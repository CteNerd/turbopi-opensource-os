# MVP 2 teleoperation interface: local demonstration (L1 simulation only)

No robot, no hardware, no SSH, no deployment. The page drives the **simulated** board through the real authenticated API, arbiter and board client.

## Run
```sh
tools/demo/teleop_demo.sh        # approved Python 3.11 image; ports published on the host loopback only
```
Open `http://127.0.0.1:8088/` and sign in with the **operator** token the script prints (viewer token: watch only). Stop with `docker stop jarvis-teleop-demo`.

## Use
- **Arm** is two taps: ARM, then CONFIRM within 5 s (a fresh single-use confirmation, ADR-0006). Clear E-stop works the same way.
- **MOVE / STRAFE** pad: up/down forward and back, left/right mecanum strafe. **TURN** bar: rotate. **CAMERA** pad: pan/tilt, `center` re-centres. Speed cap 25/50/100 %.
- **E-STOP** is always visible and always enabled for any signed-in role.
- Badges show `ARMED` / `DISARMED` / `E-STOP` / `FAULT` / `NO LINK`, plus `SIMULATION` (any non-sim backend shows a red `HARDWARE` badge instead).

## Safety behaviour
Motion streams only while a pad is held (20 Hz). Release, pointer cancel, window blur, page hide or a lost control channel send STOP immediately; the server lease expires motion if the page goes silent, and a closed channel disarms. Telemetry has a 1.5 s freshness deadline (hung requests included): when it expires the page sends STOP, drops every held pad, stops all drive/head/heartbeat renewal and shows NO LINK; a new touch is required after recovery. Held input is also dropped on blur, epoch change, disarm and channel loss. Nothing re-arms automatically: after any interruption the operator must arm again. An unrequested disarm shows a warning banner.

## iPhone / iPad
Layout is responsive (16:9 viewport, safe-area aware, landscape and portrait, multi-touch pads). Reaching the demo from a phone needs a LAN listener, which requires TLS (`API_TLS_CERT`/`API_TLS_KEY`) and an owner-approved network exposure; the loopback demo above does not provide it. The camera shows the simulated feed (`SIMULATED CAMERA` label); the real MVP 1 camera is a separate L0 service.

## Tests
`src/api/test_teleop_ui.py` replays the exact browser call sequence end to end (login, ticket, WebSocket, two-step arm, hold-to-drive with strafe, release, lease expiry, close, E-stop, viewer limits). `node --test src/ui/teleop/teleop_logic.test.js` covers the pure UI logic and `teleop_controller.test.js` runs the real controller against a stub DOM, fetch, WebSocket and clock (both also run from the Python suite when `node` exists).

## Camera integration (MVP 2)

The page shows the camera from the MVP 1 camera service through the same operator login: `jarvis-api` holds the camera token (mode-600 file, never sent to a browser) and relays `GET /video/stream`; `GET /video/source` (viewer role) reports what the pictures are.

| Setting | Meaning |
|---|---|
| `CAMERA_SERVICE_URL` | `https://host:port` of the MVP 1 service (`http://` only on loopback). Empty: the in-process simulated camera. |
| `CAMERA_SERVICE_TOKEN_FILE` | The service's access token, mode 600 |
| `CAMERA_SERVICE_CA_FILE` | CA to verify the service (the MVP 1 PKI `ca.pem`) |

Labels (video and motion are labelled independently):

- Badge on the picture: `LIVE CAMERA <fps>`, `SIMULATED CAMERA`, `CAMERA UNAVAILABLE`, or `CAMERA STATUS UNKNOWN` (status older than 6 s; never shown as live).
- Banner: `LIVE VIDEO, SIMULATED MOTION AND TELEMETRY` when the picture is real and the robot is simulated. The robot does not move. Simulated telemetry and readouts are tagged SIMULATED. Seeing live video proves nothing about motion safety.
- `tools/demo/teleop_demo.py` starts the camera service code with its **simulated** source by default; pass `--live-camera-url/--live-camera-token-file/--live-camera-ca-file` to use an owner-started L0 camera service. Starting that service on the robot is an L0 step under the MVP 1 runbook and needs the owner; this repository does not do it. See `docs/revival/MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md` for the approvals and commands, and `docs/ui/BROWSER_VALIDATION.md` for the real-browser touch check.
- **LIVE means this browser is receiving pictures.** The page reads the stream itself (multipart parser) and the badge and banner are LIVE only while the status is fresh (6 s), the source is `camera` and a frame of the current stream arrived within 3 s. No first frame, a stalled or failed stream, a rejected viewer slot, a new stream or an expired status all leave LIVE (CAMERA CONNECTING / NO PICTURE / CAMERA STATUS UNKNOWN). Stalled streams are aborted and retried every 2 s.
- **Session lifecycle:** sign-out, session end and `pagehide` abort the stream and status request, clear the picture, release frame URLs and cancel retry timers; late replies from an earlier generation are ignored; login or `pageshow` starts a fresh generation (ADR-0006).
- **Relay bounds:** every downstream write and upstream read in the relay is limited to 5 s, so a viewer that stops reading, vanishes, or an upstream stall frees the upstream connection and the viewer slot (3 viewers max) and the response ends.
- Camera loss never changes motion: video is read-only and independent of the safety path. Drive/E-stop/disconnect behaviour is unchanged (see above).
