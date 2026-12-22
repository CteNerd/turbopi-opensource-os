# ADR-0006: Security baseline before physical control

- Status: Proposed. Revision 2 (2026-12-22) adds §8–§10 for review remediation R07.
- Date: 2026-12-21

## Context
Control, camera, and telemetry interfaces are currently unauthenticated and unencrypted. The existing same-host origin check is a browser-only safeguard, as SECURITY.md acknowledges. The review requires that essential authentication and authorization **not** be deferred until after physical control is available.

## Decision
The following baseline must ship on the DEV image **before `jarvis-board` is connected to real motion hardware in any mode other than SIM**. That means before E4's hardware stories and before all of E6.

1. **Authenticated control.**
   - Every mutating REST route and the control WebSocket require a bearer credential bound to a paired client.
   - Roles: `viewer` (camera and telemetry), `operator` (drive, head, arm, E-stop reset), `admin` (updates, config, reboot, pairing).
   - **E-stop engage** is accepted from any authenticated client. A physical key also triggers it.
   - The origin checks are retained as defense-in-depth.
2. **Protected camera and telemetry.** The MJPEG stream and telemetry require `viewer` or higher, delivered via an HttpOnly, Secure, SameSite=Strict session cookie for browser `<img>` streams. There is no unauthenticated diagnostics bundle.
3. **Encrypted transport.**
   - TLS on all HTTP and WS listeners, using a per-device certificate generated on the device.
   - Clients pin the certificate fingerprint at pairing, or later trust a Core-issued local CA (ADR-0010).
   - Plaintext listeners are disabled, except a minimal plaintext redirect on the recovery AP.
4. **Least privilege.**
   - Separate users for `jarvis-api`, `jarvis-board`, `jarvis-updater`, and `jarvis-ui`.
   - No service user has sudo.
   - The updater's privileged actions go through a minimal helper with an allow-list (restart named units, switch a symlink).
   - systemd sandboxing is applied to every unit.
   - SSH is key-only. The dev user's sudo requires a password.
5. **Device identity and credential rotation.**
   - An ed25519 device key is generated on first boot and never leaves the device.
   - Client tokens are short-lived access tokens plus refresh tokens, stored hashed on the device.
   - Tokens can be revoked per client.
   - Rotation procedures are documented for the device key, the TLS certificate, client tokens, the recovery AP password, and provider keys (provider keys move to Core).
6. **Secure initial pairing and recovery** (credential recovery is amended by §10).
   - Pairing requires **physical presence**: a press of the board key opens a 120 s pairing window, and a one-time code is shown on the console or OLED, or printed in the provisioning output.
   - The recovery AP password is random per device, generated at provisioning, and stored in the owner's password manager. It is **not** derived from public identifiers.
   - Factory-reset of credentials uses a long key press. It wipes tokens and pairing but keeps calibration, and it forces **DISARMED + SIM-only** (see §10).
7. **Signed releases** (ADR-0007).

8. **Browser-compatible WebSocket authentication and session validation.**
   - Browsers cannot set an `Authorization` header on a WebSocket handshake. Clients therefore first call `POST /ws/ticket`, authenticated by the session cookie plus a CSRF token, or by a bearer token for non-browser clients. That call returns a **single-use, 30 s-or-less WS ticket** bound to the client ID, role, origin and session.
   - The handshake presents the ticket in the `Sec-WebSocket-Protocol` subprotocol value, never in the URL. The server consumes the ticket and checks it against the Origin allow-list.
   - **Ongoing validation:** on every control message the server re-checks that the session is not revoked or expired, and that the role still permits the op. Revoking a client or rotating a token closes its sockets within 1 s. A close while controlling means STOP, then DISARMED (interface §4.1).
   - **Replay protection:** each WS message carries a strictly increasing `seq` per connection. Duplicates or regressions are rejected and logged. Control-class REST calls take an `Idempotency-Key`, and replays inside the window are rejected.
   - **Message validation:** a strict JSON schema per message type; unknown fields rejected; a size limit of 4 KiB or less; numeric ranges validated before the arbiter.
   - **Rate limits:** per client and per op. Drive messages are limited to at most 50 Hz, and excess is dropped with a counter. Authentication and pairing endpoints use exponential back-off and a lock-out. E-stop is never rate-limited.
   - **Arm and clear-E-stop** require a *fresh explicit operator action* in the local UI: a confirm gesture within 5 s or less, provisional. That action produces the single-use `arm_grant` for `jarvis-board` (interface §3.1).
9. **Separation of authority.**
   - **Local operator authority** comes from a paired local client with the `operator` role and a fresh gesture. It is the **only** authority that can arm, clear E-stop or fault, change mode, or start an L3 protocol session.
   - **Core and MCP authority** comes from the device-gateway identity (ADR-0010). It may submit validated intents as the lowest-priority source, and only in modes that allow autonomy (L5). It can **never** arm, clear, change limits, mode or config, or approve its own leases.
   - **Voice** commands are a Core- or behavior-class source with the same restrictions. Voice can request `stop`, which is always honoured, but can never cause motion without an operator-armed session in an autonomy-permitted mode.
   - Tokens for the two authorities are separate, and so are their audiences. A Core token presented to the operator API is rejected (tested).
10. **Credential recovery forces safety.** A credential factory-reset (long key press):
    - wipes tokens and pairings, and keeps calibration;
    - forces **DISARMED** with mode **SIM-only** (hardware output disabled);
    - requires re-pairing **and** an explicit local operator mode change to restore any hardware mode.

    Recovery never enables physical hardware. *This supersedes the earlier "forces BENCH mode" wording.*

## Consequences
- The UI needs a login and pairing flow.
- The test suites need auth fixtures.
- OpenAPI and WebSocket docs must document 401/403 and the safety semantics (AGENTS.md).

## Verification
- An automated test proves every mutating route and the WS handshake reject missing, expired, wrong-role, revoked and replayed credentials or tickets. Revocation closes live sockets. Core tokens are rejected by operator endpoints. Recovery leaves the system in DISARMED and SIM.
- A TLS-only listener scan passes.
- No service user can run `sudo -n`.
- The rotation procedures are exercised once on DEV.
