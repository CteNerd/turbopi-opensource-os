# MVP 2 engineering handoff (living document)

- Updated 2026-12-29 against main `da360d4`. GitHub and the repository are the source of truth; this is a resume point, not a decision record.
- **Authorization:** hardware L0, software L1 (simulation only). **L2 is not approved.** Nothing here authorizes robot access, flashing, battery activation, actuation, network changes or guardrail changes. Simulation results are plumbing evidence, never physical-safety evidence.
- iPhone is the accepted MVP 1 device. A real-Safari integrated test of the MVP 2 page on iPhone and iPad is **still outstanding** (owner device check, packet A4/A10).
- Full isolated suite on main `da360d4` (`tools/test-env/run.sh src`): **1203 passed, 1 skipped.**

## Merged since the last handoff (each merge was owner-approved per PR)
| PR | Merge | What | Final review disposition | Follow-ups |
|---|---|---|---|---|
| #137 | `0eba26d` | P32 telemetry-only restriction | Claude and Codex blockers fixed | #140 |
| #138 | `2f67040` | Validated service config, installer, diagnostics source | Claude remediated; Codex diagnostics blocker fixed and verified | #142 |
| #141 | `3518e3b` | Release tarball ships board/camera/security and teleop assets, import-verified | Claude remediated; Codex no blocker | #143 |
| #144 | `946fdb0` | Board policy negotiation, mismatch rejection | Claude remediated; Codex no blocker | #146 |
| #148 | `a7bd974` | #105 simulated BENCH characterization (SIM sink only); abort/apply mutually exclusive | Claude blockers fixed; Codex ordering blocker fixed with deterministic interleaving tests | #149 |
| #150 | `753eec0` | Signed updater integration; manual update flow carries signed metadata; unsigned only in SIM | Claude blockers fixed (manifest bound to requested version, verified bytes extracted); Codex findings fixed | #151 |
| #152 | `c9d77d5` | Credential rotation, expiry report, purge | Claude: no blockers; Codex review not requested | #153 |
| #154 | `e90701a` | Board battery report forwarding; complete-report, source-age, cache and malformed-report fail-closed rules | Claude: no blockers; Codex findings fixed (final one: malformed new report fails closed immediately) | #155 |
| #147 | `da360d4` | Owner readiness packet (BENCH D-A separated from floor-driving D-B) | Claude and Codex findings fixed | |

Not merged: **#145** (this document). Evidence per PR was the isolated suite on the PR head plus green CI; the tag-only release packaging job is not exercised by PR CI.

### Combined configuration/updater regression: status correction
I earlier reported this test as "#156". **There is no PR #156**: the `gh pr create` call returned the existing #154 URL and I did not notice. The test (`TestCombinedWithValidatedConfig` in `src/updater/test_signed_gate.py`: file mode reads the validated snapshot and ignores a hostile environment; unsigned exception honoured only in SIM; a bad boolean never disables signing) is committed and pushed on branch `mvp2/combined-config-updater-test` (suite with it: 1181 passed, 1 skipped on the older main) but is **not on main**. The merged code was verified together on main `da360d4` by the 1203-test suite; only this specific regression test is outstanding. Landing it needs a small test-only PR, which waits for your instruction.

## Open follow-ups (deferred findings, with gates)
#140 P32. #142 doc sweep, restart policy, pre-deployment gates (old-path config/version migration, restart behavior). #143 board schema data and closure checks; an offline full artifact build/extract/entrypoint smoke test before any release. #146 before any non-SIM board integration (mandatory expectation, canonical evidence IDs, cached link policy, lease renegotiation). #149 gates before any hardware sink or API entry for characterization. #151 signed-updater pre-deployment gates (baseline seed, authorized rollback, key rotation wiring, crash window, locking, redirects). #153 credential-store cross-process lock before any scheduled purge/rotate. #155 battery-mirror gates before L2 (backend selection source, I/O under the arbiter lock, section 8 latch semantics).

## Decision-record state
- **#105 (P34):** owner approved the L1 development scope and draft procedure (2026-12-24); the simulated flow is merged (#148). The issue was auto-closed by that merge and is **reopened**: the final written procedure and all physical session approvals are outstanding. Codex's local branch (`dfa5063`) is not on the remote.
- **#106 (P32):** L1 implementation merged (#137). Final owner decision and specification acceptance pending. L2 is not approved.
- **#108:** open, owner action (battery-switch guardrail wording; Claude does not edit guardrails).

## Remaining critical path to physical teleoperation
**Software (L1, no owner decision needed to start):**
1. Land the combined-config regression test (needs your go-ahead for the test-only PR).
2. Pre-L2 gates: #155, #146 (non-SIM board integration), #149 (before any hardware sink), #142/#143 (pre-deployment), #153 and #151 (before scheduled/unattended use or any release).
3. E4.6 loader skeleton and fake adapter: **blocked on decision D-A**.
4. E3 provisioning and clean DEV: blocked on Gate G3 and Ansible approval.

**Owner decisions (no physical action):** listed below.

**Hardware validation (each separately approved, in order, per `OWNER_READINESS_PACKET_MVP2.md`):** S0 live camera with simulated driving (optional), A1 battery triage, A3 clean DEV card, A4 security deployment check, then BENCH sessions A5 cutoff, A6 battery telemetry (L2), A7 characterization, A8 failsafe matrix (L3, wheels lifted); then, only after D-B and the floor approvals, A9 floor load (L3F) and A10 supervised teleop (L4).

## Exact owner decisions needed to begin the next phase
1. **D-A (P11):** allow the interim `vendor-private` backend, BENCH only, private install. Unblocks E4.6 and A5-A8. Record in `DECISIONS_PENDING.md`.
2. **#108:** edit the battery-switch guardrail text (option B, bench sessions only, is the recommendation). You edit it.
3. **#106:** accept the P32 specification or send it back. Needed before any powered telemetry (A5/A6).
4. **#105:** final written procedure with limits from bench evidence (after A5/A6 evidence exists; not needed to start software).
5. **Land the combined-config regression test?** yes/no.
6. Optional: approve Step 0 (live camera, simulated driving) using the exact commands and rollback in the packet.
7. **Not needed yet:** D-B (floor route) and the floor-driving approvals; decide only after A8 passes. P10 is needed only for the own-protocol route.

## Owner and hardware blockers
D-A, #108, #106, #105 final procedure, E1.1a battery triage, clean DEV card, physical cutoff, battery telemetry, calibration, rear-left wheel fault mapping, board-level failsafe, security deployment verification, D-B and floor approvals, final acceptance.
