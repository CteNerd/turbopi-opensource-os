"""jarvis-board v1 wire contract: framing, schema validation and a protocol-layer reference checker (S1-5).

Scope: everything in interface section 3 that can be decided from the message and the
session table alone: framing, strict schema (unknown fields rejected), session binding,
``seq`` ordering, grant binding and the P33 policy-profile rule. The arbiter-style state
machine (sections 4 and 8: leases, epochs, latches, battery) is S1-6. This checker is
the oracle for the S1-5 vectors; S1-6's daemon must produce the same protocol-level
answers. It is not a security boundary: the HMAC of a grant is verified by the daemon.

Simulation verifies protocol logic only. It is not evidence of physical safety (ADR-0005).
"""
import hashlib
import hmac
import json
import os
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from board.schema_check import SchemaStore, validate

MAX_FRAME_BYTES = 4096
PROTOCOL_VERSION = 1
# Reserved L1 fixture identities. Ordinary clients must never connect to this endpoint.
FAKE_BENCH_TEST_CLIENT = "synthetic-fake-bench-test"
FAKE_BENCH_BOARD_ID = "synthetic-fake-bench"
#: Negotiated in ``hello`` (additive): the client demands, and the board attests, an owner-authorized L2 telemetry-only boot.
L2_ATTEST = 'l2-telemetry-only'
SCHEMA_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'schema', 'board', 'v1'))
SCHEMA_BASE = 'https://jarvis.invalid/schema/board/v1/'

REQUEST_OPS = ('hello', 'get_state', 'subscribe', 'set_mode', 'arm', 'disarm', 'estop', 'clear_estop',
               'clear_fault', 'drive', 'hold', 'head', 'stop', 'indicator')
EVENTS = ('telemetry', 'state_changed', 'lease_lost', 'estop_latched', 'estop_cleared', 'fault_latched',
          'fault_cleared', 'session_ended', 'battery_alarm', 'link_restored')
GRANT_OPS = ('arm', 'clear_estop', 'clear_fault')
#: Ops a telemetry-only session may send (estop is accepted from any session, section 3.2).
TELEMETRY_OPS = ('get_state', 'subscribe', 'estop', 'disarm')

_store: Optional[SchemaStore] = None


def store() -> SchemaStore:
    global _store
    if _store is None:
        _store = SchemaStore(SCHEMA_ROOT)
    return _store


def schema_id(kind: str, name: str) -> str:
    return f'{SCHEMA_BASE}{kind}/{name}.json'


class ProtocolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f'{code}: {message}')
        self.code = code
        self.message = message


def decode_frame(raw: bytes) -> Dict[str, Any]:
    """One newline-terminated UTF-8 JSON object of at most 4 KiB, or ``E_PROTO``."""
    if len(raw) > MAX_FRAME_BYTES:
        raise ProtocolError('E_PROTO', 'frame exceeds 4 KiB')
    if not raw.endswith(b'\n') or raw.count(b'\n') != 1:
        raise ProtocolError('E_PROTO', 'frame must be exactly one newline-terminated line')
    try:
        obj = json.loads(raw[:-1].decode('utf-8'), parse_constant=_reject_constant,
                         object_pairs_hook=_no_duplicate_keys)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError('E_PROTO', f'invalid JSON: {exc}')
    if not isinstance(obj, dict):
        raise ProtocolError('E_PROTO', 'frame must be a JSON object')
    return obj


def _reject_constant(name: str):
    raise ValueError(f'non-finite number {name}')


def _no_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f'duplicate key {key}')
        out[key] = value
    return out


def grant_mac(key: bytes, grant: Dict[str, Any]) -> str:
    """HMAC-SHA256 over the canonical JSON (sorted keys, compact) of the grant without ``mac``."""
    body = {k: v for k, v in grant.items() if k != 'mac'}
    return hmac.new(key, json.dumps(body, sort_keys=True, separators=(',', ':')).encode(), hashlib.sha256).hexdigest()


def check_request(obj: Dict[str, Any]) -> None:
    """Validate a decoded request against its per-op schema, or raise ``E_PROTO``."""
    op = obj.get('op')
    if not isinstance(op, str) or op not in REQUEST_OPS:
        raise ProtocolError('E_PROTO', 'unknown op')
    errors = validate(store(), schema_id('requests', op), obj)
    if errors:
        raise ProtocolError('E_PROTO', '; '.join(errors[:3]))


def response_schema_name(op: str, ok: bool) -> str:
    if not ok:
        return 'error'
    return op if op in ('hello', 'get_state', 'arm') else 'ack'


