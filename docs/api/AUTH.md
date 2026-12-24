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

## Device identity (E5.1)
`python -m security --dir <state> identity-init --name <dns-or-ipv4> [--name ...]` (the global `--dir` comes before the command) generates, on the device, an Ed25519 identity key and an ECDSA P-256 TLS key with a self-signed server certificate (SAN from the names, 365 days by default, 825 at most). Nothing private is printed or logged; commands show only SHA-256 fingerprints and error messages carry no paths. `identity-status` reports MISSING / INVALID / EXPIRED / EXPIRING (under 30 days) / OK and exits non-zero unless healthy. `identity-init` refuses to replace an existing identity. Identity commands never read or write the client token store, so a damaged `clients.json` cannot block recovery.

Storage trust: every directory must be a real (not linked) directory owned by the service user with mode exactly 0700 (the state directory: not group/other writable); every file a regular, unlinked file owned by that user with mode 0600 (the public certificate 0644). Unsafe paths are refused, never repaired. Health means the whole profile: key types, a self-signed non-CA leaf with digitalSignature and serverAuth only, exactly the recorded names (checked by OpenSSL's verifier), inside its validity interval, and consistent with the stored metadata.

Rotation and rollback: generations are immutable directories chosen by one atomically replaced selector file, under a cross-process lock. `identity-rotate` builds and fully validates a new generation, then switches the selector; an interruption at any step leaves the old selection usable and the next operation removes leftovers. One `previous` generation is kept. `identity-rollback` restores it only if it passes the same complete health check including its validity interval and has not been retired; the generation rolled away from is retired for good (its fingerprint is remembered). After a rotation or rollback, clients that trust the old certificate must be given the new fingerprint through an owner-controlled channel (certificate trust in browsers is described in the pairing section), and the listeners must be restarted to load the new files (not automated here); rotation drills belong to E5.9.

Not done (L1 library only): listener wiring, running it on a device, the rotation drill, hardware key storage, authenticated pin migration and a local CA for clients. Keep this device identity separate from the offline maintainer release-signing key and the pinned release trust set (ADR-0007). Nothing here has run on the robot.

## TLS (E5.2)
`API_TLS_CERT` and `API_TLS_KEY` enable TLS on the API HTTP and WS listeners (and the UI server via the same variables). Plaintext is allowed on loopback only; any other bind without TLS refuses to start (exit 78), as does a missing `AUTH_STATE_DIR`. The handshake runs in the worker thread with a timeout. Existing UI pages do not yet send credentials: the unified interface (MVP 2) is served same-origin by the API.
