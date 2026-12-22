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
| `mac` invalid | `E_AUTH` (daemon, S1-6) |

## Error codes
`E_STATE E_MODE E_LIMIT E_LEASE E_ESTOP E_FAULT E_LINK E_BATT_LOW E_BATT_STALE E_BATT_FAULT E_CONFIG E_CALIB E_PROTO E_REPLAY E_SESSION E_AUTH`, as in interface §3.3. The set is closed in v1. Protocol-level codes are produced by the reference checker (`src/board/contract.py`) and covered by the vectors. State-machine codes are covered when S1-6 lands.

## P33: SIM policy profiles (#107)
`sim` is the only backend that exists at L1, and BENCH and operator-armed AUTONOMY *policies* must be testable there (S1-6, S1-7) without any physical authorization.

- A **policy profile** (`policy_profile`: `none` | `BENCH` | `AUTONOMY`) makes the sim backend emulate that mode's *rules* (for example BENCH rejects non-operator sources, ADR-0012). It is not a mode: the mode stays `SIM`, and the profile never changes any limit or calibration value.
- It is set with `set_mode` (only while DISARMED) and reported in `hello` and `get_state`.
- **Hardware backends never accept it.** `set_mode` with a profile on `vendor-private` or `native`, or with any mode other than `SIM`, is `E_MODE`. The response schemas make `policy_profile != none` valid only with `mode = SIM` **and** `backend = sim`. Tests: `TestPolicyProfileIsSimOnly`.
- Real BENCH/NORMAL/AUTONOMY modes remain gated by ADR-0012 levels and ADR-0005 evidence. A profile is never evidence for them.

Status: implemented as the S1-5 recommendation. The owner confirms the decision when merging (see `DECISIONS_PENDING.md`).

## Compatibility policy
- `v` is the major version and equals the directory (`v1`). `hello.proto` negotiates it.
- **Minor, additive changes** keep `v1`: a new optional request field, a new response `result` field, a new event, a new op that older peers never receive unless they negotiate it, a new error code. Because unknown fields are rejected, an additive change needs a **minor version** that is negotiated in `hello` before it is sent. A sender must never emit a field the peer has not negotiated.
- **Anything else needs `v2`** in a new directory, with both versions served during migration: removing or renaming a field, op, event or error code; changing a type, range, unit or meaning; making an optional field required; tightening a bound; changing validation order or the closed error set.
- Safety-relevant tightening (for example a lower bound) is still `v2` unless the old bound was never reachable. The runtime `lease_max_ms` and mode caps are configuration (S1-2) and may be lowered without a version change, because the schema bound is only the outer limit.
- Any contract change updates the vectors in the same PR, and the vector tests must fail before and pass after.

## Test notes
- The restricted test image has no `jsonschema`. `src/board/schema_check.py` is a small stdlib validator for exactly the keywords used. It raises on any other keyword, so a schema cannot pass because a keyword was silently ignored. The schemas are standard draft 2020-12. Switching to the `jsonschema` package later needs an owner-approved image change.
- `ReferenceChecker` is the protocol-layer oracle. S1-6's daemon must give the same answers for `vectors/sequences.json` and add state-machine vectors in the same format.
