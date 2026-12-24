# Operator authentication, authorization, TLS and WebSocket sessions (E5.2-E5.4, ADR-0006)

**L1 simulation scope.** No device identity (E5.1), no recovery reset (E5.8), no OS hardening (E5.5). Nothing here authorizes hardware.

## Roles
`viewer` (camera, telemetry, E-stop *engage*), `operator` (drive, head, arm, clear E-stop/fault), `admin` (updates, config, restart/reboot, diagnostics). Unknown mutating routes need `admin`; unknown reads need `viewer` (`src/security/policy.py`). `GET /health` is the only public route besides login and pairing.

## Credentials
- **Per-client tokens** `jt1.<id>.<secret>`; only a hash is stored (`AUTH_STATE_DIR/clients.json`, mode 600). Each has a role, an expiry, an audience (`operator` or `core`) and can be revoked. A Core token is rejected by operator endpoints.
- **Local administration** (a console on the device is the presence proof): `python -m security --dir $AUTH_STATE_DIR issue --name N --role R`, `revoke ID`, `revoke-all`, `list`, `pair-open`.
- **Pairing:** `pair-open` prints a one-time code valid 120 s. `POST /auth/pair {code,name}` returns an `operator` token (never `admin`).
- **Browser session:** `POST /auth/login {token}` sets `jarvis_session` (HttpOnly, SameSite=Strict, Secure under TLS) and returns a CSRF token; send it as `X-CSRF-Token` on every non-GET. Sessions re-check the client on every request, so revocation is immediate. Scripts send `Authorization: Bearer <token>` (no CSRF needed).

## Responses
`401 unauthenticated` (missing, invalid, expired, revoked, wrong audience), `403 forbidden` (role), `403 csrf`, `403 confirmation_required`, `400 idempotency_key_required`, `409 replayed`, `429 rate_limited` (+`Retry-After`). Five failed attempts per source start an exponential lock-out. **E-stop engage is never locked out.** The Origin check is kept as defence in depth; the API's own origin is trusted so the unified UI can be served by the API.

## Safety semantics
- **Arm, clear E-stop, clear battery fault** need a *fresh gesture*: `POST /control/confirm {action}` returns a single-use token (5 s) sent as `X-Confirm-Token`, plus an `Idempotency-Key` (replays are rejected for 60 s).
- E-stop engage needs only a valid credential of any role.

## WebSocket `/ws/control`
1. `POST /ws/ticket` (operator; Origin required) returns a single-use ticket valid 30 s, bound to the client and origin.
2. Connect with subprotocols `["jarvis.v1", "ticket.<ticket>"]` (never in the URL). The ticket is consumed and the Origin must match.
3. Every message needs a strictly increasing integer `seq`; unknown fields, bad ranges, binary or >4 KiB frames are rejected. `drive` is limited to 50 Hz (excess dropped and counted); `stop` and `heartbeat` are never limited.
4. Each message re-validates the client. Revocation closes the socket within about 0.5 s. A close while controlling means STOP then DISARMED.

## TLS (E5.2)
`API_TLS_CERT` and `API_TLS_KEY` enable TLS on the API HTTP and WS listeners (and the UI server via the same variables). Plaintext is allowed on loopback only; any other bind without TLS refuses to start (exit 78), as does a missing `AUTH_STATE_DIR`. The handshake runs in the worker thread with a timeout. Existing UI pages do not yet send credentials: the unified interface (MVP 2) is served same-origin by the API.

## Pairing (P14, approved 2026-12-24) and certificate trust in Safari
**Production target:** physical-presence pairing: the designated board key opens a 120 s window and the one-time code appears on the OLED or console. That needs the board key (E4.9) and a display path, neither of which exists on a robot yet.
**Interim, development and supervised testing only:** `python -m security pair-open --dir <state>` on a console. It must not be the production path.
**Kept in both:** one-time code (single use, stored only as a hash), 120 s expiry, three wrong codes close the window (a person must open a new one; the check runs under a file lock so parallel guesses cannot exceed it), `operator` at most (pairing never issues `admin`), operator tokens expire, and every pairing is logged.

**Safari and the device certificate (the honest version).**
- A web page cannot pin a certificate fingerprint. Safari has no such API, so the page, the pairing screen included, cannot verify the device itself. Fingerprint pinning (ADR-0006 section 2) therefore applies to native or script clients only; do not assume it for a browser.
- The device certificate is self-signed (E5.1), so Safari warns. What Safari does about that, in order of strength:
  1. *Click through the warning.* Per-site and temporary; the browser then trusts whatever certificate answers, so a person-in-the-middle on the Wi-Fi is not excluded. Acceptable only on a network the owner controls, and only after step 3 below. The control WebSocket runs on a second port (`wss`); Safari may not extend the exception to it, so the page can load while control silently fails. Treat that as expected, not as a bug in the robot.
  2. *Install and trust the certificate on the device (recommended).* Transfer the public `tls.crt` to the iPhone/iPad by AirDrop or a file the owner controls, install the profile (Settings, General, VPN and Device Management), then enable full trust (Settings, General, About, Certificate Trust Settings). The E5.1 certificate has the SAN, `serverAuth` key usage and a lifetime under 825 days that iOS expects. Trust covers that certificate only; each rotation (`identity-rotate`) means installing the new certificate again. Not yet tried on a real iPhone: confirm the WebSocket and Safari's behaviour in the first supervised session.
  3. *Out-of-band fingerprint check before the first pairing.* On the robot console run `identity-status` and note `cert_sha256`; on a Mac, Safari's certificate details show the SHA-256 fingerprint to compare. iOS Safari shows less detail, so use the Mac or the installed profile's details. Only then pair. Without this check, a code entered over an unverified connection could be relayed by an attacker who then holds an `operator` token.
  4. *Target, not built:* a local CA (ADR-0010) so that device certificates rotate without re-trusting each phone.
- Never disable certificate validation in code, a launcher or a script to make pairing work; the demo's plaintext path is loopback only and is simulation only.
