"""Repository-wide pytest configuration (Sprint 1, S1-1).

Three responsibilities:

1. **Per-package module isolation.** Packages under ``src/`` are flat script
   directories whose tests import siblings by bare name (``from main import ...``)
   and patch them by bare name (``patch('main.x')``). Several packages share
   module names (``main``, ...). To allow a single ``python -m pytest src``
   invocation, the active package's top-level modules are swapped into
   ``sys.modules`` (and its directory is put first on ``sys.path``) before each
   module is collected and before each test runs.

2. **Simulation isolation guard (review R21, ADR-0012 L1).** Tests must never
   touch hardware. The guard:
   - forces every HAL backend selector to ``sim`` for the session;
   - blocks opening hardware device nodes (serial, I2C, GPIO, SPI, video, mem);
   - blocks importing the vendor board SDK, and reading the vendor install tree;
   - fails any test during which a blocked access was attempted, unless the test
     is marked ``hardware_boundary`` (tests that prove the guard works).

3. **Leak detection.** A test module fails if it leaves new non-daemon threads,
   or (on Linux) listening sockets or unreaped child processes, after it finishes.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"

# Packages under src/ (control, hal, vision, ...) import each other as top-level
# packages; make that explicit so no suite depends on another having run first.
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# --------------------------------------------------------------------------
# 2. Simulation isolation guard (implementation in tools/r21/r21_guard.py)
# --------------------------------------------------------------------------

sys.path.insert(0, str(ROOT / "tools" / "r21"))
import r21_guard  # noqa: E402

r21_guard.install()
SIM_BACKEND_ENV = r21_guard.SIM_BACKEND_ENV


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "hardware_boundary: test deliberately attempts blocked hardware access to prove the R21 guard",
    )
    config.addinivalue_line(
        "markers",
        "fake_board_adapter: test constructs a non-sim HAL adapter around an injected fake board (R21)",
    )


def _is_boundary(node) -> bool:
    return node.get_closest_marker("hardware_boundary") is not None


@pytest.fixture(autouse=True)
def _r21_simulation_isolation(request):
    """Fail any test that attempted hardware or vendor access (R21).

    Attempts are consumed from the guard's ledger, which also holds attempts made
    by guarded child processes. Attempts recorded *between* tests (collection,
    module/class setup such as ``setUpClass``, earlier teardown) fail the next
    test, even a boundary test; collection-time attempts and anything left at
    session end fail the run.
    """
    earlier = r21_guard.pending()
    if earlier:
        # Not attributable to this test, so even a hardware_boundary test fails here.
        _unattributed.extend(earlier)
        pytest.fail(
            "[R21] simulation isolation violated outside a test body "
            "(collection, fixture or class setup):\n  " + "\n  ".join(earlier),
            pytrace=False,
        )
    # Re-assert sim selectors in case a previous test leaked environment changes.
    saved = {k: os.environ.get(k) for k in SIM_BACKEND_ENV}
    os.environ.update(SIM_BACKEND_ENV)
    yield
    attempts = r21_guard.pending()
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    if request.node.get_closest_marker("fake_board_adapter") is not None:
        # Adapter tests may construct a vendor HAL around an injected fake board only.
        attempts = [a for a in attempts if r21_guard.FAKE_BOARD_TAG not in a]
    if attempts and not _is_boundary(request.node):
        pytest.fail("[R21] simulation isolation violated:\n  " + "\n  ".join(attempts), pytrace=False)


_unattributed: list = []


def pytest_collection_finish(session):
    """Attempts made while importing test modules are checked before any test runs,
    so a boundary test running first cannot consume them."""
    found = r21_guard.pending()
    if found:
        _unattributed.extend(found)
        sys.stderr.write("\n[R21] simulation isolation violated during collection:\n  " + "\n  ".join(found) + "\n")


def pytest_sessionfinish(session, exitstatus):
    leftover = _unattributed + r21_guard.pending()
    if leftover:
        sys.stderr.write("\n[R21] unattributed simulation isolation violations:\n  " + "\n  ".join(leftover) + "\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    ledger = os.environ.get(r21_guard.LEDGER_ENV)
    # Only the ledger-owning process deletes it; a nested pytest run must not.
    if ledger and os.environ.get(r21_guard._PARENT_PID_ENV) == str(os.getpid()):
        try:
            os.unlink(ledger)
        except OSError:
            pass


# --------------------------------------------------------------------------
# 1. Per-package module isolation
# --------------------------------------------------------------------------

_saved_modules: dict[str, dict[str, object]] = {}
_active_pkg: str | None = None


def _pkg_for(path) -> str | None:
    try:
        rel = Path(os.fspath(path)).resolve().relative_to(SRC)
    except (ValueError, TypeError):
        return None
    return rel.parts[0] if len(rel.parts) > 1 else None


def _module_dir(mod) -> Path | None:
    f = getattr(mod, "__file__", None)
    if not f:
        return None
    try:
        return Path(f).resolve().parent
    except OSError:
        return None


def _activate(pkg: str | None) -> None:
    global _active_pkg
    if pkg is None or pkg == _active_pkg:
        return
    if _active_pkg is not None:
        prev_dir = SRC / _active_pkg
        stash = {
            name: mod
            for name, mod in list(sys.modules.items())
            if "." not in name and _module_dir(mod) == prev_dir
        }
        for name in stash:
            del sys.modules[name]
        _saved_modules[_active_pkg] = stash
    sys.modules.update(_saved_modules.pop(pkg, {}))
    pkg_dir = str(SRC / pkg)
    while pkg_dir in sys.path:
        sys.path.remove(pkg_dir)
    sys.path.insert(0, pkg_dir)
    _active_pkg = pkg


@pytest.hookimpl(tryfirst=True)
def pytest_collectstart(collector):
    if isinstance(collector, pytest.Module):
        _activate(_pkg_for(collector.path))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _activate(_pkg_for(item.path))


# --------------------------------------------------------------------------
# 3. Leak detection (per test module)
# --------------------------------------------------------------------------


def _listening_socket_inodes() -> set[str] | None:
    """Inodes of LISTEN sockets owned by this process (Linux only)."""
    if not os.path.isdir("/proc/self/fd"):
        return None
    mine = set()
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if target.startswith("socket:["):
            mine.add(target[8:-1])
    listening = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as fh:
                next(fh)
                for line in fh:
                    parts = line.split()
                    if len(parts) > 9 and parts[3] == "0A":
                        listening.add(parts[9])
        except OSError:
            continue
    return mine & listening


def _child_pids() -> set[int] | None:
    """PIDs of live or unreaped (zombie) child processes of this process (Linux only)."""
    if not os.path.isdir("/proc/self"):
        return None
    me = str(os.getpid())
    kids = set()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as fh:
                stat = fh.read()
        except OSError:
            continue
        # Format: pid (comm) state ppid ... ; comm may contain spaces.
        fields = stat.rsplit(")", 1)[-1].split()
        if len(fields) > 1 and fields[1] == me:
            kids.add(int(entry))
    return kids


@pytest.fixture(autouse=True, scope="module")
def _leak_check(request):
    threads_before = {t.ident for t in threading.enumerate()}
    socks_before = _listening_socket_inodes()
    kids_before = _child_pids()
    yield
    leaked_threads = [
        t.name
        for t in threading.enumerate()
        if t.ident not in threads_before and t.is_alive() and not t.daemon
    ]
    socks_after = _listening_socket_inodes()
    leaked_socks = (socks_after - socks_before) if (socks_before is not None and socks_after is not None) else set()
    kids_after = _child_pids()
    leaked_kids = (kids_after - kids_before) if (kids_before is not None and kids_after is not None) else set()
    problems = []
    if leaked_kids:
        # Child servers own their listening sockets; an unreaped or running child is a leak.
        problems.append(f"{len(leaked_kids)} child process(es) not terminated and reaped")
    if leaked_threads:
        problems.append(f"non-daemon threads left running: {leaked_threads}")
    if leaked_socks:
        problems.append(f"{len(leaked_socks)} listening socket(s) left open")
    if problems:
        pytest.fail(f"[S1-1] resource leak after {request.module.__name__}: " + "; ".join(problems), pytrace=False)
