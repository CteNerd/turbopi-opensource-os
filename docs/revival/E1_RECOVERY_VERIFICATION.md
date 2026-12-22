# E1 — Reference Preservation: Recovery Verification Record

- Status: **E1.2 complete (D7 deferred); E1.3 complete (owner-accepted 2026-12-22); E1.4 complete.** E1 as a whole is **not** complete (see §5). Public-safe record. Network details and raw logs are in private evidence.
- Method: [REFERENCE_PRESERVATION_METHOD.md](./REFERENCE_PRESERVATION_METHOD.md). The detailed owner procedure is private.
- Evidence tags: all results here are [OBSERVED] 2026-12-21/22 unless marked otherwise.

## 1. Imaging (Gate G1) — passed

| Step | Result |
|---|---|
| Clean shutdown | Graceful poweroff. Confirmed by IP (no ping, SSH closed) and owner physical check. Battery switch OFF. |
| REF identification | 31,914,983,424 B (62,333,952 sectors). MBR. P1 FAT32 `bootfs` at sector 8,192, 536,870,912 B. P2 Linux at sector 1,056,768, 11,169,431,552 B. Matches the live discovery geometry. |
| Host side effect | macOS auto-mounted REF `bootfs` on insertion before unmount (optional fstab mitigation C1 skipped). Accepted minor risk. |
| D1 image | 60,873 × 512 KiB, no errors, written directly into an AES-256 encrypted sparse bundle (`hdiutil isencrypted`: YES) |
| D2 size | 31,914,983,424 B ✅ |
| D3 SHA-256 | `1c00288f5092bd285b1bd6195a30df292ad4a552f83d97e4a5b51ceab8d95504` |
| D4 independent re-read | identical SHA-256 ✅ |
| D5 | REF ejected, labelled, archived. **Not modified, not expanded, not booted since imaging.** |
| D6 compressed copy | `zstd` 2,726,652,539 B (8.5%); integrity test OK; decompressed SHA-256 = D3 ✅. Compressed-file SHA-256 `91beea8d15d86bf32b9609ce0494aa1f9a0f14516521464ec5df503c9b8c74bf` |
| D7 secondary copy on separate media | **Deferred** (owner-approved) until external storage is available |

## 2. Restore (Gate G2) — passed with documented deviation

| Step | Result |
|---|---|
| RECOVERY identification | 61,848,158,208 B factory exFAT card, empty; identity confirmed before every operation |
| E4 restore | 60,873 × 512 KiB written, `sync` OK, no errors |
| E5 full read-back | SHA-256 differed from D3 (`7698af1a…cecc394`) |
| E5 regional analysis | MBR+gap ✅ identical · **P1 bootfs differs** · P2 ext4 root ✅ identical · unallocated tail ✅ identical |
| E5 bootfs analysis | 32,477 differing bytes. All are attributable to macOS metadata from auto-mount after the restore: `/.fseventsd` (new) and `/.Spotlight-V100` store updates, the matching FAT/FSInfo allocations, the volume-label timestamp, and the `.fseventsd` directory entry. **365/365 non-macOS files are identical in content, size, attributes and mtime**, including `config.txt`, `cmdline.txt`, `kernel_2712.img`, `kernel8.img`, `initramfs*`, `bcm2712-rpi-5-b.dtb`, firmware, and all 323 overlays. |
| E5 decision | **The original exact-hash criterion was not met.** Accepted under an **amended criterion** with an owner-approved deviation (2026-12-22): partition table, root filesystem and unallocated region are bit-identical, and every boot file is byte-identical; the only differences are host indexing metadata. The encrypted image remains the bit-exact reference. |
| Observation | REF already contained macOS traces from an earlier host connection: a 2025-12 Spotlight store and a previously deleted `.fseventsd` entry. |

## 3. Boot verification (E7) — passed

Conditions: RECOVERY in JARVIS, Pi powered by USB-C, actuator battery switch OFF, no actuation commands sent. All checks read-only.

