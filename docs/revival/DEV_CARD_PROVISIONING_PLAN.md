# Minimum clean DEV card: provisioning plan

- Prepared 2027-01-01; §2a/§2b and Stage A updated the same day after the private adapter was completed (L1, pty-tested only). **Plan only. Nothing here has been run, and nothing here is authorized.** Hardware stays L0, software L1.
- Purpose: the smallest clean target for the first L2 telemetry-only session (`L2_OWNER_ACTIONS.md` action 6). It is **not** E3: no Ansible, services, UI, network setup or updater, and it meets none of the E3 acceptance criteria.
- The owner runs every command. Stages are approved separately, and each stops on the first unexpected result.

## 1. Owner decisions (2027-01-01, planning only)
None of these authorizes formatting, installation, robot access or battery activation.

| # | Decision | State |
|---|---|---|
| D1 | **Hand-run setup** | **Approved as a one-time exception to ADR-0002, for this DEV card only.** Every step is logged (section 6). Reflash the card once the Ansible roles exist |
| D2 | **OS release** | **Raspberry Pi OS Lite, Bookworm** (the ADR-0001 fallback), **subject to the compatibility checks in section 2a** |
| D3 | **Gate G3:** overwrite the DEV card | **Deferred** until the spare card is positively identified (section 2b) and this plan is merged |
| D4 | **Where to provision** | **The existing JARVIS Raspberry Pi**, unless a compatible spare is available. Needs robot-access approval before stage B |

## 2. Prerequisites
- The battery switch is OFF and the pack is disconnected throughout. The Pi runs from its own USB-C supply.
- REF and RECOVERY cards are out of the room before any card is written.
- A blank DEV card of 16 GB or more, a card reader, a USB stick, a USB keyboard, an HDMI display and an Ethernet cable.
- Raspberry Pi Imager already on the Mac. Installing it needs approval.
- #170 merged and main CI green. `COMMIT` below is that full main commit ID.
- Wi-Fi and SSH are never set up. Work is at the local console, and Ethernet is connected only for stage C.

### 2a. Compatibility checks (before Gate G3)
| Check | How | Who | Result |
|---|---|---|---|
| The image supports this Pi model | The image's published package list includes the Raspberry Pi 5 kernel. Confirm the model printed on the board | Owner | **Image side confirmed** (kernel 6.12.x, Raspberry Pi 5 support). **Board model:** every earlier record (discovery and the recovery verification, read-only at L0) gives Raspberry Pi 5 Model B Rev 1.0, 8 GB, the model the reference card booted. Remaining before Gate G3: the owner reads the model printed on the board, with everything unpowered, and records it privately. A different model returns D2 to the owner |
| The SDK runs on the image's Python (3.11.2, from the same list) | Read the SDK files and their imports; nothing is executed on the robot | Claude | **Done (by reading and in the isolated Python 3.11 container):** the one SDK module needs only the standard library and a serial module; the private adapter and its pseudo-terminal tests run on Python 3.11. Not yet run on the image itself |
| The serial library version matches | `python3-serial` is not in the image | Claude | **Closed, no longer needed:** the private adapter supplies its own stand-in for the serial module on the daemon's descriptor, so no serial package is installed and no version comparison remains |
| The SDK works on a descriptor that is already open, and its construction commands nothing | Read it, then test against a pseudo-terminal in the isolated container | Claude | **Done at L1:** works through the stand-in; construction and import send nothing (pseudo-terminal tests, independent review). **Not established:** the real port's control-line behaviour and the board's reaction at open; those stay L2 items (`L2_OWNER_ACTIONS.md` §4) |

No check failed, so D2 stands. Behaviour on the real board stays unknown until a separately approved L2 step.

### 2b. Identifying the DEV card (read-only, before Gate G3)
1. REF and RECOVERY stay in their labelled storage, out of the room.
2. Record the candidate's brand, printed capacity and markings. They must differ from the private records for REF and RECOVERY, or the card needs another positive proof.
3. Insert it in the Mac. If macOS offers to initialise it, choose **Ignore**. Then run `diskutil list external physical` and `diskutil info /dev/diskN`.
4. Record the size and partitions. **Stop** if it holds a Linux partition or any data you do not recognise.
5. Eject it, and label it DEV only once all of this agrees.

