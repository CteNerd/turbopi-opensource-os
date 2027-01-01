# Minimum clean DEV card: provisioning plan

- Prepared 2027-01-01. **Plan only. Nothing here has been run, and nothing here is authorized.** Hardware stays L0, software L1.
- Purpose: the smallest clean target for the first L2 telemetry-only session (`L2_OWNER_ACTIONS.md` action 6). It is **not** E3: no Ansible, services, UI, network setup or updater, and it meets none of the E3 acceptance criteria.
- The owner runs every command. Stages are approved separately, and each stops on the first unexpected result.

## 1. Decisions needed first
| # | Decision | Recommendation |
|---|---|---|
| D1 | **Hand-run setup.** ADR-0002 requires Ansible and prohibits hand-applied changes, but those roles are not built | Accept a one-time exception for this disposable card, with every command logged. Reflash it once E3 exists |
| D2 | **OS release.** ADR-0001 prefers Debian 13 (Python 3.13) and allows the Bookworm Lite release as fallback | Use the fallback. Its Python 3.11 is the only version our tests run on |
| D3 | **Gate G3:** overwrite the DEV card | Approve only after the card checks in stage A |
| D4 | **Where to provision** | A spare Raspberry Pi 5 if you have one, for stages B to D. Otherwise the robot's Pi, which also needs robot-access approval |

## 2. Prerequisites
- The battery switch is OFF and the pack is disconnected throughout. The Pi runs from its own USB-C supply.
- REF and RECOVERY cards are out of the room before any card is written.
- A blank DEV card of 16 GB or more, a card reader, a USB stick, a USB keyboard, an HDMI display and an Ethernet cable.
- Raspberry Pi Imager already on the Mac. Installing it needs approval.
- #170 merged and main CI green. `COMMIT` below is that full main commit ID.
- Wi-Fi and SSH are never set up. Work is at the local console, and Ethernet is connected only for stage C.

## 3. Stages

### Stage A: prepare and flash (Mac)
Image: `2027-01-01-raspios-bookworm-arm64-lite.img.xz`, from the official `raspios_oldstable_lite_arm64` download folder. Published SHA-256:
`ecabbd78ef1b490e2541b0142abe631f6bd336c4793d4c0a486ceec22cc199ca`

```sh
shasum -a 256 2027-01-01-raspios-bookworm-arm64-lite.img.xz      # must equal the value above
git -c core.autocrlf=false archive --format=tar --prefix=src-tree/ -o jarvis.tar COMMIT  # in a clean clone
shasum -a 256 jarvis.tar                                          # write this down; copy jarvis.tar to the USB stick
diskutil list external physical                                   # before inserting the DEV card
diskutil list external physical                                   # after: exactly one new disk, of the expected size
```
**Stop** if more than one disk is new, the size is wrong, or the card holds any partition you do not recognise.

Flash with Imager: *Use custom* image, the DEV card, **no OS customisation**. Let it verify. Then, before the first boot, edit `cmdline.txt` on the boot partition. Keep it on one line:
- remove `console=serial0,115200`, so no login prompt is ever sent to a serial port;
- add `systemd.mask=rpi-eeprom-update.service`, so first boot cannot update the Pi's bootloader. That update is stored on the Pi, and reflashing the card would not undo it.

**Rollback:** reflash or discard the card. Nothing else has changed.

### Stage B: first boot, offline (console)
No Ethernet. Boot and create the local user when asked.
```sh
cat /proc/cmdline                                  # no serial console; the mask is present
systemctl is-enabled rpi-eeprom-update.service     # masked or masked-runtime
sudo systemctl mask rpi-eeprom-update.service
vcgencmd bootloader_version                        # write this down
python3 --version                                  # 3.11.x
sudo systemctl disable --now avahi-daemon.service avahi-daemon.socket bluetooth.service
systemctl is-active ssh                            # inactive
rfkill list                                        # Wi-Fi blocked
```
**Stop** if the EEPROM service is not masked or a serial console is listed.
**Rollback:** `sudo systemctl unmask …` or `enable --now …` for the unit concerned, or reflash.

