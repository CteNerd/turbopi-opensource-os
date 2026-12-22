# ADR-0010: JARVIS Core boundary — intents and leases, never actuation

- Status: Accepted (direction). Details are Proposed.
- Date: 2026-12-21

## Context
JARVIS Core (.NET 10 on the Mac mini) will host intelligence, memory, the provider gateway, and MCP tools. AI must never control hardware outside the robot's local safety and control interfaces. The robot must remain safe and usable when Core or the internet is unavailable.

## Decision
- The robot opens an outbound session: mutually authenticated, TLS, versioned JSON over WebSocket. The device key is ADR-0006's.
- Core sends **intents** only: `stop`, `move_relative{dx,dy,dθ,max_speed}`, `look_at{pan,tilt}`, `follow{target}`, `say{text}`.
  - Each motion intent carries a **lease** (≤ 500 ms; renewed by Core) and a source tag.
  - The robot validates each intent against capabilities and limits, then submits it to the arbiter as the lowest-priority (autonomy) source.
- Core **cannot arm** the robot, clear E-stop, change limits, or select NORMAL/AUTONOMY modes. Those require a local paired operator (ADR-0006) and the ADR-0005 gate.
- When the lease expires, the session drops, or Core is unreachable, Core-originated motion stops. Local UI, teleop and safety are unaffected.
- Capability discovery: the robot sends `hello{device_id, hw_rev, os_version, app_version, mode, capabilities, limits}`.
- Telemetry: a 1 Hz heartbeat plus events.
- Provider API keys live in Core only.
- MCP tools in Core map 1:1 to validated intents and read-only queries. There are no raw actuator tools.
- Budgets: per-provider cost and token limits; rate limits on motion intents.

### Review remediation R12 (2026-12-22)
- **Parallel work is allowed.** Core contracts (JSON schemas), a **fake device gateway** and the .NET 10 scaffolding may proceed now, entirely at L1. They do not depend on E5 deployment or on any hardware level.
- **No direct actuator access from Core, ever.** No Core component, MCP tool or provider integration may reach `jarvis-board`, the board device, or any raw actuator API. The only path is validated intents through the robot's gateway client and the arbiter.
- **No automatic physical action from AI, voice or MCP.** These sources cannot arm the robot. Their motion intents are accepted only in an operator-armed session in AUTONOMY (L5), within leases and budgets. In every other mode they are rejected, and the rejection is logged. `stop` from any source is honoured.
- The Core lease is at most 500 ms (provisional). It is independent of, and nested inside, the board lease (interface §4.1).

## Consequences
- The robot needs a device-gateway client (E7) and a mock Core for tests.
- The conversation endpoints on the robot become thin forwarders, or are removed.

## Verification
- Contract tests: an expired lease stops motion; an intent exceeding limits is rejected; arm/clear-estop from Core is rejected; motion stops within the lease bound when the session drops.
