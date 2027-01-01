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
import math
import os
import stat
import types
from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
PLUGIN_ENTRY = 'create_backend'


class BackendError(Exception):
    """A backend refused, failed, or could not be loaded. Callers fail closed."""


class BoardBackend(ABC):
    """What a private adapter must implement. The host decides policy; the adapter only moves values.

    Future real adapters must acquire the reviewed exclusive device resource before I/O;
    construction must not actuate, and partial construction must release every resource.
    Reads must complete within a separately reviewed finite transport deadline, return a
    fresh integer millivolt observation (or None/error), and never return cached data as
    fresh. Close must release the resource even on failure. These are obligations of the
    trusted private adapter, not guarantees established by the in-process fake.
    """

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
    """SimOutput-compatible actuator sink (``set``/``zero``/``duty``/``head``) over a backend, with host-side gating.

    Every rejected or failed actuator command (wheels OR head, valid or malformed) makes a best-effort zero and then
    raises ``BackendError``; the caller never sees a success indication for it. If that zero could not be confirmed,
    the sink is ``faulted``: it refuses every further non-zero command until a ``zero()`` succeeds, and the error carries
    ``zero_confirmed = False`` so the caller must latch a fault (E-stop)."""

    def __init__(self, backend: BoardBackend, telemetry_only: bool = False):
        if not isinstance(backend, BoardBackend):
            raise BackendError('E_BACKEND: not a BoardBackend')
        self._backend = backend
        self._telemetry_only = bool(telemetry_only)
        self.duty: Tuple[float, ...] = ZERO
        self.head = (0.0, 0.0)
        self.faulted = False
        self.log: List[Tuple[int, Tuple[float, ...], str]] = []

    def _fail(self, message: str, cause: Optional[BaseException] = None) -> None:
        confirmed = self._safe_zero()
        err = BackendError(message if confirmed else message + ' (zero NOT confirmed)')
        err.zero_confirmed = confirmed
        if cause is not None:
            raise err from cause
        raise err

    def _safe_zero(self) -> bool:
        try:
            self._backend.write_duty(ZERO)
        except Exception:
            self.duty = ZERO                       # what we commanded; what the hardware did is unknown
            self.faulted = True
            return False
        self.duty = ZERO
        self.faulted = False
        return True

    def set(self, t_ms: int, duty, tag: str) -> None:
        try:
            vec = tuple(duty)
            invalid = (len(vec) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1.0 for v in vec))
        except Exception:
            vec, invalid = ZERO, True
        if invalid:
            self._fail('E_BACKEND: invalid duty vector')
        if any(v != 0 for v in vec):
            if self.faulted:
                self._fail('E_BACKEND: sink is faulted (zero unconfirmed)')
            if self._telemetry_only:
                self._fail('E_TELEMETRY_ONLY: non-zero output rejected')
        try:
            self._backend.write_duty(vec)
        except Exception as exc:
            self._fail('E_BACKEND: write failed', exc)
        self.duty = vec
        self.log.append((t_ms, vec, tag))

    def zero(self, t_ms: int, tag: str) -> None:
        if not self._safe_zero():
            err = BackendError('E_BACKEND: zero write failed (zero NOT confirmed)')
            err.zero_confirmed = False
            raise err
        self.log.append((t_ms, ZERO, tag))

    def set_head(self, pan_deg: float, tilt_deg: float) -> None:
        if self._telemetry_only:
            self._fail('E_TELEMETRY_ONLY: servo output rejected')
        if self.faulted:
            self._fail('E_BACKEND: sink is faulted (zero unconfirmed)')
        try:
            invalid = any(type(v) not in (int, float) or not math.isfinite(v) for v in (pan_deg, tilt_deg))
        except (OverflowError, ValueError, TypeError):
            invalid = True
        if invalid:
            self._fail('E_BACKEND: invalid head command')
        try:
            self._backend.write_head(pan_deg, tilt_deg)
        except Exception as exc:
            self._fail('E_BACKEND: head write failed', exc)
        self.head = (pan_deg, tilt_deg)

    def close(self) -> None:
        try:
            if not self._safe_zero():
                err = BackendError('E_BACKEND: zero on close NOT confirmed')
                err.zero_confirmed = False
                raise err
        finally:
            self._backend.close()


