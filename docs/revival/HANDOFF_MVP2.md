# MVP 2 engineering handoff (living document)

- Updated 2026-12-27. GitHub and the repository are the source of truth; this is a resume point, not a decision record.
- **Authorization:** hardware L0, software L1 (simulation only). **L2 is not approved.** Nothing here authorizes robot access, flashing, battery activation, actuation, network changes or guardrail changes. Simulation results are never physical-safety evidence.
- **Main:** `0eba26d` (PRs through #137 merged; #137 merged with owner approval).
- iPhone is the accepted MVP 1 device. A real-Safari integrated test of the MVP 2 page on iPhone and iPad is **still outstanding** (owner device check).

## Test evidence (isolated Docker suite, `tools/test-env/run.sh src`)
| Revision | Result |
|---|---|
| main `0eba26d` baseline | 1060 passed, 1 skipped |
| #138 `b86bacb` | 1085 passed, 1 skipped; CI green |
| #144 `0323b90` | 1076 passed, 1 skipped; CI green |
| #141 `f5a71e3` | updater suite 155 passed, release import check in the isolated container; CI green (tag-only packaging job not exercised by PR CI) |

## In flight (merge candidates need PR-specific owner approval; none deploys anything)
| PR | Scope | Independent review |
|---|---|---|
| #138 | #101 validated service config, install script, diagnostics source | Claude review remediated; Codex review: one blocker (diagnostics source) fixed at `b86bacb`, targeted re-review pending |
| #141 | Release tarball ships board/camera/security and teleop assets, import-verified | Claude review remediated; Codex: no blocker |
| #144 | Board policy negotiation, mismatch rejection | Claude review remediated; Codex: no blocker |
| #145 | This handoff | Codex requested these updates |
| (docs) | Owner readiness packet `OWNER_READINESS_PACKET_MVP2.md` | Pending review |

## Open follow-ups (deferred findings, with gates)
#140 P32 follow-ups. #142 doc sweep, restart policy, **pre-deployment gates (old-path config/version migration, restart behavior)**. #143 board schema data and closure checks: strict gate before releasing the board service; an offline full artifact build/extract/entrypoint smoke test is required before any release. #146: prerequisite before any non-SIM board integration (mandatory expectation, canonical evidence IDs, cached link policy, lease renegotiation).

## Decision-record state
- **#105 (P34):** owner approved the L1 development scope and draft procedure (2026-12-24). The final written procedure and all physical session approvals are outstanding. Codex's local branch (`dfa5063`, symbolic model and integration plan) is not on the remote or in this clone; if it exists it should be pushed so work is not duplicated. The simulated BENCH flow is being built from its documented design.
- **#106 (P32):** L1 implementation merged (#137); the issue was auto-closed by the merge and has been **reopened**: the final owner decision and specification acceptance are pending. L2 is not approved.
- **#108:** open, owner action (guardrail text; Claude does not edit guardrails).

## Remaining L1 software (dependency order)
1. #105 simulated BENCH characterization flow and draft procedure (in progress).
2. E5: signed-updater integration (E5.6 library), credential lifecycle (E5.1 identity, revocation, rotation).
3. E4.6 loader skeleton and fake adapter (needs decision D-A in the readiness packet).
4. Board policy follow-ups (#146), #142 and #143 gates.
5. E3 provisioning and clean DEV (blocked on Gate G3 and Ansible approval).

## Owner and hardware blockers
D-A (E4.6 route), #108, #106, #105 final procedure, P10 (E4.7 only), E1.1a battery triage, clean DEV card, physical cutoff, battery telemetry, calibration, rear-left wheel fault, board-level failsafe, security deployment verification, final acceptance. See `OWNER_READINESS_PACKET_MVP2.md`.

## Next executable task
Land the open PRs when approved; continue the #105 simulated flow, then E5 remainder.
