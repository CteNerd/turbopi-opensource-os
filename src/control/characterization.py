"""P34 (#105): simulated BENCH first-motion characterization flow. L1 SIMULATION ONLY.

This models the *enforcement logic* of an owner-approved characterization procedure so it can be
tested before any hardware exists. It is not a procedure, not evidence, and it produces no physical
value: every number in the tests is synthetic, every limit is supplied by the caller, and a missing
limit refuses the step (null by default, P25). Passing these tests says nothing about physical safety
(ADR-0005, ADR-0012 R18).

Rules enforced, in this order, for every step:
  1. The session holds the arbiter's reservation (disarmed, E-stop clear, SIM, not telemetry-only).
  2. The session is live (not aborted, not ended, not expired).
  3. The step is the next one in the approved protocol and is exactly the step that was granted.
  4. The grant is operator-issued, HMAC-bound to (session, index, step digest, expiry), single use.
  5. Battery gate, disabled channels, caller-supplied limits, and the compiled ceiling.
  6. Output goes to the sink for at most ``duration_ms``, then to zero, on every path.
Any abort condition (E-stop, shutdown, battery latch or not-OK state, sink failure, expired grant)
ends the session with zero output. A session is never resumed.

There is deliberately no network or API entry point here. The board-wire operation that would carry
a characterization step needs a negotiated contract minor version (BOARD_CONTRACT_V1 compatibility
policy) and is a separate, owner-gated change; until then no hardware backend can be reached.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from board.calibration import SYNTHETIC_CALIBRATION, WHEELS, validate_calibration
from config.schema import COMPILED_CEILINGS

OPERATOR = 'operator'
_EVIDENCE_RE = re.compile(r'^(synthetic|bench-evidence:[A-Za-z0-9_.-]{1,64})$')
_GRANT_TTL_MS = 2000


class CharacterizationRefused(Exception):
    """A step or session request was refused. ``code`` is a closed set; messages carry no values."""

    def __init__(self, code: str, message: str):
        super().__init__(f'{code}: {message}')
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Step:
    """One bounded, single-channel step. ``kind`` is 'wheel' (channel 1..4) or 'servo' ('pan'|'tilt').

    ``level`` is signed duty percent for a wheel or a pulse width for a servo. Polarity and mapping are
    *unknown*: a wheel step makes no claim about which way anything turns.
    """

    kind: str
    target: Any
    level: int
    duration_ms: int

    def digest(self) -> str:
        blob = json.dumps([self.kind, self.target, self.level, self.duration_ms], separators=(',', ':'))
        return hashlib.sha256(blob.encode()).hexdigest()


@dataclass(frozen=True)
class ProtocolLimits:
    """Limits supplied by the approved written protocol. ``None`` means not approved: refuse."""

    wheel_duty_cap: Optional[int] = None        # percent, applies to |level|
    wheel_max_ms: Optional[int] = None
    servo_pulse_min: Optional[int] = None
    servo_pulse_max: Optional[int] = None
    servo_max_ms: Optional[int] = None


class SimSink:
    """Simulated output. Records what would have been commanded; ``zero()`` always succeeds unless told not to."""

    def __init__(self):
        self.log: List[Tuple[str, Any]] = []
        self.fail_zero = False
        self.fail_apply = False

    def apply(self, step: Step) -> None:
        if self.fail_apply:
            raise RuntimeError('sink apply failed')
        self.log.append(('apply', step))

    def zero(self) -> None:
        self.log.append(('zero', None))
        if self.fail_zero:
            raise RuntimeError('sink zero failed')

    @property
    def active(self) -> bool:
        """True while the last recorded action is a non-zero apply."""
        return bool(self.log) and self.log[-1][0] == 'apply'


class CharacterizationSession:
    def __init__(self, arbiter, protocol: Sequence[Step], limits: ProtocolLimits, sink: Optional[SimSink] = None, *,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 session_ttl_s: float = 600.0):
        self._arbiter = arbiter
        self._protocol = list(protocol)
        self._limits = limits
        self._sink = sink or SimSink()
        if not isinstance(self._sink, SimSink):
            raise CharacterizationRefused('E_MODE', 'only the simulated sink exists at L1')
        self._clock = clock
        self._sleep = sleep
        self._key = secrets.token_bytes(32)
        self.sid = secrets.token_hex(8)
        self._lock = threading.RLock()
        # Leaf lock serialising sink.apply with sink.zero. It is never held while calling the arbiter, so it cannot
        # take part in a lock-order inversion; re-entrant so an abort raised from inside a sink call cannot self-deadlock.
        self._out_lock = threading.RLock()
        self._next = 0
        self._used: set = set()
        if type(session_ttl_s) not in (int, float) or not math.isfinite(session_ttl_s) or session_ttl_s <= 0:
            raise CharacterizationRefused('E_CONFIG', 'session TTL must be a finite positive number of seconds')
        start = clock()
        if not math.isfinite(start):
            raise CharacterizationRefused('E_CONFIG', 'clock is not finite')
        self._deadline = start + session_ttl_s
        self._latching = False
        self._reserved = False
        self._ended = False
        self.abort_reason: Optional[str] = None
        self.observations: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ lifecycle
    def begin(self) -> None:
        with self._lock:
            if self._reserved or self._ended:
                raise CharacterizationRefused('E_SESSION', 'session already used')
            for step in self._protocol:
                self._check_static(step)          # the whole protocol is validated before anything is reserved
            result = self._arbiter.begin_characterization(self)
            if result.get('status') != 'ok':
                raise CharacterizationRefused(result.get('code', 'E_MODE'), 'arbiter refused the reservation')
            self._reserved = True

    def end(self) -> None:
        with self._lock:
            self._zero_quietly()
            self._release()
            self._ended = True

    def abort(self, reason: str) -> None:
        """Called by the arbiter on E-stop/shutdown, or by this session. Always ends at zero output.

        Deliberately takes no session lock: the arbiter calls this while holding its own lock, and the
        session calls into the arbiter while holding the session lock. Only plain assignments and the
        sink's own zero() are used, so no lock order can invert. Sinks must make zero() thread-safe.
        """
        if self.abort_reason is None:
            self.abort_reason = reason
        self._ended = True
        self._zero_quietly()
        self._release()

    def _release(self) -> None:
        """Drop the arbiter reservation once the session can no longer output (lock-free; the arbiter lock is reentrant)."""
        if self._reserved:
            self._reserved = False
            self._arbiter.end_characterization(self)

    def _zero_quietly(self) -> None:
        try:
            with self._out_lock:
                self._sink.zero()
        except Exception:
            if self.abort_reason is None:
                self.abort_reason = 'zero_failed'
            self._ended = True                      # zero not confirmed: the session can never continue
            # #149: an unconfirmed zero is a safety failure of the sink: latch E-stop (once; the latch re-enters abort()).
            if not self._latching:
                self._latching = True
                try:
                    self._arbiter.engage_estop()
                except Exception:
                    pass

    # ------------------------------------------------------------------ grants (operator action)
    def issue_grant(self, index: int, source: str) -> Dict[str, Any]:
        """Mint a one-shot grant for step ``index``. Only the operator source may; autonomy/voice/core never."""
        with self._lock:
            if source != OPERATOR:
                raise CharacterizationRefused('E_MODE', 'only the operator source may grant a step')
            if not self._reserved or self._ended:
                raise CharacterizationRefused('E_SESSION', 'session is not live')
            if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(self._protocol):
                raise CharacterizationRefused('E_PROTO', 'no such step')
            exp_ms = int((self._clock() + _GRANT_TTL_MS / 1000.0) * 1000)
            body = {'sid': self.sid, 'index': index, 'step': self._protocol[index].digest(), 'exp_ms': exp_ms}
            return {**body, 'mac': self._mac(body)}

    def _mac(self, body: Dict[str, Any]) -> str:
        blob = json.dumps([body['sid'], body['index'], body['step'], body['exp_ms']], separators=(',', ':'))
        return hmac.new(self._key, blob.encode(), hashlib.sha256).hexdigest()

    # ------------------------------------------------------------------ execution
    def run_step(self, step: Step, grant: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self._check_live()
            index = self._next
            if index >= len(self._protocol) or step != self._protocol[index]:
                raise CharacterizationRefused('E_PROTO', 'step is not the next step of the approved protocol')
            self._check_grant(grant, index, step)
            self._used.add(index)                   # a validated grant is spent even if a later gate refuses (no retry)
            self._next += 1
            self._check_static(step)
            self._check_dynamic(step)
            try:
                with self._out_lock:                # abort() sets _ended first, then zeroes under this same lock, so
                    self._check_live(under_out_lock=True)   # either apply finishes before that zero, or it never happens
                    self._sink.apply(step)
                self._hold(step.duration_ms)
            except CharacterizationRefused as exc:
                if getattr(exc, 'expired', False):
                    self.abort('session_expired')       # outside the output lock: the arbiter is called from here
                raise
            except Exception:
                self.abort('sink_failure')
                raise CharacterizationRefused('E_HAL', 'sink failed; session aborted at zero') from None
            finally:
                self._zero_quietly()
            if self.abort_reason is not None:
                raise CharacterizationRefused('E_ABORT', f'session aborted: {self.abort_reason}')
            return {'status': 'done', 'index': index}

    def _hold(self, duration_ms: int) -> None:
        """Hold the output for the step, re-checking abort conditions every slice. No value is trusted past a slice."""
        end = self._clock() + duration_ms / 1000.0
        while True:
            self._poll_abort_conditions()
            if self.abort_reason is not None:
                return
            now = self._clock()
            if now >= self._deadline:
                self.abort('session_expired')
                return
            remaining = min(end - now, self._deadline - now)      # a slice never runs past the session deadline
            if remaining <= 0:
                return
            self._sleep(min(0.01, remaining))

    def _poll_abort_conditions(self) -> None:
        state = self._arbiter.get_state()
        if state.estop_latched:
            self.abort('estop')
        elif (state.battery or {}).get('state') != 'OK':
            self.abort('battery')
        elif self._clock() >= self._deadline:         # #149: the TTL also bounds a step in progress, not only its start
            self.abort('session_expired')

    # ------------------------------------------------------------------ checks
    def _check_live(self, under_out_lock: bool = False) -> None:
        """``under_out_lock``: the caller holds the sink output lock (a leaf lock). Expiry is then only REPORTED
        (``expired = True``); the caller aborts after releasing that lock, so no arbiter call ever happens inside it."""
        if not self._reserved or self._ended:
            raise CharacterizationRefused('E_SESSION', 'session is not live')
        if self.abort_reason is not None:
            raise CharacterizationRefused('E_ABORT', f'session aborted: {self.abort_reason}')
        if self._clock() >= self._deadline:
            exc = CharacterizationRefused('E_SESSION', 'session expired')
            exc.expired = True
            if not under_out_lock:
                self.abort('session_expired')
            raise exc

    def _check_grant(self, grant: Any, index: int, step: Step) -> None:
        if not isinstance(grant, dict) or set(grant) != {'sid', 'index', 'step', 'exp_ms', 'mac'}:
            raise CharacterizationRefused('E_AUTH', 'grant is malformed')
        body = {k: grant[k] for k in ('sid', 'index', 'step', 'exp_ms')}
        mac = grant['mac']
        try:
            ok = (isinstance(mac, str) and mac.isascii() and type(body['index']) is int and type(body['exp_ms']) is int
                  and isinstance(body['sid'], str) and isinstance(body['step'], str)
                  and hmac.compare_digest(mac, self._mac(body)))
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise CharacterizationRefused('E_AUTH', 'grant is not valid for this session')
        if body['sid'] != self.sid or body['index'] != index or body['step'] != step.digest():
            raise CharacterizationRefused('E_AUTH', 'grant is bound to a different step')
        if index in self._used:
            raise CharacterizationRefused('E_REPLAY', 'grant already used')
        if self._clock() * 1000 > body['exp_ms']:
            raise CharacterizationRefused('E_AUTH', 'grant expired')

    def _check_static(self, step: Step) -> None:
        """Checks that depend only on the step and the supplied limits."""
        lim = self._limits
        if not all(v is None or (type(v) is int and v > 0) for v in
                   (lim.wheel_duty_cap, lim.wheel_max_ms, lim.servo_pulse_min, lim.servo_pulse_max, lim.servo_max_ms)):
            raise CharacterizationRefused('E_LIMIT', 'limits must be positive integers or unset')
        if not all(type(v) is int for v in (step.level, step.duration_ms)) or step.duration_ms <= 0:
            raise CharacterizationRefused('E_PROTO', 'level and duration must be integers, duration positive')
        if step.kind == 'wheel':
            if type(step.target) is not int or not 1 <= step.target <= len(WHEELS):
                raise CharacterizationRefused('E_PROTO', 'wheel channel must be an integer 1..4')
            cap, max_ms = lim.wheel_duty_cap, lim.wheel_max_ms
            ceiling = COMPILED_CEILINGS['SIM']['HAL_MOTOR_MAX_DUTY']
            if cap is None or max_ms is None or ceiling is None:
                raise CharacterizationRefused('E_LIMIT', 'wheel limits are not approved')
            if abs(step.level) == 0 or abs(step.level) > min(cap, ceiling) or step.duration_ms > max_ms:
                raise CharacterizationRefused('E_LIMIT', 'wheel step is outside the protocol limits')
        elif step.kind == 'servo':
            if step.target not in ('pan', 'tilt'):
                raise CharacterizationRefused('E_PROTO', 'servo target must be pan or tilt')
            lo, hi, max_ms = lim.servo_pulse_min, lim.servo_pulse_max, lim.servo_max_ms
            if lo is None or hi is None or max_ms is None or lo > hi:
                raise CharacterizationRefused('E_LIMIT', 'servo limits are not approved')
            if not lo <= step.level <= hi or step.duration_ms > max_ms:
                raise CharacterizationRefused('E_LIMIT', 'servo step is outside the protocol limits')
        else:
            raise CharacterizationRefused('E_PROTO', 'unknown step kind')

    def _check_dynamic(self, step: Step) -> None:
        state = self._arbiter.get_state()
        if state.estop_latched:
            raise CharacterizationRefused('E_ESTOP', 'E-stop is latched')
        if (state.battery or {}).get('state') != 'OK':
            raise CharacterizationRefused('E_BATTERY', 'battery state does not permit characterization')
        if step.kind == 'wheel' and step.target in state.motor_disabled_channels:
            raise CharacterizationRefused('E_CALIB', 'channel is disabled by an open wheel fault')

    # ------------------------------------------------------------------ results (offline only)
    def record_observation(self, index: int, evidence: str, note_code: str) -> None:
        """Record that the *owner* observed a step. ``evidence`` is ``synthetic`` (tests) or ``bench-evidence:<id>``.

        No measured value is stored here: real observations live in private evidence, referenced by id.
        """
        if not isinstance(evidence, str) or not _EVIDENCE_RE.match(evidence):
            raise CharacterizationRefused('E_PROTO', 'evidence must be synthetic or bench-evidence:<id>')
        if index not in self._used:
            raise CharacterizationRefused('E_PROTO', 'step was not run')
        self.observations.append({'index': index, 'evidence': evidence, 'note': str(note_code)[:32]})


def build_candidate_calibration(provenance: str, *, wheel_sign: Optional[Sequence[int]] = None,
                                faults: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    """Return a candidate calibration (structure only), never applied to anything.

    Starts from the synthetic structure; only the owner-supplied ``wheel_sign`` and ``faults`` are copied in.
    The result is validated with the board's own validator; a bad candidate raises. Tests use ``synthetic``.
    """
    if not isinstance(provenance, str) or not _EVIDENCE_RE.match(provenance):
        raise CharacterizationRefused('E_PROTO', 'provenance must be synthetic or bench-evidence:<id>')
    cal = json.loads(json.dumps(SYNTHETIC_CALIBRATION))
    cal['provenance'] = provenance
    if wheel_sign is not None:
        cal['wheels']['sign'] = list(wheel_sign)
    cal['wheels']['faults'] = [dict(f) for f in faults]
    errors = validate_calibration(cal)
    if errors:
        raise CharacterizationRefused('E_CALIB', f'candidate is invalid ({len(errors)} violation(s))')
    return cal


def write_candidate(cal: Dict[str, Any], path: str, repo_root: str) -> None:
    """Write a candidate calibration to ``path``, refusing any location inside the repository (private data stays out)."""
    real, root = os.path.realpath(path), os.path.realpath(repo_root)
    nreal, nroot = os.path.normcase(real).lower(), os.path.normcase(root).lower()   # case-insensitive filesystems (macOS)
    if nreal == nroot or nreal.startswith(nroot + os.sep):
        raise CharacterizationRefused('E_PRIVATE', 'candidate calibration must be written outside the repository')
    fd = os.open(real, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        json.dump(cal, fh, sort_keys=True, indent=2)
