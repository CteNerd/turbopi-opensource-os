# ADR-0007: Signed releases and signing-key protection

- Status: Proposed. Revision 2 (2026-12-22) addresses review remediation R06.
- Date: 2026-12-21

## Context
Release artifacts are verified only against a SHA-256 published alongside them, and the updater installs as root. Whoever controls the release pipeline controls the robot. The documentation currently claims signing.

## Decision
- Sign release artifacts and a release manifest. The manifest records the version, artifact hashes, minimum OS/provisioning version, and `failsafe_evidence` (ADR-0005).
- **Preferred: minisign/ed25519 with an offline maintainer key.**
  - The key is kept encrypted, ideally on a hardware token or in an offline-only keystore, and never in CI.
  - CI builds the artifacts. The maintainer verifies the build hash locally and signs it. The signature is uploaded.
- **Alternative: Sigstore keyless signing** from a protected GitHub Actions environment (required reviewers, tag protection), with the updater verifying the OIDC identity. Lower friction, but trust rests on the GitHub account and the workflow.
- Devices pin the public key (or keys, for rotation), provisioned by Ansible.
- The updater rejects unsigned, mis-signed, or downgraded artifacts.
- Key rotation: two pinned keys are supported. The new key is announced in a release signed by the old key.
- Compromise procedure: revoke via a provisioning update, re-sign the current release, and record the incident.

### Anti-downgrade versus health-check rollback (R06)
- The device keeps a monotonic **security epoch**. It is stored root-only, and it is raised only by a signed manifest field `min_epoch`.
- **Automatic health-check rollback** is permitted *only* to the release that was previously installed and verified (`previous`), and only when that release's `epoch` ≥ the device's current `min_epoch`. A rollback never lowers the epoch.
- **Authorized rollback** to any other or older release requires a **signed rollback authorization**. It is a small manifest, signed by a pinned key, naming the target version and hash, the device scope, an expiry, and a reason. The updater rejects unsigned or expired rollback requests.
- A release that fixes a security issue raises `min_epoch`. After that, the older releases cannot be installed, even by rollback, unless a signed authorization is given. Such an authorization is logged as an incident.

### Evidence binding
- The manifest records `failsafe_evidence` IDs together with the hardware, firmware, software and config hashes they cover (ADR-0005). The updater refuses to activate NORMAL/AUTONOMY on a device whose hashes the evidence does not cover. SIM and BENCH are unaffected.

### Required tests
- Artifact verification:
  - valid signature;
  - tampered artifact;
  - tampered manifest;
  - wrong key;
  - missing signature;
  - downgrade below `min_epoch`;
  - health rollback to `previous` (allowed);
  - rollback to an older epoch without authorization (refused) and with a valid signed authorization (allowed);
  - an expired authorization.
- Key rotation: a release signed by the new key is accepted after an announcement signed by the old key; the old key is retired; a release signed by a revoked key is refused; a compromised-key drill is run once on DEV.

## Consequences
- Releases need a manual signing step (Option 1).
- The docs become truthful once this is implemented. Until then, E2 corrects the claims.

## Verification
Updater tests cover a valid signature, a tampered artifact, a wrong key, a missing signature, a downgrade, and a rotated key.

## Implementation status (E5.6 verifier, L1 library)
`src/security/release_verify.py` implements the verification side only: minisign `ED` signatures (pure-Python Ed25519, RFC 8032 vectors tested), pinned and revoked key ids, manifest schema, streamed artifact hash and size checks, the `min_epoch` and downgrade policy including health-check rollback and signed rollback authorizations, and key-rotation announcements. `src/security/test_release_verify.py` covers every case in "Required tests" above except the on-DEV compromised-key drill.
**Not done:** wiring into `src/updater` (a separate reviewed change), the signing procedure and tooling, generating or pinning any real key (owner action, kept offline), persisting `min_epoch` root-only, and evidence binding (`failsafe_evidence`). The module cannot sign. Until the updater calls it, releases are still verified only by SHA-256 and the docs must not claim signed releases.
