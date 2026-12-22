# ADR-0003: Preserve the Python runtime and the safety arbiter

- Status: Accepted (direction)
- Date: 2026-12-21

## Context
The arbiter (E-stop latch, deadman, manual-over-autonomy priority, disconnect stop) and its tests are the project's most mature asset. There is no evidence-based reason to rewrite them in another language.

## Decision
Keep Python services and the arbiter contract. Make these targeted changes:
- Make arbiter state thread-safe (a single lock, or a single-threaded command loop).
- Replace the in-process vendor SDK with a client of `jarvis-board` (ADR-0004).
- Add holonomic `{vx, vy, ω}` as a superset of the current `{linear, angular}` contract (pending decision).
- Keep `sim` backends as first-class options for CI and DEV.

## Consequences
- The existing tests remain the regression baseline. New tests cover concurrency, the lease, and the board client.
- Real-time guarantees are not placed in Python. Hard stop guarantees sit below the Pi software (ADR-0005).

## Verification
- All existing arbiter tests pass unchanged.
- New concurrency tests (parallel HTTP + WS command storms) show no lost E-stop and no motion after the latch.

## Amendment (2026-12-21, S1-4 #93): concurrency design
- **Chosen:** a single re-entrant lock in `ControlArbiter`, not a command loop. Every entry point, including its battery poll and policy and all HAL output, is one critical section. This is the smallest change; it keeps E-stop synchronous with its HTTP response and gives consistent state snapshots. Details: `src/control/CONCURRENCY.md` (S1-4 PR).
- **Precedence:** ESTOP > FAULT > DISARMED > ARMED.
- **Arm epoch fencing:** the epoch advances on arm and on every exit from ARMED, and stale drive commands are rejected (`E_SESSION`).
- **Disconnect:** a WebSocket disconnect or takeover disarms (interface §4.1).
- **Deviation from "existing tests pass unchanged":** none were changed. Disconnect and takeover now also disarm, which existing tests allow.
- **Still Python-level:** these are logic guarantees only. Hard stop guarantees remain below the Pi software (ADR-0005).
