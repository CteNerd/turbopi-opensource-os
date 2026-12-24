# Product roadmap

Three product milestones. Engineering issues are reused, not duplicated. All guardrails, ADRs and hardware gates are unchanged (ADR-0012 levels, ADR-0005 failsafe gate, ADR-0006 security baseline, `CLAUDE.md`).

| Milestone | Goal | Tracker | Authorization |
|---|---|---|---|
| **MVP 1 — Vision** | Real live camera on an iPhone or browser. Read-only, authenticated, local. No movement. | https://github.com/CteNerd/turbopi-opensource-os/issues/115 | L0, actuator power OFF |
| **MVP 2 — Control** | Supervised teleop: mecanum drive, pan/tilt, telemetry, battery, E-stop. Simulation first. | https://github.com/CteNerd/turbopi-opensource-os/issues/116 | Simulation (L1) now. Powered work is on hold (#108). L2 is non-motion checks only, L3 is approved bench characterization, and **operational supervised teleoperation needs L4** (ADR-0012) |
| **MVP 3 — Intelligence** | .NET 10 Core on the M1, device gateway, voice, AI providers, vision, MCP, authorized autonomy. | https://github.com/CteNerd/turbopi-opensource-os/issues/117 | Simulation-only work (e.g. #96, L1) is not gated by MVP 2. Physical autonomy needs the MVP 2 gates, L4 evidence and **L5** (ADR-0012) |

## MVP 1 — Vision: accepted complete (2026-12-23; #115 closed)
- Delivered: `src/camera/` read-only HTTPS camera service with token auth; the owner verified the live feed on **iPhone Safari** (real camera, RECOVERY, battery OFF); interruption and recovery tested. Runbook and helper: `docs/revival/MVP1_VISION_RUNBOOK.md`, `tools/camera/vision.sh`.
- Owner accepted the **iPhone Safari** verification as sufficient; iPad was not tested and is not recorded as verified. #120 is merged. The service is temporary (tmpfs, started by hand) until E5 and a service design exist.
- Acceptance (all required): real frames; `/status` reports `source: camera`; unauthenticated requests refused; the real feed verified visually on an iPhone (accepted by the owner). Simulated video never counts.
- Known limits: the camera offers only 640x480 (4:3) at about 12.7 fps, shown letterboxed in a 16:9 viewport; one process can hold the camera at a time (vendor stack conflicts); shared token, no per-user roles yet (#85, E5.3).

## MVP 2 — Control: critical path to supervised browser teleoperation
Operational teleop is **L4** (ADR-0012). Two tracks run in parallel; the hardware track is the long pole.

**Software track (L1, no owner gate, start now):**
1. E4.3 arbiter to board client; remove the in-process vendor SDK from the API (#84).
2. E5.2-E5.4 TLS, per-client tokens, viewer/operator roles, WS tickets, revocation, reusing the MVP 1 camera pattern (#85).
3. Browser teleop UI against the sim board: drive pad (mecanum), pan/tilt, E-stop, battery and link telemetry, camera view, all through the arbiter (#84, #116).
4. E4.4 OS-enforced board exclusivity; E4.9 E-stop key; #100 quarantine of legacy actuating probe scripts; #101 validated config for units.

**Hardware track (owner gates, in order):**
1. Owner decisions: #108 (battery-switch guardrail vs L3), #106 (L2 telemetry start), #105 (P34 first-motion procedure).
2. **L2** (non-motion; full entry conditions in ADR-0012): E1.1a go decision, vendor-start containment or a clean DEV card, network baseline or isolation, owner session approval, and the R18 physical battery-protection plan. L2 activities: E6.2 cutoff verification, E1.1b telemetry-versus-meter validation, and E4.6 hardware backend in BENCH only (#81, #84, #86).
3. **L3 entry:** E6.2 verified, E1.1b complete with evidence-based battery thresholds, validated minimum calibration, E6.1 approved test protocol, and **#105 (P34) resolved. #105 gates every L3 characterization activity (C2 and later), including the E6.3 failsafe matrix.** Then, in order: E6.3 failsafe gate matrix (E6.4 interlock if it fails), E6.5/E6.6 wheel and servo mapping.
4. **L3F:** owner-approved floor-load characterization (E6.10: stopping time and distance, slip, strafe accuracy), only after the lifted-wheel evidence passes. It precedes L4.
5. **L4:** E6.8 floor teleop at reduced speed. Requires both the lifted-wheel (C2) and floor-load (C3) results, ADR-0005 evidence bound to the current build, fully validated calibration, and E5 complete.

Not on the critical path: voice, AI, autonomy, image distribution (E7-E9).

## MVP 3 — Intelligence
- #87 (E7 Core), #88 (E8 voice/vision/autonomy), #89 (E9 image distribution).
- S1-7 (#96) is deferred here out of Sprint 1; its scope stays L1-only simulation, and #107 (P33) is its prerequisite. The Sprint 1 sign-off excludes it.
