# JARVIS Revival — Planning Documents

Status: **Architecture approved for implementation** (independent re-review, 2026-12-22). Sprint 1 is approved at L1, simulation only. **No physical hardware operation or deployment is authorized.**
|---|---|
| [REVIEW_REMEDIATION_MATRIX.md](./REVIEW_REMEDIATION_MATRIX.md) | Maps each review finding R01–R14 to its changes and acceptance criteria |
| [REVIEW_PACKET.md](./REVIEW_PACKET.md) | Guide for the re-review |
| [JARVIS_REVIVAL_DISCOVERY.md](./JARVIS_REVIVAL_DISCOVERY.md) | Phase 0 discovery report (v2, point in time) |
| [adr/](./adr/README.md) | Architecture decision records 0001–0012 |
| [JARVIS_BOARD_INTERFACE.md](./JARVIS_BOARD_INTERFACE.md) | `jarvis-board` interface v2: state machine, leases, replay, config integrity, battery monitor |
| [BOARD_CONTRACT_V1.md](./BOARD_CONTRACT_V1.md) | `jarvis-board` wire contract v1 (S1-5): JSON Schemas, vectors, grants, compatibility policy, P33 policy profiles |
| [PROVENANCE.md](./PROVENANCE.md) | Interim vendor-SDK provenance and contributor exposure record (ADR-0008 §3, P11) |
| [BACKLOG.md](./BACKLOG.md) | Epics, tracks, authorization levels, acceptance criteria |
| [SPRINT_01_SIMULATION.md](./SPRINT_01_SIMULATION.md) | First simulation-only sprint, issue-ready |
| [SIMULATION_WORKPLAN.md](./SIMULATION_WORKPLAN.md) | What can proceed per track |
| [PROVISIONING_DESIGN.md](./PROVISIONING_DESIGN.md) | Ansible provisioning design (rev 2) |
| [REGRESSION_TEST_PLAN.md](./REGRESSION_TEST_PLAN.md) | Test isolation, CI and defect regression tests |
| [REFERENCE_PRESERVATION_METHOD.md](./REFERENCE_PRESERVATION_METHOD.md) | Backup and restore method (public summary) |
| [E1_RECOVERY_VERIFICATION.md](./E1_RECOVERY_VERIFICATION.md) | E1 imaging, restore, boot and extraction record |
| [E1_5_VENDOR_CONTAINMENT_SUMMARY.md](./E1_5_VENDOR_CONTAINMENT_SUMMARY.md) | Vendor containment (public summary; procedure private) |
| [DECISIONS_PENDING.md](./DECISIONS_PENDING.md) | Decision register |

hardware triage is deferred |
| [REVIEW_PACKET.md](./REVIEW_PACKET.md) | Guide for the independent review of this directory |

Private operational evidence (network details, security findings, raw command output, owner log) is deliberately kept **outside** this repository, in the owner's private storage. It must never be copied here.
