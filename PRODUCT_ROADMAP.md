# Product roadmap

Three product milestones. Engineering issues are reused, not duplicated. All guardrails, ADRs and hardware gates are unchanged (ADR-0012 levels, ADR-0005 failsafe gate, ADR-0006 security baseline, `CLAUDE.md`).

| Milestone | Goal | Tracker | Authorization |
|---|---|---|---|
| **MVP 1 — Vision** | Real live camera on an iPad or browser. Read-only, authenticated, local. No movement. | https://github.com/CteNerd/turbopi-opensource-os/issues/115 | L0, actuator power OFF |
| **MVP 2 — Control** | Supervised teleop: mecanum drive, pan/tilt, telemetry, battery, E-stop. Simulation first. | https://github.com/CteNerd/turbopi-opensource-os/issues/116 | Simulation (L1) now. Powered work is on hold (#108). L2 is non-motion checks only, L3 is approved bench characterization, and **operational supervised teleoperation needs L4** (ADR-0012) |
| **MVP 3 — Intelligence** | .NET 10 Core on the M1, device gateway, voice, AI providers, vision, MCP, authorized autonomy. | https://github.com/CteNerd/turbopi-opensource-os/issues/117 | Simulation-only work (e.g. #96, L1) is not gated by MVP 2. Physical autonomy needs the MVP 2 gates, L4 evidence and **L5** (ADR-0012) |

## MVP 1 — Vision
- Reused: camera HAL and MJPEG framing (closed #19).
- New: `src/camera/` standalone read-only service; runbook `docs/revival/MVP1_VISION_RUNBOOK.md`.
- Acceptance (all required): real robot frames on the iPad; `/status` reports `source: camera`; unauthenticated requests are refused. Simulated video never counts.
- Follow-on: TLS and viewer/operator roles (#85, E5.4).

## MVP 2 — Control
- Safety core: S1-1..S1-6 done (#97-#99, #103, #112, #113); hardening #114.
- Open engineering: #81 (E1 triage), #82, #83, #84 (board driver), #85 (E5 security), #86 (E6 hardware validation), #100, #101, #104.
- Owner decisions gating hardware: #105 (P34), #106 (P32), #108.

## MVP 3 — Intelligence
- #87 (E7 Core), #88 (E8 voice/vision/autonomy), #89 (E9 image distribution).
- S1-7 (#96) is deferred here out of Sprint 1; its scope stays L1-only simulation, and #107 (P33) is its prerequisite. The Sprint 1 sign-off excludes it.
