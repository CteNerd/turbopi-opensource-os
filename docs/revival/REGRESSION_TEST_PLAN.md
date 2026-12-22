# Regression Test Improvement Plan (draft)

- Status: Proposed. Epic E2. No test code has been changed yet.

## 1. Current state (2026-12-21, clean venv)

| Suite | Result | Issue |
|---|---|---|
| control, hal, updater, voice, vision | 285 passed | — |
| api | 90 passed, 5 failed, 17 errors | Fixed ports 18080–18087 collide; a stale version assertion (`test_main.py::TestGetCurrentVersion::test_get_version_default` expects 0.1.17); cascading connection errors |
| CI | Runs a subset only | API suites excluded; single Python version |

## 2. Changes

### 2.1 Test isolation
- **Ephemeral ports.** Each fixture binds `('127.0.0.1', 0)` and reads `server.server_address[1]`. Subprocess servers receive the port through the environment and report readiness, either through a ready line on stdout or by polling `/health` with a timeout. No hard-coded ports remain.
- **Shared fixture module** (`src/api/conftest.py`). It provides the server start/stop, an env snapshot/restore (tests currently mutate `os.environ` globally), and temp directories in place of `/opt` and `/var` paths.
- **Version source of truth.** Tests read the version from the same constant or file the code uses. They never hard-code it.
- Run the suite with `-p pytest_randomly` (or an equivalent) to expose order dependence. Gate on it once it is stable.

### 2.2 CI
- One job per Python version, `3.11` and the target-OS Python (ADR-0001). Each runs `python -m pytest src -q`.
- The release job `needs` all of them.
- Add the hygiene check (vendor identifiers and file names, secrets patterns).

### 2.3 New regression tests for known defects

| Defect | Test | Expected now → after fix |
|---|---|---|
| D8 UI single-threaded | Open an idle TCP connection to the UI server, then GET `/` from a second client with a 2 s timeout | Fails (timeout) → passes |
| D4 arbiter thread safety | 8 threads issuing drive/stop/estop concurrently for 2 s, alongside a WS client; assert no motion output after the estop latch and a consistent state | Flaky or fail → passes |
| D3 stop-on-exit | Start the API with the sim HAL, arm, drive; send SIGTERM; assert a zero output was recorded before exit | Fails → passes |
| Lease expiry (new contract) | Board client stops renewing; assert zero duty within the lease bound (sim `jarvis-board`) | n/a → passes |
| No auto-resume | Sim board reset or link restore while ARMED → state DISARMED; drive is rejected | n/a → passes |
| D16 release completeness | Release-build test asserts the tarball contains every unit and launcher referenced by the install scripts | Fails → passes |
| AuthZ matrix (E5) | Parametrized over every mutating route and the WS: missing, expired, wrong-role and revoked tokens → 401/403 | Fails → passes |
| Camera privacy (E5) | `/video/stream` without a viewer credential → 401 | Fails → passes |
| Signed updates (E5) | Tampered, unsigned, wrong-key, downgrade → rejected | Fails → passes |
| Docs truth (E2) | A test that loads the capability matrix and asserts README claims reference matrix entries | n/a → passes |

### 2.4 Simulation and HIL layers

1. **Unit:** as today.
2. **Component sim:** `jarvis-board` sim backend with fault injection; arbiter + board client end-to-end in CI.
3. **Recorded-frame protocol tests:** only after the ADR-0008 provenance decision. Frames are captured from our own bench sessions, not from vendor material.
4. **HIL smoke (manual trigger, E6.9):** disarmed boot, E-stop latency, WS-disconnect stop, lease-expiry stop, battery read, servo center. Run on the bench only.

## 3. Exit criteria
- A single `python -m pytest src` invocation passes on both Python versions locally and in CI, 3 consecutive runs, in random order.
- Every new defect test is committed first as failing, or marked `xfail` with a reason, then made to pass by the fix PR.
