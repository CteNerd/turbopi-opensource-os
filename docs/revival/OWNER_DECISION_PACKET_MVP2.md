# Owner decision packet: #105, #106, #108 and the physical validation sequence (MVP 2)

- Prepared 2026-12-24 for the owner. **Nothing here authorizes any physical activity or changes a guardrail.** Hardware level stays L0 and software work stays L1 until the owner records decisions in `DECISIONS_PENDING.md` (P32, P34) and changes the guardrails directly.
- **Dependencies:** the camera runbook (`MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md`) is introduced by #126; #127 (#100) and #128 (E4.4/E4.9 sim parts) are separate PRs. This packet should merge after #126-#128 or be read with their open state in mind (the table in section 1 states each state). If any of them changes in review, this packet is re-checked.
- Recommendations are engineering advice. Each decision is independent; #108 is a prerequisite for ever running a powered session, #106 for any powered telemetry, #105 for any motion.

## 1. Where the software stands (L1 simulation, all merged unless noted)
| Capability | State |
|---|---|
| Board contract v1, simulated board, hardening | Merged (#112, #113, #119) |
| Arbiter to board, fail-closed motion path (E4.3) | Merged (#121) |
| Operator auth, roles, TLS, WS tickets (E5.2-E5.4) | Merged (#122); rest of E5 (pairing UX P14, release signing) open |
| Unified teleop UI (touch drive, strafe, pan/tilt, E-stop, telemetry), real camera relay with live/simulated labelling | Merged (#124, #125) |
| Real-browser touch validation (found and fixed 3 defects) and the real-camera runbook | Open (#126), remediated after independent review |
| E4.4 exclusivity (sim part), E4.9 physical key through board (sim part) | Open (#128) |
| #100 legacy actuation scripts quarantined | Open (#127) |
Not done and not doable at L1: floor-load stopping evidence, real polarity/mapping, battery thresholds, the physical key/GPIO mapping, OS-level device checks, iPad/iOS Safari check (iPhone accepted for MVP 1).

## 2. Decisions

### #108 Reconcile the battery-switch guardrail with ADR-0012 L3
**Problem.** The guardrail says the battery switch stays OFF "until E1.1 and the E6 failsafe gate are satisfied". The E6 gate is produced by powered E6.3 testing, so the rule can never be satisfied. ADR-0012 already resolves this by levels (the gate is not an L3 entry condition).
**Options.** (A) Keep the rule as is: no powered testing ever; MVP 2 stays simulation. (B) Keep the L0/L1 prohibition verbatim and add: "A powered session is permitted only as an explicitly approved ADR-0012 L2/L3 session with its entry conditions met, the physical battery-protection plan (R18) in place, and the owner at the cutoff; the switch is otherwise OFF." (C) Remove the rule (not recommended).
**Recommendation: B, limited to bench sessions.** Proposed wording for CLAUDE.md/AGENTS.md (owner to edit and commit; Claude does not change guardrails; **the text itself authorizes nothing**):
> The physical battery switch is OFF at L0/L1. It may be ON only during an owner-approved, owner-attended ADR-0012 **L2 or L3 bench session** (wheels lifted) whose entry conditions are met and whose physical battery-protection plan (R18) is in place; each session needs its own approval. **L3F (floor contact, the restricted C3 sub-level), L4 and L5 remain prohibited** until their separate ADR-0012 evidence exists and the owner makes a separate, explicit guardrail decision for each. Claude never asks for or assumes the switch is ON. Simulation never satisfies battery protection.
**You decide.** Unblocks: the possibility of any powered session. Does not by itself authorize one.

### #106 (P32) L2 telemetry-only start for battery-threshold evidence
**Problem.** Thresholds are `null` and a null threshold refuses every hardware start, yet E1.1b needs powered telemetry to set them.
**Options.** (A) No hardware start until thresholds exist: a deadlock, MVP 2 never leaves simulation. (B) Approve a specified L2 *telemetry-only* mode in which any non-zero output is rejected by the board and the arbiter, owner-attended, meter on the pack, cutoff in reach, time-limited.
**Recommendation: B**, as a *specification first*: Claude implements and tests in L1 the refusal of all non-zero output in a telemetry-only mode, and documents the L2 session conditions; no hardware start happens until you approve that session separately.
**#106 is not satisfied by a decision alone.** It also requires the specified telemetry-only mode, an L1 test proving every non-zero output is rejected, and documented L2 session conditions (none of these exist yet). **Needed from you:** a recorded P32 decision and a positive recorded **E1.1a go decision** (pack identification, physical and thermal inspection, per-cell readings, charger safety). **Battery protection stays physical and procedural (R18, P24); P21/P24/P30 remain on hold until an approved physical-protection plan and a containment or clean-DEV decision exist.**

### #105 (P34) First-motion characterization procedure
**Problem.** Wheel polarity, channel map, strafe directions and servo bounds exist nowhere yet; calibrated drive needs them; the only tools that produce them (legacy scripts) are now quarantined (#127).
**Needed.** A written procedure that you approve: every actuation through the arbiter and HAL in BENCH mode with grants, compiled ceilings and the battery gate; wheels lifted; single-channel pulses at a protocol duty cap; servo sweeps in a bounded subrange; no assumed polarity or mapping; every value recorded as `bench-evidence:<id>`; abort criteria; you at the cutoff.
**Recommendation.** Approve the *scope* now so Claude can build the BENCH calibration flow (simulation only, candidate calibration file validated by `config.check`, a test proving the cap and battery refusal) and a draft procedure for your review. **Approving the scope is not resolving P34:** P34 is resolved only when you approve the finished written procedure, and no characterization starts before then.
**Gates (ADR-0012 L3):** E1.1a/b, E6.2 cutoff verified, R18 plan, #100 quarantined (in review), owner-present session.

## 3. Remaining physical sequence (each step needs its own approval; none starts from this packet)
Real device testing is a separate activity from physical-safety evidence: a passing test run is evidence only for the configuration, versions and conditions it was bound to (ADR-0005, ADR-0007). Evidence from one step never authorizes the next.

| Step | Level | What | Required first |
|---|---|---|---|
| 0 | L0 | Real camera + simulated drive on the Mac (`MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md`, #126) | Robot access for the camera service, network path, CA/token mount. No actuation, battery OFF. If a vendor service holds the camera the step stops (no service action). |
| 1 | L0 | E1.1a battery triage | Owner inspection; produces the **recorded go/no-go**; no software |
| 2 | L2 | Powered, wheels lifted, cutoff in reach, **no non-zero output**: E6.2 cutoff test, E1.1b telemetry vs meter, commanded-zero check | **Software gates, all merged and tested in L1:** telemetry-only mode with the non-zero-output rejection test (#106), E4.4 exclusivity incl. its OS-level checks, E4.9 key mapping plan, an authorized board backend and provenance (E4.6 interim `vendor-private` P11, or E4.7 with P10) before *any* device access. **Decisions:** #108 wording in force, P32 recorded, positive E1.1a go, vendor software contained (E1.5) or clean DEV card, security baseline or network isolation, R18 plan, your presence. P21/P24/P30 hold until then. |
| 3 | L3 | E6.1 protocol approved; E6.3 failsafe matrix F-1..F-13 (3 reps each, T_cmd0/T_out/T_stop); E6.5/E6.6 mapping, polarity, servo bounds (C2) | L2 conditions plus: **P34 (#105) resolved in full** (procedure approved by you, not just scoped), BENCH calibration flow merged, validated minimum calibration (duty cap, disabled-channel review, servo bounds, thresholds from E1.1b evidence), E6.2 verified, owner-present session. **If E6.3 fails any case or repetition: no progress**; E6.4 Option B (hardware interlock, review, installation) and a **full matrix re-run** are required. |
| 4 | L3F (restricted C3) | Floor contact, tethered or fenced, low cap: stopping time and distance, slip, strafe accuracy | **Passed** C2 lifted-wheel failsafe evidence; its own approval |
| 5 | L4 | Supervised reduced-speed teleop with the MVP 2 UI | ADR-0005 evidence **bound to the current hardware, firmware, software and configuration versions**, from **both** a passed C2 and a passed C3; **full validated calibration**; E5 complete (pairing UX P14, release signing P13); E4.9 on hardware; E4.4 device checks on the robot; real iPhone Safari check; your explicit approval **and** a guardrail decision that permits floor operation. L5 stays prohibited. |
Software I can do next without any of the above: telemetry-only mode and the BENCH calibration flow in simulation (after #106/#105 scope), E5 remainder, E4.8 telemetry, a single-screen portrait layout for the UI.

## 4. Smallest set of answers that unblocks the most
1. #108: choose B (edit the guardrail text yourself).
2. #106: approve the telemetry-only mode *specification* (L1 work only).
3. #105: approve the *scope* of the arbiter-mediated BENCH calibration flow and a draft procedure.
4. Decide whether to run Step 0 (real camera with simulated drive); it is the only step that touches the robot at L0.
