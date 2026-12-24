"""E4.4: OS-enforced exclusivity primitives for ``jarvis-board`` (ADR-0004). L1: no device is opened by the sim daemon.

* ``InstanceLock``: a second daemon refuses to start, and never unlinks a live instance's socket.
* ``check_socket_dir`` / bind helpers: the socket directory must be owned by the daemon and closed to "other"; the
  socket is created 0600/0660 under a restrictive umask (no window where it is wider).
* ``peer_uid``: kernel-reported credentials of a Unix-socket peer, so only allow-listed users get a connection even
  if the path permissions are loosened by mistake. Fail-closed where the platform cannot report them.
* ``acquire_device``: exclusive open of a serial-like device node (``TIOCEXCL`` + ``flock``), refused when held. The
  future hardware backend (E4.6/E4.7) must open the board only through it. Tests use a pty and temp files.
"""
import fcntl
import os
import socket
import stat
import struct
import sys
from typing import Optional, Set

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

    def __init__(self, socket_path: str):
        self.path = socket_path + '.lock'
        self._fd: Optional[int] = None

    def acquire(self) -> None:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise BoardBusy(f'another jarvis-board instance holds {self.path}') from None
        os.ftruncate(fd, 0)
        os.write(fd, f'{os.getpid()}\n'.encode())
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)                          # closing drops the flock
            self._fd = None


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


def bind_unix_socket(listener: socket.socket, path: str, mode: int = 0o600) -> None:
    """Bind with a umask that makes the socket exactly ``mode`` from creation (no chmod-after-bind window)."""
    if mode not in ALLOWED_SOCKET_MODES:
        raise ValueError(f'socket mode must be one of {[oct(m) for m in ALLOWED_SOCKET_MODES]}')
    old = os.umask(0o777 & ~mode)
    try:
        listener.bind(path)
    finally:
        os.umask(old)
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


def acquire_device(path: str) -> int:
    """Exclusive open of a device node. Returns the fd; the caller owns it. Raises ``DeviceBusy`` if held."""
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if st.st_mode & stat.S_IRWXO:
            raise ExclusivityError(f'{path} is accessible to other users; the udev rule must set it 0600')
        if os.isatty(fd) and termios is not None:
            try:
                fcntl.ioctl(fd, termios.TIOCEXCL)          # later non-root opens fail with EBUSY
            except OSError as exc:
                raise ExclusivityError(f'TIOCEXCL failed: {exc}') from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DeviceBusy(f'{path} is held by another process') from None
        return fd
    except BaseException:
        os.close(fd)
        raise