| Check | Discovery baseline (REF, live) | RECOVERY | Result |
|---|---|---|---|
| Model | Raspberry Pi 5 Model B Rev 1.0 | same | ✅ |
| OS / image | Debian 12; RPi reference 2023-12-05 | same | ✅ |
| Kernel | 6.6.20+rpt-rpi-2712 | same | ✅ |
| Card | 29.7 GiB, 62,333,952 sectors | 57.6 GiB, 120,797,184 sectors; **partition table identical** (p1 8,192 / 1,048,576; p2 1,056,768 / 21,815,296); ~50 GB unallocated, not expanded | ✅ as intended |
| Root FS | 89% used, ~1.2 GiB free | 88%, ~1.3 GiB free; ext4 mounted with no errors and no journal recovery | ✅ |
| Packages | 1,872 dpkg entries | 1,872 | ✅ |
| Vendor tree local diff | 1 file (threshold edit) | same | ✅ preserved |
| Release | current 0.1.18, previous 0.1.16 | same | ✅ |
| API `/health` | ok, 0.1.18 | ok, 0.1.18 | ✅ |
| UI | HTTP 200 | HTTP 200 (~1 ms) | ✅ |
| Updater config | auto-update off, stable | same | ✅ |
| Control state | disarmed, no E-stop, backends vendor | **disarmed**, E-stop not latched, deadman not triggered, mode `disabled`, backends vendor | ✅ safe |
| Devices | UVC camera, UART0, I2C-1 | present | ✅ |
| Thermal/power | no throttling | 32 °C, `throttled=0x0`, USB-C 5.02 V | ✅ |
| Networking | Baseline (details private) | unchanged | ✅ not modified |
| Failed units | 0 | 0 | ✅ |
| Known defects reproduced | Wi-Fi unit restart loop; vendor process co-owns the board link; vendor network services present | identical | Expected (D1, D6). Containment is E1.5. |
| Journald | prior unclean-shutdown note | one "uncleanly shut down" journal-file note on first boot; no filesystem errors | Benign; logged |

**Conclusion:** RECOVERY reproduces the reference environment and is now the working reference card. REF stays archived.

## 4. Offline extraction (E1.4): complete and owner-accepted (2026-12-22; not to be repeated)

**Method:**
- Ran in a Debian bookworm-slim container with `e2fsprogs` and `mtools`.
- The container ran as an unprivileged user, with no network, a read-only root, all capabilities dropped and `no-new-privileges`.
- The backup image was mounted **read-only**. Both partitions were read directly at their byte offsets: `debugfs -c` for ext4 and `mtools` for FAT. No loop devices or privileged mode were used.
- A write attempt against the image mount was refused.
- The image's SHA-256 still equals D3 afterwards.

**Output:**
- 79 files and 72 symlinks, with a SHA-256 manifest.
- Stored **only inside the encrypted backup volume**, outside the repository.
- Covered: boot configuration, unit files and enablement links, our runtime configuration and its earlier backup, the package baseline, udev and modprobe rules, vendor servo/colour/camera calibration, and vendor application and SDK sources (kept for provenance, never redistributed).

**Excluded by design:** Wi-Fi, NetworkManager and supplicant credential stores. These were listed by entry count only, never read. Editor swap files were also skipped.

**Findings (public-safe):**

| # | Finding | Impact |
|---|---|---|
| X1 | The deployed runtime config raised the **motor duty cap from 35 % to 100 %** relative to its own earlier backup | The software speed ceiling was removed. Restoring a conservative cap is a precondition for bench motion (P25). |
| X2 | The channel-3 gate is **empty and disabled**, and the block key is duplicated in the file | Confirms readiness-plan finding 2 (P23) |
| X3 | No live provider API key in the runtime config (commented placeholder only) | Reduces the key-rotation urgency for the config file. Other locations are still checked in E5/E7.5. |
| X4 | The kernel serial console is on the Pi 5 debug UART, **not** the expansion-board UART (verified live) | No console traffic reaches the motor controller. The new OS must keep this property. |
| X5 | The image enables extra services beyond those inventoried: a container runtime, VNC, printing, a modem manager, and an AP daemon (enabled, not running) | Added to the E5 least-privilege inventory |
| X6 | The runtime state directory is empty in the image | Nothing to migrate |

## 5. Remaining E1 work

| Story | Status |
|---|---|
| E1.1 Battery evidence and inspection | **Open.** Deferred to hardware triage (owner decision). No motion testing until it is done. |
| E1.2 Encrypted image + verification | Primary done. **D7 secondary copy outstanding** (deferred by the owner until external media is available) |
| E1.3 Restore + verification + REF shelved | **Complete** (owner-accepted; E5 deviation documented) |
| E1.4 Private config/calibration extraction from the image | **Complete** (2026-12-22). See §4. |
| E1.5 Vendor-service containment on RECOVERY | **Procedure v2 drafted** (private; public summary [E1_5_VENDOR_CONTAINMENT_SUMMARY.md](./E1_5_VENDOR_CONTAINMENT_SUMMARY.md)); P21 on hold |
| E1.6 Readiness-plan doc update | **Done locally** (revival update section in `docs/init/HIWONDER_TURBOPI_READINESS_PLAN.md`; commit on hold) |
| E1.7 Tracking issues | **Drafts only.** GitHub on hold pending independent review. |
