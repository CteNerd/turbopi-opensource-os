# JARVIS Revival — Prioritized Backlog (draft for owner review)

- Status: **Approved for implementation** (re-review 2026-12-22; Sprint 1 at L1). GitHub issues are created from this file, and this file remains the source of truth. Each story below is written to become one issue, and ideally one PR (AGENTS.md).
- Labels to apply on creation: `epic`, `revival`, plus `area:*`, `security` and `hardware` as noted.

## Dependency model (revised 2026-12-22, review remediation R03/R09)

Every story belongs to one **track**. Hardware stories also carry an **authorization level** (ADR-0012).

| Track | Meaning | Depends on hardware activity? |
|---|---|---|
| **D** Design | Specs, ADRs, schemas | No |
| **S** Simulation (L1) | Code and tests against `sim` backends, on the Mac or in CI | **No.** Never waits for battery triage, card flashing or any hardware level. |
| **V** DEV deployment | Clean OS on the DEV card, `sim` backends, board device never opened for output | Gate G3 (card flash) only |
| **P** Physical | Any actuator-capable activity on a unit | L2 / L3 / L4 / L5 entry conditions (ADR-0012) |

| Epic | Track(s) | Hard dependencies | Notes |
|---|---|---|---|
| E1 | P (L0) | none | Reference preservation and L0 containment |
| E2 | S | none | Test isolation, CI, **config validation (E2.8)** |
| E3 | V | E2.2 (CI green); Gate G3; Ansible install approval | DEV only; `sim` backends |
| E4 sim (E4.1–E4.4, E4.8s, E4.10) | D/S | E2.2 for CI | **Does not depend on E3 or any hardware** |
| E4 HW (E4.6, E4.7-hw) | P (L2/L3) | ADR-0008 decision; L2/L3 entry conditions | |
| E5 design and sim (authN/Z, tickets, signing) | D/S | none | Implemented and tested in SIM |
| E5 deployment (TLS, users, NM) | V | E3 | Required before a network-reachable L2+ session (ADR-0012) |
| E6.1 protocol, E6.2 cutoff | D, P (L2) | E1.1a go decision; E1.5 or a clean DEV card | |
| E6.3–E6.7 | P (L3) | L3 entry conditions (E6.2 and E1.1b done, minimum calibration, approved protocol) | **The failsafe gate is produced here; it is not a precondition** |
| E6.8 | P (L4) | ADR-0005 evidence bound to current hashes | |
| E7 contracts, fake gateway, .NET scaffold | D/S | none (R12) | Runs in parallel now |
| E7 robot gateway on a device | V | E5 deployment | Motion intents only at L5 |
| E8 | S, then P (L5) | Autonomy: L4 evidence + E8.5 | |
| E9 | V | E3 stable, E5, ADR-0007 | |

Physical operation rule: only SIM, plus BENCH under an L2/L3 protocol, may be enabled until the ADR-0005 evidence exists. Autonomous motion is never permitted in BENCH.

---

## E1 — Reference Preservation and Containment

**Goal:** preserve the only working environment, establish battery safety, and stop uncommanded actuation paths. All of this without modifying REF.
**Dependencies:** none. **Approved first implementation epic (2026-12-21).** Progress (2026-12-22): E1.2 done (D7 deferred), **E1.3 complete**, E1.6 done. **E1.4 complete.** E1.5 procedure drafted; on hold pending independent review (P21) and the P24 battery-protection constraint. E1.1 deferred. E1.7 drafts only. See [E1_RECOVERY_VERIFICATION.md](./E1_RECOVERY_VERIFICATION.md). **E1 is not complete.**

| Story | Type | Description |
|---|---|---|
| E1.1 | Owner, hardware | Battery triage, split per ADR-0012. **E1.1a (L0):** pack identification, physical and thermal inspection, per-cell meter readings, charger safety, then a go/no-go to power at all. **E1.1b (L2):** rested telemetry versus meter, to measure the ADC offset and set thresholds. The method is in [REFERENCE_PRESERVATION_METHOD.md](./REFERENCE_PRESERVATION_METHOD.md) step 1; the detailed checklist is private. |
| E1.2 | Owner, ops | Encrypted offline image of REF; double-read verification; encrypted secondary copy (Phases A–D) |
| E1.3 | Owner, ops | Restore to RECOVERY; read-back verification; boot test with motor power off (Phase E); REF shelved |
| E1.4 | Ops | Private extraction of config, units and calibration from the image: unprivileged container, no network, image mounted read-only, partitions read at byte offsets, output in encrypted storage. **Complete 2026-12-22.** |
| E1.5 | Ops, L0 (**approval required**) | Containment on **RECOVERY only**, per the revised private procedure (R04): unit-by-unit with checkpoints, captured-state rollback, verified console recovery, documented loss of vendor battery monitoring. Battery switch OFF throughout. |
| E1.6 | Docs | Record verified facts and gaps in `docs/init/HIWONDER_TURBOPI_READINESS_PLAN.md` (public-safe) |
| E1.7 | Tracking | Issues for CH3 stiction, servo mapping, the "UART cable" question, beeping, and battery |

