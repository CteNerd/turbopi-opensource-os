# First L2 session: consolidated owner checklist (A5 cutoff, A6 battery telemetry)

- Prepared 2026-12-29 from `OWNER_READINESS_PACKET_MVP2.md`, ADR-0012, ADR-0005, `HANDOFF_MVP2.md`. **Authorizes nothing.** Hardware stays L0, software L1. No robot access, deployment, battery activation or actuation is approved. Each physical activity needs its own approval. Simulation is never hardware evidence.
- L2 = powered, wheels lifted, head clear, owner at the physical cutoff, **every non-zero command refused** (ADR-0012). No numeric limit or threshold appears here; they come only from owner-run bench evidence (`bench-evidence:<id>`).

## 1. Software prerequisites (Claude, L1)
| Item | State |
|---|---|
| #155 battery mirror gates (PR #157), #146 negotiation (PR #160), #149 subset (PR #161) | Merged; final remediation and combined CI independently checked on main 4783669 |
| Combined config/updater test (PR #156) | Merged |
| D-A and P32 decision records (PR #158) | Merged; specification approval only, not L2 authorization |
| E4.6 interface, loader, fake adapter (PR #159) | Merged; final remediation and combined CI independently checked on main 4783669 |
| Daemon integration: non-sim backend and BENCH mode in `hello`, telemetry-only entry, evidence IDs, `BackendOutput` wired into the board core | **L1 integration candidate:** in-process fake, boot-fixed BENCH wire policy isolated to an explicitly named raw test fixture (normal BoardClient/HAL refuse it, never export fake samples as hardware), raw UNKNOWN telemetry, fail-closed zero and lock/close sequencing. CI and independent review pending. No real adapter or hardware startup is enabled. Still needs a separately reviewed real telemetry-only config/negotiation contract (including explicit boot attestation), private adapter lifecycle and bounded reads, and applicable #149 gates before any real hardware sink/API entry |
| E4.4 OS-level exclusivity checks on the target; E4.9 physical E-stop key mapping *plan* (mapping itself is a hardware-evidence item) | Not started; after daemon integration |
| E6.1 L2 protocol draft (stand, cutoff procedure, recording method, abort criteria, session time limit) | Claude drafts for your approval after daemon integration |

## 2. Owner actions, in order
| # | Action | Who | Needed for | Evidence / output |
|---|---|---|---|---|
| 1 | All #156–#162 merged; independent final remediation check complete (main 4783669; 1,245 passed, 1 skipped). Review and approve subsequent L1 integration PR after CI | Owner | Everything below that is software | Merged PRs; L1 integration review still pending |
| 2 | **#108:** edit the battery-switch guardrail in `CLAUDE.md` and `AGENTS.md`. Recommended option B: the L0/L1 prohibition stays verbatim; a powered session is allowed only as an explicitly approved ADR-0012 L2/L3 session with entry conditions met, R18 plan in place and the owner at the cutoff; L3F, L4, L5 stay prohibited. Claude does not edit guardrails | Owner | Any powered session (A5 onward) | Committed guardrail text |
| 3 | D-A and P32 records merged (#158); #106 specification acceptance recorded, no L2 approval | Owner | A5, A6 | Merged decision record |
| 4 | **A1 battery triage (E1.1a), L0, no software:** identify the pack; physical and thermal inspection; per-cell meter readings; charger safety; record a **positive go** or no-go. A no-go ends all powered work. Pack disconnected or switch OFF throughout | Owner | L2 entry | Private record outside the repo |
| 5 | **R18 physical protection plan** (written, in force for A5-A10): attended time-limited session, external pack meter, per-cell pre-check, physical cutoff within reach. No software is credited as battery protection | Owner (Claude can draft the template) | L2 entry; also E1.5 | Approved plan |
| 6 | **Target decision, one of:** (a) **clean DEV card**: needs Gate G3, Ansible install approval, and the E3 provisioning software, which is **not built**; or (b) **E1.5 vendor containment on RECOVERY**: on hold (P21, P24, P30) and only reconsidered together with item 5 | Owner | L2 entry (ADR-0012) | Recorded decision. Note: (a) is slower because E3 does not exist yet; (b) needs a new approval and has its own procedure and rollback |
| 7 | **Security baseline (A4) on the target, or a network-isolated session** (ADR-0012 L2 allows either). Isolation is the shortest route for a telemetry-only session | Owner | L2 entry | Statement of isolation, or A4 evidence |
| 8 | Plan private adapter installation and enablement only. Actual installation, configuration or enablement on the target requires separate explicit owner approval, with commands and rollback reviewed before execution. The adapter stays outside the repo and must implement the `BoardBackend` interface | Owner | A5 | Adapter in private storage outside the repo, owner-only permissions |
| 9 | Approve the E6.1 L2 protocol (A5 and A6) | Owner | A5 | Approved protocol text |
| 10 | Equipment: lifted stand, external pack meter with per-cell access, timer, insulated tools | Owner | A5, A6 | |
| 11 | Per-session approval (separate for A5 and A6): level, target, commands and rollback presented by Claude beforehand | Owner | Each session | Recorded approval |

## 3. Session cards (each separately approved; nothing below is authorized)
**A5 Cutoff verification (E6.2), L2.** Entry: items 1-11. Expected: actuator power is removed at the cutoff in every trial while commanded output stays zero. Pass: meter record shows power removed on every trial. Fail/abort: any non-zero output, heat, smell, unexpected sound or motion; use the cutoff. Rollback: cutoff, switch OFF, pack disconnected. Required approval: yes, session-specific.

**A6 Battery telemetry validation (E1.1b), L2.** Entry: A5 passed, L2 entry conditions and R18 plan still in force, owner present, separate A6 approval. Expected: telemetry-versus-meter offset on a rested pack; thresholds *proposed* from evidence for your approval. Pass: reviewed offset and thresholds with `bench-evidence` provenance. Abort/rollback as A5. Required approval: yes, session-specific.

## 4. After A6 (not part of the first session)
A7 characterization needs #105's final procedure (limits from A5/A6 evidence), validated minimum calibration, and the #149 gates before any hardware sink. A8 failsafe matrix follows. A9 (L3F) and A10 (L4) stay blocked until D-B and separate approvals.

## 5. Stop rules
Claude stops and reports on any approval gap, any blocker it cannot resolve within L1, any finding in the publication scan, or any request that would touch hardware, the robot, the battery or guardrails.
