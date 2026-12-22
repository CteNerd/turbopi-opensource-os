# ADR-0012: Hardware authorization levels

- Status: **Approved** (re-review 2026-12-22). Revision 2 adds R18 and R19.
- Date: 2026-12-22

## Context
The independent review found inconsistent hardware preconditions:
- E1 implied "E1 complete" before any hardware work.
- E4 required E1 and E5 for its hardware stories.
- E6 needed bench motion to *produce* the failsafe evidence, while other text required that same evidence before bench work. That is a circular dependency.

There was also no single definition of what "bench" permits.

## Decision
All physical work is classified into one of six **authorization levels**. Each level has explicit entry conditions, permitted actions and forbidden actions. A level never inherits permission from a later level's evidence. A level's evidence comes from activities authorized at that level or below.

| Level | Name | Actuator battery | Permitted | Forbidden |
|---|---|---|---|---|
| **L0** | Non-actuating inspection | **OFF** (physically verified by the owner) | Read-only diagnostics, imaging, offline extraction, and owner-approved service and config changes that cannot actuate | Any actuation command; enabling any software that actuates at start |
| **L1** | Simulation | Not connected (no hardware path) | `sim` backends, unit, contract and fault-injection tests, synthetic calibration | Opening the board device; real calibration values in tests |
| **L2** | Powered, non-motion bench | ON, wheels lifted, head clear, owner at the physical cutoff | Telemetry reads, verifying the cutoff removes actuator power (E6.2), battery telemetry versus meter (E1.1b), commanded-zero output measurement | Any non-zero motor or servo command; buzzer or LED tests without per-test approval |
| **L3** | Authorized bench motion | ON, wheels lifted, owner at the cutoff | Steps of an **approved written test protocol**, each attended, at the protocol's duty cap. Includes the failsafe characterization (E6.3), wheel and servo mapping (E6.5/E6.6) and sensor reads (E6.7). | Floor contact; autonomy, behaviors, voice, Core or MCP-originated motion; unattended operation; exceeding the protocol cap |
| **L4** | Normal operation | ON, wheels on the floor | Operator teleop within approved limits | Autonomy; operation without recorded failsafe evidence bound to the current configuration (ADR-0005) |
| **L5** | Autonomous operation | ON | Autonomy behaviors within the approved envelope | Operation without the L4 evidence and the E8.5 autonomy review |

### Entry conditions
- **L0:** none beyond the guardrails. *Current level of the project.*
- **L1:** none. Runs on the Mac or in CI.
- **L2:**
  - **E1.1a** (done at L0, pack disconnected or the switch OFF) has a positive recorded go decision: pack identification, physical and thermal inspection, per-cell meter readings, charger safety. **E1.1b**, the telemetry-versus-meter offset, is an L2 *activity* and therefore not an entry condition.
  - The vendor software that actuates at start is contained on the target card (E1.5), **or** the target is a clean DEV card with no vendor services.
  - The security baseline is present on the target if it is network-reachable (ADR-0006), **or** the target is network-isolated for the session.
  - The owner approves the session.
  - The physical battery-protection plan (R18) is in place.
