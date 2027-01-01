# `jarvis-board` wire contract v1 (S1-5, #94)

- Status: **Implemented for review (S1-5, L1 simulation only).** Normative text is [JARVIS_BOARD_INTERFACE.md](./JARVIS_BOARD_INTERFACE.md) §3. This document fixes what that section left open and describes the machine-readable contract.
- Schemas (JSON Schema draft 2020-12): [`schema/board/v1/`](../../schema/board/v1/). Vectors: `schema/board/v1/vectors/`. Tests: `src/board/test_contract_v1.py`.
- Simulation results here are **logic verification only**. They are not evidence of physical safety (ADR-0005). All values in vectors are `synthetic`.

## Layout

| Path | Content |
|---|---|
| `common.json` | Shared definitions: ids, modes, states, error codes, `grant`, `snapshot`. Provisional protocol bounds are labelled. |
| `requests/<op>.json` | One schema per op: `hello get_state subscribe set_mode arm disarm estop clear_estop clear_fault drive hold head stop indicator`. |
| `response.json`, `responses/*.json` | Envelope; result payloads for `hello`, `get_state`, `arm`; `ack` (ops with no payload); `error`. |
| `events/<name>.json` | `telemetry state_changed lease_lost estop_latched estop_cleared fault_latched fault_cleared session_ended battery_alarm link_restored`. |
| `vectors/*.json` | Valid and invalid messages, framing cases and stateful sequences. |

Integers follow draft 2020-12: `1`, `1.0` and `1e0` are the same integer value. `hello` and `get_state` share one capability rule (`common.json#/$defs/capability_rules`): mode `SIM` if and only if backend `sim`, and a policy profile only in `SIM` on `sim`.

Every message schema sets `additionalProperties: false`. **Unknown fields are a protocol error (`E_PROTO`), never ignored.**

## Framing and validation order
A frame is exactly one UTF-8 JSON object followed by one `\n`, at most **4096 bytes** including the newline. Duplicate keys and non-finite numbers are rejected. The receiver applies these checks in order, and stops at the first failure:

1. Framing: size, one line, UTF-8, JSON object, no duplicate keys. Failure: `E_PROTO`.
2. Schema for the named `op`, including unknown fields and ranges. Failure: `E_PROTO`.
3. `hello` only: a common protocol version (`proto` contains `1`), otherwise `E_PROTO`.
4. Session: unknown or ended `sid` → `E_SESSION`. A telemetry-only session sending a control op → `E_SESSION` (`estop`, `disarm`, `get_state` and `subscribe` are allowed).
5. Ordering: `seq ≤ last_seq` → `E_REPLAY`, logged. A rejected message never advances `last_seq`.
6. Grant (arm-class ops): see below.
7. Op semantics and the state machine (§4, §8). S1-6.

## Sessions and `seq`
- `hello` carries no `sid` and creates one. `sid` is a server-generated random 128-bit value, 32 lowercase hex characters.
- The `seq` of `hello` is only echoed. After `hello` the session's `last_seq` is 0, so the first request needs `seq ≥ 1`. `seq` is a `uint64` that must strictly increase. Gaps are allowed.
- A `hello` with `role: "control"` (the default) takes over: the previous control session ends and every later message carrying its `sid` gets `E_SESSION`, `estop` and `disarm` included. A `role: "telemetry"` session never takes control. (`role` is the one field v1 adds to the §3.3 `hello` argument list, to express "other sessions are telemetry-only".)
- Responses are `{"v":1,"seq":N,"ok":true,"result"?:{…}}` or `{"v":1,"seq":N,"ok":false,"error":{"code","message"}}`. `result` exists for `hello`, `get_state` (`snapshot`) and `arm` (`arm_epoch`, `lease_ms`). Other ops return a bare `ok`.
- `drive`, `hold`, `head` and `stop` carry the `arm_epoch` returned by `arm`. The epoch comparison itself is state-machine behaviour (S1-6).

## `arm_grant` structure
`arm`, `clear_estop` and `clear_fault` carry `grant`: `{op, sid, mode, boot_id, nonce, operator, exp_mono_ms, mac}`. The `mac` is a 64-hex HMAC-SHA256 over the other fields, verified by `jarvis-board` with the key it shares with `jarvis-api`. The schema checks structure only. Rejections:

| Condition | Code |
|---|---|
| `op`, `sid` or `mode` does not match the request or current mode; `boot_id` is not this boot; `exp_mono_ms` has passed | `E_AUTH` |
| `nonce` already used (only after every check above passed, so a rejected grant does not burn its nonce) | `E_REPLAY` |
| `mac` invalid: HMAC-SHA256, hex, over the canonical JSON (sorted keys, compact separators) of the grant without `mac`. Checked after the binding checks and **before** the nonce is consumed | `E_AUTH` |