**Result (owner, 2027-01-01):** the spare card was identified by removal and reinsertion: 61.8 GB (well over the 16 GB minimum), ExFAT, macOS metadata only, no Linux partition. Device node and card markings are in the owner's private record. That completes §2b. Gate G3 remains **deferred**: it needs this plan merged and the owner's explicit approval, and the node must be re-checked (it can change) immediately before Stage A.

### 2c. Using the JARVIS Pi
- Shut down normally and remove USB-C power before changing cards. Return the card that was fitted to its labelled storage.
- **The motor board may still have power with the battery switch OFF.** It reported about 5.55 V in that state (`JARVIS_REVIVAL_DISCOVERY.md`), so it may be fed from the Pi. **Recommended:** the owner unplugs the motor board from the Pi before stage B and reconnects it only for the later, separately approved serial step.
- If it stays connected: wheels lifted, head clear, owner present. **Stop and remove USB-C power** on any movement, sound or unexpected light.
- **Rollback:** power off, remove the DEV card and refit the previous card. The Pi's bootloader is the one thing outside the card, which is why stage A blocks its update.

## 3. Stages

### Stage A: prepare and flash (Mac)
**Not approved.** Steps A1 to A3 only download and verify files. Steps A4 onward overwrite the card and need Gate G3 and approval to install Raspberry Pi Imager. Stop at the first unexpected result.

Image: `2027-01-01-raspios-bookworm-arm64-lite.img.xz` (Raspberry Pi OS Lite, Bookworm, ARM64; kernel 6.12.x, Debian 12), from the official `raspios_oldstable_lite_arm64` download folder. Published download size 438255116 bytes. Published SHA-256:
`ecabbd78ef1b490e2541b0142abe631f6bd336c4793d4c0a486ceec22cc199ca`
Checked on 2027-01-01 against both the `.sha256` file and the image's `.os.json` in that folder. Both come from the same site, so they catch a corrupt or partial download but not a compromised mirror. The folder also holds a `.sig` signature; verifying it is optional and needs the publisher's key from an independent source, which this plan does not supply.

**A1. Download into a new empty folder** (network on the Mac only; nothing else). `mkdir` without `-p` refuses a folder that already exists, and the `&&` chain stops if either `mkdir` or `cd` fails. **Stop** in that case: choose another name and never reuse a folder that holds anything else.
```sh
mkdir ~/jarvis-dev-card && cd ~/jarvis-dev-card && pwd      # must print the new folder
B=https://downloads.raspberrypi.com/raspios_oldstable_lite_arm64/images/raspios_oldstable_lite_arm64-2027-01-01
curl -fLO "$B/2027-01-01-raspios-bookworm-arm64-lite.img.xz"
curl -fLO "$B/2027-01-01-raspios-bookworm-arm64-lite.img.xz.sha256"
ls -l 2027-01-01-raspios-bookworm-arm64-lite.img.xz      # 438255116 bytes
```
**A2. Verify the checksum** (both must match; a mismatch means delete the file and stop):
```sh
shasum -a 256 2027-01-01-raspios-bookworm-arm64-lite.img.xz
cat 2027-01-01-raspios-bookworm-arm64-lite.img.xz.sha256
echo "ecabbd78ef1b490e2541b0142abe631f6bd336c4793d4c0a486ceec22cc199ca  2027-01-01-raspios-bookworm-arm64-lite.img.xz" | shasum -a 256 -c -
```
**A3. Build the software archive** from a clean clone, so the card gets exactly what was reviewed:
```sh
git -c core.autocrlf=false archive --format=tar --prefix=src-tree/ -o jarvis.tar COMMIT  # COMMIT = full main commit ID, #170 included
shasum -a 256 jarvis.tar                          # write this down; copy jarvis.tar to the USB stick
```
**A4. Re-identify the card** (Gate G3 approved; REF and RECOVERY out of the room). **Take the baseline listing with the DEV card NOT inserted**, then insert it. If macOS offers to initialise it, choose **Ignore**:
```sh
diskutil list external physical                   # 1. baseline: the DEV card is not inserted yet
                                                  # 2. now insert the DEV card
diskutil list external physical                   # 3. exactly one new disk versus the baseline: 61.8 GB, ExFAT, macOS metadata only
diskutil info /dev/diskN                          # N from the listing, read it again now; do not reuse an old number
```
**Stop** if more than one disk is new, the size differs, or the card holds any partition or file you do not recognise.

