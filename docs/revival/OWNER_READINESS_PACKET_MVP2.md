# MVP 2 owner readiness packet: Step 0 request and the physical validation sequence through L4

- Prepared 2026-12-27 (revised after independent review). **Nothing here authorizes any physical activity, robot access, deployment or guardrail change.** Hardware level stays L0 and software stays L1 until the owner records approvals. Each activity needs its own explicit approval; approving one never approves the next (ADR-0012). No activity here has been approved.
- Companion documents: `OWNER_DECISION_PACKET_MVP2.md` (decisions and the L2-L4 entry rows this packet expands), `MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md` (Step 0 runbook, authoritative for its commands), ADR-0005, ADR-0006, ADR-0008 (**Status: Proposed**), ADR-0012, `HANDOFF_MVP2.md` (software state).
- Simulation evidence is never physical-safety evidence. No threshold, ceiling, mapping, polarity, servo bound or duty value appears here: those come only from owner-run bench evidence (`bench-evidence:<id>`, private). The 300/500 ms figures are the *provisional* ADR-0005 targets, not approved bounds.

## 1. Shortest safe path and what limits it
`S0 live camera` → `A1 battery triage` → `A2 owner decisions` → `A3 clean DEV card and vendor containment` → `A4 security deployment check` → `A5 cutoff (L2)` → `A6 battery telemetry (L2)` → `A7 characterization (L3)` → `A8 failsafe matrix (L3)` → `A9 floor-load (L3F)` → `A10 supervised teleop acceptance (L4)`.

