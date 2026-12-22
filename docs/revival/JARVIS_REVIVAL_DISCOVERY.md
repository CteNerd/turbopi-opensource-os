# JARVIS Revival — Phase 0 Discovery and Architecture (v2, public)

> **Revision note (2026-12-22).** This is a point-in-time discovery report, reflecting facts observed 2026-12-21. Superseding decisions: ADR-0005 rev 2 (stop definitions, provisional targets), [ADR-0012](./adr/0012-hardware-authorization-levels.md) (authorization levels), the board interface v2 (lease semantics), and [REVIEW_REMEDIATION_MATRIX.md](./REVIEW_REMEDIATION_MATRIX.md). Where this report conflicts with them, they win.

| Field | Value |
|---|---|
| Status | **DRAFT v2 — revised after architectural review; awaiting owner approval.** |
| Inspection date | 2026-12-21 |
| Repository baseline | `main` @ `ffd69f2` (tag `v0.1.18`) |
| Publication class | **Public-safe.** Network addresses, exposed-service details, privilege findings, and raw command output are kept in private operational evidence outside this repository. Unreviewed security findings are summarized here by category only. |

Related documents:
- [Architecture decision records](./adr/README.md)
- [Revised backlog](./BACKLOG.md)
- [Reference preservation method](./REFERENCE_PRESERVATION_METHOD.md) (the detailed owner procedure is private)
- [`jarvis-board` interface design](./JARVIS_BOARD_INTERFACE.md)
- [Provisioning design](./PROVISIONING_DESIGN.md)
- [Regression test plan](./REGRESSION_TEST_PLAN.md)
- [Decisions requiring approval](./DECISIONS_PENDING.md)

## Evidence legend

| Tag | Meaning |
|---|---|
| **[LIVE]** | Verified on the robot during read-only inspection |
| **[REPO]** | Verified from repository source, tests, or GitHub metadata |
| **[OWNER]** | Provided by the owner from physical observation |
| **[HIST]** | Historical docs or commits; not re-verified |
| **[PROPOSED]** | Proposed design |
| **[ASSUMPTION]** | Unverified inference; must be confirmed |

## Changes from v1

1. Battery findings were reconciled with owner evidence and a second set of telemetry samples (§3.3, §8).
2. A physical safety model covering six failure classes was added. Physical operation is now gated by a **release-blocking board-level failsafe requirement** (§10.3, [ADR-0005](./adr/0005-board-level-failsafe-gate.md)).
3. Security moves **ahead** of physical control in the sequence ([ADR-0006](./adr/0006-security-baseline-before-physical-control.md)).
4. Vendor strategy is revised. Protocol documentation, licensing, and provenance come before any driver. The work is no longer described as "clean-room" ([ADR-0008](./adr/0008-vendor-dependency-provenance.md)).
5. Backup is revised: fully encrypted images and archives, offline imaging, verified restore to separate media, and REF preserved unmodified ([ADR-0009](./adr/0009-reference-preservation-and-encrypted-backup.md)).
6. The backlog is reorganized into nine epics with explicit dependencies ([BACKLOG.md](./BACKLOG.md)).
7. Public and private material are now separated.

---

## 1. Executive summary

The repository contains a coherent safety-first architecture with extensive simulation tests: 285 non-API tests pass (control, HAL, updater, voice, vision), and the API suite has 90 passing, 5 failing and 17 erroring tests (2026-12-21, clean venv). **The physical robot is not in a verified-safe or verified-operational state.** Several advertised capabilities exist only in simulation.

Key findings:

1. **The vendor application is still running and shares the motion hardware with our stack** [LIVE].
   - It holds the STM32 expansion-board serial link and the I2C bus.
   - It can command motors and servos outside our safety arbiter.
   - It moves the head servos and sounds the buzzer at boot.
   - Our API also opens the same serial link through the vendor SDK.
   - This violates our "single path to actuators" and "disarmed boot" invariants.
2. **Battery health is unknown** [LIVE][OWNER].
   - With the battery switch off (owner-confirmed), the board reported about 5.55 V.
   - Later samples report about 6.1 V (20 samples, 6.08–6.16 V).
   - The owner observed about 7.8 V after switching on.
   - These readings disagree, and total voltage alone cannot establish health in any case.
   - Per-cell measurement and a physical inspection are required before any charging decision or motion test.