### Stage C: one package (Ethernet on, then off)
```sh
sudo apt-get update
sudo apt-get install -y --no-install-recommends minisign     # no general upgrade: it could pull new firmware
dpkg-query -W minisign && ls -l /usr/bin/minisign
```
Unplug Ethernet and leave it unplugged.
```sh
ip -br addr                                        # only loopback has an address
```
**Rollback:** `sudo apt-get purge -y minisign`, or reflash.

### Stage D: install the software, simulation only (console)
`REL` is the first 12 characters of `COMMIT`. Mount the USB stick read-only at `/mnt`.
```sh
sudo mount -o ro /dev/sdX1 /mnt                    # X from lsblk
sha256sum /mnt/jarvis.tar                          # must equal the value from stage A
sudo install -d -m 0755 /opt/jarvis/releases/REL/bin /etc/jarvis
sudo tar -xf /mnt/jarvis.tar -C /opt/jarvis/releases/REL --strip-components=1 --no-same-owner
sudo chmod -R u=rwX,go=rX /opt/jarvis/releases/REL
sudo tee /opt/jarvis/releases/REL/bin/jarvis-board >/dev/null <<'EOF'
#!/bin/sh
cd /opt/jarvis/current/src || exit 1
exec /usr/bin/python3 -B -m board "$@"
EOF
sudo chmod 0755 /opt/jarvis/releases/REL/bin/jarvis-board
sudo ln -sfn releases/REL /opt/jarvis/current
sudo install -m 0644 /opt/jarvis/current/system/board/jarvis-board.sysusers /etc/sysusers.d/jarvis-board.conf
sudo systemd-sysusers /etc/sysusers.d/jarvis-board.conf
id jarvis-board                                    # not in dialout, gpio, i2c, spi or sudo
```
Check it in simulation, as the daemon user. No device is opened:
```sh
sudo -u jarvis-board env HOME=/tmp sh -c 'cd /opt/jarvis/current/src && PYTHONPATH=.:../tools/r21 python3 -B -m unittest -q \
  board.test_l2_session board.test_l2_preflight board.test_l2_recovery board.test_exclusivity board.test_state_files'
sudo -u jarvis-board sh -c 'd=$(mktemp -d); mkdir -m 700 $d/s $d/st
  timeout 5 /opt/jarvis/current/bin/jarvis-board --socket $d/s/control.sock --state-dir $d/st; echo "exit $?"'
```
Expected: `OK`, then `exit 0` or `exit 124` with no error text. No unit is installed, so nothing starts at boot.

**Rollback:**
```sh
sudo rm /etc/sysusers.d/jarvis-board.conf /opt/jarvis/current
sudo rm -r /opt/jarvis/releases/REL                # only this release
sudo userdel jarvis-board; sudo userdel jarvis-api; sudo groupdel jarvis-board-ipc
```
or reflash.

### Stage E: closing check
```sh
vcgencmd bootloader_version                        # unchanged from stage B
sudo ss -tulpn                                     # no listener beyond loopback; explain anything else
systemctl list-unit-files 'jarvis*' 'turbopi*'     # none
sudo systemctl poweroff
```
Record the image hash, `COMMIT`, tar hash, package version and every command and result privately. Label the card DEV.

## 4. Left out on purpose
Each needs its own approval, exact commands and rollback, after the item it waits for:

| Later step | Waits for |
|---|---|
| Enable the board's serial port, set the device rule and install the L2 unit | Stages A to E passed; device values from the private record. **Enabling the port changes the signal lines to the motor board**, so it is not a harmless setting |
| Serial library and private adapter | Vendor SDK material, adapter review and hashes |
| Owner public key at `/etc/jarvis/l2-owner.pub` | The owner creates the key pair. The private key never touches the card |
| Preflight, then any session | All of the above, #108, battery triage, protection plan and protocol |

## 5. Not yet verified
- No command here has run on a Raspberry Pi. The launcher and the simulation checks were rehearsed only in the isolated Python 3.11 test container.
- The EEPROM service name and its behaviour at first boot come from general documentation. Stage B checks them.
- A newer Bookworm image may replace this one. If so, update the file name and hash here before approval.
