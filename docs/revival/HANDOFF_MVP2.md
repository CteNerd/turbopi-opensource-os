# MVP 2 engineering handoff (living document)

- Updated 2026-12-27. GitHub and the repository are the source of truth; this is a resume point, not a decision record.
- **Authorization:** hardware L0, software L1 (simulation only). **L2 is not approved.** Nothing here authorizes robot access, flashing, battery activation, actuation, network changes or guardrail changes. Simulation results are never physical-safety evidence.
- **Main:** `0eba26d` (PRs through #137 merged; #137 merged with owner approval).
- iPhone is the accepted MVP 1 device. A real-Safari integrated test of the MVP 2 page on iPhone and iPad is **still outstanding** (owner device check).

## Test evidence (isolated Docker suite, `tools/test-env/run.sh src`; CI "Unit tests" on the same head)
| PR / head | Isolated suite | CI |
|---|---|---|
| main `0eba26d` baseline | 1060 passed, 1 skipped | |
| #138 `b86bacb` | 1085 passed, 1 skipped | green |
| #141 `f5a71e3` | updater suite 155 passed; release import check in the isolated container (tag-only packaging job not exercised by PR CI) | green |
| #144 `0323b90` | 1076 passed, 1 skipped | green |
| #148 `ef12503` | 149 control tests; suite 1106 before the last fix | green |
| #150 `c86b1a7` | 1098 passed, 1 skipped; combined with #138 in a throwaway local merge: 1116 passed, 1 skipped | green |
| #152 `6e9592a` | 1075 passed before follow-ups; security suite 180 passed after | green |
| #154 `1481137` | 1090 passed, 1 skipped | pending when written |
Simulation results are plumbing evidence only; none is physical-safety evidence.

## In flight (merge candidates need PR-specific owner approval; none deploys anything)
| PR | Scope | Independent review and disposition |
|---|---|---|
| #138 | #101 validated service config, installer, diagnostics source | Claude remediated; Codex blocker (diagnostics source) fixed and verified. **Ready for owner approval/merge.** Follow-up #142 |
| #141 | Release tarball ships board/camera/security and teleop assets, import-verified | Claude remediated; Codex no blocker. **Ready.** Follow-up #143 |
| #144 | Board policy negotiation, mismatch rejection | Claude remediated; Codex no blocker. **Ready.** Follow-up #146 |
| #145 | This handoff | Updated to this state |
| #147 | Owner readiness packet; BENCH (D-A) separated from floor driving (D-B); A9/A10 blocked until D-B | Claude blockers fixed; Codex boundary blocker addressed |
| #148 | #105 simulated BENCH characterization (SIM sink only) | Claude blockers fixed; Codex abort/apply ordering fixed with a leaf output lock and deterministic interleaving tests. Gates #149 |
| #150 | E5.6 signed updater integration | Claude blockers fixed (manifest bound to requested version; verified bytes are the extracted bytes). Codex: manual update flow now carries signed metadata and refuses unsigned releases clearly; unsigned is honoured only in SIM mode (API and updater share the policy). Pre-deployment gates #151 |
| #152 | Credential lifecycle (rotate, expiring, purge) | Claude: no blockers; follow-ups #153. Codex review not requested |
| #154 | E4.8 board battery report forwarding | Claude: no blockers. Codex: OK reports must be complete, the board's sample age counts, cached re-reads never renew freshness (all implemented with tests in this PR). Remaining items #155 (before L2) |

## Open follow-ups (deferred findings, with gates)
#140 P32 follow-ups. #142 doc sweep, restart policy, **pre-deployment gates (old-path config/version migration, restart behavior)**. #143 board schema data and closure checks: strict gate before releasing the board service; an offline full artifact build/extract/entrypoint smoke test is required before any release. #146: prerequisite before any non-SIM board integration (mandatory expectation, canonical evidence IDs, cached link policy, lease renegotiation). #149: gates before any hardware sink or API entry for characterization. #151: signed-updater pre-deployment gates (baseline seed, authorized rollback, key rotation wiring, crash window, locking, redirects). #153: credential store cross-process lock before any scheduled purge/rotate. #155: battery mirror gates before L2 (backend selection source, I/O under the arbiter lock, section 8 latch semantics). The #138 x #150 combined-config test lives only in a throwaway merge; add it after #138 lands.

## Decision-record state
- **#105 (P34):** owner approved the L1 development scope and draft procedure (2026-12-24). The final written procedure and all physical session approvals are outstanding. Codex's local branch (`dfa5063`, symbolic model and integration plan) is not on the remote or in this clone; if it exists it should be pushed so work is not duplicated. The simulated BENCH flow is being built from its documented design.
- **#106 (P32):** L1 implementation merged (#137); the issue was auto-closed by the merge and has been **reopened**: the final owner decision and specification acceptance are pending. L2 is not approved.
- **#108:** open, owner action (guardrail text; Claude does not edit guardrails).

## Remaining L1 software (dependency order)
1. Land the PRs above when approved; then add the #138 x #150 combined config test.
2. E4.6 loader skeleton and fake adapter (needs D-A in the readiness packet).
3. Follow-up issues #146, #149, #151, #153, #155, #142, #143 by gate (several are required before L2).
4. E3 provisioning and clean DEV (blocked on Gate G3 and Ansible approval).
Done in simulation: #105 flow (#148), signed updater (#150), credential lifecycle (#152), board battery forwarding (#154), pending merge.

## Owner and hardware blockers
D-A (BENCH-only E4.6 route; floor driving needs the separate decision D-B and is blocked until then), #108, #106, #105 final procedure, P10 (E4.7 only), E1.1a battery triage, clean DEV card, physical cutoff, battery telemetry, calibration, rear-left wheel fault, board-level failsafe, security deployment verification, final acceptance. See `OWNER_READINESS_PACKET_MVP2.md`.

## Next executable task
Owner approves and merges #138, #141, #144 (then the rest by PR); owner decisions D-A, #108, #106 in the packet. Next software: E4.6 loader and fake adapter once D-A is decided.
