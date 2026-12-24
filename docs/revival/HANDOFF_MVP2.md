# MVP 2 engineering handoff (living document)

- Updated 2026-12-24. Source of truth is GitHub and the repository; this file is a resume point, not a decision record.
- **Authorization:** hardware L0, software L1 (simulation only). Nothing here authorizes robot access, flashing, battery activation, actuation, network changes or guardrail changes. Simulation results are never physical-safety evidence.
- **Main:** `0eba26d` (PRs through #137 merged; #137 merged with owner approval after independent review).
- **Suite evidence:** isolated Docker suite (`tools/test-env/run.sh src`) 1060 passed, 1 skipped on main `0eba26d`-parent baseline; branches below 1069-1083 passed.

## Completed (merged)
MVP 1 camera; board contract/sim/hardening (#112, #113, #119); E4.3 (#121); E5.2-E5.4 (#122); unified teleop UI, camera integration, browser validation, quarantine #100, E4.4/E4.9 sim, decision packet (#124-#130); portrait layout (#131); E4.8 telemetry sheet (#132); E5.6 release verification library (#133); camera preflight (#134); E5.1 device identity (#135); P14 pairing decision (#136); P32 SIM-only telemetry restriction (#137).

## In flight
| PR | Scope | Review |
|---|---|---|
| #138 | #101 validated service config (units, `config.setting`, install script) | Independent review done; blockers remediated; awaiting owner approval and merge |
| #139 | Release tarball packages board/camera/security | Independent review running |

## Open follow-ups (deferred findings)
#140 P32 review follow-ups; #142 doc sweep and unit restart policy; #139 packaging.

## Remaining L1 software (dependency order, verify before starting)
1. #105 / P34 arbiter-mediated BENCH calibration flow in simulation plus draft procedure (scope needs owner approval; owner packet recommends approving scope).
2. Board policy negotiation and mismatch rejection.
3. E5 remainder: pairing UX integration (P14 recorded), TLS deployment form, credential lifecycle, signed updater integration with the E5.6 library.
4. E3 provisioning and clean DEV preparation (blocked on Gate G3 and Ansible install approval).
5. iPad/iOS Safari check (physical device; owner), concurrency and fault-injection extensions.

## Owner and hardware blockers
Decisions #105, #106, #108; E1.1a battery triage; vendor containment or clean DEV; physical cutoff, battery telemetry, calibration, rear-left wheel investigation, board-level failsafe. The consolidated readiness packet (all activities with level, entry conditions, evidence, pass/fail, abort, rollback) is a separate deliverable after the software prerequisites.

## Review dispositions
#137: approve, 3 deferred (#140). #138: changes requested, fixed or deferred (#142). Policy: no Copilot reviews; fresh independent reviewer per PR; merges only with PR-specific owner approval.

## Next executable task
Merge #138/#139 when owner-approved; then board policy negotiation (no owner decision needed), then the #105 BENCH flow once scope is approved.
