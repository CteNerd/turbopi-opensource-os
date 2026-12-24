# MVP 2: real JARVIS camera video with simulated driving and telemetry

Goal: the unified teleoperation page on the Mac shows the **real** onboard camera (MVP 1 service, read-only) while drive, pan/tilt, battery and telemetry stay on the **simulated** board. The robot does not move. Seeing live video next to simulated controls is not evidence of motion safety. Authorization stays L0 (non-actuating); this adds no new robot capability.

Everything the software can do is already merged (#125): the API relays the camera service behind the operator login, with separate `LIVE CAMERA` / `SIMULATED` labels. What follows needs the owner.

## Approvals required (none are assumed)
| # | Action | Why it is gated | Rollback |
|---|---|---|---|
| 1 | Robot access (SSH) to start the camera service with `tools/camera/vision.sh start` | Any robot access (CLAUDE.md); only the existing MVP 1 L0 procedure, tmpfs, no sudo, no unit, battery switch stays OFF, actuator power not applied | `tools/camera/vision.sh stop` then `clean`; a robot reboot also clears it |
| 2 | Mac to robot network path: HTTPS from the demo container to the camera service on the Wi-Fi address (one listener, TLS, token) | Network use against the robot. No change to either network configuration | Stop the demo container; stop the service |
| 3 | Mount the private CA certificate and camera token read-only into the demo container | Private material is used on this machine only; nothing enters the repo or the image | `docker stop jarvis-teleop-demo` (container is `--rm`) |
| 4 | Camera conflict: if a vendor or other service holds the camera | **Stop and defer.** Do not free the camera: stopping or later restarting a vendor service is a service change, and a vendor service may actuate at start (P21/P24/P30 hold, battery protection is physical, R18). Any freeing of the camera needs its own owner-approved, non-actuating plan with its own rollback; none is prescribed here | Not applicable: nothing is changed |

Preconditions (MVP 1 runbook, section A4): no other process holds the camera (if one does, this procedure stops: see row 4 and the runbook's "Camera conflicts" rule); the service shares no user with anything that can reach the board, I2C or serial; motion API, UI and updater not started.

## Local preflight (optional, no approval needed: it only inspects this Mac)
`tools/demo/camera_preflight.sh` checks, with the same environment variables as below: the URL is a well-formed `https://host[:port]` (no credentials, path or query) and the optional host map is `name:ipv4` for that same host; the private directory is a real (not linked) directory outside the repository, owned by you, mode exactly 700, holding regular, unlinked `ca.pem` (certificate blocks only, parses) and a non-empty `token`, both owned by you with mode exactly 600; Docker is the local default endpoint (a remote endpoint or `DOCKER_HOST` is refused), the approved `jarvis-test-py311` image is present locally and no demo container is running; and loopback ports 8088/8766 are free. A check it cannot perform (no Docker, no port check, unreadable file) is reported as a failure, never as a pass. It contacts nothing, starts, pulls and builds nothing, and prints no value you provided (no token, path, host or address). Passing it is **not** an approval to start step 1.

## Commands (the owner runs these; values stay in the owner's shell, never in the repo or issues)
```
export JARVIS_CAMERA_PKI=<private dir with ca.pem, server.pem, server.key, token>   # outside the repo
tools/camera/vision.sh start                      # step 1; prints /status, `source` must be `camera`
tools/camera/vision.sh url                        # note https://<robot-name>:<port>

JARVIS_LIVE_CAMERA_URL=https://<robot-name>:<port> JARVIS_CAMERA_HOST_MAP=<robot-name>:<robot-address> \
  tools/demo/teleop_demo.sh                       # steps 2-3; page at http://127.0.0.1:8088/
```
Sign in with the printed demo operator token. Expected: badge `LIVE CAMERA <fps>`, banner `LIVE VIDEO, SIMULATED MOTION AND TELEMETRY`, readouts tagged SIMULATED. Move a hand in front of the lens to confirm the picture follows. Then `tools/camera/vision.sh stop`.

## Acceptance (owner-verified)
Real frames in the page; banner reads live video with simulated motion; unplugging or stopping the service turns the badge to CAMERA UNAVAILABLE/NO PICTURE within a few seconds; driving controls still operate the simulator only; no actuator process or service was started on the robot.