- **L3:**
  - L2 conditions, plus:
  - E6.2 verified that the physical cutoff removes actuator power;
  - E1.1b completed, with battery thresholds set from evidence;
  - a **validated minimum calibration** (below);
  - an approved written test protocol (E6.1) with abort criteria;
  - **P34 resolved (#105):** an owner-approved first-motion characterization procedure that goes through the arbiter and HAL, with characterization-only limits, and with no assumed polarity, mapping or servo bounds. **No physical characterization activity (C2 or later) may start until P34 is resolved**, even if every other L3 condition holds;
  - an owner-present session.
  - **The failsafe gate is *not* an entry condition for L3.** E6.3 is the activity that produces it.
- **L4:** the ADR-0005 failsafe evidence, bound to the current hardware, firmware, software and configuration versions; full validated calibration; E5 complete.
- **L5:** L4, plus the E8.5 autonomy safety review and an approved autonomy envelope.

### Battery protection rule (R18)
- **Simulation can never authorize removing, weakening or replacing physical battery protection.** A passing simulated monitor (S1-3) is logic verification only.
- Until our runtime monitor has thresholds validated by E1.1b evidence **and** passes hardware verification under an L2 protocol, battery protection for any powered session is **physical and procedural**:
  - an owner-attended, time-limited session;
  - an external meter on the pack;
  - the physical cutoff within reach;
  - a pre-session per-cell check (E1.1a).
- No software component, ours or the vendor's, is credited as battery protection before that verification. In particular the vendor alarm is not credited, because it was found weakened.
- Consequently, **E1.5 containment and all powered testing remain on hold** (P21, P24, P30). Containment may be reconsidered only together with an approved physical-protection plan for the first L2 session. It is never justified by simulation results.

### Staged calibration and stopping evidence (R19)

| Stage | Level | Produces | Requires |
|---|---|---|---|
| C0 Synthetic | L1 | Test-only calibration (`provenance: synthetic`) | — |
| C1 Electrical | L2 | Telemetry offsets (E1.1b), commanded-zero output check, cutoff verification (E6.2) | E1.1a, physical protection plan (R18) |
| C2 Lifted-wheel | L3 | Wheel map and polarity, per-channel response, servo bounds, **lifted-wheel** failsafe matrix (`T_cmd0`, `T_out`, `T_stop`, wheels free) | C1, approved protocol, minimum calibration |
| C3 Floor-load characterization | **L3F**: a restricted L3 sub-level, floor contact, tethered or within a fenced area, a protocol-specific low cap, the owner at the cutoff | Floor-load stopping time and **distance**, slip, strafe accuracy | C2 lifted-wheel failsafe evidence passed |
| C4 Operational | L4 | Approved operating limits | C2 + C3 evidence bound to versions (ADR-0005) |

- Lifted-wheel measurements characterize the electrical and drive-train stop with no load. They are **not** evidence of floor-load stopping performance, and L4 needs both.
- No stage depends on evidence produced at its own stage or a later one.
- **No physical test is authorized by this ADR.** Each stage needs its own owner approval.
- **C2 additionally requires P34 (#105).** C2 is where wheel polarity, mapping and servo bounds are first produced, so it needs its own owner-approved characterization procedure; calibrated-drive prerequisites do not apply to it. P34 is not implemented in Sprint 1.

### Validated minimum calibration (L3)
- An approved duty cap for the protocol.
- A disabled-channel list reviewed against known faults. An unresolved wheel fault blocks that channel, and configuration cannot override this (ADR-0005, interface §7).
- Servo bounds, if servos are exercised.
- Battery thresholds, for refuse-to-arm.

Every value carries a provenance of `bench-evidence:<id>`. `synthetic` and `null` values block L2 actuation-capable modes and above.

### Mode mapping (`jarvis-board`)
- `SIM` = L1.
- `BENCH` = L2/L3. In L2 every non-zero command is refused. In L3 only protocol-attended operator commands are accepted, and autonomy sources are rejected at the arbiter **and** at `jarvis-board`.
- `NORMAL` = L4.
- `AUTONOMY` = L5.
- **SIM policy profiles (P33).** L1 tests may select `policy_profile = BENCH` or `AUTONOMY` inside mode `SIM` on the `sim` backend, to exercise those modes' *rules* without authorization. A profile is not a mode, changes no limit or calibration, is refused by every hardware backend (`E_MODE`), and is never evidence for L2 or above. See `docs/revival/BOARD_CONTRACT_V1.md`.

## Consequences
- The backlog dependencies are rewritten in terms of levels (R09). Simulation work (L1) depends on no hardware activity.
- E6 is split: E6.1 and E6.2 (L2), E6.3–E6.7 (L3), E6.8 (L4).
- Any instruction to "test on hardware" must name its level and protocol.

## Verification
- `jarvis-board` tests show that BENCH refuses autonomy-tagged and Core-tagged commands, and that L2 refuses all non-zero output.
- The backlog review shows every hardware story tagged with its level, and no story depending on evidence its own level produces.
