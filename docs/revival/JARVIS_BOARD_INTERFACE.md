# `jarvis-board` Interface Design (draft v2)

- Status: **Approved for implementation** (re-review 2026-12-22). Revision 3 adds R15, R16 and R17 to revision 2 (R01, R10, R13, R14).
- Implements [ADR-0004](./adr/0004-jarvis-board-exclusive-hardware-owner.md). Respects [ADR-0005](./adr/0005-board-level-failsafe-gate.md) and [ADR-0012](./adr/0012-hardware-authorization-levels.md).
- Scope: the service boundary, socket protocol, state machine, configuration integrity and safety enforcement. Board wire-protocol details are **out of scope** until the ADR-0008 provenance decision.

## 1. Responsibilities

| In scope | Out of scope |
|---|---|
| Exclusive ownership of motion hardware (board serial link; future interlock GPIO) | Teleop UX and end-user authentication (`jarvis-api`) |
| Motion leases, duty and slew limits, servo bounds, modes | Behaviors, follow and autonomy logic |
| Arming state, E-stop latch (outranks the arbiter's) | Network endpoints (none: Unix socket only) |
| Mecanum mixing, using validated per-unit calibration | Calibration *authoring* (bench tools, E6) |
| Battery monitor (§8), link health, fault latching | Long-term telemetry storage |
| Physical E-stop key; optional interlock heartbeat | |

## 2. Process and OS contract

**Unit and hardening:**
- systemd unit `jarvis-board.service`, run as user and group `jarvis-board`.
- `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateNetwork=yes`.
- `DeviceAllow=` limited to the board serial device and the GPIO chip.
- `Restart=on-failure` with back-off. A restart never restores ARMED. It comes up in ESTOP or FAULT if that latch was persisted (§3.2a). Otherwise it comes up in DISARMED, and only after the self-checks pass (§4).

**Device access:**
- A udev rule maps the board UART to `/dev/jarvis-board-uart`, owned `jarvis-board`, mode `0600`.
- The kernel serial console must not be on this UART. On the Pi 5 the console uses the separate debug UART, verified on the deployed unit [OBSERVED].
- At open, take `TIOCEXCL` and an `flock` on `/run/jarvis-board/uart.lock`. If either is held, exit non-zero.

**Startup sequence:**
1. Load and validate the configuration and calibration (§7). On failure, enter FAULT(`E_CONFIG`) and never open the device for output.
2. Open the device.
3. Send all-zero motor output.
4. Do not command servos (policy: no servo output at start).
5. Read telemetry until link health and battery freshness are established, or the timeout expires.
6. Enter DISARMED, or FAULT.

Clients are accepted only after this sequence.

**Shutdown and sockets:**
- On SIGTERM: zero output, flush, close. `ExecStopPost=` runs a best-effort zero.
- These are mitigations only. Crash, OS and power failures rely on ADR-0005.
- Socket: `/run/jarvis-board/control.sock`, mode `0660`, group `jarvis-board-clients`. Only the `jarvis-api` user is a member, and `SO_PEERCRED` is checked against an allow-list.

## 3. Wire format, ordering and replay protection

- Newline-delimited JSON, UTF-8, at most 4 KiB per message. Unknown fields are a protocol error (`E_PROTO`), not ignored.
- Requests: `{"v":1, "sid":"<session id>", "seq":<uint64>, "op":"<name>", ...}`.
- Responses: `{"v":1, "seq":<same>, "ok":bool, "result"?:{…}, "error"?:{code, message}}`. Machine-readable schemas: `schema/board/v1/` (S1-5); see [BOARD_CONTRACT_V1.md](./BOARD_CONTRACT_V1.md).
- Events are pushed as `{"v":1, "event":"<name>", "eseq":<uint64>, ...}`.

### 3.1 Sessions, ordering and replay
- **Control session.** `hello` creates a session with a server-generated random 128-bit `sid`. There is exactly one *control* session at a time. Other sessions are telemetry-only.
- **Strict ordering.** A session's `seq` must be strictly increasing. A message with `seq ≤ last_seq` is rejected (`E_REPLAY`) and logged. Messages are processed in arrival order on one control queue. Gaps are allowed and are never reordered.
- **Session binding.** A new `hello` from the controlling client, a socket close, or a takeover **ends** the old session. Any later message carrying the old `sid` is rejected (`E_SESSION`). Ending a session while ARMED gives zero output and DISARMED.
- **Grants (R16).** `arm`, `clear_estop` and `clear_fault` each require a single-use **grant** issued by `jarvis-api` after a *fresh, explicit local operator action* (ADR-0006 §8). The grant is an HMAC-authenticated structure, using a key that only the two services share:
  ```json
  {"op":"arm|clear_estop|clear_fault", "sid":"<session>", "mode":"SIM|BENCH|…",
   "boot_id":"<jarvis-board boot id>", "nonce":"<128-bit>", "operator":"<id>",
   "exp_mono_ms":<board monotonic deadline>}
  ```
  `jarvis-board` rejects the grant (`E_REPLAY` / `E_AUTH`) when:
  - the op, session or mode doesn't match the request and current state;
  - the deadline has passed (≤ 5 s provisional);
  - the nonce has been seen;
  - `boot_id` ≠ the current boot.

  `boot_id` is a random value generated at every service start, and grants are obtained from the board via `jarvis-api` (`get_state.boot_id`). As a result, **every grant issued before a restart is invalid after it.** Replay across restarts is impossible without persisting nonce state.
- **Monotonic time only.** All lease and expiry arithmetic uses `CLOCK_MONOTONIC` at the time of receipt. Client-supplied times are never used for expiry. Wall-clock jumps (for example an NTP step at boot, which happens because there is no RTC) cannot extend a lease.

### 3.2 E-stop precedence
- `estop` is accepted from **any** session, telemetry-only sessions included, and from the physical key.
- It is processed **ahead of** the control queue on a priority path. Output is zeroed before any queued command is examined.
- ESTOP latches. While ESTOP is latched, every motion and arm request is rejected (`E_ESTOP`). No later message can override it.
- `clear_estop` requires all of:
  - an `operator_session` with a fresh arm-class grant;
  - no active E-stop source (the key released, the software source cleared).

  It moves to DISARMED, **never** directly to ARMED.

### 3.2a Latched-state persistence (R15)
- ESTOP and every latched FAULT **survive**:
  - `disarm` and `stop`;
  - session end and takeover;
  - client reconnect and `set_mode`;
  - `indicator` and `subscribe`;
  - every other op except, respectively, `clear_estop` or `clear_fault` with a valid grant, once the clearing conditions hold.
- They also survive a `jarvis-board` restart: the latch file `/run/jarvis-board/latched` (tmpfs, cleared only by a reboot) is read at BOOT. A restart enters ESTOP/FAULT if it was latched. A reboot enters BOOT → DISARMED/FAULT, and only after the self-checks pass.
- Precedence when several conditions hold: **ESTOP > FAULT > DISARMED > ARMED**. Clearing ESTOP while a FAULT is latched moves to FAULT, not DISARMED. `clear_fault` while ESTOP is latched is rejected (`E_ESTOP`).

### 3.3 Operations

| op | Args | Effect | Allowed in |
|---|---|---|---|
| `hello` | `client`, `proto:[1]`, `role?` (`control` default, or `telemetry`) | New session; returns `sid`, `board_id`, `hw_rev`, `fw_id?`, `backend`, `mode`, `limits`, `config_hash`, `calibration_hash`, `evidence_ids` | any |
| `get_state` | — | Snapshot (§6) | any |
| `subscribe` | `topics`, `hz ≤ 10` | Telemetry push | any |
| `set_mode` | `mode`, `policy_profile?` | Only while DISARMED. A `policy_profile` (`BENCH`/`AUTONOMY`) is valid only with mode SIM on the `sim` backend (P33, §9). Mode rules per ADR-0012; NORMAL/AUTONOMY need covering evidence (ADR-0005). | DISARMED |
| `arm` | `grant(op=arm)`, `lease_ms` | DISARMED → ARMED if every arm condition (§4.2) holds. **Starts a zero-motion lease** of `lease_ms`. New `arm_epoch`. | DISARMED |
| `disarm` | — | Zero output. ARMED → DISARMED. In ESTOP or FAULT the latch is **preserved** (no state change; only `clear_estop` or `clear_fault` clears it, §3.2a). In DISARMED: no-op. | any |
| `estop` | `source` | §3.2 | any |
| `clear_estop` | `grant(op=clear_estop)` | ESTOP → FAULT if a fault is latched, else DISARMED. Requires the key released and the software sources cleared. | ESTOP |
| `clear_fault` | `grant(op=clear_fault)`, `codes:[…]` | Clears the named latched faults whose conditions are absent for their dwell time. Rejected in ESTOP. FAULT → DISARMED when none remain. | FAULT |
| `drive` | `vx, vy, wz` ∈ [-1, 1], `lease_ms` ≤ `lease_max_ms` | Sets the command and renews the lease. Clamped to the mode cap and slew limit. `source` must be `operator` in BENCH. | ARMED |
| `hold` | `lease_ms` | Commands zero motion and renews the lease. This is the "operator idle but connected" message. | ARMED |
| `head` | `pan_deg, tilt_deg, duration_ms` | Clamped to *validated* bounds and slewed | ARMED |
| `stop` | — | Zero output, stay ARMED. The **current lease continues** and must be renewed by `hold`, otherwise lease loss → DISARMED (§4.1). Explicit and operator-initiated. | ARMED |
| `indicator` | pattern ID | Fixed patterns only, rate-limited. The buzzer counts as actuation and needs an L3 protocol on hardware. | ARMED, or SIM |

Errors:
- `E_STATE`, `E_MODE`, `E_LIMIT`, `E_LEASE`
- `E_ESTOP`, `E_FAULT`, `E_LINK`
- `E_BATT_LOW`, `E_BATT_STALE`, `E_BATT_FAULT`
- `E_CONFIG`, `E_CALIB`
- `E_PROTO`, `E_REPLAY`, `E_SESSION`, `E_AUTH`

## 4. State machine (resolves the earlier lease-semantics conflict)

States: `BOOT`, `FAULT` (latched, with a code set), `DISARMED`, `ARMED`, `ESTOP`.

```
 BOOT ──config/calib invalid──▶ FAULT
  │                               ▲  (any state: safety fault → zero output → FAULT)
  └──ok──▶ DISARMED ──arm(grant)──▶ ARMED
              ▲  ▲                    │
              │  └──disarm / lease LOSS / session end / link_restored? (never) ──┘
              │
           clear_estop(grant)
              │
            ESTOP ◀── estop (any state, priority path)
 FAULT ──condition cleared AND clear_fault(grant)──▶ DISARMED
```

### 4.1 Lease semantics (single definition, completed by R16)
- **After `arm`:** a zero-motion lease starts immediately. The client must renew it with `hold` or `drive` before it expires, otherwise lease loss follows. An armed robot never sits without a lease.
- **After `stop`:** output is zero, the state stays ARMED, and the **current lease continues**. It must be renewed by `hold`; it is not cleared.
- **After `hold`:** zero motion, lease renewed.
- **Session takeover or end:** the old session's lease is void immediately. Output goes to zero, the state to **DISARMED**, and the queue is flushed. The new session must obtain its own grant and `arm`.
- **Epoch fencing (stale commands):** every `arm` creates a new `arm_epoch`, and `drive`, `hold` and `head` must carry the current `arm_epoch`. Any transition out of ARMED **flushes the control queue** and advances the epoch, so queued or delayed commands from before can never resume motion (`E_SESSION`).

- While ARMED, the controlling session must keep a valid lease by sending `drive` or `hold`.
- **Lease loss** means no valid `drive` or `hold` arrived before the lease expired (monotonic). It is treated as **loss of operator communication**, which is safety-relevant:
  1. Output goes to zero immediately, on the control-loop tick at which expiry is detected.
  2. Transition to **DISARMED**, with event `lease_lost`.
  3. **A fresh `arm` with a new operator grant is required.** There is no "stay ARMED after expiry".
- An explicit `stop` is operator intent, not loss. It zeroes output and stays ARMED. The client must then send `hold` to keep the lease, otherwise lease loss follows.

### 4.2 Arm conditions (all required)
- Mode is not SIM-only for hardware backends. Backend and mode are consistent with ADR-0012.
- Configuration and calibration are valid (§7) and carry provenance acceptable for the mode.
- No latched fault. Not in ESTOP. Link healthy (`rx_age_ms` below the bound).
- Battery monitor state is **exactly `OK`** with fresh data (§8). `WARN` refuses arming (R17, conservative). In SIM the battery is simulated.
- A valid, unused, unexpired `arm_grant`.

### 4.3 Events that force DISARMED or FAULT (never auto-resume)

| Event | Result |
|---|---|
| Lease loss, session end, client death, takeover | Zero → DISARMED |
| Link lost, CRC storm, board reset detected, unexpected telemetry | Zero → FAULT (latched) |
| Battery `CRITICAL`, `STALE`, `SENSOR_FAULT` while ARMED | Zero → FAULT (latched) |
| Battery `LOW` while ARMED | Zero → DISARMED, and arming is refused while LOW |
| Service restart | BOOT → ESTOP/FAULT if that latch persisted (§3.2a), otherwise DISARMED after the self-checks pass. ARMED is never restored. |
| `link_restored` | Clears nothing by itself. A latched fault needs `clear_fault` plus a fresh arm. |

Invariants:
1. Any transition out of ARMED zeroes output first.
2. No path re-enters ARMED without a fresh `arm_grant`.
3. The control loop runs at a fixed period (50 Hz proposed). Output is re-sent each period only while the lease is valid.

## 5. Command flow guarantees
- Exactly one writer to the board (ADR-0004). The API never imports the board SDK (E4.3).
- The source tag (`operator`, `behavior`, `core`, `voice`) is carried from the arbiter.
- `jarvis-board` rejects non-operator sources in BENCH, and rejects every source but the operator in L3 protocol sessions (ADR-0012). The arbiter applies the same rule: defense in depth.

## 6. Telemetry model (`get_state` / push)
```json
{"mode":"SIM","state":"DISARMED","faults":[],"estop":false,"lease_ms_left":0,
 "battery":{"state":"OK","mv":7400,"age_ms":120,"thresholds_provenance":"synthetic"},
 "link":{"healthy":true,"rx_age_ms":12,"crc_errors":0},
 "duty":[0,0,0,0],"head":{"pan_deg":0,"tilt_deg":0},
 "config_hash":"…","calibration_hash":"…","backend":"sim"}
```
Values shown are synthetic.

## 7. Configuration and calibration integrity (R10, R13)

### 7.1 Strict validation (fail closed)
- One typed schema covers `jarvis.env` and `calibration.yaml`, shared by `jarvis-api` and `jarvis-board`. Every load is validated.
- These are **rejected at load**, with startup in FAULT(`E_CONFIG`):
  - Duplicate keys, in env files or YAML. The deployed runtime config was found to contain a duplicated safety key [OBSERVED].
  - Unknown keys.
  - Type and range errors.
  - Missing required safety keys.
- Contradictions are also rejected. Examples:
  - a channel listed as disabled while motion on it is permitted;
  - a mode cap above the compiled ceiling;
  - `NORMAL` enabled without evidence IDs;
  - a lease longer than the maximum;
  - hardware enabled with a `sim` calibration.
- **No silent defaults for safety keys.** A safety key that is missing or `null` means the hardware modes that need it are refused.
- The `config_hash` and `calibration_hash` are reported in `hello` and `/health`, and bound into failsafe evidence (ADR-0005).

### 7.2 Calibration file (per unit, private)
Path: `/etc/jarvis/calibration.yaml`. It is provisioned from private storage and never committed.

```yaml
schema: 1
unit_id: "<private>"
provenance: synthetic            # synthetic | bench-evidence:<id>
hw_rev: null
wheels:
  order: [FL, FR, RL, RR]
  sign: [null, null, null, null] # from E6.5 bench evidence only
  scale: [null, null, null, null]
  faults: []                     # e.g. {channel: 3, status: open, ref: "<issue>"}
limits:
  duty_cap: {BENCH: null, NORMAL: null, AUTONOMY: null}
  slew_per_s: null
servos:
  pan:  {id: null, min_us: null, max_us: null, center_us: null}
  tilt: {id: null, min_us: null, max_us: null, center_us: null}
battery:
  thresholds_mv: {warn: null, low: null, critical: null}
  stale_ms: null
```

Rules:
- `provenance: synthetic` is accepted **only** in `SIM`. Hardware backends refuse it.
- A SIM **policy profile** (P33) emulates a mode's rules only. It uses synthetic calibration, sets no BENCH or AUTONOMY cap, and does not make a `null` actuation value usable. Hardware backends refuse any profile.
- Every actuation-relevant `null` blocks the modes that need it. No operational default exists in code or in public configuration (R10).
- **Wheel faults cannot be bypassed.** A wheel listed in `faults` with status `open` makes every command that would drive that channel non-zero fail with `E_CALIB`. No configuration flag can disable this check. It replaces the current runtime's `HAL_MOTOR_BLOCK_ON_DISABLED_CHANNELS=false` behaviour, which allowed motion despite a disabled channel. A fault is closed only by a bench-evidence record.
- **Conservative motor limits (P25, approved as a requirement).** `jarvis-board` compiles in per-mode **hard ceilings**. Configuration may set lower caps, never higher ones (contradiction, so rejected). Two cautions:
  - The historical 35 % runtime cap is **not** an approved value.
  - The ceilings and caps for BENCH are set by the E6.1 protocol review. Until then they are `null`, and BENCH motion is impossible.

## 8. Battery monitor (R14)

The battery monitor is a component of `jarvis-board`. Its inputs are board telemetry samples (`mv`, monotonic receipt time).

| State | Condition | Effect |
|---|---|---|
| `UNKNOWN` | No sample yet since boot | Arm refused |
| `OK` | Fresh sample ≥ `warn` (with hysteresis) | Arm allowed (other conditions permitting) |
| `WARN` | `low` ≤ mv < `warn` | **Arm refused** (R17). If already ARMED, it stays ARMED, with an alarm event and UI warning, so a run can end under control. |
| `LOW` | `critical` ≤ mv < `low` | Arm refused. If ARMED: zero → **DISARMED (not latched)**. Alarm. |
| `CRITICAL` | mv < `critical` | Zero → **FAULT (latched)** |
| `STALE` | No sample for `stale_ms` | When DISARMED: arm refused, not latched; fresh samples return to evaluation. When ARMED: zero → **FAULT (latched)**. |
| `SENSOR_FAULT` | Implausible: out of physical range, impossible rate of change, a stuck value over N samples, a parse or CRC error streak | Arm refused. If ARMED: zero → FAULT (latched). |

Rules (R17):
- **Threshold validation** at config load (§7.1). Config is rejected unless all of these hold:
  - `critical < low < warn`, all `> 0`, all within the sensor's plausible range;
  - `0 < hysteresis < min(low − critical, warn − low)`;
  - `stale_ms > 2 ×` the telemetry period and within a maximum;
  - `N ≥ 1`;
  - `dwell_ms > 0`.

  `null` means hardware arming is refused (SIM may use a labelled synthetic set).
- **Recovery conditions:**
  - LOW and WARN → OK requires `mv ≥ warn + hysteresis` for `dwell_ms` with fresh, plausible samples. LOW never latches, but the monitor never re-arms anything.
  - CRITICAL, STALE-while-armed and SENSOR_FAULT latch. Clearing them needs the condition absent for `dwell_ms` **and** `clear_fault` with a grant.
- Transitions use hysteresis and an N-sample confirmation (configurable), so one noisy sample cannot cause flapping. Downward transitions to `CRITICAL` or `SENSOR_FAULT` are immediate.
- A **latched** battery fault clears only when the condition has been absent for a dwell time **and** an operator issues `clear_fault` with a grant.
- **Thresholds are configuration, and none are validated.** The vendor documentation suggests a warning level; that figure is kept in private evidence only. The pack chemistry and cell count are not yet verified. The deployed vendor app had its alarm lowered locally [OBSERVED]. **Neither value is treated as validated** until E1.1 battery triage and the board ADC offset measurement are complete (L2). Until then the thresholds are `null`, and hardware arming is refused.
- **A passing simulation does not constitute verified physical battery protection.** Simulation verifies the state machine only.
- Telemetry exposes the state, mV, age and threshold provenance in `/health` and `/control/state` (E4.8).

## 9. Backends

| Backend | Purpose | Allowed modes |
|---|---|---|
| `sim` | CI and DEV. Deterministic. Fault injection: link loss, reset, CRC storm, battery profiles, stale or implausible data, replay. | SIM only. BENCH/AUTONOMY *policy* emulation for L1 tests is a **policy profile** inside SIM (P33, [BOARD_CONTRACT_V1.md](./BOARD_CONTRACT_V1.md)): never accepted by a hardware backend (`E_MODE`), and never evidence for a real mode. |
| `vendor-private` | Interim. Loads the privately installed vendor SDK; never distributed (ADR-0008) | BENCH (L2/L3) only |
| `native` | Our own protocol implementation per ADR-0008 | BENCH; NORMAL/AUTONOMY after the ADR-0005 evidence |

Optional interlock (ADR-0005 Option B): a heartbeat GPIO toggles only while healthy and ARMED.

## 10. Test strategy
- **Unit tests:**
  - every state transition in §4, including lease loss → DISARMED → arm required;
  - R15: ESTOP and FAULT survive disarm, stop, takeover, set_mode, unrelated ops and a service restart; precedence ESTOP > FAULT; `clear_fault` rejected in ESTOP;
  - R16: lease after arm, stop and hold; takeover → DISARMED; grants bound to op, session, mode and boot (a grant reused after a restart is rejected); a queued pre-transition command is rejected by epoch;
  - R17: WARN refuses arm; LOW disarms without latching; CRITICAL latches; threshold-ordering rejection; stale-while-disarmed does not latch;
  - replay and stale-session rejection;
  - E-stop priority over a full queue;
  - monotonic expiry under a wall-clock jump;
  - strict config rejection (duplicates, contradictions, nulls, synthetic in hardware mode);
  - the wheel-fault bypass attempt;
  - every battery-monitor state and its latching.
- **Sim fault injection:** link loss, board reset, CRC storm, battery profiles (slow decay, step drop, stuck value, dropout), client `SIGKILL` while driving.
- **Exclusivity tests on DEV:** L1, with the device node present but **not opened** for output.
- **Hardware tests:** only under ADR-0012 L2/L3 protocols (E6).
