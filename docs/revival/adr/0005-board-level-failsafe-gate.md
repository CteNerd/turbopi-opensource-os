# ADR-0005: Release-blocking board-level failsafe gate

- Status: **Approved** (re-review 2026-12-22). Revision 3: R02, R06, R19.
- Date: 2026-12-21

## Context
The expansion-board firmware latches the last commanded motor duty. Whether it times out on serial silence is **unknown** [UNVERIFIED]. Software watchdogs, systemd stop helpers and signal handlers cover clean exits and API failures only. They cannot cover:
- a crash or hang of the serial-owning process;
- a kernel hang;
- serial link loss;
- Pi power loss while the actuator battery is on;
- a board reset or brown-out that resumes a prior state.

## Definitions (three different "stops")

| Term | Meaning | Measured by |
|---|---|---|
| **Commanded zero** (`T_cmd0`) | Time from the triggering event until software has *issued* zero output | Software timestamps (monotonic) |
| **Output removal** (`T_out`) | Time from the event until the **electrical drive** to the motors is zero or removed | Current probe or scope on the motor leads, or the interlock relay state |
| **Physical stop** (`T_stop`) | Time from the event until the wheels **stop rotating** | High-frame-rate video or an encoder, wheels lifted |

A fourth quantity, **floor-load stopping time and distance**, is measured only in calibration stage C3 (L3F, ADR-0012). Lifted-wheel `T_stop` is not evidence of floor-load stopping performance (R19). L4 requires both.

A commanded zero is not proof that the output was removed. Output removal is not proof that the wheels have stopped (inertia, back-driving). Evidence must state which quantity was measured.

## Decision
**No release may enable NORMAL (L4) or AUTONOMY (L5) operation** (ADR-0012) until failsafe evidence exists for the target unit, from Option A or Option B below.

**Provisional engineering targets** (not yet validated; to be confirmed or revised after E6.3 characterization and review):
- Board lease ≤ 200 ms.
- `T_out` ≤ 300 ms.
- `T_stop` ≤ 500 ms, wheels lifted, at the protocol duty cap.

These numbers are design targets. **No claim of physical safety may be made from simulation results**; simulation verifies only `T_cmd0` logic.

**Option A, board-level failsafe.** Firmware removes motor output on serial silence, disconnect, Pi power loss and reset, within the targets.

**Option B, independent interlock.** A fail-open hardware interlock removes actuator power independently of Pi software. Power is removed on heartbeat loss, Pi power loss or interlock power loss. Examples: a retriggerable watchdog, or a supervisor MCU driving a relay or MOSFET.

### Failure matrix (E6.3)
Each case is run three times, wheels lifted, under an approved L3 protocol. For each case, record `T_cmd0` (where software is alive), `T_out` and `T_stop`.

| # | Case | Expected |
|---|---|---|
| F-1 | Serial command silence while driving (owner process `SIGSTOP`) | Output removed within target |
| F-2 | Serial physically disconnected while driving | Same |
| F-3 | Pi power removed with the actuator battery on | Same |
| F-4 | Board reset or brown-out while driving | Board restarts with outputs off and requires a new command, a new arm and a new lease |
| F-5 | Unexpected `jarvis-board` restart (crash, `SIGKILL`) while driving | Output removed; the service restarts DISARMED and does not resume |
| F-6 | Unexpected Pi reboot while driving | Same as F-3, then DISARMED at boot |
| F-7 | **Stale command**: a delayed or replayed drive frame or socket message after lease expiry or E-stop | Rejected; no output |
| F-8 | **Concurrency**: a second writer attempts to open or command the board | Refused (exclusivity); no output change |
| F-9 | **Controller fault**: firmware hang or corrupted frames (CRC storm) | Output **measured removed** within the reviewed bound **and** FAULT latched. A reported link fault alone does not pass: hung firmware may keep its last duty. |
| F-10 | **Actuator limits**: a command above the cap, a slew-rate violation, a stalled wheel (a blocked wheel within the protocol) | Clamped or refused; stall detected or documented; no overheating within the protocol duration |
| F-11 | **Servo behavior**: on silence, on reset, on power loss and on power return | Documented; servos **must not move** on reset or power return. Holding position is acceptable. |
| F-12 | E-stop key and software E-stop latency | `T_out` within target |
| F-13 | Battery thresholds (simulated by supply, under protocol), per interface §8 | WARN: arm refused; if armed, stays armed with an alarm. LOW: arm refused; if armed, zero → DISARMED, no latch. CRITICAL: zero → FAULT latched. |

Results from Option A that fail any case lead to Option B, with the full matrix re-run.

### Evidence binding (with ADR-0007)
A failsafe evidence record has an ID and a signed hash. It names:
- the board hardware revision;
- the firmware version or identifier (or "unidentifiable", recorded as such);
- the `jarvis-board` version;
- the calibration hash and safety-config hash;
- the interlock revision, if Option B is used.

`jarvis-board` refuses NORMAL/AUTONOMY when the running hardware, firmware, software or config hash is **not** covered by a referenced evidence record. Any change to these invalidates the evidence until it is re-tested or explicitly re-approved.

## Consequences
- If Option A fails, Option B becomes a hardware project. That cost is accepted.
- The firmware identity may be unreadable. The evidence then binds to the board revision plus a recorded "firmware unknown" state, and any board replacement requires a re-test.

## Verification
- The E6.3 report, measured per the definitions above, with owner sign-off.
- `jarvis-board` tests show NORMAL is refused for uncovered hashes.