**Acceptance criteria**
- [ ] Battery identity, per-cell voltages, physical condition, rested meter versus telemetry offset, and the decision are recorded in the private log. No motion test happens before a positive decision.
- [x] D3 hash recorded. The D4 double-read and the D6 compressed copy match exactly.
- [x] RECOVERY read-back: **amended criterion** (owner-approved deviation, 2026-12-22). The original criterion required an exact full-card hash match, and that criterion was **not met**. The amended criterion: partition table, root filesystem and unallocated region are bit-identical, and every non-host-metadata file in the boot partition is byte-identical. The difference is limited to macOS indexing metadata created by auto-mount. The encrypted image remains the bit-exact reference.
- [ ] Primary and secondary encrypted copies exist on separate media. **Outstanding (D7 deferred by the owner until external media is available).** The primary is done. No plaintext image or archive exists anywhere.
- [x] RECOVERY boots and reports `/health` 0.1.18 with the battery switch off.
- [x] REF is labelled, bagged, shelved, not expanded and not booted after imaging.
- [x] Private extraction answers the open gaps: deployed config keys (secrets redacted in notes), unit parity, release contents (E1.4).
- [ ] After E1.5 on RECOVERY: one process owns the board serial device and there are no vendor network listeners, checked at each checkpoint and after a separately approved reboot. Loss of vendor battery monitoring is recorded. The rollback is captured-state, reviewed and ready. **Executing the rollback is not required for acceptance**; a rehearsal is optional and needs its own approval. Servo and buzzer behaviour at boot cannot be observed with the battery OFF, so it is re-checked at L2.
- [ ] Tracking issues are drafted (created only after approval).

---

## E2 — Truthful Baseline, Regression Tests and CI

**Goal:** make the documentation accurate and the test signal trustworthy before new work lands.
**Dependencies:** none.

| Story | Description |
|---|---|
| E2.1 | Correct overstated docs (discovery §5.1): signing, wake word, AP, vision, base image, readiness plan, HAL README; remove the SSH password-auth advice |
| E2.2 | Replace fixed ports with ephemeral ports (port 0) in all API tests; fix the stale version assertion; isolate subprocess servers; add the API suites to CI |
| E2.3 | CI matrix: Python 3.11 and the target-OS Python; pin test deps; fix or document dev venv setup |
| E2.4 | Arbiter concurrency tests (parallel HTTP + WS) and a thread-safety fix (ADR-0003) |
| E2.5 | Regression tests for known defects: UI server concurrency (idle connection must not block), stop-on-exit hooks, wake-word launcher in the release |
| E2.6 | Repository hygiene guard: CI check rejecting vendor file names and identifiers, and secrets patterns |
| E2.7 | Capability status matrix doc kept in sync (one table, linked from README) |
| E2.9 | **Simulation isolation guard** (R21): Python and .NET test harnesses fail on any hardware device open, vendor SDK import, or non-sim backend initialization; a boundary test proves it |
| E2.8 | **Strict configuration validation** (R13): typed schema; reject duplicate, unknown, invalid and contradictory keys; fail closed on missing safety config or calibration; regression tests built from the unsafe patterns found in the deployed config (duty cap raised to 100 %, wheel-fault gate disabled, duplicated key) |

**Acceptance criteria**
- [ ] `python -m pytest src` from the repo root passes in one invocation, with no fixed ports and no reliance on test order.
- [ ] CI runs every suite on both Python versions; the release job requires them.
- [ ] No document claims a capability whose status is not "Implemented" or "HW-validated" without labelling it planned or simulated.
- [ ] New regression tests fail on the current code (where they cover a defect) and pass after the fixes.
- [ ] The hygiene check runs in CI and blocks on violations.
- [ ] Config validation rejects every unsafe fixture, and startup fails closed (tested).
- [ ] The isolation guard is active in every Python and .NET test run. A deliberate hardware-open attempt fails the test run (R21).

See [REGRESSION_TEST_PLAN.md](./REGRESSION_TEST_PLAN.md).