def check_private_ancestors(path: str, owners: Optional[Tuple[int, ...]] = None) -> None:
    """Every ancestor must be owned by root or the running user (or exactly ``owners`` when given) and not writable by group/other (a root-owned sticky
    directory such as a shared temp dir is accepted: others cannot rename or remove our entries inside it)."""
    allowed = (0, os.geteuid()) if owners is None else owners
    cur = os.path.dirname(path)
    while True:
        st = os.lstat(cur)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise BackendError('E_PLUGIN: an ancestor directory is not a plain directory')
        if st.st_uid not in allowed:
            raise BackendError('E_PLUGIN: an ancestor directory has an untrusted owner')
        if st.st_mode & 0o022 and not (st.st_mode & stat.S_ISVTX and st.st_uid == 0):
            raise BackendError('E_PLUGIN: an ancestor directory is writable by group or others')
        parent = os.path.dirname(cur)
        if parent == cur:
            return
        cur = parent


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


def open_regular(path: str, flags: int = os.O_RDONLY) -> int:
    """Open a regular file, for reading by default, without ever opening anything else. The entry is pinned first with ``O_PATH``, which
    runs no device or FIFO open; the type check and the content open then use that same object, whatever the path becomes."""
    pin = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(pin).st_mode):
            raise OSError('not a regular file')
        try:
            return os.open('/proc/self/fd/%d' % pin, flags | os.O_CLOEXEC)
        except FileNotFoundError:
            raise OSError('cannot reopen the pinned file') from None      # it exists: callers must not read this as "absent"
    finally:
        os.close(pin)


def create_or_open_regular(path: str, flags: int) -> int:
    """Create the file exclusively (0600), or open the regular file that is already there. Never truncates."""
    try:
        return os.open(path, flags | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        return open_regular(path, flags)


def _read_validated_source(real: str) -> bytes:
    """Open the plugin once (no symlink), validate THAT descriptor, and return exactly those bytes. The executed code is
    the validated content: no bytecode cache, no second path lookup."""
    fd = open_regular(real)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077 or st.st_nlink != 1:
            raise BackendError('E_PLUGIN: plugin file is not a private regular file')
        with os.fdopen(fd, 'rb', closefd=False) as fh:
            return fh.read(1_000_001)
    finally:
        os.close(fd)


def read_private_plugin(path: str) -> bytes:
    """Return the exact bytes of a private adapter after every location check. Executes nothing."""
    if not isinstance(path, str) or not os.path.isabs(path) or not path.endswith('.py'):
        raise BackendError('E_PLUGIN: an absolute path to a .py file is required')
    try:
        real = os.path.realpath(path)
        if real != os.path.abspath(path):
            raise BackendError('E_PLUGIN: the path must not traverse symlinks')
        if os.path.commonpath([real, REPO_ROOT]) == REPO_ROOT:
            raise BackendError('E_PLUGIN: the private adapter must live outside the repository')
        check_private_ancestors(real)
        _private(os.path.dirname(real), 'plugin directory', True)
        _private(real, 'plugin file', False)
        source = _read_validated_source(real)
    except OSError as exc:
        raise BackendError('E_PLUGIN: plugin location unavailable') from exc
    if len(source) > 1_000_000:
        raise BackendError('E_PLUGIN: plugin file is too large')
    return source

def load_private_backend(path: str, *, mode: str, enabled: bool) -> BoardBackend:
    """Load the private adapter. Refuses outside BENCH, without the explicit flag, or from an unsafe location.

    The plugin is trusted owner code (it can import anything); what is enforced is that the code executed is the exact
    content of a private file in a private directory under trusted ancestors. Nothing is executed before every check."""
    if mode != 'BENCH':
        raise BackendError('E_MODE: the private backend is BENCH only')
    if enabled is not True:
        raise BackendError('E_PLUGIN: the private backend is not enabled')
    source = read_private_plugin(path)
    module = types.ModuleType('jarvis_private_backend')
    module.__file__ = path
    try:
        exec(compile(source, path, 'exec'), module.__dict__)
        backend = getattr(module, PLUGIN_ENTRY)()
    except Exception as exc:
        raise BackendError('E_PLUGIN: the plugin failed to initialize') from exc
    if not isinstance(backend, BoardBackend):
        raise BackendError('E_PLUGIN: the plugin entry did not return a BoardBackend')
    return backend
