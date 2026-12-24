# MVP 1 — JARVIS Vision: runbook and L0 authorization packet

Goal: live onboard camera video on an iPhone or browser. Read-only, authenticated, local network only, no movement.

## What exists
- `src/camera/server.py`: standalone read-only service. Reuses `hal.camera` (OpenCV backend) and the MJPEG framing of closed issue #19. It has no actuator, board or control route.
- The old `/video/stream` in `src/api/main.py` is **not** used for MVP 1: it is unauthenticated and shares a process with the motion API.
- Auth: shared access token in a mode-600 file (never in the repo); browser login sets an HttpOnly, SameSite=Strict, Secure cookie (ADR-0006 `viewer`); HTTPS is mandatory off loopback; `Authorization: Bearer` for scripts. 5 failures per minute locks out a client. Max 4 viewers. Loopback bind unless `--allow-lan`.
- SIM can never pass as real: the page and `/status` show `SIMULATED` unless `--backend opencv`, and `opencv` never falls back to sim.

## Authorization level and gates
Level **L0** (non-actuating). Actuator power stays OFF (battery switch OFF, ADR-0012). Every step needs explicit owner approval; none is covered by the Sprint 1 L1 grant.

| # | Step | Why it needs approval |
|---|---|---|
| A1 | Pi on its own supply, battery switch OFF, RECOVERY card (owner confirms) | Power state is the owner's |
| A2 | Read-only inspection: camera nodes, OpenCV, running services, listeners, boot-time actuation paths | Robot access |
| A3 | Copy `src/camera/`, `src/hal/`, `src/config/`, the server certificate, its key and the token into a **RAM-backed tmpfs directory** (`/dev/shm/<dir>`, mode 700). **Nothing is written to the RECOVERY card** (no files, credentials, bytecode or logs); the directory vanishes on reboot or on removal | Write to robot RAM only |
| A4 | Run in the foreground as an unprivileged user with `PYTHONDONTWRITEBYTECODE=1`, no `sudo`, no unit, bound to the Wi-Fi interface address only (see below) | Camera device access and **network exposure** |
| A5 | Open `https://<robot-name>:<port>/` in Safari on the iPhone | |

**Preconditions for A4 (stop if any fails):** no other process holds the camera device; no process started by the service or sharing its user can reach the board, I2C or serial paths; the motion API, UI and updater are neither started nor modified. If a vendor or project service already uses the camera, the owner decides how to free it (stopping a service is itself an approval item).

### Certificates (on the Mac, outside the repo)
1. Create a private CA: `openssl req -x509 -newkey rsa:3072 -nodes -days 1825 -subj "/CN=JARVIS Private CA" -keyout ca.key -out ca.pem`. **Keep `ca.key` on the Mac only.**
2. Create a dedicated server key and CSR, and sign it with SAN entries for the robot's mDNS name, valid for 90 days and with `extendedKeyUsage=serverAuth`.
3. Copy only `server.pem` and `server.key` (mode 600) to the robot. Never copy `ca.key`.
4. iPad: AirDrop `ca.pem`, install the profile (Settings → General → VPN & Device Management), then enable full trust (Settings → General → About → Certificate Trust Settings).

### Run (A4)
`cd /dev/shm/<dir> && PYTHONDONTWRITEBYTECODE=1 python3 src/camera/server.py --backend opencv --device <n> --host <wifi-interface-address> --port <port> --allow-lan --tls-cert server.pem --tls-key server.key --token-file token`

`--allow-lan` is refused without both TLS flags. Only this one listener is added, on one interface; do not bind `0.0.0.0` (the robot may have a second interface, and vendor services already listen on all interfaces). Sessions use a Secure, HttpOnly, SameSite=Strict cookie. Stop with Ctrl-C.

Out of scope: installing packages, enabling a systemd unit, changing existing services, firewall changes, pan/tilt.

## Token
Generate on the Mac: `umask 077; python3 -c "import secrets;print(secrets.token_urlsafe(32))" > token`. Keep it out of the repo and shell history.

## Operating procedures (repeatable; helper: `tools/camera/vision.sh`)
Set `JARVIS_CAMERA_PKI` to the private directory (outside the repo) that holds `ca.pem`, `server.pem`, `server.key` and `token` (mode 600).
- **Start:** `tools/camera/vision.sh start` deploys code and credentials to tmpfs on the robot and runs the service bound to the Wi-Fi address (no sudo, no unit, RECOVERY untouched). It prints `/status`; `source` must be `camera`.
- **Status / URL:** `tools/camera/vision.sh status`, `tools/camera/vision.sh url`.
- **Stop:** `tools/camera/vision.sh stop` kills the process; `clean` also removes the tmpfs directory. A robot reboot clears everything, so start again afterwards.
- **Onboard a device (iPhone or iPad, same Wi-Fi):** AirDrop `ca.pem` and install it (Settings → General → VPN & Device Management); enable full trust (Settings → General → About → Certificate Trust Settings); open the `url`, enter the token, and confirm the green LIVE CAMERA banner with non-zero fps. Move your hand in front of the lens to confirm the picture follows. Transfer the token with Universal Clipboard (`pbcopy < "$JARVIS_CAMERA_PKI/token"`) or AirDrop; never paste it into chat or an issue.
- **Authentication:** one shared token, 5 failed attempts per minute lock a client out, sessions last 8 hours and are lost on restart (log in again). To rotate the token: write a new one (`umask 077; python3 -c "import secrets;print(secrets.token_urlsafe(32))" > token`), then `stop` and `start`. The server certificate is valid 90 days: re-issue it from the CA on the Mac and `start` again. The CA key never leaves the Mac.
- **Recovery behaviour (tested):** if the service stops, open streams end and the page shows UNAVAILABLE; after `start`, `/status` is `available: true` and new streams deliver frames. If the camera read fails, the service retries by itself, and frames older than 3 s are never shown as live (regression test `test_source_recovers_after_camera_failure`).
- **Camera conflicts:** only one process can use the camera. If the vendor stack has it, the page shows UNAVAILABLE; the owner decides whether to free it (stopping a service needs approval).

## Verification record
- Physical camera on RECOVERY (L0, battery OFF): real frames captured; 640x480 (4:3, no 16:9 mode) at about 12.7 fps; served over HTTPS with authentication from the Pi's RAM-backed filesystem.
- Safari on **iPhone**: owner verified the live camera feed visually. **iPad Safari has not been tested** and is not recorded as verified.
- Interruption and recovery: stream ended cleanly when the service stopped, the service refused connections while down, and a restart restored `source: camera` and streaming.

## Acceptance (MVP 1)
Real frames from the robot camera visible on the iPhone (owner-accepted 2026-12-23; iPad not tested); `/status` says `source: camera`; unauthenticated requests get 401; no actuator process or service was started. Simulated video is not acceptance.

## Rollback
Ctrl-C the process, then `rm -rf /dev/shm/<dir>` (or reboot: tmpfs is cleared). The RECOVERY card is never written, so its verified state is unchanged. Any alternative that needs on-card files requires separate owner-approved working media, not RECOVERY.
