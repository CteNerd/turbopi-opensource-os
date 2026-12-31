# Decisions Requiring Owner Approval

- Status: revised 2026-12-22 after the **re-review: architecture approved for implementation; Sprint 1 approved at L1**. No physical operation or deployment is authorized. Status words are defined as follows:
  - **Approved**: approved by the owner.
  - **Accepted (review)**: direction accepted by the independent review.
  - **Hold**: explicitly paused.
  - **Deferred**: postponed until a stated condition.
  - **Open**: awaiting a decision.
  - **Done**: decided and executed.

## Accepted by the independent review (2026-12-22)
- Raspberry Pi OS Lite 64-bit. The current stable release is preferred, with Bookworm as the fallback subject to the compatibility spike (ADR-0001).
- Ansible provisioning before image building (ADR-0002).
- Preserve the Python runtime and safety arbiter (ADR-0003).
- Dedicated `jarvis-board` with exclusive hardware ownership (ADR-0004).
- An independent board-level failsafe (ADR-0005).
- Security before physical control (ADR-0006).
- Signed releases with protected keys (ADR-0007).
- Preserve REF permanently; RECOVERY is the working reference; DEV is reserved for the clean OS (ADR-0009).
- .NET 10 JARVIS Core on the M1; a provider-agnostic AI gateway (ADR-0010).
- NetworkManager as the canonical network manager (ADR-0011).
- Keep the repository name.

Required remediation R01–R14: see [REVIEW_REMEDIATION_MATRIX.md](./REVIEW_REMEDIATION_MATRIX.md).

## Decision register

