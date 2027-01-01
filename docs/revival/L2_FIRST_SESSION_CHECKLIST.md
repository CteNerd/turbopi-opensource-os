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
| Daemon integration (#163) | Merged at main c167bc3; combined CI 1,259 passed, 1 skipped. Fake BENCH wire restricted to the raw fixture; normal client/HAL cannot consume synthetic hardware-shaped samples. |
| Explicit L2 startup rehearsal | L1 candidate: immutable BENCH/telemetry-only/synthetic-only contract; owner-only socket/state; shared synthetic device claim precedes the fake adapter factory; zero and valid raw sample required before exposure. Tests exercise the existing loader with a private synthetic plugin. Candidate CI and independent review pending. **Not a real startup selector.** |
| E4.4 OS-level exclusivity checks on the target; E4.9 physical E-stop key mapping *plan* (mapping itself is a hardware-evidence item) | Not started; after daemon integration |
| E6.1 L2 protocol draft (stand, cutoff procedure, recording method, abort criteria, session time limit) | Claude drafts for your approval after daemon integration |

## 1a. Explicit startup contract (P32/E4.6, L1 rehearsal only)

The L2 mode is BENCH with an immutable telemetry-only policy, not a SIM policy profile or a socket role. Production startup must refuse absent, false, unknown or inconsistent policy/authorization; no runtime mode change or arm/lease, head, indicator, fault/E-stop clear, or other actuator operation. Stop/disarm/E-stop remain available and must not acknowledge an unconfirmed zero. No synthetic limits, calibration, hardware identity or evidence may cross into the physical negotiation path.

The future physical startup must additionally bind the approved session and target to a reviewed adapter and the exact boot configuration (including explicit telemetry-only attestation in negotiated HELLO); verify ADR-0012 entry gates, a verified owner authorization channel, owner-only adapter provenance and OS device exclusivity; acquire resources before factory execution, then confirm zero, restore safety latches, obtain a valid fresh raw observation and only then expose the owner-restricted endpoint. Failure at any stage refuses startup; cleanup zeroes/closes before releasing claims. The existing v1 HELLO is unchanged, so physical boot attestation and authenticated negotiation remain open, not silently inferred from BENCH or a role. No physical configuration exception is enabled.

Uncalibrated battery observations remain UNKNOWN with null threshold provenance; a malformed or missing first observation refuses the rehearsal startup and later missing/invalid samples do not refresh age. The adapter must supply fresh samples with finite reviewed transport deadlines (including failure/close behavior); a delayed result must not masquerade as a newly sampled value. No numerical physical deadlines or thresholds are invented. The in-process fake proves ordering, not bounded I/O or actual cutoff/device exclusivity. The real private adapter's implementation/provenance, bounded I/O and device-specific exclusion proof need the owner-approved target and independent review. L3 motion-grant, calibration and characterization gates (#149) are deferred; no API/physical sink is opened by this rehearsal.

## 2. Owner actions, in order
| # | Action | Who | Needed for | Evidence / output |
|---|---|---|---|---|
| 1 | All #156–#163 merged (main c167bc3; 1,259 passed, 1 skipped). Review the subsequent L1 startup rehearsal after CI and independent verification | Owner | Everything below that is software | Merged PRs; startup rehearsal review pending |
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