---

## E3 — Clean OS Provisioning with Simulated Hardware

**Goal:** a drift-free, reproducible JARVIS OS on the DEV card, running `sim` backends only.
**Dependencies:** E2.2, and owner approval for Gate G3 and Ansible installation on the Mac.

| Story | Description |
|---|---|
| E3.1 | OS compatibility spike (ADR-0001): UART0 device node present (not opened), UVC streaming, I2C bus present (not probed), the suite on the system Python, websockets and libgpiod API drift |
| E3.2 | Ansible skeleton: inventory, `site.yml`, roles `base`, `hardware` (boot parameters, udev), `users`, `runtime`, `services` ([PROVISIONING_DESIGN.md](./PROVISIONING_DESIGN.md)) |
| E3.3 | Secrets handling (encrypted vars) and the private-inputs path (`~/jarvis-private/…`) |
| E3.4 | Config migration: private extract (E1.4) → `jarvis.env`, `calibration.yaml`, secrets |
| E3.5 | Release install layout `/opt/jarvis` with `sim` backends; health checks |
| E3.6 | Two consecutive fresh installs; drift report |

**Acceptance criteria**
- [ ] A fresh DEV card plus `ansible-playbook site.yml` reaches green `/health` with no manual steps.
- [ ] The second run reports `changed=0`, and `--check` reports no changes.
- [ ] Every file under `/etc/jarvis`, `/etc/systemd/system/jarvis*` and `/opt/jarvis` is traceable to a role or an encrypted secret.
- [ ] Boots disarmed, `sim` backends, no service user with sudo, SSH key-only.
- [ ] No vendor component is installed, and the board serial device is not opened by any process.

---

## E4 — Board Service and Driver Integration

**Goal:** `jarvis-board` becomes the exclusive, safety-enforcing owner of motion hardware (ADR-0004), with an interface that keeps hardware out of the API.
**Dependencies:** sim stories (track S) need only E2.2 for CI. They do **not** need E3 or any hardware. Hardware stories (marked **HW**) need the ADR-0008 decision and their ADR-0012 level's entry conditions.

| Story | Description |
|---|---|
| E4.1 | Interface spec and socket protocol ([JARVIS_BOARD_INTERFACE.md](./JARVIS_BOARD_INTERFACE.md)); versioned schema |
| E4.2 | `jarvis-board` daemon with a **sim backend**: leases, limits, modes (SIM/BENCH/NORMAL/AUTONOMY), no auto-resume, telemetry model |
| E4.3 | Arbiter → board client; remove the in-process vendor SDK from the API |
| E4.4 | OS-enforced exclusivity: user, udev rule, device lock, socket permissions; tests. **Sim part done** (instance lock, socket perms, peer-uid allow-list, `acquire_device`, `system/board/` templates); installation and the device-level checks need hardware and owner approval |
| E4.5 | Protocol provenance: `PROVENANCE.md`, vendor contact, documented sources, model choice (ADR-0008) |
| E4.6 | **HW**: interim `vendor-private` backend (BENCH only), loaded from private on-device storage |
| E4.7 | **HW**: our own protocol backend per the ADR-0008 model, plus a recorded-frame simulator |
| E4.8 | Telemetry: battery, IMU, keys → API/UI. **E4.8s (sim, first sprint):** battery monitor per interface §8 (states, stale and sensor-fault detection, configurable null-by-default thresholds, arming restrictions, latched faults) |
| E4.9 | Physical E-stop key mapped through `jarvis-board`. **Sim part done** (input path, spoof refusal, debounce, boot, API mirror); the physical key/GPIO mapping, polarity and liveness are hardware evidence items |
| E4.10 | Session, ordering and replay protection; grants bound to op, session, mode, boot and expiry; epoch fencing; monotonic leases (interface §3.1, §4; R16) |
| E4.11 | Latched ESTOP/FAULT persistence and precedence, `clear_fault` protocol op (interface §3.2a; R15) |

