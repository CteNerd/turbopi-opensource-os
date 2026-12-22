# JARVIS Architecture Decision Records

Format: lightweight MADR (Context, Decision, Consequences, Alternatives, Verification).

Status values: **Accepted (direction)**, meaning the review accepted the direction and details may still change; **Proposed**, meaning the owner has not yet approved it; **Superseded**.

| ADR | Title | Status |
|---|---|---|
| [0001](./0001-base-os-raspberry-pi-os-lite.md) | Raspberry Pi OS Lite as the base OS | Accepted (direction); release choice Proposed |
| [0002](./0002-ansible-provisioning-before-image-build.md) | Idempotent Ansible provisioning before image building | Accepted (direction) |
| [0003](./0003-preserve-python-runtime-and-arbiter.md) | Preserve the Python runtime and the safety arbiter | Accepted (direction) |
| [0004](./0004-jarvis-board-exclusive-hardware-owner.md) | `jarvis-board` as the exclusive software owner of motion hardware | Accepted (direction); details Proposed |
| [0005](./0005-board-level-failsafe-gate.md) | Release-blocking board-level failsafe gate | Approved (re-review 2026-12-22), rev 3 |
| [0006](./0006-security-baseline-before-physical-control.md) | Security baseline before physical control | Accepted (direction, review 2026-12-22); details Proposed |
| [0007](./0007-release-signing-and-key-protection.md) | Signed releases and signing-key protection | Accepted (direction, review 2026-12-22); details Proposed |
| [0008](./0008-vendor-dependency-provenance.md) | Vendor dependency provenance and licensing before driver work | Proposed |
| [0009](./0009-reference-preservation-and-encrypted-backup.md) | Reference preservation and encrypted backup | Accepted (direction, review 2026-12-22); details Proposed |
| [0010](./0010-core-boundary-intents-and-leases.md) | JARVIS Core boundary: intents and leases, never actuation | Accepted (direction); details Proposed |
| [0011](./0011-networkmanager-canonical-networking.md) | NetworkManager-canonical networking with single-radio recovery AP | Accepted (direction, review 2026-12-22); details Proposed |
| [0012](./0012-hardware-authorization-levels.md) | Hardware authorization levels L0–L5, battery-protection rule, staged calibration | Approved (re-review 2026-12-22), rev 2 |
