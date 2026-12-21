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
