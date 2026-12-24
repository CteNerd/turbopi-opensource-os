# P32 / #106 — telemetry-only start specification (DRAFT)

Owner approved L1 design and implementation scope only. This is not approval to start
hardware, change guardrails, or mark P32 resolved. Read with
[ADR-0012](adr/0012-hardware-authorization-levels.md), [ADR-0004](adr/0004-jarvis-board-exclusive-hardware-owner.md),
[ADR-0005](adr/0005-board-level-failsafe-gate.md), [ADR-0006](adr/0006-security-baseline-before-physical-control.md)
and [the owner packet](OWNER_DECISION_PACKET_MVP2.md).

## L1 implementation

- [x] A boot-fixed SIM-only restriction separate from P33 profile and telemetry **session role**.
- [x] Independent board allowlist and arbiter restrictions: reads/subscriptions, stop/disarm
  and E-stop engage; no arm, lease renewal, drive (including zero), head (including
  center), indicator, mode switch or latch clear. Invalid session, schema and grants
  retain their existing validation precedence. Valid but forbidden operations return
  E_MODE. Existing safety latches are not cleared.
- [x] No change to hardware validation or ceilings, wire shape or version. The board
  SIM launcher accepts a local startup flag; the arbiter reads the validated
  restart-required JARVIS_SIM_TELEMETRY_ONLY boolean. Set both for the SIM exercise.
  Board config hash changes with the flag; hello/state still report SIM and existing
  P33 profile. No wire-level discovery of the flag: never infer restriction from SIM
  alone; negotiated capability/discovery and mismatch refusal are follow-up gates
  before a real implementation.
- [ ] Run targeted regression tests plus complete isolated Python 3.11 suite.
- [ ] Independent Claude review and owner acceptance.

The test is a logical zero-output guarantee, not electrical output removal. In normal
SIM, synthetic thresholds remain synthetic. P32 uses an isolated uncalibrated reader:
the existing simulated source produces synthetic observations, but the reader publishes
UNKNOWN, null threshold provenance and increasing sample age, with arm always refused.
Raw malformed/replayed observations cannot refresh age. Existing BatteryMonitor and
board wire shape remain unchanged.

The HTTP control state adds `arbiter_telemetry_only` (local policy only, not board
attestation). E4.8 UI should label this SIM-only, inhibit arming and head/drive controls,
and distinguish raw UNKNOWN samples from calibrated battery status. The board-backed
API intentionally reports no sample until Claude's E4.8 board snapshot forwarding is
integrated; it does not create a separate fake battery observation. That forwarding
and explicit board capability/mismatch negotiation remain open before any real mode.

## Proposed L2 session prerequisites — not a runnable procedure

Before a separate owner-authorized session: #108 guardrail decision; recorded P32
decision; positive E1.1a go; R18/P24 physical and procedural protection plan; E1.5
containment or clean DEV; security baseline or isolation; E4.4 device exclusivity,
E4.9 key plan and awake/live input checks as applicable; approved backend provenance
(E4.6/P11 or E4.7/P10); approved telemetry-only software and independent review.

A future session protocol must state owner attendance, external meter, pre-session
per-cell check, cutoff in reach, time window and abort criteria, wheels lifted and
head clear. Only read telemetry, commanded-zero measurement and cutoff verification
are in scope. Any unexpected output, incorrect mode, missing/stale telemetry,
unexpected voltage, thermal concern, loss of supervision or uncertain protection
ends the session. The owner controls the cutoff. A failed check is not passed by a
simulation result. Record observations and evidence IDs privately, not unit-specific
details in this repository; thresholds remain unapproved until reviewed.

No nonzero command, buzzer/LED operation, characterization, deployment or physical
action is authorized by this draft. P21/P24/P30 holds remain. Scope and final P32
owner decision are tracked separately in #106.
