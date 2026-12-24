# WebSocket Control Protocol

## Endpoint
/ws/control

## URL
- ws://<robot-ip>:8765/ws/control (default)
- Port is configurable via API_WS_PORT

## Purpose
Low-latency manual control channel for teleoperation.

## Connection Rules
- Only one active control connection allowed
- Disconnect triggers immediate STOP **and DISARM** (S1-4, interface 4.1)
- Connection takeover also triggers immediate STOP and DISARM for the previous session; the new session must arm explicitly
- Drive commands are fenced by the **arm epoch**: each command is tagged with the epoch at receipt, or with the `arm_epoch` the client sends. A command from an earlier epoch (issued before a disarm, E-stop or re-arm) is rejected with `{"status": "blocked", "code": "E_SESSION"}` and never moves the robot
- Messages are ignored unless robot is ARMED
- P32 SIM-only policy: when /control/state reports arbiter_telemetry_only=true, drive and head requests are blocked (E_MODE), heartbeat never renews a motion lease, and stop/disarm/E-stop engage remain available. This reports the local arbiter restriction, never board attestation or authorization to actuate.
- Drive messages are clamped to configured safety limits
- WebSocket handshake must originate from same-host TurboPi UI origin

---

## Message Types

### Drive Command
{
  "type": "drive",
  "linear": 0.3,
  "lateral": 0.1,
  "angular": -0.2,
  "arm_epoch": 7
}

`lateral` (m/s, optional, default 0) is the mecanum strafe, positive = right (sign unverified until #105). It is clamped to the linear limit, forwarded to the board as `vy`, and reported back in the acknowledgement and in `GET /control/state` as `lateral_mps` (the *accepted, clamped* value; it returns to `0` on every stop, disarm, E-stop, disconnect, re-arm and autonomous command). With authentication enabled (`docs/api/AUTH.md`) each message also needs a strictly increasing `seq`.

`arm_epoch` is optional (an integer from `/control/state`). If omitted, the epoch at receipt is used.

### Stop Command
{
  "type": "stop"
}

### Head Command
{
  "type": "head",
  "pan_deg": 15.0,
  "tilt_deg": -5.0
}

### Head Center Command
{
  "type": "head",
  "center": true
}

### Heartbeat
{
  "type": "heartbeat"
}

### Server Acknowledgement (example)
{
  "status": "ok"
}

---

## Safety
- Missing heartbeat > timeout triggers STOP
- E-Stop overrides all messages
- Deadman timeout is configured via DEADMAN_TIMEOUT_MS
- Speed limits are configured via MAX_LINEAR_SPEED and MAX_ANGULAR_SPEED
- Head pan/tilt values are clamped to HAL_HEAD_* configured bounds