## Error codes
`E_STATE E_MODE E_LIMIT E_LEASE E_ESTOP E_FAULT E_LINK E_BATT_LOW E_BATT_STALE E_BATT_FAULT E_CONFIG E_CALIB E_PROTO E_REPLAY E_SESSION E_AUTH`, as in interface §3.3. The set is closed in v1. Protocol-level codes are produced by the reference checker (`src/board/contract.py`) and covered by the vectors. State-machine codes are covered when S1-6 lands.

## P33: SIM policy profiles (#107)
`sim` is the only backend that exists at L1, and BENCH and operator-armed AUTONOMY *policies* must be testable there (S1-6, S1-7) without any physical authorization.

- A **policy profile** (`policy_profile`: `none` | `BENCH` | `AUTONOMY`) makes the sim backend emulate that mode's *rules* (for example BENCH rejects non-operator sources, ADR-0012). It is not a mode: the mode stays `SIM`, and the profile never changes any limit or calibration value.
- It is set with `set_mode` (only while DISARMED) and reported in `hello` and `get_state`.
- **Hardware backends never accept it.** `set_mode` with a profile on `vendor-private` or `native`, or with any mode other than `SIM`, is `E_MODE`. The response schemas make `policy_profile != none` valid only with `mode = SIM` **and** `backend = sim`. Tests: `TestPolicyProfileIsSimOnly`.
- Real BENCH/NORMAL/AUTONOMY modes remain gated by ADR-0012 levels and ADR-0005 evidence. A profile is never evidence for them.

