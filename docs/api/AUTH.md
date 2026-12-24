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

## Pairing (P14, approved 2026-12-24) and certificate trust in Safari
**Production target:** physical-presence pairing: the designated board key opens a 120 s window and the one-time code appears on the OLED or console. That needs the board key (E4.9) and a display path, neither of which exists on a robot yet.
**Interim, development and supervised testing only:** `python -m security --dir <state> pair-open` on a console (the global `--dir` comes before the command). It must not be the production path.
**Kept in both:** one-time code (single use, stored only as a hash), 120 s expiry, three denied attempts close the window (every denied submission counts, including malformed or non-ASCII input; a person must open a new window), `operator` at most (pairing never issues `admin`), operator tokens expire, and every pairing is logged. The check, count and consumption run under one file lock, so parallel or cross-process guesses cannot exceed the limit and a correct code redeems exactly once. The pairing store must be an owner-only directory with 0600 regular files; unsafe or linked paths are refused, and a failed write closes the window.

**Certificate validation is mandatory for pairing.** The one-time code and the operator token it yields travel over the connection, so that connection must be authenticated. Do not pair through a certificate warning that was clicked through, not even on a network you control: a click-through exception is not authenticated transport, and comparing a fingerprint on a *different* device (a Mac) does not authenticate the iPhone or iPad's own connection.

**What a browser can and cannot do (Safari).**
- A web page cannot pin a certificate fingerprint; Safari has no such API. The pairing screen cannot verify the device itself. Fingerprint pinning (ADR-0006 section 2) therefore applies to native or script clients only; do not assume it for a browser.
- Before entering a pairing code, the actual client must hold a certificate or CA it trusts, verified out of band, and both the HTTPS page and the `wss` control connection (a second port) must load without any warning. If either shows a warning, stop: do not pair.
- Candidate procedure, **not yet verified on a real device**: transfer the public device certificate to the iPhone/iPad over an owner-controlled channel, install it as a profile, then enable full trust (Settings, General, About, Certificate Trust Settings). Apple documents that procedure for *root certificates* (https://support.apple.com/en-us/102390). The E5.1 certificate is a non-CA self-signed leaf, and whether iOS honours it that way (for HTTPS and for WSS) is unverified; treat the procedure as a candidate to confirm on real hardware in a supervised session, not as a guaranteed workflow. Each rotation means installing the new certificate again.
- Target, not built: a local CA (ADR-0010) whose root is trusted once per client, so device certificates can rotate without re-trusting each phone. This also needs the real-device check above.
- Never disable certificate validation in code, a launcher or a script to make pairing work. The demo's plaintext listener is loopback-only simulation, where no pairing over a network takes place.

**Dependency on #135 (E5.1):** `identity-init`, `identity-status` and `identity-rotate` exist only once the device-identity change is merged; until then there is no on-device certificate to trust, so browser pairing over a network cannot meet the requirement above. Console-based pairing on the device itself remains possible for development.
