"""jarvis-board client (E4.3): the only way ``jarvis-api`` reaches motion hardware (ADR-0004).

Speaks the S1-5 wire contract v1 over the board's Unix socket: one control session, strictly increasing
``seq``, signed single-use arm grants. Stdlib only. No hardware path exists here; the daemon owns it.

Fail-closed rules: any transport error or timeout drops the session (the board then zeroes output and
DISARMS), forgets the arm epoch, and never reconnects into an armed state. A new session must arm again.
"""
import contextlib
import json
import logging
import os
import re
import secrets
import socket
import stat
import threading
import time
from typing import Any, Dict, Optional

from board.contract import FAKE_BENCH_BOARD_ID, grant_mac
from config.evidence import parse_evidence_ids
from config.schema import EVIDENCE_REQUIRED_MODES, LEASE_MAX_MS, MODES

logger = logging.getLogger(__name__)

MAX_LINE_BYTES = 65536
MIN_KEY_BYTES = 32


class BoardLinkError(Exception):
    """The transport failed (connect, send, timeout, EOF, framing). The session is dropped."""


class BoardRejected(Exception):
    """The board answered ``ok: false``. ``code`` is one of the closed v1 error codes."""

    def __init__(self, code: str, message: str):
        super().__init__(f'{code}: {message}')
        self.code = code
        self.message = message


class BoardPolicyMismatch(BoardRejected):
    """The board's ``hello`` disagrees with the API's own configuration (E4.3 negotiation).

    The session is dropped before any arm or drive; the HAL factory refuses to start.
    """

    def __init__(self, problems):
        super().__init__('E_MODE', 'board policy mismatch: ' + '; '.join(problems))
        self.problems = list(problems)


def expectation_problems(expected: Any) -> list:
    """A usable expectation names the mode, the evidence policy (a list of valid ids) and the compiled lease ceiling."""
    if not isinstance(expected, dict) or not expected:
        return ['no policy expectation configured']
    problems = []
    if expected.get('mode') not in MODES:
        problems.append('expectation lacks a valid mode')
    ids = expected.get('evidence_ids')
    if not isinstance(ids, (list, tuple)):
        problems.append('expectation lacks an evidence id list')
    else:
        try:
            parsed = parse_evidence_ids(','.join(ids) if all(isinstance(i, str) for i in ids) else 5)
            if parsed != list(ids):
                raise ValueError('evidence list entries must be canonical individual ids')
            if expected.get('mode') in tuple(EVIDENCE_REQUIRED_MODES) and not parsed:
                raise ValueError('operational modes require evidence ids')
        except ValueError:
            problems.append('expectation evidence ids are malformed')
    ceiling = expected.get('lease_ceiling_ms')
    if type(ceiling) is not int or not 1 <= ceiling <= LEASE_MAX_MS:
        problems.append('expectation lacks a valid lease ceiling')
    return problems