**A5. Flash with Raspberry Pi Imager:** *Use custom* image (the file from A1), the DEV card only, **no OS customisation**, let it verify. Imager ejects the card when it finishes. **Reinsert it now** (remove it and insert it again, or unplug and replug the reader): `cmdline.txt` sits on the small boot partition, which macOS mounts only on insertion. If macOS says the disk is not readable (it cannot read the Linux root partition), choose **Ignore**, never Initialize.

**A6. Edit `cmdline.txt` on the boot partition** (the volume that appeared after the reinsertion in A5, normally named `bootfs`) before the first boot. Use a plain-text editor such as `nano` in Terminal, never TextEdit's rich text. Keep it on one line:
- remove `console=serial0,115200`, so no login prompt is ever sent to a serial port;
- add `systemd.mask=rpi-eeprom-update.service`, so first boot cannot update the Pi's bootloader. That update is stored on the Pi, and reflashing the card would not undo it.

Check the result with `cat /Volumes/bootfs/cmdline.txt` (one line; the serial console entry gone; the mask present). Eject with `diskutil eject /dev/diskN` (N read again), label the card DEV, and stop. **Booting it is Stage B and needs separate approval.**

**Rollback:** reflash or discard the card. Nothing else has changed. The download folder is the one A1 created and nothing else; check `pwd` and `ls` show only the files from A1 before deleting it.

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
sudo -u jarvis-board env HOME=/tmp sh -c 'cd /opt/jarvis/current/src && export JARVIS_R21_GUARD=1 PYTHONPATH=.:../tools/r21
  python3 -B -c "import r21_guard, builtins; print(\"guard on:\", builtins.open is not r21_guard._real_open)"
  python3 -B -m unittest -q \
  board.test_l2_session board.test_l2_preflight board.test_l2_recovery board.test_exclusivity board.test_state_files'
sudo -u jarvis-board sh -c 'd=$(mktemp -d); mkdir -m 700 $d/s $d/st
  export JARVIS_R21_GUARD=1 PYTHONPATH=/opt/jarvis/current/tools/r21
  timeout 5 /opt/jarvis/current/bin/jarvis-board --socket $d/s/control.sock --state-dir $d/st; echo "exit $?"'
```
`JARVIS_R21_GUARD=1` makes Python refuse hardware device opens and vendor SDK imports. **Stop** unless the first line is `guard on: True`.

Expected: `guard on: True`, `OK`, then `exit 0` or `exit 124` with no error text. No unit is installed, so nothing starts at boot.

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
| Private adapter and the vendor module it wraps (no serial library) | Written privately and reviewed at L1. **Installing the files** is its own approval (commands and rollback: private directory, modes, owner, hash checks; no device is opened) and waits only for Stages A to E. It is not held back by the physical gates in `L2_OWNER_ACTIONS.md` §4: the pre-session hardware checks (device-exclusivity record, line behaviour) are entry conditions for a *session* and are settled through preflight, and the A5/A6 evidence is produced *by* sessions that need the adapter installed first |
| Owner public key at `/etc/jarvis/l2-owner.pub` | The owner creates the key pair. The private key never touches the card |
| Preflight, then any session | All of the above, #108, battery triage, protection plan and protocol |

## 5. Not yet verified
- The private adapter has run only against pseudo-terminals in the isolated container, never on a Raspberry Pi or a real serial port.
- No command here has run on a Raspberry Pi. The launcher and the simulation checks were rehearsed only in the isolated Python 3.11 test container.
- The EEPROM service name and its behaviour at first boot come from general documentation. Stage B checks them.
- A newer Bookworm image may replace this one. If so, update the file name and hash here before approval.

## 6. Step log (kept privately)
One line per command: time, stage, exact command, result (pass, fail or stop), and any deviation with its reason. Keep it with the private records, not in this repository. A step that is not logged did not happen, and a deviation stops the stage until the owner has accepted it.