**Acceptance criteria**
- [ ] No process other than `jarvis-board` can open the board serial device (tested). A second instance refuses to start.
- [ ] With the sim backend, killing `jarvis-api` gives zero commanded duty within the lease bound (≤ 200 ms proposed). Tested in CI.
- [ ] Mode policy enforced: NORMAL and AUTONOMY are refused without failsafe evidence in the release metadata.
- [ ] No auto-resume after a client reconnect, a board reset, or a telemetry gap (tested).
- [ ] `PROVENANCE.md` exists and is approved before E4.7 starts. No vendor code or identifiers are in the repo (E2.6 check passes).
- [ ] Battery state is visible in the API and UI; arming is refused for UNKNOWN, LOW, STALE and SENSOR_FAULT; CRITICAL, STALE and SENSOR_FAULT latch (tested in SIM). Thresholds stay `null` (hardware arming refused) until E1.1 and L2 evidence. **Simulation results are not claimed as physical protection.**
- [ ] Lease loss → zero → DISARMED → fresh arm required; replayed or stale-session messages are rejected; E-stop preempts a full queue (tested).
- [ ] R15: ESTOP and FAULT survive disarm, stop, takeover, unrelated ops and a service restart; precedence is tested. R16: grants are bound and single-use across restarts; epoch fencing is tested. R17: the WARN, LOW and CRITICAL semantics and threshold ordering are tested.

---

## E5 — Secure Device Networking and Administration

**Goal:** the security baseline (ADR-0006, ADR-0007, ADR-0011) is in place **before** physical control.
**Dependencies:** E3.

| Story | Description |
|---|---|
| E5.1 | Device identity: on-device ed25519 key and TLS certificate generation; rotation procedure |
| E5.2 | TLS on all listeners; plaintext disabled |
| E5.3 | Physical-presence pairing; per-client tokens; roles viewer/operator/admin; revocation |
| E5.4 | AuthZ on every mutating route and the WS; browser-compatible WS tickets; ongoing session validation; revocation closes sockets; replay protection; rate limits; schema validation (ADR-0006 §8–§10); camera and telemetry protected; OpenAPI and WS docs updated with 401/403 and safety semantics |
| E5.5 | Least privilege: per-service users, systemd sandboxing, an allow-listed updater helper, dev sudo with a password |
| E5.6 | Signed releases: CI build plus maintainer signing, pinned keys, updater verification, rotation |
| E5.7 | NetworkManager-only networking; retire the raw supplicant unit and the hostapd AP; recovery AP via `jarvis-netwatch`; Ethernet recovery (DEV only) |
| E5.8 | Secure recovery: credential factory-reset by long key press, forcing **DISARMED + SIM-only** (no hardware output until re-pairing and an explicit operator mode change); a random recovery-AP password stored in the owner's password manager |
| E5.9 | Credential rotation runbook exercised once (device cert, tokens, AP password; provider key moved to Core later) |

**Acceptance criteria**
- [ ] Automated tests: every mutating route and the WS reject missing, expired, wrong-role and revoked credentials; camera and telemetry require `viewer`.
- [ ] A port scan of DEV shows only TLS listeners (plus SSH).
- [ ] `sudo -n true` fails for every service user.
- [ ] The updater rejects tampered, unsigned, wrong-key and downgrade artifacts (tests). The signing key never resides in CI (Option 1).
- [ ] Pairing works only inside the physical-presence window.
- [ ] Recovery AP appears within N seconds without the home network; Ethernet recovery works; network units have `NRestarts=0` over 24 h.
- [ ] The rotation runbook is executed once on DEV and recorded.

---

## E6 — Hardware Validation

**Goal:** evidence-based validation on the bench, including the **release-blocking failsafe gate** (ADR-0005).
**Dependencies:** per story level (ADR-0012). E6.1 is design. E6.2 is L2: the E1.1a go decision, plus E1.5 or a clean DEV card. E6.3–E6.7 are L3: E6.2, the minimum validated calibration, an approved protocol. E6.8 is L4: ADR-0005 evidence. **E6.3 produces the failsafe evidence; it does not require it.**

