"""E4.6 (L1 part): the BENCH-only private-backend plugin interface, its loader and a fake adapter.

Approved scope (owner decision P11/D-A, 2026-12-29): an interim backend for BENCH sessions (wheels lifted) on owner
devices, installed privately and never distributed. This repository holds ONLY the interface, the loader and a fake
adapter. The adapter that talks to real hardware lives in private storage outside the repository and is not written here.
Nothing in this module opens a device, and nothing here authorizes robot access, L2 or actuation (ADR-0012).

Safety properties enforced here, in the host, so a plugin cannot weaken them:
  * the loader refuses unless mode is BENCH, the explicit enable flag is set, and the plugin file and directory are
    private (owned by the user, no group/other access, no symlinks, outside the repository checkout);
  * ``BackendOutput`` validates every command (finite, |duty| <= 1), rejects any non-zero output in telemetry-only
    mode (P32), and on any plugin failure makes a best-effort zero and raises so the caller latches a fault.
"""
import importlib.util
import math
import os
import stat
from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
PLUGIN_ENTRY = 'create_backend'


class BackendError(Exception):
    """A backend refused, failed, or could not be loaded. Callers fail closed."""


class BoardBackend(ABC):
    """What a private adapter must implement. The host decides policy; the adapter only moves values."""

    @abstractmethod
    def write_duty(self, duty: Tuple[float, float, float, float]) -> None: ...

    @abstractmethod
    def write_head(self, pan_deg: float, tilt_deg: float) -> None: ...

    @abstractmethod
    def read_battery_mv(self) -> Optional[int]: ...

    @abstractmethod
    def close(self) -> None: ...


class FakeBackend(BoardBackend):
    """Records every call; failure injection for tests. It touches nothing outside the process."""

    def __init__(self):
        self.duty_log: List[Tuple[float, ...]] = []
        self.head_log: List[Tuple[float, float]] = []
        self.battery_mv: Optional[int] = 7400
        self.fail_next_duty = False
        self.closed = False

    def write_duty(self, duty):
        if self.fail_next_duty:
            self.fail_next_duty = False
            raise OSError('injected write failure')
        self.duty_log.append(tuple(duty))

    def write_head(self, pan_deg, tilt_deg):
        self.head_log.append((pan_deg, tilt_deg))

    def read_battery_mv(self):
        return self.battery_mv

    def close(self):
        self.closed = True


ZERO = (0.0, 0.0, 0.0, 0.0)


class BackendOutput:
    """SimOutput-compatible actuator sink (``set``/``zero``/``duty``/``head``) over a backend, with host-side gating."""

    def __init__(self, backend: BoardBackend, telemetry_only: bool = False):
        if not isinstance(backend, BoardBackend):
            raise BackendError('E_BACKEND: not a BoardBackend')
        self._backend = backend
        self._telemetry_only = bool(telemetry_only)
        self.duty: Tuple[float, ...] = ZERO
        self.head = (0.0, 0.0)
        self.log: List[Tuple[int, Tuple[float, ...], str]] = []

    def set(self, t_ms: int, duty, tag: str) -> None:
        vec = tuple(duty)
        if len(vec) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1.0 for v in vec):
            self._safe_zero(t_ms, 'reject_invalid')
            raise BackendError('E_BACKEND: invalid duty vector')
        if self._telemetry_only and any(v != 0 for v in vec):
            self._safe_zero(t_ms, 'reject_telemetry_only')
            raise BackendError('E_TELEMETRY_ONLY: non-zero output rejected')
        try:
            self._backend.write_duty(vec)
        except Exception as exc:
            self._safe_zero(t_ms, 'write_failed')
            raise BackendError('E_BACKEND: write failed') from exc
        self.duty = vec
        self.log.append((t_ms, vec, tag))

    def zero(self, t_ms: int, tag: str) -> None:
        try:
            self._backend.write_duty(ZERO)
        except Exception as exc:
            self.duty = ZERO                       # the commanded value is zero; the caller must latch a fault
            raise BackendError('E_BACKEND: zero write failed') from exc
        self.duty = ZERO
        self.log.append((t_ms, ZERO, tag))

    def set_head(self, pan_deg: float, tilt_deg: float) -> None:
        if self._telemetry_only:
            raise BackendError('E_TELEMETRY_ONLY: servo output rejected')
        vals = (pan_deg, tilt_deg)
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in vals):
            raise BackendError('E_BACKEND: invalid head command')
        try:
            self._backend.write_head(pan_deg, tilt_deg)
        except Exception as exc:
            raise BackendError('E_BACKEND: head write failed') from exc
        self.head = (pan_deg, tilt_deg)

    def _safe_zero(self, t_ms: int, tag: str) -> None:
        try:
            self._backend.write_duty(ZERO)
        except Exception:
            pass
        self.duty = ZERO

    def close(self) -> None:
        try:
            self._backend.write_duty(ZERO)
        finally:
            self._backend.close()


def _private(path: str, what: str, want_dir: bool) -> os.stat_result:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise BackendError(f'E_PLUGIN: {what} must not be a symlink')
    if want_dir != stat.S_ISDIR(st.st_mode) or (not want_dir and not stat.S_ISREG(st.st_mode)):
        raise BackendError(f'E_PLUGIN: {what} has the wrong type')
    if st.st_uid != os.geteuid():
        raise BackendError(f'E_PLUGIN: {what} is not owned by the running user')
    if st.st_mode & 0o077:
        raise BackendError(f'E_PLUGIN: {what} must have no group or other access')
    return st


def load_private_backend(path: str, *, mode: str, enabled: bool) -> BoardBackend:
    """Load the private adapter. Refuses outside BENCH, without the explicit flag, or from an unsafe location."""
    if mode != 'BENCH':
        raise BackendError('E_MODE: the private backend is BENCH only')
    if enabled is not True:
        raise BackendError('E_PLUGIN: the private backend is not enabled')
    if not isinstance(path, str) or not os.path.isabs(path) or not path.endswith('.py'):
        raise BackendError('E_PLUGIN: an absolute path to a .py file is required')
    try:
        real = os.path.realpath(path)
        if real != os.path.abspath(path):
            raise BackendError('E_PLUGIN: the path must not traverse symlinks')
        if os.path.commonpath([real, REPO_ROOT]) == REPO_ROOT:
            raise BackendError('E_PLUGIN: the private adapter must live outside the repository')
        _private(os.path.dirname(real), 'plugin directory', True)
        _private(real, 'plugin file', False)
    except OSError as exc:
        raise BackendError('E_PLUGIN: plugin location unavailable') from exc
    spec = importlib.util.spec_from_file_location('jarvis_private_backend', real)
    if spec is None or spec.loader is None:
        raise BackendError('E_PLUGIN: cannot load the plugin')
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        backend = getattr(module, PLUGIN_ENTRY)()
    except Exception as exc:
        raise BackendError('E_PLUGIN: the plugin failed to initialize') from exc
    if not isinstance(backend, BoardBackend):
        raise BackendError('E_PLUGIN: the plugin entry did not return a BoardBackend')
    return backend
