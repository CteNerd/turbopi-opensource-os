# ADR-0009: Reference preservation and encrypted backup

- Status: Proposed
- Date: 2026-12-21

## Context
The original 32 GB card (REF) is the only copy of the working vendor and TurboPi environment, including unit calibration. It contains credentials (Wi-Fi, provider key) and vendor proprietary files. It has experienced unclean shutdowns.

## Decision
- **Media roles:**
  - REF: original 32 GB card, preserved.
  - RECOVERY: 64 GB card, verified restore.
  - DEV: 64 GB card, clean JARVIS OS.
- **Offline imaging only**, after a clean shutdown, using the Mac's USB reader. No live imaging from the running robot, and no sudo on the robot.
- **Encryption at rest for everything derived from REF.**
  - The raw image is written directly into an AES-256 encrypted APFS sparse bundle (`hdiutil`).
  - Compressed copies and extracted archives live only inside encrypted containers.
  - The passphrase is kept in the owner's password manager, not in the login keychain.
- **Verification:**
  1. The image size equals the device size.
  2. SHA-256 of the image.
  3. A second independent read of REF matches.
  4. The restore to RECOVERY reads back matching for the image length.
  5. RECOVERY boots, with motor power off, to a healthy API.
- **REF is not modified:** no expansion, no cleanup, no boot after imaging unless needed for recovery. It is stored labelled in an anti-static bag. RECOVERY becomes the working reference.
- **Second copy:** an encrypted compressed image on separate media (owner choice: external drive or encrypted cloud object).
- **Calibration and config extraction** from the image through a read-only loop mount in a Linux VM. Outputs go into encrypted private storage.

## Consequences
- The macOS host may attach and mount REF's FAT boot partition on insertion. This can write filesystem metadata. The checklist mitigates it with an immediate unmount and an optional fstab `noauto` rule, and the residual risk is accepted and recorded.
- About 32 GB of encrypted space is needed on the Mac, plus the secondary copy.

## Verification
The checklist records each hash and the boot-test results in the owner's log (private).
