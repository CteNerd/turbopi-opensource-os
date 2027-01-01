"""E4.4: OS-enforced exclusivity primitives for ``jarvis-board`` (ADR-0004). L1: no device is opened by the sim daemon.

* ``InstanceLock``: a second daemon refuses to start, and never unlinks a live instance's socket.
* ``check_socket_dir`` / bind helpers: the socket directory must be owned by the daemon and closed to "other"; the
  socket is created 0600/0660 under a restrictive umask (no window where it is wider).
* ``peer_uid``: kernel-reported credentials of a Unix-socket peer, so only allow-listed users get a connection even
  if the path permissions are loosened by mistake. Fail-closed where the platform cannot report them.
* ``acquire_device``: exclusive open of a serial-like device node (``TIOCEXCL`` + ``flock``), refused when held. The
  future hardware backend (E4.6/E4.7) must open the board only through it. Tests use a pty and temp files.
"""
import errno
import fcntl
import os
import socket
import stat
import struct
import sys
from typing import Callable, Optional, Set

from board.backend import create_or_open_regular

try:
    import termios
except ImportError:                                    # pragma: no cover
    termios = None

ALLOWED_SOCKET_MODES = (0o600, 0o660)


class ExclusivityError(Exception):
    pass


class BoardBusy(ExclusivityError):
    """Another ``jarvis-board`` instance holds the lock."""


class DeviceBusy(ExclusivityError):
    """The device node is already open exclusively elsewhere."""


class InsecureSocketDir(ExclusivityError):
    pass


class InstanceLock:
    """flock on ``<socket>.lock``. Held for the life of the process; released by the OS on any exit, including a crash."""

    def __init__(self, lock_path: str):
        self.path = lock_path
        self._fd: Optional[int] = None

    def acquire(self) -> None:
        try:
            fd = create_or_open_regular(self.path, os.O_RDWR)
        except OSError as exc:
            raise ExclusivityError('instance lock is unavailable or not a regular file') from exc
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid()
                    or stat.S_IMODE(st.st_mode) != 0o600 or st.st_nlink != 1):
                raise ExclusivityError('instance lock must be a private, single-link regular file')
        except BaseException:
            os.close(fd)
            raise
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise BoardBusy(f'another jarvis-board instance holds {self.path}') from None
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f'{os.getpid()}\n'.encode())
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)                          # closing drops the flock
            self._fd = None