def check_hello(result: Any, expected: Optional[Dict[str, Any]]) -> list:
    """Return mismatches between a ``hello`` result and what this client was configured to expect.

    ``expected`` keys: ``mode`` (the API's JARVIS_MODE), ``evidence_ids`` (the API's configured
    ids; compared as sets and only outside SIM), ``lease_ceiling_ms`` (the compiled lease ceiling).
    Mismatch messages name keys and rule names, never configuration values.
    """
    bad = expectation_problems(expected)
    if bad:
        return bad                                        # #146: negotiation is mandatory and the expectation complete
    if not isinstance(result, dict):
        return ['hello result is not an object']
    problems = []
    if result.get('board_id') == FAKE_BENCH_BOARD_ID:
        problems.append('synthetic BENCH fixture cannot be used by a board client')
    if type(result.get('proto')) is not int or result.get('proto') != 1:
        problems.append('proto is not 1')
    mode, backend = result.get('mode'), result.get('backend')
    if mode != expected.get('mode'):
        problems.append('mode differs from the API configuration')
    if backend not in ('sim', 'vendor-private', 'native') or (mode == 'SIM') != (backend == 'sim'):
        problems.append('mode and backend violate the capability rule (SIM iff sim)')
    if backend == 'vendor-private' and mode != 'BENCH':
        problems.append('private backend is BENCH only')
    limits = result.get('limits')
    lease = limits.get('lease_max_ms') if isinstance(limits, dict) else None
    ceiling = expected.get('lease_ceiling_ms')
    if type(lease) is not int or lease < 1 or (ceiling is not None and lease > ceiling):
        problems.append('lease_max_ms is missing or outside 1..compiled ceiling')
    if expected.get('mode') != 'SIM':
        board_ids = result.get('evidence_ids')
        try:
            if (not isinstance(board_ids, list) or len(board_ids) > 32
                    or not all(isinstance(i, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', i) for i in board_ids)):
                raise ValueError('evidence ids must comply with the v1 HELLO wire schema')
            parsed = parse_evidence_ids(','.join(board_ids))
            if parsed != board_ids or set(parsed) != set(expected['evidence_ids']):
                raise ValueError('evidence ids do not match')
        except ValueError:
            problems.append('evidence_ids differ from the API configuration or are malformed')
    return problems


def load_grant_key(path: str) -> bytes:
    """Read the shared grant key (hex, >= 32 bytes) from an owner-only file."""
    st = os.stat(path)
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ValueError('E_CONFIG: grant key file must not be accessible to group or others')
    key = bytes.fromhex(open(path, 'r', encoding='ascii').read().strip())
    if len(key) < MIN_KEY_BYTES:
        raise ValueError('E_CONFIG: grant key must be at least 32 bytes')
    return key


class BoardReadAbandoned(BoardLinkError):
    """An interruptible telemetry read was abandoned so a safety command could take the link. The session is NOT dropped:
    the late reply is discarded by sequence number."""


class BoardClient:
    def __init__(self, socket_path: str, grant_key: bytes, *, operator: str = 'operator',
                 client_name: str = 'jarvis-api', timeout_s: float = 1.0, grant_ttl_ms: int = 2000,
                 clock=time.monotonic, expected: Optional[Dict[str, Any]] = None,
                 allow_unchecked: bool = False):
        if expected and not allow_unchecked:
            bad = expectation_problems(expected)
            if bad:
                raise ValueError('E_CONFIG: ' + '; '.join(bad))
        self.expected = expected
        self.allow_unchecked = allow_unchecked
        self.socket_path = socket_path
        self._key = grant_key
        self.operator = operator
        self.client_name = client_name
        self.timeout_s = timeout_s
        self.grant_ttl_ms = grant_ttl_ms
        self._clock = clock
        self._lock = threading.RLock()
        self._interrupt = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._buf = b''
        self._seq = 1
        self.sid: Optional[str] = None
        self.backend: Optional[str] = None
        self.limits: Dict[str, Any] = {}
        self.arm_epoch: Optional[int] = None

    # ------------------------------------------------------------------ session
    @property
    def connected(self) -> bool:
        return self._sock is not None

    def connect(self) -> None:
        with self._lock:
            if self._sock is None:
                self._connect_locked()

    def close(self) -> None:
        with self._lock:
            self._drop_locked()

    def _drop_locked(self) -> None:
        sock, self._sock = self._sock, None
        self._buf = b''
        self.sid = None
        self.arm_epoch = None          # no auto-resume: a new session must arm explicitly
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _connect_locked(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout_s)
        try:
            sock.connect(self.socket_path)
        except OSError as exc:
            sock.close()
            raise BoardLinkError(f'E_LINK: cannot connect to board: {exc}') from exc
        self._sock, self._buf, self._seq, self.sid, self.arm_epoch = sock, b'', 1, None, None
        try:
            resp = self._roundtrip_locked({'v': 1, 'seq': 1, 'op': 'hello', 'client': self.client_name,
                                           'proto': [1], 'role': 'control'})
        except Exception:
            self._drop_locked()
            raise
        if not resp.get('ok'):
            self._drop_locked()
            err = resp.get('error', {})
            raise BoardRejected(err.get('code', 'E_PROTO'), err.get('message', 'hello refused'))
        result = resp.get('result')
        try:
            problems = [] if self.allow_unchecked and not self.expected else check_hello(result, self.expected)
        except Exception:                      # a hostile hello is a mismatch, never a half-open session
            problems = ['hello result is malformed']
        if isinstance(result, dict) and result.get('board_id') == FAKE_BENCH_BOARD_ID:
            problems = ['synthetic BENCH fixture cannot be used by a board client']
        if not problems and (not isinstance(result, dict) or not isinstance(result.get('sid'), str)
                             or not isinstance(result.get('backend'), str)):
            problems = ['hello result lacks a string sid and backend']
        if problems:
            self._drop_locked()
            raise BoardPolicyMismatch(problems)
        self.sid, self.backend, self.limits = result['sid'], result['backend'], result.get('limits') or {}

    # ------------------------------------------------------------------ framing
    @contextlib.contextmanager
    def priority(self):
        """Take the link for a command. An in-flight *interruptible* telemetry read is
        abandoned within one slice instead of making the safety command wait for its full timeout (#155)."""
        end = time.monotonic() + self.timeout_s + 1.0
        while not self._lock.acquire(timeout=0.02):
            self._interrupt.set()
            if time.monotonic() > end:
                self._lock.acquire()
                break
        try:
            self._interrupt.clear()
            yield
        finally:
            self._lock.release()

    def _roundtrip_locked(self, msg: Dict[str, Any], interruptible: bool = False) -> Dict[str, Any]:
        data = (json.dumps(msg, separators=(',', ':')) + '\n').encode()
        deadline = time.monotonic() + self.timeout_s
        try:
            self._sock.settimeout(self.timeout_s)
            self._sock.sendall(data)
            while True:
                nl = self._buf.find(b'\n')
                if nl >= 0:
                    line, self._buf = self._buf[:nl], self._buf[nl + 1:]
                    obj = json.loads(line)
                    if not isinstance(obj, dict):
                        raise ValueError('frame is not an object')
                    if 'event' in obj:
                        continue                      # telemetry and state events are not responses
                    if obj.get('seq') == msg['seq']:
                        return obj
                    continue                          # a stale response never satisfies this request
                left = deadline - time.monotonic()
                if left <= 0:
                    raise socket.timeout()
                if len(self._buf) > MAX_LINE_BYTES:
                    raise ValueError('frame too large')
                if interruptible:
                    if self._interrupt.is_set():
                        raise BoardReadAbandoned('E_LINK: telemetry read abandoned for a safety command')
                    self._sock.settimeout(min(left, 0.02))
                    try:
                        chunk = self._sock.recv(4096)
                    except socket.timeout:
                        continue
                else:
                    self._sock.settimeout(left)
                    chunk = self._sock.recv(4096)
                if not chunk:
                    raise ConnectionError('board closed the connection')
                self._buf += chunk
        except BoardReadAbandoned:
            raise
        except (OSError, ValueError) as exc:           # includes timeout, EOF and JSON errors
            self._drop_locked()
            raise BoardLinkError(f'E_LINK: board link failed: {exc}') from exc

    def request(self, op: str, *, _interruptible: bool = False, **fields) -> Dict[str, Any]:
        with self._lock:
            if self._sock is None:
                self._connect_locked()
            self._seq += 1
            msg = {'v': 1, 'sid': self.sid, 'seq': self._seq, 'op': op}
            msg.update(fields)
            resp = self._roundtrip_locked(msg, _interruptible)
            if not resp.get('ok'):
                err = resp.get('error', {})
                if err.get('code') == 'E_SESSION':
                    self._drop_locked()
                raise BoardRejected(err.get('code', 'E_PROTO'), err.get('message', ''))
            return resp.get('result', {})

    # ------------------------------------------------------------------ grants
    def _grant(self, op: str, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        grant = {'op': op, 'sid': self.sid, 'mode': snapshot['mode'], 'boot_id': snapshot['boot_id'],
                 'nonce': secrets.token_hex(16), 'operator': self.operator,
                 # board monotonic ms: jarvis-board runs on the same host, so CLOCK_MONOTONIC is shared
                 'exp_mono_ms': int(self._clock() * 1000) + self.grant_ttl_ms}
        grant['mac'] = grant_mac(self._key, grant)
        return grant

    # ------------------------------------------------------------------ operations
    def get_state(self, interruptible: bool = False) -> Dict[str, Any]:
        result = self.request('get_state', _interruptible=interruptible)
        return result.get('snapshot', result)

    @staticmethod
    def _lease(value) -> int:
        return value() if callable(value) else value

    def arm(self, lease_ms) -> int:
        """``lease_ms`` may be a callable: it is evaluated AFTER the session is (re)negotiated, so the arm request carries
        a lease computed from the CURRENT board limits (#146)."""
        with self.priority():
            snap = self.get_state()                 # connects (and re-negotiates) first when the link was dropped
            result = self.request('arm', grant=self._grant('arm', snap), lease_ms=self._lease(lease_ms))
            self.arm_epoch = int(result['arm_epoch'])
            return self.arm_epoch

    def _epoch(self) -> int:
        if self.arm_epoch is None:
            raise BoardRejected('E_STATE', 'not armed on this session')
        return self.arm_epoch

    def drive(self, vx: float, vy: float, wz: float, lease_ms, source: str = 'operator') -> None:
        with self.priority():
            epoch = self._epoch()                   # a dropped session has no epoch: nothing resumes on a new session
            self.request('drive', arm_epoch=epoch, vx=vx, vy=vy, wz=wz, lease_ms=self._lease(lease_ms), source=source)

    def hold(self, lease_ms) -> None:
        with self.priority():
            epoch = self._epoch()
            self.request('hold', arm_epoch=epoch, lease_ms=self._lease(lease_ms))

    def stop(self) -> None:
        with self.priority():
            self.request('stop', arm_epoch=self._epoch())

    def head(self, pan_deg: float, tilt_deg: float, duration_ms: int) -> None:
        with self.priority():
            self.request('head', arm_epoch=self._epoch(), pan_deg=pan_deg, tilt_deg=tilt_deg, duration_ms=duration_ms)

    def disarm(self) -> None:
        with self.priority():
            try:
                self.request('disarm')
            finally:
                self.arm_epoch = None

    def estop(self, source: str = 'api') -> None:
        with self.priority():
            try:
                self.request('estop', source=source)
            finally:
                self.arm_epoch = None

    def clear_estop(self) -> None:
        with self.priority():
            snap = self.get_state()
            self.request('clear_estop', grant=self._grant('clear_estop', snap))