| # | Decision | Status / recommendation | Blocks |
|---|---|---|---|
| P1 | E1 as the first implementation epic | **Approved** 2026-12-21 | — |
| P2 | Battery: charge, retire or replace | **Deferred** to E1.1a (L0 inspection and per-cell evidence); decide on evidence only | L2 and above |
| P3 / D7 | Encrypted secondary image copy on separate media | **Outstanding, deferred.** E1 must not be marked complete while this is open. | E1 completion |
| P4 | Shelve REF permanently; RECOVERY is the working reference | **Approved and done** | — |
| P5 | Containment of vendor services on RECOVERY | Superseded by P21 | — |
| P6 | Read-only image extraction tool | **Done:** existing Docker Desktop, unprivileged, no network, read-only image | — |
| P7 | Install `ansible-core` and `ansible-lint` on the Mac | **Approved** (install when E3 needs it) | E3 |
| P8 | Secrets tooling | Open. Recommend `ansible-vault`. | E3.3 |
| P9 | Base OS release after the spike | Accepted (review). Current stable preferred, Bookworm fallback. | E3.1 |
| P10 | Vendor provenance model (ADR-0008) | **Owner contacting the vendor** | E4.7 |
| P11 (D-A) | Interim `vendor-private` backend, BENCH (L2/L3) only | **Approved by the owner 2026-12-29: BENCH only (A5-A8, wheels lifted), private install only.** The repository holds only the loader, plugin interface and a fake adapter; the adapter that calls the vendor SDK stays in private storage outside the repo. Not permission for floor load or floor teleop (D-B), does not waive ADR-0008 step 2 for E4.7, and authorizes no robot access, deployment or actuation. | E4.6 |
| P12 | Failsafe targets: board lease ≤ 200 ms, `T_out` ≤ 300 ms, `T_stop` ≤ 500 ms | **Provisional engineering targets** (R02). Confirm after E6.3 characterization. Option B only if Option A fails. | E6.3 |
| P13 | Release signing: offline minisign key vs Sigstore keyless | Accepted (review): signed releases with protected keys. Recommend offline minisign. | E5.6 |
| P14 | Pairing UX (key press plus code) | **Approved (owner, 2026-12-24): Option A.** Production target: physical-presence pairing with the designated board key and an OLED or console code. Interim development and supervised-testing fallback: console-only pairing (`python -m security --dir <state> pair-open`). Kept: one-time code, 120 s expiry, three-attempt limit, operator-only role, certificate validation always on and mandatory for pairing (no click-through). No browser-side fingerprint pinning is assumed, and iOS trust of the non-CA leaf is unverified: see docs/api/AUTH.md, section "Pairing (P14) and certificate trust in Safari". Hardware key and OLED path remain gated on E4.9/E4.5 and L2+ approval. | E5.3 |
| P15 | Holonomic (mecanum) motion in the contract | Open. Recommend approve. | E4.2 |
| P16 | Lease bounds: board ≤ 200 ms, Core ≤ 500 ms | **Provisional** (R02) | E4, E7 |
| P17 | Voice hardware and always-listening policy | Deferred to E8 | E8 |
| P18 | Third-party ML licensing policy | Open. Explicit approval per component. | E8.3 |
| P19 | GitHub commits, pushes, PRs and issues | **Conditionally lifted** (2026-12-22) for sanitized documentation PRs and tracking issues, after the publication checks. Code pushes and merges still need explicit owner approval. The owner approved pushing the S1-1..S1-3 branches as stacked, unmerged PRs #97–#99 (2026-12-21). | Publication |
| P20 | The two historical stashes on `copilot/hal-module` | **Preserve untouched** | — |
| P21 | E1.5 vendor containment on RECOVERY | **Hold** (R18) | E1.5, L2 |
| P22 | Docker extraction environment | **Approved and done**. E1.4 complete and accepted. | — |
| P23 | Live motor-channel configuration changes on RECOVERY | **Deferred** | — |
| P24 | Battery protection | **Retained requirement.** Battery protection is not removed or weakened without verified physical protection. Simulation never satisfies this (R18). | E1.5, L2 |
| P25 | Conservative compiled motor ceilings | **Approved as an architectural requirement.** No operational value is approved. The synthetic SIM values in S1-2/S1-3 (#98, #99) are **accepted for simulation testing only** (2026-12-21): SIM ceilings duty 100, 2.0 m/s, 6.0 rad/s; lease and deadman maximum 500 ms; synthetic battery thresholds. They are **not authorized hardware operating values**. The BENCH, NORMAL and AUTONOMY ceilings stay unset, so every hardware-mode config is rejected. | E6.1, L3 |
| P26 | Private storage split (FileVault home folder for docs, encrypted volume for extraction output) | **Approved.** Encryption and permissions are verified locally. | — |
| P27 | Git history containing earlier unit/vendor-derived text | **Preserve history.** No rewriting, no force-push, no stash changes. The working copy is sanitized (R20). | — |
| P28 | Python 3.11 test environment | **Approved:** an isolated Python 3.11 Docker environment only; no unrelated installs | S1-1 |
| P29 | Core repository | **Approved:** private `CteNerd/jarvis-core`, .NET 10, versioned shared contracts, a simulated device gateway; no real AI providers in Sprint 1 | S1-7 |
| P30 | E1.5 vs loss of vendor battery monitoring | **Hold.** The simulated monitor is not physical protection (R18). | P21 |
| P31 | Start Sprint 1 | **Approved** (2026-12-22), L1 only | — |
| P32 | L2 telemetry-only hardware start (non-zero output blocked) to collect battery-threshold evidence for C1/E1.1b, versus refusing every hardware start while thresholds are `null` | **Specification accepted by the owner 2026-12-29 (#106):** the L1 telemetry-only restriction (#137, `P32_TELEMETRY_ONLY_DRAFT.md`). **This does not approve L2.** An L2 telemetry-only session still needs ADR-0012 L2 entry conditions, #108, D-A backend readiness, the pre-L2 gates (#155, #146) and a separately approved session. | C1, L2 |
| P33 | How L1 simulation exercises BENCH and operator-armed AUTONOMY *policies* (S1-6, S1-7) without physical authorization | **Approved by the owner 2026-12-22 (#107): SIM-only policy profiles** (`none`/`BENCH`/`AUTONOMY` inside mode `SIM` on the `sim` backend). Contract in S1-5 (#112, merged). Hardware backends refuse any profile (`E_MODE`); a profile is never evidence for a real mode, and authorizes no physical operation. Implemented in the S1-6 simulated board. | S1-6, S1-7 |
| P34 | First-motion characterization path: C2 produces wheel polarity and servo bounds, but calibrated drive and servo use require them | **Open (owner), #105. Enforceable prerequisite:** ADR-0012 lists it as an L3 entry condition and a C2 requirement, so no physical characterization starts until it is resolved. Needs an evidence-backed, owner-approved characterization procedure through the arbiter and HAL. Never resolved by assuming mappings or bounds. Not implemented in Sprint 1. | C2, E6.5, L3 |
| P35 | Gating physical follow behaviour on operator-armed AUTONOMY at L5 | **Open (owner).** Recommended. Follow stays simulation-only until then. | E8.4 |