| Story | Description |
|---|---|
| E6.1 | (D) Bench protocol doc per level, including approved duty caps (P25): stand, duty cap, operator at the motor-power cutoff, recording method, abort criteria |
| E6.2 | (L2) Verify that the battery switch (or another physical cutoff) removes motor power |
| E6.3 | (L3) **Failsafe gate matrix** F-1…F-13 (ADR-0005 rev 2); 3 repetitions each; measure T_cmd0, T_out and T_stop separately |
| E6.4 | If E6.3 fails: hardware interlock design, review and installation (Option B), then re-run E6.3 |
| E6.10 | (L3F) Floor-load stopping time and distance, slip, strafe accuracy: calibration stage C3, after the lifted-wheel evidence (ADR-0012 R19) |
| E6.5 | (L3) Wheel map, polarity, mecanum strafe directions; CH3 swap test and root cause. **Blocked by P34 (#105)**, the owner-approved characterization procedure. |
| E6.6 | (L3) Servo ID mapping, safe pulse bounds, centers → private calibration. **Blocked by P34 (#105).** |
| E6.7 | (L2/L3) Sensors: sonar and line-follower reads (read-only), keys and LEDs, buzzer source |
| E6.8 | (L4) Floor-load supervised teleop at reduced speed (**only after E6.3 passes**) |
| E6.9 | HIL smoke suite automation (manual trigger) |

**Acceptance criteria**
- [ ] The lifted-wheel results (C2) and the floor-load results (C3, E6.10) are reported separately. L4 needs both (R19).
- [ ] The E6.3 report shows T_out and T_stop within the **reviewed** bounds (the provisional targets are 300/500 ms) for every case and repetition. It is signed off by the owner, and its evidence ID is bound to the hardware, firmware, software and config hashes (ADR-0005, ADR-0007).
- [ ] If Option B is used, the interlock fails open on heartbeat loss, Pi power loss and interlock power loss, with the same matrix passing.
- [ ] Wheel, servo and sensor maps are recorded from bench evidence; the CH3 root cause is classified (motor/gearbox versus board channel) with a remedy.
- [ ] The HIL smoke suite passes on the target unit: disarmed boot, E-stop latency, WS-disconnect stop, lease-expiry stop, battery read, servo center.

---

## E7 — JARVIS Core Integration

**Goal:** the Core boundary per ADR-0010.
**Dependencies:** E7.1 and the Core scaffold are track D/S with **no dependencies** (R12). The on-device gateway needs E5 deployment. Motion intents are accepted only at L5.

| Story | Description |
|---|---|
| E7.1 | Device-gateway contract (hello, heartbeat, events, intents, leases); JSON schemas; mock Core |
| E7.2 | Robot-side gateway client: mutual auth, reconnect, lease enforcement |
| E7.3 | Core v0 (.NET 10), track S first, against the fake gateway: device registry, telemetry ingest, provider gateway abstraction, budgets |
| E7.4 | MCP tools mapped to validated intents and read-only queries |
| E7.5 | Provider keys moved off the robot; old key rotated |
| E7.6 | Read-only intents first (status, snapshot, say); motion intents after the E6 gate |

**Acceptance criteria**
- [ ] Contract tests: lease expiry stops motion; arm, clear-estop and mode changes from Core are rejected; over-limit intents are rejected; a session drop stops Core-originated motion within the lease bound.
- [ ] No provider key remains on the robot.
- [ ] Core enforces daily cost and token budgets (tested with a fake provider).

---

## E8 — Voice, Vision and Autonomy

**Goal:** real perception and interaction, safely.
**Dependencies:** E5. **Any autonomous motion needs the E6.3 gate** plus an autonomy safety review.

| Story | Description |
|---|---|
| E8.1 | Audio hardware selection (mic and speaker) and always-listening policy (owner decision) |
| E8.2 | Real wake-word engine (license-reviewed); on-device capture; cloud STT/TTS through Core |
| E8.3 | Real detector selection (license-reviewed; AGPL needs an explicit decision); on-device versus Core inference |
| E8.4 | Follow behavior on real detections, **in simulation only**. Behaviour-originated motion is rejected in BENCH and NORMAL (ADR-0012). Physical following needs operator-armed AUTONOMY at L5 after the ADR-0005 gate (open decision P35). |
| E8.5 | Autonomy safety review: speed limits, geofence or obstacle stop via sonar, operator override |

**Acceptance criteria**
- [ ] Wake word detects from real audio with a measured false-accept rate. Voice can never arm the robot or bypass the arbiter (tests).
- [ ] The detector runs at a documented FPS and latency on the target, with license approval recorded.
- [ ] Autonomy is enabled only in AUTONOMY mode with gate evidence; obstacle stop is verified on the bench.

---

## E9 — Reproducible Image Distribution

**Goal:** a flashable, signed JARVIS OS image built from the provisioning roles.
**Dependencies:** E3 (two drift-free installs), E5, ADR-0007.

| Story | Description |
|---|---|
| E9.1 | Image builder evaluation (`rpi-image-gen` / `pi-gen`) reusing the roles |
| E9.2 | First-boot identity and credential generation inside the image |
| E9.3 | CI image build plus maintainer signing; SBOM; release notes |
| E9.4 | No vendor components or unit calibration in public images; private overlay mechanism for owner devices |

**Acceptance criteria**
- [ ] Two images built from the same commit are functionally identical (package list and file manifest diff empty, excluding timestamps).
- [ ] A flashed image plus pairing reaches green health with no manual steps.
- [ ] The image and manifest are signed and verified by the documented procedure. The SBOM is published.
- [ ] Repository and image scans find no vendor or secret material.
