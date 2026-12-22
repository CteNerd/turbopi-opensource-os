# Reference preservation method (public summary)

- Status: Executed for E1.2/E1.3 (see [E1_RECOVERY_VERIFICATION.md](./E1_RECOVERY_VERIFICATION.md)). Implements [ADR-0009](./adr/0009-reference-preservation-and-encrypted-backup.md).
- The step-by-step owner procedure is kept in the owner's private storage, per review remediation R05: exact commands, device identifiers, battery-inspection log and confirmation gates. This page describes the method only.

## Media roles
| Card | Role |
|---|---|
| **REF** | The original card. Imaged once, then archived permanently. Never written, expanded or booted again. |
| **RECOVERY** | A restored copy of REF. The working reference. |
| **DEV** | Reserved for the clean JARVIS OS (E3). Untouched until Gate G3. |

## Method
1. **Hardware safety first.** The actuator battery switch is OFF, and the battery is inspected and documented before any decision about charging. A single voltage reading never declares a pack healthy. Per-cell measurement, physical inspection and a telemetry-versus-meter comparison are required (E1.1).
2. **Clean shutdown** of the robot, confirmed by network checks and physical observation before the card is removed.
3. **Gate G1, identify then image.** The source device is identified by size, partition layout and physical attributes. The owner confirms the identifiers explicitly, then images the whole card, read-only, **directly into an encrypted container** (AES-256). No plaintext copy exists at any point.
4. **Verify.** SHA-256 of the image, an independent second read of the source, and a compressed copy whose decompressed hash must match.
5. **Gate G2, restore.** The destination device is identified and confirmed by the owner, then the image is written and read back. A verification difference is localized by per-region hashing (partition table, each partition, unallocated space) and analyzed at file level before acceptance.
6. **Offline extraction** of configuration and calibration (E1.4): a network-isolated, unprivileged container reads the encrypted image read-only. Output stays in encrypted storage. Credential stores are excluded.
7. **Secondary copy (D7)** on separate media. Outstanding; deferred until external media is available.

## Lessons recorded
- Desktop hosts may auto-mount the FAT boot partition on insertion and write indexing metadata. Prevent auto-mount before inserting cards, or expect and analyze FAT-only differences. This happened during E1.3 and is documented as an owner-approved deviation.
