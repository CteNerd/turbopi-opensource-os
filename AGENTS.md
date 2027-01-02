# Agent instructions (TurboPi OpenSource OS)

When working an assigned issue:
- Start by restating the acceptance criteria as a checklist in the PR.
- Identify required files from docs/* and link them in the PR description.
- Prefer incremental commits that map to acceptance criteria.
- If anything is unclear, write a short "Questions/Assumptions" section in the PR and proceed only with safe defaults.

When addressing PR feedback:
- Reply to every review comment/thread, even when no code change is required.
- For each unresolved thread, either (a) link to the exact fix commit/file or (b) explain why no change is needed.
- Do not resolve a thread without posting a reviewer-facing reply.
- If tooling reports no active PR, fall back to explicit PR number/branch and continue.

Bounded review policy (all PRs; see CLAUDE.md, "Review policy"):
- At most two explicitly requested automated review rounds per PR, including completed rounds. Do not request more once at the limit.
- Triage automatically generated findings in a single pass. Do not start a new review cycle because of them.
- Classify each finding as blocking, deferred, duplicate or incorrect, and reply with the disposition.
- Always fix verified safety, security, functional, regression and acceptance-criteria blockers. Defer out-of-scope findings to linked issues with acceptance criteria and dependency gates.
- If a blocker cannot be fixed within the approved scope, stop that PR and report it.
- Make targeted changes only: run targeted tests plus one full suite run per affected branch.
- Leave approvals, thread resolution and merges to the maintainer. Never alter rulesets or bypass approval requirements.
## Hardware and battery guardrails

- All agents must follow the owner-approved hardware and battery restrictions in CLAUDE.md, including the #108 battery-switch rule and separate L2/L3 session approvals.
- If instructions conflict, follow the more restrictive rule until the owner resolves the conflict.
- Only the owner may modify these guardrails.

Control/WebSocket safety checklist (manual control work):
- Enforce same-host UI origin policy for control HTTP endpoints and websocket handshake.
- On websocket disconnect OR connection takeover, force immediate STOP.
- Validate API_WS_PORT and fail startup on invalid values.
- Treat websocket server dependency as required when teleoperation is enabled.
- Keep OpenAPI and websocket docs synchronized with 403/error behavior and safety semantics.
- Avoid hard-coded joystick limits in UI; derive from backend-reported limits/config.

Hardware readiness intake checklist (TurboPi bring-up):
- Collect explicit hardware evidence before coding drivers: board revision, motor chip, pin/channel map, servo limits, sensor bus map.
- Prefer vendor manuals/tutorial bundles over product listing text.
- Record verified facts and open gaps in `docs/init/HIWONDER_TURBOPI_READINESS_PLAN.md`.
- Never guess motor channel ordering or GPIO/I2C mappings.
- Preserve safety invariants during bring-up: disarmed boot, estop priority, disconnect-stop.
