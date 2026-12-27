# MVP 2 owner readiness packet: Step 0 request and the physical validation sequence through L4

- Prepared 2026-12-27. **Nothing here authorizes any physical activity, robot access, deployment or guardrail change.** Hardware level stays L0 and software stays L1 until the owner records approvals. Each activity below needs its own explicit approval; approving one never approves the next (ADR-0012).
- Companion documents: `OWNER_DECISION_PACKET_MVP2.md` (decisions #105/#106/#108), `MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md` (Step 0 runbook), ADR-0005 (failsafe gate), ADR-0006 (security), ADR-0012 (levels), `HANDOFF_MVP2.md` (software state).
- Simulation evidence is never physical-safety evidence. No threshold, ceiling, mapping, polarity or servo bound is given here: those come only from owner-run bench evidence (`bench-evidence:<id>`, private).

## 1. Shortest safe path and what limits it
`S0 live camera` → `A1 battery triage` → `A2 owner decisions` → `A3 clean DEV card` → `A4 security deployment check` → `A5 cutoff (L2)` → `A6 battery telemetry (L2)` → `A7 characterization (L3)` → `A8 failsafe matrix (L3)` → `A9 floor-load (L3F)` → `A10 supervised teleop acceptance (L4)`.

Two limits are not software-only and decide how soon real driving is possible:
1. **No hardware backend exists.** The board contract, simulator, safety logic, arbiter integration and browser UI are done in simulation, and the legacy vendor scripts are quarantined (#127). Real wheel/servo output needs the interim `vendor-private` backend (E4.6, ADR-0008 item 3: BENCH only, owner devices, loaded from private storage, never distributed) or our own protocol backend (E4.7, blocked on the P10 provenance decision). **Decision needed (D-A):** authorize the E4.6 interim route. Engineering proposal: the repository holds only the backend loader, its plugin interface and a fake adapter with tests; the adapter that calls the vendor SDK stays in `~/jarvis-private/`, so no vendor identifiers enter the repository. Without D-A, A7 onward cannot start even after every gate below passes.
2. **Everything from A5 on is owner-attended hardware work** with physical battery protection (R18). The software side only becomes the long pole if D-A is delayed.

## 2. Decisions to make together (no physical action)
| ID | Decision | Recommendation | Unblocks |
|---|---|---|---|
| D-A | E4.6 interim `vendor-private` backend route (above) | Approve the route; adapter kept private | A7-A10 |
| #108 | Battery-switch guardrail wording (B, bench sessions only; owner edits the guardrail text) | B | any powered session (A5+) |
| #106 | P32 final decision and specification acceptance (L1 implementation is merged; **L2 is not approved**) | Accept the specification | A5, A6 |
| #105 | P34: final written procedure approval (L1 scope and draft were approved 2026-12-24) | Approve after the simulated flow and its review land | A7 |
| P10 | ADR-0008 provenance model | Only needed for E4.7; not on this path if D-A is approved | E4.7 |

## 3. Software prerequisites (L1) and status
| Item | Status |
|---|---|
| Board contract, sim board, hardening, exclusivity/E-stop key (sim) | Merged |
| Operator auth, TLS, WS sessions (E5.2-E5.4); device identity (E5.1); pairing decision (P14); release verification library (E5.6) | Merged (libraries; deployment form in A4) |
| Teleop UI, camera integration, portrait layout, telemetry sheet, real-browser harness | Merged |
| P32 telemetry-only restriction | Merged (#137); follow-ups #140 |
| Validated service config (#101), release packaging (#139), board policy negotiation | Open PRs #138, #141, #144, independently reviewed |
| #105 simulated BENCH characterization flow | In progress |
| Signed-updater integration, credential lifecycle | Not started |
| E4.6 loader and fake adapter | Not started (needs D-A) |
| Clean DEV provisioning (E3), board OS units | Blocked on Gate G3 and Ansible approval |
| Real iPad/iPhone Safari integrated test | Owner device check (A4/A10) |

## 4. Step 0: live camera with simulated driving (approval request)
**Level L0. Robot does not move. Battery switch stays OFF; actuator power not applied.**
Approve, individually, the four actions in `MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md`: (1) robot access to start the MVP 1 camera service (`tools/camera/vision.sh start`, tmpfs, no sudo, no unit); (2) one HTTPS path from the Mac demo container to the camera service (TLS and token, no network configuration change); (3) read-only mount of the private CA and token into the demo container; (4) if another service holds the camera, **stop and defer**, never free it.
- **Entry:** battery switch verified OFF by you; `tools/demo/camera_preflight.sh` passes on the Mac (it sends nothing to the robot).
- **Commands (you run them; values stay in your shell):** as in the runbook. Rollback: stop the camera service (`tools/camera/vision.sh stop`) and `docker stop jarvis-teleop-demo`.
- **Evidence:** screenshot of badge `LIVE CAMERA`, banner `LIVE VIDEO, SIMULATED MOTION AND TELEMETRY`; badge changes to CAMERA UNAVAILABLE within seconds when the service stops.
- **Pass:** real frames follow a hand in front of the lens; drive controls move only the simulator. **Fail/abort:** any actuator sound or motion, any unexpected listener, camera held by another service (defer).
- Value: confirms the real video path and gives an iPhone/iPad check of the page (use the owner's device on the same network only if you approve that network path).

## 5. Physical sequence
Each activity: **Level / Entry / Owner actions / Equipment / Evidence / Pass-fail / Abort / Rollback**. Numeric limits are placeholders for the approved protocol (E6.1); none is approved here.

**A1 Battery triage (E1.1a), L0.** Entry: none beyond guardrails; pack disconnected or switch OFF. Owner: identify pack, inspect physically and thermally, per-cell meter readings, charger safety; record a go/no-go (private log). Equipment: multimeter with per-cell access, insulated tools. Evidence: private record of identity, readings, decision. Pass: positive recorded go; **fail: no-go stops all powered work.** Abort: swelling, heat, damage, unexpected readings. Rollback: pack stays disconnected/OFF.

**A3 Clean DEV card and vendor containment, L0 (no actuation).** Entry: Gate G3 approval, Ansible install approval on the Mac, E3 software (not yet built). Owner: flash the DEV card from the reproducible build; `sim` backends only; board device never opened. Alternative is E1.5 containment on RECOVERY, which stays **on hold** (R18, P21, P30). Evidence: clean provisioning report, second-run drift report. Pass: `/health` green, boots disarmed, no vendor service, no listener beyond the intended ones. Abort: any vendor service starting. Rollback: reboot with the RECOVERY card; REF is never touched.

**A4 Security deployment verification, L0.** Entry: A3. Owner: pair via the approved flow (P14), install device identity and TLS, verify with iPhone/iPad Safari (certificate-trust guidance exists). Evidence: unauthenticated and wrong-role requests refused, token revocation works, credential rotation tested. Pass: ADR-0006 baseline holds on the target. Abort: any unauthenticated control path. Rollback: revoke credentials, reflash DEV.

**A5 Cutoff verification (E6.2), L2.** Entry: A1 go, A3, #108/#106 decided, R18 plan, protocol E6.1 approved, owner present. Owner: wheels lifted, head clear, cutoff in reach; run the telemetry-only mode; operate the cutoff. Equipment: external pack meter, lifted stand. Evidence: meter/probe record that actuator power is removed. Pass: power removed on cutoff in every trial. Abort: any non-zero output, heat, smell, unexpected motion (use the cutoff). Rollback: switch OFF, pack disconnected.

**A6 Battery telemetry validation (E1.1b), L2.** Entry: A5. Owner: rested telemetry versus meter; commanded-zero check. Evidence: offset record; thresholds proposed from evidence for owner approval. Pass: reviewed offset and thresholds with provenance. Abort: as A5. Rollback: as A5.

**A7 Characterization and calibration (C2, E6.5/E6.6), L3.** Entry: A5, A6, **D-A**, final P34 procedure approved (#105), validated minimum calibration (approved duty cap, disabled-channel list, servo bounds, thresholds), owner present. Flow: arbiter-mediated BENCH steps, single channel, one-shot, wheels lifted (the simulated flow is being built). Includes the rear-left wheel fault: the suspect channel per the E1.7 notes (CH3; its mapping to rear-left is unverified until this step) with the swap test and root cause (motor/gearbox versus board channel). Evidence: private calibration with `bench-evidence:<id>`. Pass: map, polarity, strafe directions, servo bounds recorded; fault classified with a remedy. Abort: any unexpected motion, heat, stall, protocol limit reached. Rollback: cutoff, switch OFF; discard the candidate calibration.

**A8 Board-level failsafe matrix (E6.3), L3.** Entry: A7. Cases F-1..F-13 (ADR-0005), 3 repetitions each, wheels lifted. Equipment: current probe or scope on the motor leads, high-frame-rate camera, cutoff. Evidence: `T_cmd0`, `T_out`, `T_stop` per case, bound to hardware, firmware, software and config hashes. Pass: within the **reviewed** bounds (provisional targets 300/500 ms) for every case and repetition, owner sign-off. Fail: any miss leads to Option B interlock design and a full re-run. Abort: cutoff on any uncontrolled output. Rollback: switch OFF.

**A9 Floor-load characterization (E6.10), L3F.** Entry: A8 passed, separate approval. Tethered or fenced, low protocol cap, owner at cutoff. Evidence: stopping time and distance, slip, strafe accuracy. Pass: reviewed bounds. Abort: any loss of control. Rollback: cutoff.

**A10 Supervised teleop and MVP 2 acceptance (E6.8), L4.** Entry: A8 and A9 evidence bound to the deployed versions and configuration, full validated calibration, E5 complete, hardware-bound failsafe evidence, no release-blocking findings, separate approval. Owner: drive, pan/tilt, E-stop, disconnect, lease expiry and restart behavior from iPhone, iPad and desktop browser with live camera and real telemetry. Pass: the MVP 2 definition of done (issue #116). Abort/rollback: E-stop, cutoff, switch OFF; revert to the previous release.

## 6. Owner calendar summary
1. Now (no hardware): D-A, #108, #106; review PRs #138/#141/#144 and this packet; optionally approve Step 0.
2. Owner hardware at L0: A1 triage.
3. After approvals and software: A3, A4.
4. Powered sessions, one at a time, each separately approved: A5, A6, A7, A8, A9, A10.