class ReferenceChecker:
    """Protocol-layer oracle: framing, schema, sessions, ``seq``, grants and policy profiles.

    ``sid_source`` and ``boot_id`` are injected so vectors are deterministic (test-only).
    ``backend`` is fixed per checker: a policy profile is refused unless it is ``sim``.
    """

    def __init__(self, boot_id: str, sid_source: Iterator[str], backend: str = 'sim', mode: str = 'SIM'):
        self.boot_id = boot_id
        self.backend = backend
        self.mode = mode
        self.policy_profile = 'none'
        self._sids = sid_source
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.telemetry_ops = TELEMETRY_OPS
        self.control_sid: Optional[str] = None
        self.seen_nonces: Set[str] = set()
        self.replays_logged: List[Tuple[str, int]] = []
        self.last_error_message = ''

    # -- public ---------------------------------------------------------------------------
    def handle_raw(self, raw: bytes, now_ms: int = 0) -> Dict[str, Any]:
        try:
            return self.handle(decode_frame(raw), now_ms)
        except ProtocolError as exc:
            return {'ok': False, 'error': exc.code}

    def handle(self, obj: Dict[str, Any], now_ms: int = 0) -> Dict[str, Any]:
        try:
            check_request(obj)
            return self._dispatch(obj, now_ms)
        except ProtocolError as exc:
            self.last_error_message = exc.message
            return {'ok': False, 'error': exc.code}

    # -- internals ------------------------------------------------------------------------
    def _dispatch(self, req: Dict[str, Any], now_ms: int) -> Dict[str, Any]:
        op = req['op']
        if op == 'hello':
            return self._hello(req)
        session = self.sessions.get(req['sid'])
        if session is None or session['ended']:
            raise ProtocolError('E_SESSION', 'unknown or ended session')
        if session['role'] == 'telemetry' and op not in self.telemetry_ops:  # step 4, before ordering
            raise ProtocolError('E_SESSION', 'telemetry-only session')
        if req['seq'] <= session['last_seq']:  # step 5
            self.replays_logged.append((req['sid'], req['seq']))
            raise ProtocolError('E_REPLAY', 'seq not strictly increasing')
        if op in GRANT_OPS:
            self._check_grant(req, now_ms)
        if op == 'set_mode':
            self._check_set_mode(req)
        out = self.apply(req, now_ms)
        session['last_seq'] = req['seq']   # a rejected message never advances last_seq (section 5 of the contract)
        return out

    def apply(self, req: Dict[str, Any], now_ms: int) -> Dict[str, Any]:
        """Op semantics after every protocol check passed. The daemon (S1-6) overrides this and may
        raise ``ProtocolError`` with a state-machine code. The oracle only tracks mode and profile."""
        if req['op'] == 'set_mode':
            self.mode = req['mode']
            self.policy_profile = req.get('policy_profile', 'none')
        return {'ok': True}

    def _hello(self, req: Dict[str, Any]) -> Dict[str, Any]:
        if PROTOCOL_VERSION not in req['proto']:
            raise ProtocolError('E_PROTO', 'no common protocol version')
        if 'attest' in req and self.backend == 'sim':
            raise ProtocolError('E_MODE', 'this board has no L2 session to attest')
        role = req.get('role', 'control')
        sid = next(self._sids)
        if role == 'control':
            if self.control_sid is not None:  # takeover: the old session ends
                self.sessions[self.control_sid]['ended'] = True
                self.session_ended(self.control_sid, 'takeover')
            self.control_sid = sid
        self.sessions[sid] = {'last_seq': 0, 'ended': False, 'role': role}
        return self.hello_result(sid, role)

    def session_ended(self, sid: str, reason: str) -> None:
        """Hook: a session ended (takeover or close). The oracle has no output to zero."""

    def hello_result(self, sid: str, role: str) -> Dict[str, Any]:
        return {'ok': True, 'sid': sid}

    def _check_grant(self, req: Dict[str, Any], now_ms: int) -> None:
        grant = req['grant']
        if (grant['op'] != req['op'] or grant['sid'] != req['sid'] or grant['mode'] != self.mode
                or grant['boot_id'] != self.boot_id or grant['exp_mono_ms'] <= now_ms):
            raise ProtocolError('E_AUTH', 'grant not bound to this op, session, mode, boot or time')
        if not self.verify_grant_mac(grant):
            raise ProtocolError('E_AUTH', 'grant MAC invalid')   # before the nonce is consumed
        if grant['nonce'] in self.seen_nonces:
            raise ProtocolError('E_REPLAY', 'grant nonce already used')
        self.seen_nonces.add(grant['nonce'])

    def verify_grant_mac(self, grant: Dict[str, Any]) -> bool:
        """Hook: the oracle checks structure only. The daemon verifies the HMAC (BOARD_CONTRACT_V1.md)."""
        return True

    def _check_set_mode(self, req: Dict[str, Any]) -> None:
        profile = req.get('policy_profile', 'none')
        if profile != 'none' and (self.backend != 'sim' or req['mode'] != 'SIM'):
            raise ProtocolError('E_MODE', 'policy profiles are SIM-only (P33)')
        if self.backend == 'sim' and req['mode'] != 'SIM':
            raise ProtocolError('E_MODE', 'sim backend allows mode SIM only')
