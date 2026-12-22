# MVP 1 — JARVIS Vision: runbook and L0 authorization packet

Goal: live onboard camera video on an iPad or browser. Read-only, authenticated, local network only, no movement.

## What exists
- `src/camera/server.py`: standalone read-only service. Reuses `hal.camera` (OpenCV backend) and the MJPEG framing of closed issue #19. It has no actuator, board or control route.
- The old `/video/stream` in `src/api/main.py` is **not** used for MVP 1: it is unauthenticated and shares a process with the motion API.
- Auth: shared access token in a mode-600 file (never in the repo); browser login sets an HttpOnly, SameSite=Strict cookie (ADR-0006 `viewer`); `Authorization: Bearer` for scripts. 5 failures per minute locks out a client. Max 4 viewers. Loopback bind unless `--allow-lan`.
- SIM can never pass as real: the page and `/status` show `SIMULATED` unless `--backend opencv`, and `opencv` never falls back to sim.

## Authorization level and gates
Level **L0** (non-actuating). Actuator power stays OFF (battery switch OFF, ADR-0012). Every step below needs explicit owner approval; none is covered by the Sprint 1 L1 grant.

| # | Step | Why it needs approval |
|---|---|---|
| A1 | Power the Pi from its own supply (battery switch OFF) | Power state is the owner's; the agent never assumes the switch |
| A2 | Read-only check: `python3 -c "import cv2"`; `ls /dev/video*` (owner or agent over SSH) | Robot access (guardrail) |
| A3 | Copy `src/camera/`, `src/hal/`, `src/config/` to a scratch dir on the robot (not into the installed tree) | Write on the robot |
| A4 | Run in the foreground as an unprivileged user, no `sudo`, no service: `python3 src/camera/server.py --backend opencv --token-file <t> --host <robot-lan-ip> --allow-lan` | Camera device access and **network exposure** |
| A5 | View from the iPad on the home network; stop with Ctrl-C | |

Out of scope and not approved here: installing packages, enabling a systemd unit, touching `turbopi-api`/`turbopi-ui`, firewall or network changes, TLS (tracked under E5; the token crosses the LAN in cleartext until then, so use a unique token and a trusted network), and any servo/pan-tilt.

Open risk to confirm at A2: the camera is USB. Only read the device; the pan/tilt servos sit on the board and are not touched.

## Token
Owner generates on the Mac and copies it by hand: `umask 077; python3 -c "import secrets;print(secrets.token_urlsafe(32))" > token`. Keep it out of the repo and shell history.

## Acceptance (MVP 1)
Real frames from the robot camera visible on the iPad; `/status` says `source: camera`; unauthenticated requests get 401; no actuator process or service was started. Simulated video is not acceptance.

## Rollback
Ctrl-C the process; delete the scratch dir and token file. Nothing else on the robot changed.