3. **No verified failsafe exists if the controlling software, the OS, the serial link, or Pi power fails** while motors are commanded [REPO][ASSUMPTION]. Whether the board firmware stops motors on serial silence is unknown. This is now a release-blocking gate.
4. **Networking is degraded** [LIVE].
   - The repository's home Wi-Fi unit conflicts with NetworkManager and restarts in a loop. Connectivity comes from NetworkManager.
   - The emergency access point was never installed, and its two-radio design does not fit this single-radio robot.
5. **The UI timeout did not reproduce.** The UI is served by a single-threaded HTTP server without socket timeouts [REPO], which is the probable cause [ASSUMPTION].
6. **Documentation overstates capability** [REPO]:
   - Releases are checksum-verified, not signed.
   - Wake-word detection is text matching, and no microphone or speaker is installed [LIVE].
   - Object detection is a mock.
   - Sensors are simulated only.
   - There is no battery telemetry in our stack.
   - API authentication is not implemented. SECURITY.md acknowledges this.
7. **The current install is not reproducible** [LIVE][REPO]. It depends on hand-applied service overrides, vendor files copied from the vendor home directory into each release, an un-versioned runtime config, and a full vendor desktop image.
8. **Replacing the vendor OS is feasible.** The only runtime-required vendor function is the expansion-board serial protocol plus two I2C peripherals. The vendor files carry no license terms, so **documented protocol sources, licensing, and provenance must be established before we write our own driver** ([ADR-0008](./adr/0008-vendor-dependency-provenance.md)).
9. The 32 GB card has about 18.8 GiB unallocated. **It will not be expanded.** REF is preserved unmodified.