def remove_stale_socket(path: str) -> None:
    """Called only while holding the instance locks. Removes a leftover Unix socket that nothing answers on; refuses to
    touch anything else (a regular file, a directory, a symlink, or a socket someone is listening on)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.geteuid():
        raise ExclusivityError(f'{path} exists and is not a stale socket owned by this user; refusing to remove it')
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        probe.connect(path)
    except (ConnectionRefusedError, FileNotFoundError):
        os.unlink(path)                                  # nobody is listening: stale
        return
    except OSError as exc:
        raise ExclusivityError(f'cannot confirm {path} is stale: {exc}') from exc
    finally:
        probe.close()
    raise BoardBusy(f'{path} has a live listener')


def check_socket_dir(path: str, uid: Optional[int] = None) -> None:
    """The directory holding the socket: a real directory, owned by the daemon, no access for "other"."""
    d = os.path.dirname(os.path.abspath(path))
    st = os.lstat(d)
    uid = os.geteuid() if uid is None else uid
    if not stat.S_ISDIR(st.st_mode):
        raise InsecureSocketDir(f'{d} is not a directory (symlinks are refused)')
    if st.st_uid != uid:
        raise InsecureSocketDir(f'{d} is not owned by the daemon user')
    if st.st_mode & stat.S_IRWXO:
        raise InsecureSocketDir(f'{d} is accessible to other users (mode {stat.S_IMODE(st.st_mode):04o})')


def bind_unix_socket(listener: socket.socket, path: str, mode: int = 0o600, *,
                     on_bound: Optional[Callable[[], None]] = None) -> None:
    """Bind with a umask that makes the socket exactly ``mode`` from creation (no chmod-after-bind window)."""
    if mode not in ALLOWED_SOCKET_MODES:
        raise ValueError(f'socket mode must be one of {[oct(m) for m in ALLOWED_SOCKET_MODES]}')
    old = os.umask(0o777 & ~mode)
    try:
        listener.bind(path)
    finally:
        os.umask(old)
    if on_bound is not None:
        on_bound()  # record ownership before any post-bind permission check can fail
    if stat.S_IMODE(os.stat(path).st_mode) != mode:      # umask cannot add bits it does not have
        os.chmod(path, mode)


def peer_uid(sock: socket.socket) -> Optional[int]:
    """Kernel-attested uid of the peer of a connected Unix socket, or None where the platform cannot say."""
    try:
        if sys.platform.startswith('linux'):
            creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
            return struct.unpack('3i', creds)[1]
        if sys.platform == 'darwin':
            LOCAL_PEERCRED = 0x001
            xucred = sock.getsockopt(0, LOCAL_PEERCRED, 76)             # struct xucred: u32 version, u32 uid, ...
            return struct.unpack('II', xucred[:8])[1]
    except (OSError, struct.error):
        return None
    return None


def peer_allowed(sock: socket.socket, allowed: Set[int]) -> bool:
    uid = peer_uid(sock)
    return uid is not None and uid in allowed             # unknown credentials are refused


def acquire_device(path: str, *, _test_double: bool = False) -> int:
    """Exclusive open of the board's device node, fail closed. The node must be a CHARACTER device that is a tty, owned by
    the caller with mode exactly 0600 (ADR-0004: udev sets this), and both exclusion mechanisms must work: ``TIOCEXCL``
    (later non-root opens get EBUSY) and ``flock``. Returns the fd; the caller owns it. Raises ``DeviceBusy`` if held.

    ``_test_double=True`` (tests only) lets a regular file stand in for the node and skips TIOCEXCL; the hardware backend
    must never pass it. No physical device is claimed by any test.
    """
    try:
        # Non-blocking open: a serial line waiting for carrier must not hang startup. Blocking mode is restored on success.
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.EBUSY:                       # an exclusive (TIOCEXCL) holder already has it
            raise DeviceBusy(f'{path} is held exclusively by another process') from None
        raise ExclusivityError(f'cannot open {path}: {exc.strerror}') from exc
    excl = False
    try:
        st = os.fstat(fd)
        if not _test_double:
            if not stat.S_ISCHR(st.st_mode):
                raise ExclusivityError(f'{path} is not a character device')
            if not os.isatty(fd) or termios is None:
                raise ExclusivityError(f'{path} is not a tty or TIOCEXCL is unavailable on this platform')
        elif not (stat.S_ISREG(st.st_mode) or stat.S_ISCHR(st.st_mode)):
            raise ExclusivityError(f'{path} is not a file or device')
        if st.st_uid != os.geteuid():
            raise ExclusivityError(f'{path} is not owned by the daemon user')
        if stat.S_IMODE(st.st_mode) != 0o600:
            raise ExclusivityError(f'{path} must be mode 0600 (is {stat.S_IMODE(st.st_mode):04o}); the udev rule sets it')
        # ORDER MATTERS. TIOCEXCL is per-tty state, not per-fd: a claimant that lost the race must never touch it, or it would
        # clear the current owner's exclusion. So the advisory lock is taken FIRST; only the winner changes tty exclusivity.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):   # another holder: leave everything of theirs intact
                raise DeviceBusy(f'{path} is held by another process') from None
            raise ExclusivityError(f'flock failed on {path}: {exc}') from exc
        if not _test_double:
            try:
                fcntl.ioctl(fd, termios.TIOCEXCL)          # later non-root opens fail with EBUSY
                excl = True                                # set by us, so only we may clear it on a later failure
            except OSError as exc:
                raise ExclusivityError(f'TIOCEXCL failed: {exc}') from exc
        os.set_blocking(fd, True)
        return fd
    except BaseException:
        if excl:
            try:
                fcntl.ioctl(fd, termios.TIOCNXCL)           # a failed acquisition leaves nothing held
            except OSError:
                pass
        os.close(fd)
        raise
