"""Bounded, killable host for the private adapter in a telemetry-only session (E4.6, P32).

An in-process adapter that hangs would hold the core lock for ever, and with it the E-stop. Here every operation has a finite
deadline. Missing one, a malformed reply or a dead process is terminal: the adapter process group is killed, the backend is
``lost``, and every later call fails at once, so the core latches ``BACKEND_ZERO_UNCONFIRMED``. Nothing is retried.

What this does NOT prove: that hardware output is zero after a failure. Only the physical cutoff establishes that.
"""
import json
import math
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, Optional

from board.backend import ZERO, BackendError, BoardBackend

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'adapter_worker.py')
#: The adapter inherits no configuration, credentials or import path from the daemon.
CHILD_ENV: Dict[str, str] = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
REAP_TIMEOUT_S = 1.0
MAX_REPLY = 512


#: How long a wait may go without rereading the clock: bounds what a resumed adapter can still do after a suspend.
WAIT_SLICE_S = 0.05


def _now() -> float:
    """The authorization's clock. CLOCK_MONOTONIC stops during suspend, so a deadline on it could outlive the session."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class ProcessBackend(BoardBackend):
    def __init__(self, source: bytes, device_fd: int, *, io_deadline_ms: int, init_deadline_ms: int,
                 expires_s: float = math.inf):
        """``expires_s``: absolute ``CLOCK_BOOTTIME`` end of the authorization. Only zero and close may run past it."""
        for value in (io_deadline_ms, init_deadline_ms):
            if type(value) is not int or value < 1:
                raise BackendError('E_BACKEND: finite positive deadlines are required')
        self.lost = False
        self._closed = False
        self._ident = 0
        self._io_s = io_deadline_ms / 1000.0
        self._expires_s = expires_s
        self._sock, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            with tempfile.TemporaryFile() as src:              # a file, not a pipe: a stuck child can never block this write
                src.write(source)
                src.seek(0)
                if _now() >= expires_s:                        # the disk work before this point may have been slow
                    raise BackendError('E_BACKEND: the authorization ended before the adapter could start')
                self._proc = subprocess.Popen(
                    [sys.executable, '-P', '-s', '-B', WORKER, str(child.fileno()), str(device_fd), str(io_deadline_ms),
                     repr(float(expires_s))],
                    stdin=src, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd='/', env=dict(CHILD_ENV),
                    pass_fds=(child.fileno(), device_fd), start_new_session=True)
        except BackendError:
            self._sock.close()
            raise
        except OSError as exc:
            self._sock.close()
            raise BackendError('E_BACKEND: adapter process could not start') from exc
        finally:
            child.close()
        try:
            reply = self._receive(0, min(_now() + init_deadline_ms / 1000.0, expires_s))
            if not reply['ok']:
                raise BackendError('E_BACKEND: adapter initialization failed (%s)' % reply['err'])
        except BaseException:
            self._abandon()
            raise

    # ------------------------------------------------------------------ process
    def _abandon(self) -> None:
        """Kill the whole adapter group and reap it in bounded time. If the kernel cannot end it yet, the child's own copy of
        the locked descriptor keeps the device claimed, so no second owner can start."""
        self.lost = True
        if self._proc.returncode is None:
            try:
                os.killpg(self._proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                self._proc.wait(REAP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                pass
        self._sock.close()

    def _receive(self, ident: int, deadline: float) -> Dict[str, Any]:
        data = None
        while data is None:
            left = deadline - _now()
            if left <= 0:
                raise BackendError('E_BACKEND: adapter deadline exceeded')
            self._sock.settimeout(min(left, WAIT_SLICE_S))
            try:
                data = self._sock.recv(MAX_REPLY)
            except socket.timeout:
                continue
            except OSError:
                raise BackendError('E_BACKEND: adapter process failed') from None
        if _now() > deadline:                                   # it arrived, but only after a suspend outlasted the deadline
            raise BackendError('E_BACKEND: adapter deadline exceeded')
        try:
            reply = json.loads(data)
        except ValueError:
            raise BackendError('E_BACKEND: adapter process failed') from None
        if (not isinstance(reply, dict) or type(reply.get('id')) is not int or reply['id'] != ident
                or type(reply.get('ok')) is not bool or (not reply['ok'] and not isinstance(reply.get('err'), str))):
            raise BackendError('E_BACKEND: adapter protocol violation')
        return reply

    def _call(self, op: str) -> Dict[str, Any]:
        if self.lost or self._closed:
            raise BackendError('E_BACKEND: adapter process is gone')
        deadline = _now() + self._io_s
        if op == 'read' and deadline > self._expires_s:         # nothing was sent, so the adapter stays usable for zero and close
            raise BackendError('E_BACKEND: the authorization ends before this read could')
        self._ident += 1
        try:
            self._sock.settimeout(self._io_s)
            try:
                self._sock.send(json.dumps({'id': self._ident, 'op': op}).encode())
            except OSError:
                raise BackendError('E_BACKEND: adapter process failed') from None
            reply = self._receive(self._ident, deadline)
        except BaseException:
            self._abandon()                                     # a late reply must never answer a later request
            raise
        if not reply['ok']:
            raise BackendError('E_BACKEND: adapter reported %s' % reply['err'][:64])
        return reply

    # ------------------------------------------------------------------ BoardBackend
    def write_duty(self, duty) -> None:
        if tuple(duty) != ZERO:
            raise BackendError('E_TELEMETRY_ONLY: the adapter process accepts zero only')
        self._call('zero')

    def write_head(self, pan_deg: float, tilt_deg: float) -> None:
        raise BackendError('E_TELEMETRY_ONLY: the adapter process has no servo operation')

    def read_battery_mv(self) -> Optional[int]:
        mv = self._call('read').get('mv')
        if mv is not None and type(mv) is not int:
            self._abandon()
            raise BackendError('E_BACKEND: adapter protocol violation')
        return mv

    def close(self) -> None:
        if self._closed or self.lost:
            return
        try:
            self._call('close')
            self._proc.wait(self._io_s)
        except BaseException as exc:
            self._abandon()
            if isinstance(exc, subprocess.TimeoutExpired):
                raise BackendError('E_BACKEND: adapter did not exit after close') from None
            raise
        finally:
            self._closed = True
        self._sock.close()
