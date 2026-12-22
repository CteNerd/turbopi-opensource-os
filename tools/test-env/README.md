# Test environment (Sprint 1, S1-1)

Isolated Python 3.11 test environment (owner decision P28). Python 3.11 matches the current target OS (Bookworm). It runs with **no network, no devices, and no added privileges**.

```sh
docker build -t jarvis-test-py311 tools/test-env    # one-time; the only step that needs network
tools/test-env/run.sh                               # full suite: python -m pytest src
tools/test-env/run.sh src/api -q                    # a subset
```

## Guarantees
- **Single invocation.** `python -m pytest src` runs every suite. The root `conftest.py` isolates each package's flat modules (`main`, …), both at collection and at runtime.
- **Simulation isolation (review R21).**
  - The root `conftest.py` and `tools/r21/` force every HAL backend selector to `sim`.
  - They block opening hardware device nodes and reading the vendor install tree, and block importing the vendor SDK.
  - Child Python processes started with `r21_guard.subprocess_env()` are guarded too.
  - A test that attempts blocked access fails, unless it is a boundary test marked `hardware_boundary` (`src/hal/test_r21_simulation_isolation.py`).
- **No fixed ports, no leaks.** Tests bind ephemeral ports. A per-module leak check fails on leftover non-daemon threads or listening sockets.
- **Simulation results are logic verification only.** They are never evidence of physical safety (ADR-0005).

## Local virtualenv (alternative to Docker)
The repository's old `.venv` is corrupted. It is left untouched (do not delete it without owner approval). To use a fresh venv on Python 3.11:
```sh
python3.11 -m venv ~/.venvs/turbopi-test && ~/.venvs/turbopi-test/bin/pip install -r tools/test-env/requirements-test.txt
~/.venvs/turbopi-test/bin/python -m pytest src
```

## CI (CR-01)
GitHub Actions builds this image and runs the suite through `run.sh`, with the same restrictions: no network, no devices, no privileges, every capability dropped, and a non-root user. The Python-level R21 guards stay active inside the container as defense in depth.
