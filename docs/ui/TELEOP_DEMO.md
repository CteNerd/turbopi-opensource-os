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
