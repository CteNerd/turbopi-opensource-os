# Arbiter concurrency model (S1-4, #93)

> Logic verification only (ADR-0005). Simulated HAL and synthetic values. Nothing here is evidence of physical safety.

## Design: one lock (ADR-0003 amendment)
`ControlArbiter` keeps all control state behind a single re-entrant lock (`threading.RLock`). Every public entry point runs as one critical section:
- `arm`, `disarm`, `engage_estop`, `clear_estop`, `clear_battery_fault`;
- `apply_drive`, `apply_autonomy`, `apply_head`, `center_head`, `stop`;
- `heartbeat`, `on_disconnect`, `check_safety`, `get_state`, `shutdown`.

Each critical section includes its battery poll and policy, and every HAL output. Callers come from `ThreadingHTTPServer` request threads, the WebSocket event loop, the safety timer and the follow loop.

I chose a lock over a command queue because it is the smallest change, keeps E-stop synchronous (the HTTP response means the E-stop has been applied), and makes snapshots trivially consistent.

## Precedence
**ESTOP > FAULT > DISARMED > ARMED**, reported as `control_state`:
- E-stop latched: arm, drive, autonomy and head commands are rejected.
- `clear_battery_fault` is rejected while E-stop is latched (`E_ESTOP`).
- Clearing E-stop while a battery fault is latched gives `FAULT`, not `DISARMED`.

## Arm epoch fencing
`arm_epoch` advances on every successful arm and on every transition out of ARMED: disarm, E-stop, battery LOW or fault, HAL failure, WebSocket disconnect or takeover. Drive commands carry an epoch, either the one at receipt or the client's `arm_epoch`. If it isn't current, the command is rejected with `E_SESSION`, so a queued or delayed command can never resume motion.

## Other S1-4 behaviour
- **WebSocket disconnect or takeover:** zero output and **DISARM**. The new session must arm.
- **Every arm starts from zero output**, including a repeated arm while moving. The WebSocket bridge rejects a client `arm_epoch` that differs from the server epoch at receipt, before it waits on the arbiter or feeds the deadman, so a future epoch cannot become valid behind a concurrent arm.
- **HAL error during a drive or autonomy command:** zero output and disarm. A previous output is never left running.
- **API process exit, SIGTERM or SIGINT:** `stop_on_exit` calls `shutdown()`. That latches a terminal **SHUTDOWN** state first, then zeroes and disarms, in one critical section. Afterwards every arm, drive, autonomy and head command is rejected (`E_SHUTDOWN`), so a request still being served cannot restart output. SHUTDOWN outranks ESTOP in `control_state`.
- **UI server:** threaded, with a per-connection socket timeout, so an idle client cannot block it.

## Test instrumentation
The tests use the unmodified production `ControlArbiter`. Its optional `on_event` hook is called inside the arbiter's own critical sections (estop, estop_clear, battery_latched, battery_clear, shutdown) and adds no synchronization. Removing `@_locked` from a method therefore fails the interleaving tests; this was checked by mutation.

## Tests
- `src/control/test_concurrency.py`:
  - deterministic interleavings: E-stop vs in-flight output, state read vs half-applied E-stop;
  - epoch fencing, precedence and HAL failure;
  - a seeded 3000-step fault-injection run with invariants checked after every step.
- `src/api/test_control_concurrency_api.py`:
  - a 10 s stress test with parallel HTTP (arm, E-stop, reset, state reads) and WebSocket clients (drive, stop, stale drives, takeover) against the real handlers, with a battery CRITICAL injected at 7.5 s;
  - the stop-on-exit hooks.
- `src/ui/test_ui_server.py` and `src/updater/test_release_layout.py`: regressions.

## CR-04 evidence (#104)
CR-04 asks for concurrent battery polling, arming, disarming, drive commands, fault clearing and state reads to be handled. S1-4 satisfies it as follows:

| Operation | How it is serialized | Test evidence |
|---|---|---|
| Battery polling and policy | `_poll_battery` and `_apply_battery_policy` run only inside locked entry points (`check_safety`, `arm`, `apply_*`, `clear_battery_fault`, `get_state`) | `TestProductionLocking`; stress test (CRITICAL injected while all clients run) |
| Arm, disarm | `@_locked`. Arm also re-checks battery and config inside the same critical section | Stress test (HTTP arm and HTTP disarm clients); `check_log`: no arm while a fault is latched |
| Drive | `@_locked` plus epoch fencing | Deterministic interleavings; stale-drive WebSocket client in the stress test |
| Fault clearing | `@_locked`. ESTOP outranks it (`E_ESTOP`). `BatteryMonitor.clear_fault` enforces freshness and dwell itself (CR-05) | Stress test (HTTP clear client; no clear succeeds after CRITICAL); seeded fault injection (successful clears asserted); `TestPrecedence` |
| State reads | `get_state` is `@_locked`, so snapshots are consistent | `test_state_read_never_sees_a_half_applied_estop`; `check_snapshot` on every stress-test read |

Mutation checks: removing `@_locked` from `engage_estop`, or removing the shutdown latch, makes these tests fail.