Status: **approved by the owner 2026-12-22** (see `DECISIONS_PENDING.md`, P33 / #107). The S1-6 sim board enforces it: a BENCH profile rejects every non-operator `drive` source (`E_MODE`); an AUTONOMY profile accepts `operator`, `behavior` and `core` but never `voice`; plain `SIM` accepts all four.

## Client-side policy negotiation (E4.3, L1)
The API does not trust a `hello` blindly. `board.client.check_hello` compares it with the API's own configuration on **every** connect, including reconnects: `proto` is 1; `mode` equals the API's `JARVIS_MODE`; mode `SIM` if and only if backend `sim`; `limits.lease_max_ms` is an integer in 1..the compiled lease ceiling; outside SIM, `evidence_ids` equal the API's `JARVIS_EVIDENCE_IDS` as sets. Any mismatch drops the session before any `arm` or `drive`, raises `BoardPolicyMismatch` (`E_MODE`, messages name rules, never values), and the HAL factory refuses to start. No contract change: `config_hash` is not compared (the board and API may legitimately load different files), and calibration comparison stays a board-side concern. Simulation only; not physical-safety evidence.

## L2 attestation (additive, negotiated in `hello`)
A client may send `attest: "l2-telemetry-only"`. A board running an owner-authorized L2 session answers only such a request, only with `role: "telemetry"`, and adds `attestation` (`kind`, `session_id`, `authorization_sha256`, `adapter_sha256`, `expires_in_ms`) to the result; anything else gets `E_MODE`. In such a session the telemetry role may also send `stop` (it commands zero; P32). Every other board refuses `attest` with `E_MODE`, and an older board rejects the unknown field with `E_PROTO`, so the demand always fails closed. `attestation` is never sent unrequested. The client must compare `authorization_sha256` with the document the owner signed. `config_hash` and `calibration_hash` are all zeros in an L2 session: it has neither.

## Compatibility policy
- `v` is the major version and equals the directory (`v1`). `hello.proto` negotiates it.
- **Minor, additive changes** keep `v1`: a new optional request field, a new response `result` field, a new event, a new op that older peers never receive unless they negotiate it, a new error code. Because unknown fields are rejected, an additive change needs a **minor version** that is negotiated in `hello` before it is sent. A sender must never emit a field the peer has not negotiated.
- **Anything else needs `v2`** in a new directory, with both versions served during migration: removing or renaming a field, op, event or error code; changing a type, range, unit or meaning; making an optional field required; tightening a bound; changing validation order or the closed error set.
- Safety-relevant tightening (for example a lower bound) is still `v2` unless the old bound was never reachable. The runtime `lease_max_ms` and mode caps are configuration (S1-2) and may be lowered without a version change, because the schema bound is only the outer limit.
- Any contract change updates the vectors in the same PR, and the vector tests must fail before and pass after.

## Test notes
- The restricted test image has no `jsonschema`. `src/board/schema_check.py` is a small stdlib validator for exactly the keywords used. It raises on any other keyword, so a schema cannot pass because a keyword was silently ignored. The schemas are standard draft 2020-12. Switching to the `jsonschema` package later needs an owner-approved image change.
- `ReferenceChecker` is the protocol-layer oracle. S1-6's daemon must give the same answers for `vectors/sequences.json` and add state-machine vectors in the same format.

## S1-6: the simulated board (`src/board/`)
**L1 simulation only. There is no hardware backend: no serial device, GPIO, vendor SDK or network socket exists in the package.** Passing tests are logic verification, not evidence of physical safety (ADR-0005).

| Module | Role |
|---|---|
| `core.py` | `BoardCore`: interface §4 state machine on top of the S1-5 `ReferenceChecker` (framing, schema, session, `seq`, grants, P33 rule). Injected monotonic clock only. |
| `server.py` | Unix-socket daemon in a caller-supplied directory (mode 0600; no `SO_PEERCRED` allow-list in the sim). One control queue, one worker. `estop` bypasses the queue. Leaving ARMED flushes queued motion commands (`E_SESSION`). A closed socket ends its session. |
| `calibration.py` | Strict structural validation of the §7.2 calibration (unknown keys rejected). The default is a labelled synthetic one. |
| `__main__.py` | `python -m board --socket DIR/control.sock --state-dir DIR` runs the sim daemon with synthetic config. |

- **BOOT:** validate config (S1-2) and calibration, zero output, no servo output, restore latches, read first telemetry (S1-3 battery, simulated), then DISARMED, FAULT or ESTOP. Invalid inputs give `FAULT(E_CONFIG)` and output is never non-zero. That fault clears only by restart with valid inputs.
- **Latches (R15):** ESTOP and FAULT survive disarm, stop, session end, takeover, `set_mode`, and a restart (a `0600` latch file in the state directory; an unreadable file fails closed as `LATCH_STATE_INVALID`). Precedence ESTOP > FAULT > DISARMED > ARMED. `clear_estop` goes to FAULT if a fault remains, else DISARMED, never ARMED. `clear_fault` is refused in ESTOP and needs the condition absent for a dwell (synthetic 500 ms).
- **Grants (R16):** the daemon verifies `mac` with a shared key (injected in the sim, random per process, never a real secret). A correctly bound and authenticated grant consumes its nonce whether or not the state machine then accepts the op. A rejected request never advances `last_seq`. A restart changes `boot_id`, so earlier grants die (`E_AUTH`).
- **Leases and epochs:** `arm` starts a zero-motion lease and a new `arm_epoch`; any exit from ARMED zeroes first, advances the epoch and voids the lease. `stop` zeroes and keeps the lease running. Expiry is detected on every control tick and on every request. Output is re-sent only while a lease is valid.
- **Fault injection (sim only):** `inject_link_loss`, `inject_link_restore`, `inject_board_reset`, `inject_crc_error`, plus the battery profiles of S1-3. The `link_restored` event clears nothing.
- **Wheel faults** in the calibration make non-zero output on that channel `E_CALIB`; there is no flag to bypass it.
- **Synthetic constants** (slew, head limit, fault dwell, CRC storm streak) are labelled in `core.py`. They are not operating values (P25).
- **Vectors:** `sequences.json` runs against both the oracle and the daemon over the socket. A step may carry `daemon_expect` where the state machine refuses a protocol-valid message (for example `clear_fault` with nothing latched is `E_STATE`). Sequences for hardware backends run against the oracle only, because the daemon has no hardware backend.

### S1-6 review hardening (PR #113)
- **Zero-first shutdown:** `BoardServer.shutdown()` first refuses further commands (`E_STATE`; E-stop stays accepted) and disarms and zeroes under the core lock, then closes sockets and joins threads.
- **Never blocked by a client:** each connection has a bounded output queue and its own writer; a consumer that cannot keep up is disconnected. Ticks, lease expiry and the E-stop path never wait on a socket.
- **Queue:** admission and flush are atomic (`ControlQueue`), with no drain-and-reinsert window. An E-stop stamps a new epoch: queued or in-flight `arm`, `clear_estop`, `clear_fault` and motion requests admitted earlier are answered `E_SESSION`, so recovery needs fresh actions.
- **Sessions:** a connection that drops with a queued `hello` creates no session. A second `hello` on a connection first ends that connection's previous session (zero and DISARMED if it controlled).
- **Latches:** the latch file is validated as a whole (`{"estop": bool, "faults": [unique codes]}`, nothing else) or the board comes up `FAULT(LATCH_STATE_INVALID)`, which an operator can clear after the dwell. `E_CONFIG` is recomputed from the current inputs at every BOOT and is never persisted. A battery latch that is superseded (for example CRITICAL then SENSOR_FAULT) is persisted and announced again. A restored battery fault clears through the live monitor first.
- **Calibration:** validated recursively: required keys, nested unknown keys, types and ranges; channels are integers only; documented SIM nulls stay valid.
- **Sim motor and head:** output moves toward its target by at most the slew limit times the **real elapsed time**, applied per control tick and per message, so a burst of messages gains nothing. Zero is immediate. `head` interpolates over `duration_ms` on the injected clock and stops where it is when ARMED is left.
- **Topics:** `state` subscribers receive `state_changed`; `events` subscribers receive every event.

## E4.3: arbiter to board client (MVP 2)
**L1 simulation only.** `jarvis-api` reaches motion only through `src/board/client.py` (`BoardClient`) and the board-backed HALs in `src/hal/board_hal.py`, selected with `HAL_MOTOR_BACKEND=board` and `HAL_HEAD_BACKEND=board` plus `BOARD_SOCKET` and `BOARD_GRANT_KEY_FILE` (owner-only hex key shared with the board; `python -m board --grant-key-file`).

- The in-process vendor path is removed from the API: `HAL_*_BACKEND=vendor` raises `E_CONFIG` in the factories and the vendor SDK is never imported. The legacy vendor adapter classes remain only until E4.6 re-homes them as the board's private backend (BENCH only, hardware-gated) and #100 quarantines the probe scripts.
- Fail closed: any transport error drops the session (the board zeroes and DISARMS), clears the epoch, and a new session must arm again. A second control session fences the first. Board refusals (battery, link, fault, E-stop) surface as `blocked` from `arm`.
- E-stop is forwarded to the board and latches there (E4.11). Clearing needs a signed `clear_estop` grant. The arbiter stays latched if the board refuses.
- Heartbeats renew the lease by re-sending the last command (rate-limited to a quarter lease). No heartbeat means the lease expires and the board disarms.
- Head moves need an armed session (interface 4). `vy` is not yet exposed by the arbiter (mecanum strafe arrives with the teleop UI).
- Sim convention only: `wz = -angular_rps` so the arbiter's right-turn-positive meaning is kept. Real polarity is characterised under #105. The arbiter's battery monitor still runs its simulated source; board telemetry replaces it in E4.8.
- Tests: `src/hal/test_board_hal.py` (arbiter over a real socket to the sim board, including kill-the-API-connection, lease expiry, no auto-resume, wrong key, takeover).

## E4.4 exclusivity and E4.9 physical E-stop key (L1 simulation)

**Exclusivity (E4.4).** The daemon takes two `flock`s before it reads or writes any state: `<socket>.lock` (the endpoint) and `<state-dir>/.jarvis-board.lock` (the state), so a second daemon is refused even on a different socket path. It exits with "refuses to start" and never unlinks a live socket; only a stale Unix socket owned by the daemon user with no listener is ever removed (a regular file, directory or live listener at the endpoint aborts the start). The socket directory must be a real directory owned by the daemon and closed to "other"; the socket is created exactly `0600` (or `0660` with `--socket-mode 0660` for a separate API user) with no chmod window. Each connection's kernel-attested peer uid must be allow-listed (`--allow-user`, daemon user always); unknown credentials are refused. `board.exclusivity.acquire_device` is the only way the future hardware backend may open the board, and fails closed unless the node is a character-device tty owned by the daemon user with mode exactly 0600 and both `TIOCEXCL` and `flock` work (a regular-file stand-in needs an explicit test-only flag). The OS side (dedicated users, udev ownership, `DevicePolicy=closed`) is in `system/board/` as templates; it is installed only by an owner-approved provisioning step. Verified in simulation only: `src/board/test_exclusivity*.py`.

**Physical E-stop key (E4.9).** The key reaches the board only through its input path (`BoardCore.key_event(key_id, pressed)`), never through the socket: a request with `source: "key"` is refused `E_PROTO`, so a client cannot fake the key (which would pin the latch) or claim a release. A press latches ESTOP at once (not debounced; works with the control worker stalled), zeroes output, voids queued requests and fences the epoch. A release counts only after a stable 50 ms; `clear_estop` is refused (`E_ESTOP`) while the key is pressed or bouncing, and still needs a fresh grant. A key held at boot latches ESTOP before any request is accepted. Other key ids can neither latch nor release. The latch persists across restart. The API mirrors a board-side E-stop into its own E-STOP state (`check_safety` → `board_estop_latched`), so the UI shows E-STOP rather than a refusal. The mirror's 250 ms read cache is invalidated by a successful clear, so a cleared latch is never re-asserted from a stale read (a new physical press still latches again). **The mapping of `estop_key` to a physical key or GPIO, its polarity, and key-sampling liveness (a dead or stale key input must fail closed) need hardware evidence (E1.1, E4.6/E4.7) and are not asserted by the simulation.**
