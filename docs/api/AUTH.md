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
