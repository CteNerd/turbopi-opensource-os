# Sprint 1: simulation-only implementation plan (issue-ready)

- Status: **APPROVED** (P31, re-review 2026-12-22). L1 simulation only. Tracking issues are created from this file. Each item below is written to become one issue and, ideally, one PR (AGENTS.md).
- Level: **L1 only** ([ADR-0012](./adr/0012-hardware-authorization-levels.md)).
  - No item opens a hardware device, touches JARVIS, or needs the battery, a card flash or hardware triage.
  - Work runs on the Mac with `sim` backends. Commits stay local until P19 is lifted.
- Toolchain: an isolated Python 3.11 Docker test environment (P28 approved), and .NET SDK 10.0.405, already installed. The Core lives in the private repo `CteNerd/jarvis-core` (P29). There are no real AI providers in Sprint 1.
- Order, as set by the owner: S1-1 → S1-6. **S1-7 is deferred to MVP 3 (see `PRODUCT_ROADMAP.md`); its L1-only scope is unchanged.** S1-2 and S1-3 may overlap once S1-1 is green.

## Global rules (every item)
- [ ] The acceptance criteria are restated as a checklist in the PR (AGENTS.md).
- [ ] Every new safety behaviour has a test that **fails before** the change and passes after.
- [ ] No real unit calibration, thresholds, addresses or vendor identifiers in code, tests or fixtures. Test values are labelled `synthetic`.
- [ ] Sim results are documented as **logic verification only**, never as physical safety (ADR-0005).
- [ ] The full suite passes in one invocation: `python -m pytest src`.

---

## S1-1: API test isolation, CI reliability and simulation isolation guard (E2.2, part of E2.3, E2.9 / R21)
**Problem:** API suite at 90 passed / 5 failed / 17 errors, caused by fixed ports 18080–18087, a stale version assertion and leaking subprocess servers. CI excludes the API suites.

**Acceptance criteria**
- [ ] All API tests bind port `0` (ephemeral) or use in-process servers. A repo grep finds no hard-coded test port.
- [ ] Version assertions read the version from its single source of truth, not a literal.
- [ ] Every subprocess or threaded server started by a test is torn down in a fixture `finally`. A leak detector fixture fails the test if threads or ports remain open.
- [ ] `python -m pytest src -p no:randomly` and a randomized-order run (if the plugin is available) both pass. 3 consecutive full runs pass.
- [ ] The CI workflow change, adding the API suites to the matrix and making release depend on them, is **prepared on a local branch**. Pushing it is P19.
- [ ] A documented dev-venv recipe replaces the corrupted repo `.venv`, without deleting it until approved.
- [ ] **R21 isolation guard** (root `conftest.py`):
  - forces every HAL backend to `sim`;
  - fails any test that opens `/dev/tty*`, `/dev/i2c*`, `/dev/gpiochip*`, `/dev/video*`, `/dev/serial*` or `/dev/spidev*`;
  - fails any test that imports the vendor SDK or instantiates a non-sim backend.
  An explicit boundary test proves each of these is caught.

## S1-2: Strict configuration validation (E2.8, R13, R10)
**Problem:** settings are read ad hoc via `os.getenv` across modules. systemd `EnvironmentFile` silently takes the last duplicate. The deployed config weakened safety limits without any detection.

**Acceptance criteria**
- [ ] A new `src/config/` package with one typed schema for every runtime key: type, range, required, safety-critical flag, allowed modes.
- [ ] Our own env-file parser (no `EnvironmentFile` semantics) **rejects**:
  - duplicate keys (even when the values agree);
  - unknown keys;
  - malformed lines;
  - out-of-range values.
- [ ] Contradiction rules are rejected, each with a test:
  - a disabled channel while blocking is off;
  - a cap above the compiled ceiling;
  - a hardware backend with synthetic or missing calibration;
  - NORMAL/AUTONOMY without evidence IDs;
  - a lease above the maximum;
  - a deadman timeout of 0 or above the maximum.
- [ ] **Fail closed:** a missing or `null` safety-critical value refuses startup of hardware backends (`E_CONFIG`) and allows `sim`. (Whether an explicitly authorized L2 *telemetry-only* start, with non-zero output blocked, is allowed to collect threshold evidence is open decision P32.)
- [ ] The wheel-fault bypass flag is **removed**. Any config still setting it is rejected with a clear message.
- [ ] Regression fixtures replay the unsafe patterns found in the deployed config, with synthetic values: the duty cap raised to the maximum, the channel gate disabled, a duplicated key. All are rejected.
- [ ] `python -m config.check <file>` CLI. Exit code ≠ 0 on any violation; output names keys, **never values** of secret-class keys.
- [ ] `api`, `control` and `hal` read only through the validated config object. The arbiter's limits come from it (no literals).

