# MVP 1 — JARVIS Vision: runbook and L0 authorization packet

Goal: live onboard camera video on an iPad or browser. Read-only, authenticated, local network only, no movement.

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
| A5 | Open `https://<robot-name>:<port>/` in Safari on the iPad | |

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

## Acceptance (MVP 1)
Real frames from the robot camera visible on the iPad; `/status` says `source: camera`; unauthenticated requests get 401; no actuator process or service was started. Simulated video is not acceptance.

## Rollback
Ctrl-C the process, then `rm -rf /dev/shm/<dir>` (or reboot: tmpfs is cleared). The RECOVERY card is never written, so its verified state is unchanged. Any alternative that needs on-card files requires separate owner-approved working media, not RECOVERY.
