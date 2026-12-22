# ADR-0002: Idempotent Ansible provisioning before image building

- Status: Accepted (direction)
- Date: 2026-12-21

## Context
The deltas from stock Lite are small: boot parameters, packages, users, units, config, and secrets. Today they are applied by hand and have drifted. A golden image built before these deltas are stable would freeze unknowns into it.

## Decision
Provision with an **Ansible playbook run from the Mac over SSH**. It must be idempotent, support `--check --diff`, encrypt its secrets, and pull private inputs (vendor components, unit calibration) from private storage outside the repository. Image building (E9) reuses the same role definitions once provisioning has produced two consecutive clean installs with zero drift.

## Consequences
- Ansible is installed on the Mac (owner approval needed).
- Every on-device file is traceable to a role or to an encrypted secret. Hand-applied overrides are prohibited.
- First-boot identity generation must work both under provisioning and inside a later image.

## Alternatives
- Bash scripts: lower dependency cost, but making them idempotent and supporting dry runs takes more effort.
- cloud-init only: good for first boot, weak for ongoing convergence.
- Image first: rejected (see Context).

## Verification
- A second playbook run reports `changed=0`.
- `--check` on a converged host reports no changes.
- A fresh-card install reaches green health with no manual steps.