**Recommended first implementation epic: E1 — Reference Preservation and Containment** ([BACKLOG.md](./BACKLOG.md#e1--reference-preservation-and-containment)).

---

## 2. Verified repository baseline [REPO]

| Item | Value |
|---|---|
| Branch | `main` == `origin/main` @ `ffd69f2`; clean; two historical stashes preserved |
| Latest release | `v0.1.18` (2026-04-19), tarball + SHA-256; downloaded asset hash matches published checksum |
| Issues / PRs | 34 issues (#1–#29, #36–#40) all closed; PRs #35–#79 merged/closed; no open issue tracks any hardware defect |
| Code | ~18.7k lines Python/shell in `src/` and `system/` |
| Governance | `AGENTS.md`, `.github/copilot-instructions.md`, `.github/instructions/*`, agents, skills, templates |

Module overview:
- `src/control`: arbiter with E-stop latch, deadman, and manual-over-autonomy priority; WebSocket bridge; behaviors.
- `src/hal`: motor (sim | vendor SDK), head (sim | vendor SDK), camera (fake | OpenCV), sensor (fake).
- `src/updater`: download (SHA-256), install, atomic apply, health-check rollback.
- `src/voice`: text-based wake word, intent parser, cloud TTS.
- `src/vision`: mock detector, tracker, target selector, benchmark.
- `src/api` and `src/ui`.
- `system/`: install scripts, network scripts, systemd units, motor probe tools.

Local test results (clean venv):

| Suite | Result |
|---|---|
| control | 30 passed |
| hal | 25 passed |
| updater | 143 passed |
| voice | 53 passed |
| vision | 34 passed |
| api | 90 passed, **5 failed, 17 errors** |

The API errors are hard-coded test ports colliding (`Address already in use`), one stale version assertion, and cascading connection failures. CI excludes the API suites. See [REGRESSION_TEST_PLAN.md](./REGRESSION_TEST_PLAN.md).

---

## 3. Verified live robot baseline [LIVE]

### 3.1 Platform

- Raspberry Pi 5 Model B Rev 1.0, 8 GB.
- Vendor image based on *Raspberry Pi reference 2023-12-05* (full desktop, pi-gen stage4), Debian 12.
- Kernel 6.6.20; Python 3.11.2.
- NTP synchronized. **No RTC battery fitted**, so the clock is stale at boot until NTP syncs.
- There has been at least one unclean shutdown (journal corruption recorded).

### 3.2 Storage

- 29.7 GiB card: 512 MiB boot partition, 10.4 GiB root partition at 89% used.
- About 18.8 GiB is unallocated and contiguous after the root partition.
- Large consumers:
  - Vendor user-site ML packages: about 1.1 GB.
  - Editor and IDE remote servers: about 0.9 GB.
  - Vendor `third_party`: about 0.5 GB.
  - Desktop stack.

### 3.3 Hardware interfaces (non-actuating inspection)

| Interface | Observation |
|---|---|
| Expansion board (STM32) | Header UART0, enabled by a boot-config parameter; framed serial protocol (details private, ADR-0008); opened by both the vendor process and our API |
| I2C bus 1 | Vendor sonar/RGB module and 4-channel line follower (addresses from vendor source; **not probed**) |
| GPIO | Two keys and two LEDs (pins from vendor source) |
| Camera | USB UVC camera (not CSI); our API streams MJPEG through OpenCV |
| Audio | HDMI playback only; **no capture device** |
| Battery telemetry | Board reports pack millivolts through its serial protocol. Samples: switch OFF [OWNER] ≈ 5.55 V (n=6); later ≈ 6.11 V mean (n=20, range 6.08–6.16 V); owner-observed ≈ 7.8 V after switch-on [OWNER]. **Unreconciled.** |
| Pi power | USB-C input 5.06 V; no throttling or under-voltage events recorded this boot |

### 3.4 Services

| Unit | State |
|---|---|
| `turbopi-api`, `turbopi-ui`, `turbopi-updater` | active. API reports `vendor` motor and head backends, disarmed, no E-stop latched. |
| `turbopi-home-wifi` | restart loop (>100 restarts this boot) caused by the NetworkManager conflict |
| `turbopi-emergency-ap` | not installed |
| `turbopi-wake-word` | disabled |
| Vendor application and helper services | active; some run with elevated privileges (details private) |
| Desktop/remote-access/printing services | active (not required by JARVIS) |

Security-relevant observations exist in the categories below. Details are in private evidence pending owner review:
- Network exposure of vendor services.
- Local privilege configuration.
- Unauthenticated control and camera access.
- Plaintext transport.
- Release-trust chain.
- Credential storage on the device.

---

## 4. Repository versus deployed state

| Aspect | Repository | Deployed |
|---|---|---|
| App version | v0.1.18 | v0.1.18 current, v0.1.16 previous |
| Release content | API, UI, updater, source, 3 units | Plus the vendor SDK and servo calibration copied in from the vendor home directory, and a wake-word launcher generated outside the release |
| Runtime config | Example defaults to `sim` backends | Live config selects `vendor` backends (file itself not read) |
| Service overrides | None in repo | Two hand-applied overrides (Wi-Fi interface, updater paths) |
| Install root | Docs instruct a git clone into the install root | Install root mixes a legacy git checkout with the release directories |
| On-device dev checkout | — | 9 PRs behind `main` |
| Vendor tree | — | Vendor release v1.0.0 (2024-03-14), **locally modified: the low-voltage alarm threshold was weakened** (details private) |

---

## 5. Capability readiness matrix

| Capability | Status | Evidence |
|---|---|---|
| Arbiter: E-stop, deadman, manual priority | Implemented; simulated | [REPO]. No locking across threads; no stop-on-exit; physical failsafe unverified. |
| WS disconnect/takeover → STOP | Implemented; simulated | [REPO] |
| Drive (mecanum, driven as differential) | Implemented through the vendor SDK; partially bench-tested | [HIST]. 3 of 4 channels nominal in a wheels-lifted probe; rear-left (CH3) stiction **unresolved** |
| Pan/tilt head | Implemented through the vendor SDK | [REPO]. Servo-ID-to-joint mapping and bounds unvalidated. |
| Camera + MJPEG | Implemented; functional | [LIVE] |
| Object detection / follow | Simulated (mock detector) | [REPO] |
| Wake word | Simulated (text match); no audio hardware | [REPO][LIVE] |
| STT / TTS / conversation | Implemented as cloud passthrough; no on-device audio I/O | [REPO] |
| Sensors (sonar, line, IMU, keys) | Simulated only | [REPO] |
| Battery telemetry | Absent from our stack | [REPO] |
| Updater / rollback | Implemented; live upgrades observed; rollback drill not recorded | [LIVE][REPO] |
| Release authenticity | Checksum only; **not signed** | [REPO] |
| Home Wi-Fi unit | Broken (conflict) | [LIVE] |
| Emergency AP | Broken (not installed; design mismatch) | [LIVE][REPO] |
| UI | Implemented; intermittent hang risk | [REPO] |
| API authentication | Not implemented | [REPO] |
| Reproducible install | Incomplete | [LIVE] |
| ROS 2 | Documentation only | [REPO] |

### 5.1 Documentation corrections required [REPO]

| Document | Overstated claim | Correction |
|---|---|---|
| README.md, SECURITY.md, `docs/init/UPDATE_AND_RELEASE_MODEL.md`, `docs/updater/RELEASE_INSTALL_LAYOUT.md` | Signed releases; unsigned releases rejected | Checksum verification only; signing planned (ADR-0007) |
| README.md | Wake-word voice, emergency AP, vision follow | Mark as simulated / planned |
| `docs/init/BASE_OS_IMAGE.md` | Pre-built image, AP on first boot, UI port 8080 | No image exists; UI on 8081; AP not functional |
| `docs/init/HIWONDER_TURBOPI_READINESS_PLAN.md` | "Software integration complete; remaining risk narrowed to rear-left wheel" | Add vendor-process contention, failsafe, battery, telemetry gaps |
| `src/hal/README.md` | Calibrated sensor reads | Fake sensor HAL only |
| `docs/copilot/SESSION_HANDOFF_*` | Advises enabling SSH password authentication | Remove the advice |

---

## 6. Vendor dependency inventory (revised)

Disposition: **Retain**, **Replace**, **Remove**, **Investigate**. Vendor files carry no license terms. Treat them as **proprietary and not redistributable**. They are preserved privately only ([ADR-0008](./adr/0008-vendor-dependency-provenance.md)).

| Dependency | Purpose | HW relation | Runtime need | Disposition | Gate before change |
|---|---|---|---|---|---|
| Expansion-board serial SDK | Motors, servos, buzzer, LEDs, battery, IMU, keys | Critical | Yes (function) | **Investigate → Replace** | Documented protocol source + license/permission + provenance record |
| Expansion-board firmware | Motor drive, servo timing, low-voltage alarm | Critical | Yes | **Retain / Investigate** | Version ID; failsafe characterization (ADR-0005) |
| Sonar/RGB I2C module driver | Distance, LEDs | I2C | Feature | **Investigate → Replace** | Register documentation + provenance |
| Line-follower I2C driver | Line sensing | I2C | Feature | **Investigate → Replace** | Same |
| Key/LED GPIO helpers | Buttons, LEDs; vendor Wi-Fi reset on long press | GPIO | Optional | **Replace** | Pin map confirmed from docs |
| Vendor application (RPC, MJPEG, demos, voltage monitor) | Vendor UX | Shares UART/I2C | No (harmful when concurrent) | **Remove** (contain on RECOVERY; see E1_5_VENDOR_CONTAINMENT_SUMMARY.md) | T0 image verified |
| Vendor network/phone helpers | App provisioning, discovery | Network | No | **Remove** | Same |
| Servo center calibration (unit data) | Head centers | Servo | Yes (data) | **Retain as private unit data** | Confirm pan/tilt ID mapping |
| Color thresholds, camera intrinsics (unit data) | Vision | — | Optional | **Retain as private data / Investigate** | Validate against camera |
| Boot config (UART0, I2C1) | Enables board link | Critical | Yes | **Retain (re-declare in provisioning)** | Verify on a clean OS |
| Device groups (serial, I2C, GPIO, video) | Non-root access | — | Yes | **Retain (redesigned least privilege)** | — |
| Stock kernel/firmware, UVC, OpenCV, pyserial, smbus2 | Platform | — | Yes | **Retain (Debian/RPi packages)** | Compatibility spike |
| Vendor ML user-site packages, `third_party`, desktop stack | Vendor demos | — | No | **Remove** | — |
| NetworkManager | Wi-Fi | Radio | Yes | **Retain as canonical** | — |

---

## 7. Known defects and technical debt

| ID | Sev | Defect |
|---|---|---|
| D1 | S1 | Vendor process co-owns the motion hardware and can actuate outside the arbiter, including servo motion and the buzzer at boot |
| D2 | S1 | Battery state unverified; vendor low-voltage alarm locally weakened; no battery monitoring in our runtime |
| D3 | S1 | No verified stop on API, board-software, OS, serial, or Pi-power failure (§10.3) |
| D4 | S1 | Arbiter state mutated across threads without locking |
| D5 | S2 | Multiple SDK instances share one serial link and split received frames between them. Plausible cause of the historical battery-telemetry issues [ASSUMPTION]. |
| D6 | S2 | Home Wi-Fi unit conflicts with NetworkManager |
| D7 | S2 | Emergency AP design does not fit single-radio hardware |
| D8 | S2 | Single-threaded UI server with no timeouts |
| D9 | S2 | No authentication or encryption on control, camera, or telemetry interfaces |
| D10 | S2 | Releases unsigned; privileged updater |
| D11 | S2 | No battery, IMU, or sensor telemetry in our stack |
| D12 | S2 | Mecanum chassis driven as differential (no holonomic motion) |
| D13 | S3 | Fixed-port tests; stale assertion; API tests excluded from CI |
| D14 | S3 | Repo-local virtualenv corrupted; Python version mismatch with target |
| D15 | S3 | Configuration drift; artifacts generated outside releases |
| D16 | S3 | Release omits the wake-word launcher and unit |
| D17 | S3 | Root filesystem 89% full |
| D18 | S3 | Unclean shutdowns; no RTC battery |
| D19 | S3 | UI logs not reaching the journal (stdout buffering) |
| D20 | S3 | Excess services and attack surface on the vendor desktop image |

---

## 8. Hardware risks and outstanding validation

### 8.1 Historical concerns

| Concern | Resolved? | Current evidence |
|---|---|---|
| Rear-left wheel (CH3) stiction | **No** | Only a configuration mitigation exists; the swap test was never recorded |
| Missing UART cable | **Unknown** | The board serial link over the GPIO header is functional. The cable in question needs owner clarification. |
| Battery telemetry issues | **No** (cause plausibly identified) | Telemetry is reachable but unreconciled (§3.3); our stack never reads it |
| Persistent rhythmic beeping | **No** | Consistent with a firmware low-voltage alarm at the observed board-reported voltages [ASSUMPTION]. Not observed remotely. |
| Sensor/servo validation | **No** | Sensors simulated; servo mapping unvalidated |

### 8.2 Battery position

- **Do not declare the battery healthy** on the basis of any single total-voltage reading.
- Required before any charging decision or motion test (see the [reference preservation method](./REFERENCE_PRESERVATION_METHOD.md); the detailed owner procedure is private):
  - Pack identification (chemistry, cell count, capacity, protection board).
  - Visual and thermal inspection (swelling, damage, heat).
  - Per-cell voltage with a meter, and cell balance.
  - The charger in use, and whether it was connected during the ~7.8 V observation.
  - Switch state during each reading.
  - A rested reading at least 30 minutes after switch-on with no charger connected, compared against board telemetry, to establish the board ADC offset.
- If any cell is below the manufacturer's minimum, or the pack shows damage, retire the pack. Do not attempt recovery charging.

### 8.3 Risk register

| Risk | Impact | Mitigation |
|---|---|---|
| Damaged or over-discharged pack charged | Critical (fire) | §8.2; retire if in doubt |
| Uncommanded motion via vendor software | High | Containment after T0 image (E1); robot powered down or wheels lifted when unattended |
| Motors continue after a software, OS, serial or Pi-power failure | High | ADR-0005 gate; physical motor-power cutoff during all tests |
| Reference card loss or corruption | High | E1 encrypted image + verified restore; REF shelved |
| Calibration lost in migration | Medium | Private extraction from the offline image |
| OS change breaks UART/camera | Medium | E3 compatibility spike on the DEV card with simulated hardware |

---

## 9. Backup and recovery (revised) [PROPOSED]

See [ADR-0009](./adr/0009-reference-preservation-and-encrypted-backup.md) and the [reference preservation method](./REFERENCE_PRESERVATION_METHOD.md).

- **Media roles:**
  - **REF**: the original 32 GB card, preserved and shelved after imaging. It is never expanded or modified.
  - **RECOVERY**: a 64 GB card, the verified restore of REF.
  - **DEV**: a 64 GB card for clean JARVIS OS work.
- **Imaging:** offline, after a clean shutdown, through the USB reader on macOS. The raw image is written **directly into an AES-256 encrypted disk image** (`hdiutil` sparse bundle), so no plaintext copy ever touches unencrypted storage.
- **Verification:**
  - Image size equals the card size.
  - SHA-256 of the image.
  - A second independent read of REF hashes identically.
  - The restore to RECOVERY is read back and hashes identically for the image length.
  - Boot test of RECOVERY with motor power off.
- **Secondary copy:** compressed (`zstd`) inside a second encrypted container on separate media (owner's choice of location).
- **Calibration and config extraction:** from the image, using a read-only loop mount in a Linux VM. This needs no sudo on the robot. Outputs stay in encrypted private storage.
- **Storage required on the Mac:** about 32 GB for the raw image plus about 6–8 GB compressed [ASSUMPTION], inside encrypted containers. The Mac currently has enough free space.
- **Rollback:** boot RECOVERY, or restore another copy from the image. REF itself is the last resort.
- **Partition expansion:** feasible [LIVE] but **deferred and not performed on REF**. RECOVERY stays bit-identical in its imaged region until boot-tested. DEV uses a fresh OS that expands itself on first boot.

---

## 10. Proposed JARVIS OS architecture (revised) [PROPOSED]

### 10.1 Accepted direction

- Raspberry Pi OS Lite 64-bit ([ADR-0001](./adr/0001-base-os-raspberry-pi-os-lite.md)).
- Idempotent Ansible provisioning before image building ([ADR-0002](./adr/0002-ansible-provisioning-before-image-build.md)).
- Preserve the Python runtime and the safety arbiter ([ADR-0003](./adr/0003-preserve-python-runtime-and-arbiter.md)).
- A dedicated `jarvis-board` service ([ADR-0004](./adr/0004-jarvis-board-exclusive-hardware-owner.md)).
- Repository name retained.

### 10.2 Runtime components

| Component | Responsibility | Hardware access |
|---|---|---|
| `jarvis-board` | **Exclusive** owner of the expansion-board serial link and the motion-related I2C/GPIO; command validation; leases; software watchdog; telemetry | Only process with device permissions (dedicated user; device nodes owned by that user, mode 0600) |
| `jarvis-api` | Arbiter, REST/WS, auth, intent validation | None. It talks to `jarvis-board` over a local Unix socket. |
| `jarvis-ui` | Static UI | None |
| `jarvis-updater` | Signed-release verification, atomic switch | None (privileged helper limited to service restarts) |
| `jarvis-netwatch` | Network fallback (recovery AP) | Radio through NetworkManager |

The interface specification is in [JARVIS_BOARD_INTERFACE.md](./JARVIS_BOARD_INTERFACE.md).

### 10.3 Physical safety model: failure classes

A watchdog inside `jarvis-board` cannot stop the motors if `jarvis-board` itself crashes, hangs, or loses the serial link. Safe shutdown in those cases has to come from **below** the Pi software stack.

| # | Failure | Detection | Required safe response | Responsible layer | Status |
|---|---|---|---|---|---|
| F1 | API process failure (crash, hang, restart, update) | `jarvis-board` motion-lease expiry (no renewed lease within ≤ 200 ms [PROPOSED]) | `jarvis-board` commands zero duty, releases or holds servos per policy, and latches "no lease" until re-armed | `jarvis-board` (software) | Design |
| F2 | Board service failure (crash, SIGKILL, hang, OOM) | **Cannot be detected by itself** | Motors stop within a bounded time with no further Pi software action | **Board-level failsafe or independent equivalent** (ADR-0005). systemd stop helpers are best-effort mitigations only. | **Unverified — release-blocking** |
| F3 | OS failure (kernel panic, hang, filesystem read-only, reboot) | Pi hardware watchdog may reboot the Pi; the serial link goes silent | Same as F2 | Board-level failsafe or independent equivalent | **Unverified — release-blocking** |
| F4 | Loss of serial communication (cable, connector, UART fault, framing/CRC storm) | Board side: command silence. Pi side: telemetry silence. | Board side: stop within a bounded time. Pi side: `jarvis-board` reports fault, refuses arm. | Board-level (stop) + `jarvis-board` (report) | **Unverified — release-blocking** |
| F5 | Network failure (Wi-Fi drop, client loss, Core unreachable) | WS disconnect, heartbeat deadman, Core intent-lease expiry | Immediate STOP of the affected motion source; local safety retained | Arbiter + `jarvis-board` lease | Implemented in simulation for WS/deadman; Core lease is design |
| F6 | Power interruption: (a) Pi USB-C power lost while battery on; (b) battery lost or brown-out while Pi on; (c) both | (a) as F3; (b) board resets or telemetry drops; (c) n/a | (a) motors stop as F2/F3. (b) board must come up with **motors off** after reset or brown-out, and `jarvis-board` must not auto-resume motion on telemetry return. (c) inherently safe. | Board-level + `jarvis-board` (no auto-resume) | **Unverified — release-blocking for (a) and (b)** |

**Release-blocking requirement ([ADR-0005](./adr/0005-board-level-failsafe-gate.md)).** Before any **normal physical operation** (wheels on the floor beyond the bench protocol) or **any autonomous motion**, at least one of the following must be verified by recorded bench tests:
- **(A) Board-level failsafe.** The expansion-board firmware stops all motor outputs within a documented bound (target ≤ 500 ms) after serial command silence (F2/F3/F4), after Pi power loss (F6a), and after its own reset or brown-out (F6b).
- **(B) Independent equivalent.** A hardware motor-power interlock independent of Pi software, for example a watchdog-gated relay or MOSFET on the motor supply. It is kept alive only by a periodic heartbeat from `jarvis-board`, and it fails open (power removed) on heartbeat loss, Pi power loss, or interlock power loss. It must be verified with the same test matrix.

Until the gate passes, only **BENCH mode** is permitted:
- Wheels lifted.
- Duty capped.
- An operator at a physical motor-power cutoff (the battery switch, if verified to remove motor power).
- No autonomy.

### 10.4 Networking and administration

- NetworkManager is canonical.
- A single-radio recovery AP is triggered by boot-time connectivity failure or a physical key press.
- Ethernet is available as a recovery path (DEV card only).
- Admin access: SSH key-only; dev user sudo requires a password; service users have no sudo.

### 10.5 Security (before physical control)

[ADR-0006](./adr/0006-security-baseline-before-physical-control.md) and [ADR-0007](./adr/0007-release-signing-and-key-protection.md):
- Authenticated control interfaces.
- Authenticated and encrypted camera and telemetry.
- TLS with a per-device identity.
- Least-privilege service users.
- Credential rotation and revocation.
- Signed releases with protected keys.
- Physical-presence pairing and secure recovery.

These are **prerequisites for connecting `jarvis-board` to real motion hardware on the DEV image**.

### 10.6 Provisioning

See [PROVISIONING_DESIGN.md](./PROVISIONING_DESIGN.md). Ansible runs from the Mac and is idempotent with check mode. Secrets are encrypted. Vendor components and unit calibration come from private storage, never from the repository.

---

## 11. Proposed JARVIS Core architecture and boundaries [PROPOSED]

See [ADR-0010](./adr/0010-core-boundary-intents-and-leases.md).

- A .NET 10 service on the Mac mini; API-first and provider-agnostic; no local LLM required.
- **The robot retains motion authority.**
  - Core and AI emit only validated, time-leased **intents** (`stop`, `move_relative`, `look_at`, `follow`, `say`). They never send actuator values.
  - Intents enter the arbiter as the lowest-priority source.
  - Core cannot arm the robot.
  - Core-originated motion stops on lease expiry.
- Robot-initiated, mutually authenticated, encrypted session. The device identity key is generated on the device. Pairing requires physical presence.
- Core owns: device registry, capability discovery, telemetry ingest, event bus, conversation and memory, the provider gateway (which holds provider keys, so they move off the robot), MCP tools mapped 1:1 to validated intents and read-only queries, the home-automation bridge, and cost/rate budgets.
- Offline: the local UI, teleop, and safety continue to work, along with a small local intent grammar.

---

## 12. Architecture decisions

The status of every decision is in [DECISIONS_PENDING.md](./DECISIONS_PENDING.md). Records are in [adr/](./adr/README.md).

## 13–15. Backlog, acceptance criteria, sequence

See [BACKLOG.md](./BACKLOG.md). There are nine epics with explicit dependencies, acceptance criteria, and a first-epic breakdown.

## 16. Open questions and evidence gaps

1. Battery: pack identity, per-cell voltages, charger, switch state, and charger connection during the ~7.8 V reading; board ADC offset.
2. Which "UART cable" is missing?
3. Beeping: when does it occur, and does it correlate with battery switch state or voltage?
4. Expansion-board firmware version, update path, and motor behavior on serial silence, Pi power loss, and reset.
5. Vendor protocol documentation and redistribution terms (vendor contact).
6. Board revision identifiers (silkscreen photos).
7. Is the battery switch a verified motor-power cutoff?
8. Deployed config, release contents, and unit parity. To be extracted from the offline image.
9. Servo ID → pan/tilt mapping and safe pulse bounds.
10. Sonar and line-follower register documentation.
11. Voice hardware preference and the policy on always-listening.
12. Disposition of the two historical stashes (preserved; no action taken).
