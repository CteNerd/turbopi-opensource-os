# MVP 2 engineering handoff (living document)

- Updated 2026-12-24. Source of truth is GitHub and the repository; this file is a resume point, not a decision record.
- **Authorization:** hardware L0, software L1 (simulation only). Nothing here authorizes robot access, flashing, battery activation, actuation, network changes or guardrail changes. Simulation results are never physical-safety evidence.
- **Main:** `0eba26d` at time of writing (PRs through #137 merged; #137 merged with owner approval after independent review).
- **Suite evidence:** isolated Docker suite (`tools/test-env/run.sh src`): 1060 passed, 1 skipped on main `8e0caa1`; branch runs below: #138 1083, #141 1069 (+ updater 155 after remediation), #144 1074 (each 1 skipped).

## Completed (merged)
MVP 1 camera; board contract/sim/hardening (#112, #113, #119); E4.3 (#121); E5.2-E5.4 (#122); unified teleop UI, camera integration, browser validation, quarantine #100, E4.4/E4.9 sim, decision packet (#124-#130); portrait layout (#131); E4.8 telemetry sheet (#132); E5.6 release verification library (#133); camera preflight (#134); E5.1 device identity (#135); P14 pairing decision (#136); P32 SIM-only telemetry restriction (#137).

## In flight (all L1; none merged without owner approval)
| PR | Scope | Review |
|---|---|---|
| #138 | #101 validated service config (units, `config.setting`, install script) | Independent review done; blockers fixed; deferred items in #142; awaiting owner approval and merge |
| #141 | Release tarball packages board/camera/security + teleop assets, import-verified (#139) | Independent review done; blockers fixed; deferred in #143; awaiting owner approval and merge |
| #144 | E4.3 board policy negotiation and mismatch rejection | Independent review running |

## Open follow-ups (deferred findings)
#140 P32 review follow-ups; #142 doc sweep and unit restart policy; #143 packaging follow-ups; #139 (fixed by #141).

## Remaining L1 software (dependency order, verify before starting)
1. #105 / P34 arbiter-mediated BENCH calibration flow in simulation plus draft procedure (scope needs owner approval; owner packet recommends approving scope).
2. (done in #144, pending merge) Board policy negotiation and mismatch rejection.
3. E5 remainder: pairing UX integration (P14 recorded), TLS deployment form, credential lifecycle, signed updater integration with the E5.6 library.
4. E3 provisioning and clean DEV preparation (blocked on Gate G3 and Ansible install approval).
5. iPad/iOS Safari check (physical device; owner), concurrency and fault-injection extensions.

## Owner and hardware blockers
Decisions #105, #106, #108; E1.1a battery triage; vendor containment or clean DEV; physical cutoff, battery telemetry, calibration, rear-left wheel investigation, board-level failsafe. The consolidated readiness packet (all activities with level, entry conditions, evidence, pass/fail, abort, rollback) is a separate deliverable after the software prerequisites.

## Review dispositions
#137: approve, 3 deferred (#140). #138: changes requested, fixed or deferred (#142). Policy: no Copilot reviews; fresh independent reviewer per PR; merges only with PR-specific owner approval.

## Next executable task
Merge #138, #141, #144 when owner-approved. Then E5 remainder items that need no owner decision (credential lifecycle, signed-updater integration using the E5.6 library), then #105 BENCH flow once its scope is approved.
