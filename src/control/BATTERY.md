# Battery monitor (S1-3): simulated, not physical protection

> **This is not verified physical battery protection.** The monitor verifies state-machine logic against simulated telemetry only (R18). No threshold is validated for any pack: E1.1 battery triage and the board ADC offset measurement are still pending. Do not remove, weaken or replace any physical protection because these tests pass.

Implementation: `control/battery.py`. Spec: interface rev 3, section 8 (R14, R17).

## Behaviour
- **States:** `UNKNOWN`, `OK`, `WARN`, `LOW`, `CRITICAL`, `STALE`, `SENSOR_FAULT`.
- **Arming** is allowed only in `OK` with fresh data. `WARN` refuses arming (R17).
- **While armed:**
  - `WARN` raises an alarm and stays armed;
  - `LOW` zeroes output and goes to DISARMED (not latched);
  - `CRITICAL`, `SENSOR_FAULT` and `STALE` zero output and latch FAULT.
- **Latched faults** clear only when the condition has been absent for `BATTERY_DWELL_MS`, **and** an operator clear arrives (`POST /control/battery/clear`). After a clear, the state is `UNKNOWN` and is re-confirmed over N samples. The monitor never re-arms anything.
- **`clear_fault` enforces its own conditions (CR-05),** whatever the caller did:
  - the last valid sample is no older than `BATTERY_STALE_MS` at clear time (otherwise `telemetry_stale`, and the dwell restarts);
  - the most recent sample was valid and at or above critical + hysteresis;
  - that condition held for `BATTERY_DWELL_MS`, measured between samples actually received. A gap longer than `BATTERY_STALE_MS` restarts the dwell, and it is never extrapolated past the last valid sample.
- **Sample ordering (CR-06):**
  - sample timestamps (monotonic ms) must strictly increase and may not be later than the monitor's clock;
  - a duplicate, out-of-order or future sample is rejected before use: it never refreshes freshness, advances the staleness clock or counts toward a recovery dwell;
  - rejections are counted (`rejected_samples`) and count toward the error streak, so a persistently misordered stream becomes `SENSOR_FAULT`.
- **Bounded backlog (CR-07):** one poll of `SimulatedBatterySource` never replays more than `max(BATTERY_STALE_MS, initial history)` of samples. After a longer scheduling delay only the newest sample is delivered, so the gap appears as `STALE` (latched if armed) instead of being filled with buffered history. Memory and time do not grow with the delay.
- **Transitions:**
  - downward transitions need N consecutive confirming samples (`BATTERY_CONFIRM_SAMPLES`);
  - `CRITICAL` and `SENSOR_FAULT` are immediate;
  - recovery to `OK` needs `mv >= warn + hysteresis` for the dwell time.
- **Time:** staleness and dwell use the monotonic clock only. Wall-clock steps have no effect.
- **Sensor faults:** out of plausible range, impossible slew, a stuck value over `BATTERY_STUCK_SAMPLES`, or a parse/CRC error streak of `BATTERY_ERROR_STREAK`.
- **Thresholds** come from validated config (`BATTERY_*`), with the R17 rules enforced at load. `null` thresholds refuse hardware. SIM uses a labelled, deliberately non-physical synthetic profile.
- **Telemetry sources:**
  - SIM motor backend: `SimulatedBatterySource` (`BATTERY_SIM_PROFILE`: `nominal`, `slow_decay`, `step_drop`, `noisy_threshold`, `dropout`, `stuck`);
  - any other backend: no source yet (E4), so the state stays `UNKNOWN` and arming is refused.

## Telemetry block
The same block appears in `GET /control/state` as `battery`, with a sibling `battery_alarm: bool`, and in `GET /health` as `battery`.

| Field | Type | Meaning |
|---|---|---|
| `state` | string | One of the states above |
| `latched` | bool | A battery fault is latched |
| `reason` | string or null | Last transition reason, e.g. `confirmed`, `threshold_crossed`, `below_critical`, `stale_while_armed`, `impossible_slew`, `control_not_started` |
| `mv` | int or null | Last valid sample, in mV |
| `age_ms` | int or null | Monotonic age of the last valid sample |
| `arm_permitted` | bool | Whether the battery allows arming now |
| `rejected_samples` | int | Samples rejected for a duplicate, out-of-order or future timestamp (CR-06) |
| `thresholds` | object or null | `warn_mv`, `low_mv`, `critical_mv`, `hysteresis_mv`, `stale_ms` |
| `threshold_provenance` | string or null | `synthetic-sim-default`, or `config:<file\|env>` |
| `physical_protection_verified` | bool | Always `false` until hardware validation (L2+) |

## Board battery mirror: pre-L2 behavior notes (#155)
- **Selection:** the mirror is chosen by the configured `HAL_MOTOR_BACKEND` (anything but `sim`) and the HAL's report interface, never by the board-reported `backend_name()` string.
- **Telemetry outside the arbiter lock:** the shared board report is fetched before the outermost lock is taken, and the mirror reads only the cached copy. STOP, E-stop, disarm, disconnect and shutdown never fetch telemetry. Control commands can abandon an in-flight interruptible telemetry reply; command round trips (including grant reads) are still bounded by their transport timeouts. The board lease is an independent zero-output safeguard. This is L1 transport verification, not physical latency evidence.
- **STALE latch (stricter than interface section 8):** a stale report latches the mirror's fault view even while disarmed, and the view is recomputed from the board's report each time (it is not sticky). Arming is refused while stale. The board still owns the real latch and its clearing (E4.11).
- **Age display:** `age_ms` is the sample age plus the time the report has waited here, with the same formula as the staleness decision, so it never exceeds `BATTERY_STALE_MS` next to state OK. `BATTERY_STALE_MS` is a validated positive integer (config error otherwise).
