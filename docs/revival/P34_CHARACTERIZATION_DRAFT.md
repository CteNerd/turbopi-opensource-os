# P34 / #105: first-motion characterization (DRAFT procedure and L1 simulation model)

**Draft only.** The owner approved the L1 development scope and this draft on 2026-12-24 (#105). This is **not** the final procedure, **not** approval for any physical step, and contains **no** numeric physical limit, polarity, channel mapping or servo bound. Final written procedure approval and every L3 gate (ADR-0012) remain outstanding. Read with ADR-0005, ADR-0006, ADR-0012 and `OWNER_READINESS_PACKET_MVP2.md` (activity A7).

## What exists at L1 (simulation)
`src/control/characterization.py` models the enforcement a real procedure needs, against the simulated arbiter only:
- The session reserves the arbiter: it must be disarmed, E-stop clear, in SIM mode and not in the P32 telemetry-only policy. While reserved, ordinary arm, drive, head and autonomy requests are refused; STOP, disarm, disconnect and E-stop stay available and each abort the session (the reservation is released on every abort, even if the caller forgets `end()`).
- A protocol is a fixed list of single-channel steps (one wheel channel or one servo, signed level, duration). The **limits come from the approved protocol and are null by default**: a missing limit refuses the whole protocol before anything is reserved. The compiled SIM ceiling can only lower a cap.
- Each step needs a one-shot, operator-issued grant bound to session, step index, step digest and expiry (HMAC). Other sources never grant; replay, reuse, wrong step, wrong session and expiry are refused. Steps run in protocol order only.
- Per-step gates: battery state must be OK (re-checked every 10 ms slice), E-stop clear, channel not disabled by an open wheel fault. Any failure, a sink error or an unconfirmed zero ends the session at zero; it never resumes.
- Results are offline: an observation is only a reference to private evidence (`bench-evidence:<id>`), and a candidate calibration is built from owner-supplied values, validated with the board's validator, never applied, and refused if the path is inside the repository.

## Not done (explicitly out of scope until owner gates)
- No board-wire operation. A per-channel step needs a new negotiated contract minor version (see BOARD_CONTRACT_V1 compatibility policy), schemas and vectors; that is a separate owner-visible change and #146 is a prerequisite.
- No hardware sink, no vendor call, no assumed mapping or polarity, no change to any ceiling.
- No API or UI entry point.

## Draft abort conditions for the future written procedure (owner to complete)
Owner at the physical cutoff for the whole session; wheels lifted, head clear. Abort immediately on: any unexpected motion, sound, heat or smell; a step that does not return to zero; E-stop or cutoff use; battery state not OK or telemetry stale; loss of supervision; any refused or unexpected response; the protocol's own limits being reached. A failed step is investigated, never retried automatically.

## Owner approvals still required
Final procedure text and limits (from bench evidence), the E6.1 protocol, validated minimum calibration, D-A (hardware backend route), #108, #106 acceptance, R18 plan, and an explicit owner-present session approval. Simulation results are not evidence for any of these.