## S1-3: Simulated battery monitoring and protection (E4.8s, R14)
**Acceptance criteria**
- [ ] A `BatteryMonitor` component with states UNKNOWN, OK, WARN, LOW, CRITICAL, STALE and SENSOR_FAULT, per [interface §8](./JARVIS_BOARD_INTERFACE.md#8-battery-monitor-r14).
- [ ] Thresholds (`warn`, `low`, `critical`, `stale_ms`, hysteresis, N-sample confirmation) come from validated config. With `null` thresholds, hardware arming is refused; SIM uses a labelled synthetic profile.
- [ ] Monotonic-clock staleness. A test advances a fake monotonic clock and also steps the wall clock, and only the monotonic clock affects staleness.
- [ ] Sensor-fault detection: out-of-range, impossible slew, a stuck value over N samples, a parse or CRC error streak.
- [ ] Arming restrictions: arm allowed **only in OK**. It is refused for WARN (R17), UNKNOWN, LOW, STALE, SENSOR_FAULT and CRITICAL.
- [ ] Threshold validation: the ordering `critical < low < warn`, the hysteresis bound, the `stale_ms` bound. Invalid sets are rejected at load (R17).
  - While armed, LOW → zero → DISARMED.
  - While armed, CRITICAL, STALE and SENSOR_FAULT → zero → **latched FAULT**.
  - Clearing needs the condition absent for the dwell time **plus** an operator clear.
- [ ] Sim battery profiles: slow decay, step drop, noisy-near-threshold (no flapping), dropout, stuck value. Each has a test.
- [ ] Battery state, mV, age and threshold provenance appear in `/health` and `/control/state` (schema-documented).
- [ ] The docs state that this is **not** verified physical protection.

## S1-4: Arbiter concurrency and regression testing (E2.4, E2.5)
**Acceptance criteria**
- [ ] A stress test with parallel HTTP and WS clients issuing drive, stop and E-stop for at least 10 s, run 3 times. Invariants hold throughout:
  - E-stop always wins;
  - no drive is applied after E-stop or disarm;
  - no torn state reads.
- [ ] The arbiter state is guarded by a single lock, or made single-threaded through a command queue. The design is noted in ADR-0003.
- [ ] Regression tests for the known defects:
  - an idle UI connection must not block other requests (single-threaded UI server);
  - stop-on-exit hooks issue a zero command;
  - the wake-word launcher is present in the release layout.
- [ ] A WS disconnect or takeover produces an immediate STOP (AGENTS.md checklist), covered under concurrency.

## S1-5: Versioned `jarvis-board` interface (E4.1, E4.10 schema)
**Acceptance criteria**
- [ ] JSON Schemas (draft 2020-12) for every request, response and event in [interface §3](./JARVIS_BOARD_INTERFACE.md), versioned `v1`, under `schema/board/v1/`.
- [ ] Session, `seq`, `arm_grant` structure and error codes are fully specified. Unknown fields are rejected.
- [ ] Contract test vectors (valid and invalid) cover every op, including replay, stale session, oversize and unknown field.
- [ ] A compatibility policy is documented: additive changes need a minor version; anything else needs `v2`.

## S1-6: Simulated `jarvis-board` implementation (E4.2, E4.10)
**Acceptance criteria**
- [ ] A daemon in a new `src/board/` package with the `sim` backend only. Hardware backends are absent; they arrive in later, gated work.
- [ ] It runs on a Unix socket in a temp directory. The S1-5 contract vectors pass against it.
- [ ] The state machine matches interface §4. Tests cover:
  - lease loss → zero → DISARMED → fresh grant required;
  - `stop` keeps ARMED, and without `hold` becomes lease loss;
  - E-stop preempts a full queue;
  - `clear_estop` goes to FAULT if a fault is latched, otherwise DISARMED; never directly to ARMED, and unrelated latched faults are preserved;
  - restart never resumes;
  - replayed `seq`, a stale `sid` and a reused grant nonce are rejected;
  - a lease survives no wall-clock jump.
- [ ] Integrates S1-2 (config and calibration validation at BOOT → FAULT on failure) and S1-3 (battery gating).
- [ ] R15/R16 behaviours per interface rev 3: latched persistence and precedence, `clear_fault`, bound grants with `boot_id`, epoch fencing, the lease after arm, stop and hold, and takeover → DISARMED.
- [ ] BENCH-mode policy is enforced even in sim: non-operator sources are rejected (ADR-0012).
- [ ] Fault injection: link loss, board reset, CRC storm, client `SIGKILL` while driving gives commanded zero within one control tick after lease expiry. This is logic timing only.

## S1-7: JARVIS Core contract and simulated integration (E7.1, R12) — deferred to MVP 3
**Acceptance criteria**
- [ ] JSON Schemas for the device-gateway contract (`hello`, heartbeat, events, intents with leases ≤ 500 ms, read-only queries) under `schema/gateway/v1/`.
- [ ] A **fake device gateway**, in Python against the arbiter in SIM, so that Core can be exercised without a robot.
- [ ] A .NET 10 Core scaffold in the private repo `CteNerd/jarvis-core` (P29), with versioned shared contracts, and:
  - a gateway client;
  - a contract-test project that runs the shared vectors;
  - no provider integration beyond a fake provider;
  - an R21 test asserting that no device, socket or actuator path exists outside the simulated gateway.
- [ ] Contract tests prove the boundary:
  - Core cannot arm, clear, change mode, limits or config;
  - motion intents are rejected in every mode except an operator-armed AUTONOMY;
  - lease expiry stops Core-originated motion;
  - `stop` from Core is always honoured;
  - no raw actuator operation exists in the contract or the MCP tool list.

---

## Definition of done (sprint)
- [ ] S1-1 to S1-6 acceptance criteria met on local branches. The full Python suite is green in one invocation. (S1-7 and its .NET contract tests are deferred to MVP 3 and not part of this sign-off.)
- [ ] Docs updated: capability matrix (E2.7), interface and ADR cross-links, test plan.
- [ ] No hardware access occurred. Reviewed against the guardrails in `CLAUDE.md`.
- [ ] A review request goes to the owner. Commits and pushes happen only after P19.
