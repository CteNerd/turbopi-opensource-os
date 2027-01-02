# First L2 session: consolidated owner checklist (A5 cutoff, A6 battery telemetry)

- Prepared 2026-12-29 from `OWNER_READINESS_PACKET_MVP2.md`, ADR-0012, ADR-0005, `HANDOFF_MVP2.md`. **Authorizes nothing.** Hardware stays L0, software L1. No robot access, deployment, battery activation or actuation is approved. Each physical activity needs its own approval. Simulation is never hardware evidence.
- **Start with `L2_OWNER_ACTIONS.md`:** the remaining owner actions, decisions and drafts in one place.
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
| Physical L2 startup: signed session, bounded adapter process, HELLO attestation, recorder, unit template | Merged (#166); main CI on b7bbd24: 1,309 passed, 1 skipped. L1 evidence only |
| Private adapter | **Written privately, L1 only** (record ADAPTER-REC-20270101-A; outside the repository). Wraps the owner's vendor module on the daemon's descriptor; 25 pseudo-terminal tests pass in the isolated container through the real worker; independent review plus a targeted re-review of its two fixes found no blocker. **Not installed, never run on a serial port.** Signed deadlines must be `io_deadline_ms` >= 500 and `init_deadline_ms` >= 6000. Physical gates in `L2_OWNER_ACTIONS.md` section 4. Read-only check: `board/l2_preflight.py` |
| E4.4 OS-level exclusivity checks on the target; E4.9 physical E-stop key mapping *plan* (mapping itself is a hardware-evidence item) | Not started; after daemon integration |
| E6.1 L2 protocol draft (stand, cutoff procedure, recording method, abort criteria, session time limit) | Drafted in `L2_OWNER_ACTIONS.md` section 5; awaiting owner input and approval |

## 1a. Explicit startup contract (P32/E4.6)

The L2 mode is BENCH with an immutable telemetry-only policy, not a SIM policy profile or a socket role. Production startup must refuse absent, false, unknown or inconsistent policy/authorization; no runtime mode change or arm/lease, head, indicator, fault/E-stop clear, or other actuator operation. Stop/disarm/E-stop remain available and must not acknowledge an unconfirmed zero. No synthetic limits, calibration, hardware identity or evidence may cross into the physical negotiation path.

**Physical startup path (implemented and tested at L1 with a pty and a synthetic adapter; never run on hardware).** `python -m board --l2-authorization FILE --l2-adapter FILE` is the only non-simulated start. It authorizes nothing: it refuses unless the owner signed a session document.

| Step | Enforced by |
|---|---|
| Owner signature (minisign) by the key pinned in the root-owned `/etc/jarvis/l2-owner.pub`, which no repository step installs | `board/l2_session.py` |
| Bound to this kernel boot, device node, adapter SHA-256, time limit and deadlines; one record ID for every ADR-0012 L2 entry condition; single use | `board/l2_session.py` |
| State directory pinned to `/var/lib/jarvis-board-l2`, so another directory can neither reuse a document nor drop a latch | `board/l2_session.py` |
| Claims socket, state, then the device (`flock` + `TIOCEXCL`), all before adapter code runs | `board/server.py`, `board/exclusivity.py` |
| Adapter runs in its own process, which has only `zero`, `read` and `close`; a missed deadline kills it and latches `BACKEND_ZERO_UNCONFIRMED` | `board/process_backend.py`, `board/adapter_worker.py` |
| Zero, latch restore and a valid first sample before the owner-only socket exists; no SIM configuration, calibration or threshold is accepted | `board/core.py` |
| HELLO attests the session only to a telemetry client that demands it; control sessions and the API client are refused | `board/core.py`, contract v1 `attest` / `attestation` |
| Startup counts against the signed time limit; zero, close and exit when it is reached | `board/core.py`, `board/__main__.py` |
| Recorder that aborts on any fault, E-stop, non-zero output, stale sample, wrong session or reaching the signed expiry | `board/l2_read.py` |
| Single-device, no-network, never-enabled unit template | `system/board/jarvis-board-l2.service.in` |

**What the private adapter must do** (kept outside the repository, D-A):
- Define `create_backend(device_fd)` returning a `BoardBackend`, and use that descriptor. Opening the node again by path fails, because the daemon holds it exclusively. An SDK that only accepts a path needs a wrapper, or the adapter cannot run.
- Construction must not actuate, and must wait (within the signed init deadline) until a first battery sample can be read.
- `read_battery_mv` returns a fresh integer millivolt value, or `None`. Never return a cached value as new.
- `write_duty` is only ever called with zero. `write_head` is never called and may raise.

**Not established by this software:** that the signed entry records are true, that output is physically zero, that the deadlines suit the real link, or that merely opening the real device node has no side effect (some serial boards react to control lines). The last one must be settled in the device-exclusivity record before the first session.

**Latch recovery (#165, option B approved 2027-01-01 for L1 implementation only):** an E-stop, an unconfirmed zero, a failed adapter start, or a daemon crash or power loss during a session (the `l2-open` marker) persists in the state directory, and P32 forbids clearing latches in telemetry-only mode, so every later L2 session is refused. If operating the cutoff also drops the board link, A5 itself will cause this; the owner has said to treat that as an abort until an approved protocol says otherwise. A reviewed recovery step is needed before A5 (specified in `L2_OWNER_ACTIONS.md` section 2, not implemented); do not delete the latch file or marker by hand.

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