Two limits are not software-only:
1. **No hardware backend exists.** The board contract, simulator, safety logic, arbiter integration and browser UI are done in simulation; legacy vendor scripts are quarantined (#127). Real wheel/servo/telemetry access needs the interim `vendor-private` backend (E4.6, **P11, Open**) or our own protocol backend (E4.7, blocked on the P10 provenance decision and ADR-0008 step 2). ADR-0008 is **Proposed**: item 3 *describes* the interim route (BENCH only, owner devices, loaded from private storage, never distributed, behind an explicit flag) but nothing has approved it. **Decision D-A = P11.** Engineering proposal if you approve: the repository holds only the loader, its plugin interface and a fake adapter with tests; the adapter that calls the vendor SDK stays in `~/jarvis-private/`, so no vendor identifiers enter the repository. D-A does **not** waive ADR-0008 step 2 (vendor terms, sources, provenance model) for E4.7. Without D-A, even **A5/A6** (telemetry reads, cutoff test) cannot access the board, so D-A gates A5 onward. **D-A is a BENCH-only approval (A5-A8: powered, wheels lifted, mode BENCH). It is not permission for floor load (A9, L3F) or supervised floor teleop (A10, L4); those need the separate decision D-B in section 2 and are marked BLOCKED until you decide it.**
2. **Everything from A5 on is owner-attended hardware work** with physical battery protection (R18, which carries through every powered activity A5-A10).

## 2. Decisions to make together (no physical action)
| ID | Decision | Entry / what you do | Evidence | Recommendation | Gates |
|---|---|---|---|---|---|
| D-A (P11) | Allow the interim `vendor-private` backend, **BENCH only**, private install | Record the decision in `DECISIONS_PENDING.md` | Entry in the decision record | Allow, private install only | A5-A8 (L2/L3, wheels lifted) |
| D-B (floor route) | Which backend route may drive the robot on the floor (L3F/L4, modes above BENCH). Options: (1) extend the interim `vendor-private` route beyond BENCH (needs an ADR-0008 amendment you write; engineering does not propose it), or (2) our own protocol backend E4.7 (needs P10 and ADR-0008 step 2). **Not decided.** | Decide the route after BENCH evidence (A5-A8) exists | Signed decision plus the ADR-0008 text change if (1) | Defer until A8 has passed; then choose | **A9 and A10 are BLOCKED until decided** |
| Floor-driving approvals | Separate, per-activity approvals for A9 (L3F) and A10 (L4); the guardrail wording for floor operation (#108 option B covers bench sessions only); NORMAL-mode policy ceilings from C2/C3 evidence (the compiled NORMAL ceilings are unset, so NORMAL cannot run) | After D-B and A8 | Each approval recorded before that activity | Ask only when A8 has passed | A9, A10 |
| #108 | Battery-switch guardrail wording; **you** edit the guardrail text, Claude does not | Choose option B (bench sessions only) or keep as is | Edited and committed guardrail | B | any powered session (A5+) |
| #106 | P32 final decision and acceptance of the specification (L1 implementation merged; the issue is open; **L2 is not approved**) | Review `P32_TELEMETRY_ONLY_DRAFT.md` | Decision recorded on #106 | Accept the specification | A5, A6 |
| #105 | P34 final written procedure (L1 scope and draft were approved 2026-12-24; the draft is `P34_CHARACTERIZATION_DRAFT.md`) | Review the simulated flow (PR #148) and write the final procedure with limits from bench evidence | Approved procedure text | Approve after A5/A6 evidence exists | A7 |
| P10 | ADR-0008 provenance model | Seek vendor terms; choose a model | Signed decision | Needed for E4.7 only. It is not needed for BENCH (A5-A8) if D-A is approved; it **is** the route for floor driving unless D-B option (1) is chosen | E4.7, possibly D-B |

## 3. Software prerequisites (L1) and status
| Item | Status |
|---|---|
| Board contract, sim board, hardening, exclusivity and E-stop key (sim parts) | Merged |
| Operator auth, TLS, WS sessions (E5.2-E5.4); device identity (E5.1); pairing decision (P14); release verification library (E5.6) | Merged (libraries; deployment form in A4) |
| Teleop UI, camera integration, portrait layout, telemetry sheet, real-browser harness | Merged |
| P32 telemetry-only restriction | Merged (#137); follow-ups #140 |
| Validated service config (#101), release packaging, board policy negotiation, handoff doc | Open PRs #138, #141, #144, #145, independently reviewed (Codex and Claude); #138, #141, #144 are ready for your approval |
| #105 simulated BENCH characterization flow | Open PR #148 (abort/apply ordering fixed with deterministic tests); hardware sink and API entry gated by #149 |
| Signed-updater integration | Open PR #150 (manual update flow carries signed metadata; unsigned is a SIM-only dev exception); pre-deployment gates in #151 |
| Credential lifecycle (rotate, expiry reporting, purge) | Open PR #152; follow-ups #153 (cross-process lock before any scheduled purge) |
| Board battery report forwarding (E4.8) | Open PR #154; follow-ups #155 (before L2) |
| E4.6 loader and fake adapter | Not started (needs D-A) |
| Clean DEV provisioning (E3), board OS units | Blocked on Gate G3 and Ansible approval |
| Real iPhone/iPad Safari check of the MVP 2 page | Owner device check (A4, A10) |

## 4. Step 0: live camera with simulated driving (approval request)
**Level L0. The robot does not move. Battery switch stays OFF; actuator power not applied.** Runbook: `MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md` (authoritative).

**Approvals requested (three; a fourth row is a stop rule, not an approval):**
1. Robot access (SSH) to start the MVP 1 camera service: `tools/camera/vision.sh start` (tmpfs, no sudo, no unit).
2. One Mac-to-robot network path: HTTPS from the demo container to the camera service on the robot's Wi-Fi address (one listener, TLS, token). No change to either network configuration.
3. Read-only mount of the private CA certificate and camera token into the demo container (private material stays on the Mac; nothing enters the repo or image).
- **Stop rule (runbook row 4):** if a vendor or other service holds the camera, **stop and defer**. Do not free the camera; any freeing needs its own owner-approved non-actuating plan.

**Preconditions:** battery switch verified OFF by you; no other process holds the camera; the service shares no user with anything that can reach the board, I2C or serial; motion API, UI and updater not started; `tools/demo/camera_preflight.sh` passes on the Mac (it contacts nothing and is not an approval).

**Exact commands (you run them; values stay in your shell, never in the repo or issues):**
```
export JARVIS_CAMERA_PKI=<private dir with ca.pem, server.pem, server.key, token>   # outside the repo
tools/camera/vision.sh start        # prints /status; `source` must be `camera`
tools/camera/vision.sh url          # note https://<robot-name>:<port>
JARVIS_LIVE_CAMERA_URL=https://<robot-name>:<port> JARVIS_CAMERA_HOST_MAP=<robot-name>:<robot-address> \
  tools/demo/teleop_demo.sh         # page at http://127.0.0.1:8088/ on the Mac (loopback only)
```
**Rollback:** `docker stop jarvis-teleop-demo`; `tools/camera/vision.sh stop` **then** `tools/camera/vision.sh clean` (removes the tmpfs holding the server key, token and staged code on the robot); a robot reboot also clears it. No configuration, service or unit was changed.
**Evidence:** screenshot of badge `LIVE CAMERA <fps>` and banner `LIVE VIDEO, SIMULATED MOTION AND TELEMETRY`; badge changes to CAMERA UNAVAILABLE/NO PICTURE within a few seconds of stopping the service.
**Pass:** real frames that follow a hand in front of the lens; drive controls move only the simulator; no actuator process or service started on the robot. **Abort:** any actuator sound or motion, any unexpected listener, camera held by another service (defer).
**Not part of Step 0:** viewing the page from an iPhone or iPad. The page is served on loopback only; showing it on another device needs a separate network approval with its own commands and rollback, and is not requested here. The real-Safari check is scheduled in A4/A10.

## 5. Physical sequence
Each card: **Level / Entry / Owner actions / Equipment / Evidence / Pass-fail / Abort / Rollback**. No numeric limit is approved here; protocols (E6.1) supply them.

**A1 Remaining E1 inspection (E1.1a, plus E1.7 items), L0, no software.**
- Entry: guardrails only; pack disconnected or switch OFF.
- Owner actions: identify the pack; inspect physically and thermally; per-cell meter readings; charger safety; record a go/no-go. Also open and review the E1.7 tracking items (these are draft notes, not evidence): CH3 stiction, servo mapping, the "UART cable" question, beeping, battery.
- Equipment: multimeter with per-cell access, insulated tools, gloves.
- Evidence: private record of identity, readings and decision (outside the repo).
- Pass/fail: pass is a positive recorded go; no-go ends all powered work (fail is not a retry).
- Abort: swelling, heat, damage, unexpected readings. Rollback: pack stays disconnected/OFF.

**A2 Owner decisions, L0, no hardware.** Cards in section 2. Entry: the referenced drafts and PRs read. Evidence: recorded decisions in `DECISIONS_PENDING.md` / issues. Pass: each decision recorded or explicitly deferred. Abort: any decision that would require an unapproved physical step is deferred. Rollback: decisions are revisable by a new record; guardrail text changes are yours to make and revert.

**A3 Clean DEV card and vendor containment, L0 (no actuation; robot access needs its own approval).**
- Entry: Gate G3 approval; Ansible install approval on the Mac; E3 software (not yet built); battery switch verified OFF.
- Owner actions: flash the DEV card from the reproducible build (`sim` backends only; the board device is never opened); boot with the switch OFF. **Vendor containment alternative:** E1.5 on RECOVERY stays **on hold** (R18, P21, P30); it is reconsidered only together with an approved physical-protection plan, never on simulation results. The clean-DEV route needs no containment because no vendor service exists on it.
- Equipment: card writer, spare card, labelled storage for REF/RECOVERY (never modified).
- Evidence: provisioning report; second-run drift report (`changed=0`); listener and service inventory.
- Pass: `/health` green, boots disarmed, no vendor service, no board-device open, no unexpected listener, SSH key-only. Fail/abort: any vendor service or actuator-capable process starting, any listener not in the plan.
- Rollback: power off, swap back to the RECOVERY card (verified restore of REF); REF is never touched. Battery switch stays OFF throughout.

**A4 Security deployment verification, L0.**
- Entry: A3; target on an isolated or trusted network.
- Owner actions: pair via the approved flow (P14: attempt limit, Safari certificate-trust guidance); install device identity and TLS; check from your iPhone and iPad in Safari (this is the real-Safari check; it needs your network approval for that path).
- Equipment: iPhone, iPad, desktop browser, a second client without credentials.
- Evidence: unauthenticated and wrong-role requests refused; token revocation and credential rotation work; certificate shows the pinned device identity; Safari loads the page and the WebSocket works.
- Pass: ADR-0006 baseline holds on the target. Abort: any unauthenticated control or video path. Rollback: revoke credentials; reflash the DEV card.

**A5 Cutoff verification (E6.2), L2.**
- Entry (ADR-0012 L2 and the decision packet): A1 go; D-A decided (board access needs an authorized backend); #108 and #106 decided; A3 clean DEV card (or approved E1.5 containment) **and** A4 security baseline or network isolation for the session; E4.4 OS-level exclusivity checks and the E4.9 key mapping plan done; R18 physical-protection plan; E6.1 protocol approved; owner present.
- Owner actions: wheels lifted, head clear, cutoff in reach; start the telemetry-only mode (no non-zero output possible); operate the cutoff as the protocol directs.
- Equipment: lifted stand, external pack meter, the cutoff, timer.
- Evidence: meter record that actuator power is removed at the cutoff in every trial.
- Pass: power removed on every cutoff trial; commanded output stays zero. Abort: any non-zero output, heat, smell, unexpected motion or sound (use the cutoff). Rollback: cutoff, switch OFF, pack disconnected.

**A6 Battery telemetry validation (E1.1b), L2.**
- Entry: A5 passed; R18 plan in force; owner present.
- Owner actions: rested pack; compare telemetry to the meter; commanded-zero check.
- Equipment: external pack meter, per-cell meter. Evidence: offset record; thresholds *proposed* from evidence for your approval (none exist yet).
- Pass: reviewed offset and thresholds with `bench-evidence` provenance. Abort/rollback: as A5.

**A7 Characterization and calibration (C2, E6.5/E6.6), L3, including the reported rear-left wheel symptom.**
- Entry: all L2 conditions (A5, A6, E6.1 protocol); D-A; **P34 (#105) approved in full**; the BENCH calibration flow merged (#148 or its successor); validated minimum calibration inputs (approved duty cap, disabled-channel review, servo bounds, thresholds from A6); owner present.
- Owner actions: run the approved arbiter-mediated BENCH steps (single channel, one-shot, wheels lifted). The reported rear-left symptom (the E1.7 draft notes call it CH3; **its mapping to a physical wheel is unverified until this step**): channel swap test and root cause (motor/gearbox versus board channel).
- Equipment: lifted stand, cutoff, high-frame-rate camera, marker for wheel position.
- Evidence: private calibration with `bench-evidence:<id>`: wheel map, polarity, strafe directions, servo bounds; fault classification and remedy.
- Pass: all four wheels and both servos mapped; the symptom classified. Abort: unexpected motion, heat, stall, a protocol limit reached, any refused/unexpected response. Rollback: cutoff, switch OFF, discard the candidate calibration.

**A8 Board-level failsafe matrix (E6.3), L3.**
- Entry: A7 complete; E6.1 and the failure-matrix protocol approved; R18; owner present.
- Owner actions: run F-1..F-13 (ADR-0005), 3 repetitions each, wheels lifted.
- Equipment: current probe or scope on the motor leads, high-frame-rate camera, the cutoff.
- Evidence: `T_cmd0`, `T_out`, `T_stop` per case and repetition, bound to hardware, firmware, software and configuration hashes (ADR-0007).
- Pass: every case and repetition within the **reviewed** bounds (provisional 300/500 ms), owner sign-off. Fail: any miss means E6.4 (Option B interlock) and a **full re-run**. Abort: cutoff on any uncontrolled output. Rollback: switch OFF.

**A9 Floor-load characterization (E6.10), L3F.**
- Entry: **D-B decided (BLOCKED until then)**; A8 passed; its own approval, separate from the BENCH approvals; tether or fenced area; protocol-specific low cap; owner at the cutoff.
- Owner actions: run the approved floor-contact steps. Equipment: tether or fence, marked floor grid, high-frame-rate camera, the cutoff.
- Evidence: stopping time and distance, slip, strafe accuracy (reported separately from lifted-wheel results).
- Pass: within reviewed bounds. Abort: any loss of control or leaving the fenced area. Rollback: cutoff, switch OFF.

**A10 Supervised teleop and MVP 2 acceptance (E6.8), L4.**
- Entry: **D-B decided and its approvals recorded (BLOCKED until then)**; evidence from **both** a passed C2 (A8) and a passed C3 (A9), bound to the deployed hardware, firmware, software and configuration versions; full validated calibration; E5 complete (pairing UX, release signing) and A4 repeated on the deployed build; E4.9 on hardware; E4.4 device checks on the robot; a guardrail decision that permits floor operation; no release-blocking findings; your explicit approval.
- Owner actions: drive, pan/tilt, E-stop, connection loss, lease expiry and restart behavior from iPhone, iPad and desktop browser with live camera and real telemetry, at reduced speed, supervised.
- Equipment: the three clients, cutoff within reach, a clear floor area.
- Evidence: acceptance record against the MVP 2 definition of done (issue #116).
- Pass: every definition-of-done item met. Abort: E-stop or cutoff on any unexpected behavior. Rollback: E-stop, cutoff, switch OFF; revert to the previous release.

## 6. Owner calendar summary
1. Now (no hardware): D-A (BENCH only), #108, #106; approve and merge #138, #141, #144 when ready; review #145, #148, #150, #152, #154 and this packet; optionally approve Step 0.
2. Owner hardware at L0: A1.
3. After approvals and software: A3, A4.
4. BENCH powered sessions, one at a time, each separately approved: A5, A6, A7, A8.
5. After A8 passes: decide D-B and the floor-driving approvals; only then A9 (L3F) and A10 (L4), each separately approved.
