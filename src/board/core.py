"""Simulated ``jarvis-board`` core: the interface section 4 state machine on the ``sim`` backend (S1-6).

No serial device, GPIO or vendor SDK is opened here. Without an owner-signed ``L2Session`` only ``sim`` and in-process fakes exist;
with one, the backend is a telemetry-only adapter process (P32) that cannot express a non-zero output.
Passing tests verify state-machine and protocol *logic*. They are not evidence of physical safety (ADR-0005).

Protocol layers (framing, schema, session, ``seq``, grant binding, P33 profile rule) come from the S1-5
``ReferenceChecker``. This class adds the state machine on top: BOOT self-checks (S1-2 config and
calibration validation), battery gating (S1-3), leases and epoch fencing, E-stop and fault latches with
persistence and precedence (R15), bound grants (R16) and the BENCH/AUTONOMY policy profiles (P33).

All time is the injected monotonic clock. Wall-clock time is never read.
"""
import hmac
import json
import os
import re
import secrets
import threading
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from board.backend import BackendError, BackendOutput, FakeBackend, create_or_open_regular, open_regular
from board.calibration import (SYNTHETIC_CALIBRATION, calibration_hash, open_fault_channels, validate_calibration)
from board.contract import FAKE_BENCH_BOARD_ID, FAKE_BENCH_TEST_CLIENT, L2_ATTEST, ProtocolError, ReferenceChecker, grant_mac
from board.l2_session import L2Session
from board.l2_startup import FakeL2Startup
from board.process_backend import ProcessBackend
from control.battery import BatteryAction, BatteryMonitor, BatteryState, BatteryThresholds, SimulatedBatterySource
from control.telemetry_only import UncalibratedTelemetryMonitor

ESTOP_VOIDED_OPS = ('drive', 'hold', 'head', 'stop', 'arm', 'clear_estop', 'clear_fault')
_FAULT_CODE = re.compile(r'^[A-Z0-9_]{1,32}$')
#: Faults recomputed from the current inputs at every BOOT, never restored from the latch file.
RECOMPUTED_FAULTS = ('E_CONFIG',)
STATES = ('BOOT', 'FAULT', 'DISARMED', 'ARMED', 'ESTOP')
#: Synthetic SIM-only constants. They describe no real unit and are not safety thresholds (R10, P25).
SIM_SLEW_PER_S = 4.0
SIM_HEAD_LIMIT_DEG = 45.0
SIM_FAULT_DWELL_MS = 500
SIM_CRC_STORM_STREAK = 5
HOLD_PERIOD_MS = 100
SOURCE_POLICY = {'none': ('operator', 'behavior', 'core', 'voice'),
                 'BENCH': ('operator',),                       # ADR-0012: BENCH rejects non-operator sources
                 'AUTONOMY': ('operator', 'behavior', 'core')}  # operator-armed AUTONOMY; voice never drives


def _provenance(value: Optional[str]) -> str:
    text = str(value or 'null')
    if text.startswith('synthetic'):
        return 'synthetic'
    return text if text.startswith('bench-evidence:') else 'null'


class SimOutput:
    """The only 'actuator' in the sim: a log of commanded duty vectors. Nothing leaves the process."""

    def __init__(self):
        self.duty: Tuple[float, ...] = (0.0, 0.0, 0.0, 0.0)
        self.log: List[Tuple[int, Tuple[float, ...], str]] = []
        self.head = (0.0, 0.0)

    def set(self, t_ms: int, duty, tag: str) -> None:
        self.duty = tuple(duty)
        self.log.append((t_ms, self.duty, tag))

    def zero(self, t_ms: int, tag: str) -> None:
        self.set(t_ms, (0.0, 0.0, 0.0, 0.0), tag)


LEASE_OPS = ('arm', 'drive', 'hold')
#: Physical E-stop key (E4.9). The id is a SYMBOL: mapping it to a real board key or GPIO needs hardware evidence (E1.1/E4.6)
#: and is deliberately not defined here. A press latches at once (no debounce); a release counts only after it has been
#: stable for the debounce window, so contact bounce can never allow a clear.
ESTOP_KEY_SIM_ID = 'estop_key'
KEY_RELEASE_DEBOUNCE_MS = 50


def checked_latches(data):
    """The one rule for a well-formed latch file, shared with the L2 preflight. Raises on anything else."""
    faults = data['faults']
    if (not isinstance(data, dict) or set(data) != {'estop', 'faults'} or not isinstance(data['estop'], bool)
            or not isinstance(faults, list) or len(set(faults)) != len(faults)
            or not all(isinstance(c, str) and _FAULT_CODE.match(c) for c in faults)):
        raise ValueError('latch structure')
    return data


class BoardCore(ReferenceChecker):
    def __init__(self, *, clock: Callable[[], float], config=None, config_error: Optional[str] = None,
                 calibration: Optional[Dict[str, Any]] = None, state_dir: Optional[str] = None,
                 boot_id: Optional[str] = None, sid_source: Optional[Iterator[str]] = None,
                 battery_profile: Optional[str] = None, grant_key: Optional[bytes] = None,
                 estop_key_id: str = ESTOP_KEY_SIM_ID, key_release_debounce_ms: int = KEY_RELEASE_DEBOUNCE_MS,
                 fake_bench_backend: Optional[FakeBackend] = None,
                 fake_l2_startup: Optional[FakeL2Startup] = None,
                 l2_session: Optional[L2Session] = None):
        # Physical L2: no SIM configuration, calibration or threshold may cross into it, so none is accepted.
        if l2_session is not None and (type(l2_session) is not L2Session or fake_bench_backend is not None
                                       or fake_l2_startup is not None or config is not None or config_error is not None
                                       or calibration is not None or grant_key is not None
                                       or state_dir != l2_session.state_dir):
            raise ValueError('E_CONFIG: an L2 session excludes configuration, calibration, grants and fixtures')
        # L1-only injection seam: exercise the actual non-SIM wire policy on
        # an in-process fake. No CLI/config selector or real adapter is enabled.
        if fake_l2_startup is not None and (type(fake_l2_startup) is not FakeL2Startup
                                           or fake_bench_backend is not None or not state_dir or config_error is not None):
            raise ValueError('E_CONFIG: L2 fixture requires exclusive startup and persistent state')
        if (fake_bench_backend is not None or fake_l2_startup is not None) and (
                (fake_bench_backend is not None and type(fake_bench_backend) is not FakeBackend) or config is None
                or config.get('JARVIS_MODE') != 'SIM'
                or config.get('JARVIS_SIM_TELEMETRY_ONLY') is not True
                or calibration is not None):
            raise ValueError('E_MODE: fake BENCH requires boot-fixed SIM telemetry-only configuration')
        self._backend = fake_bench_backend
        self._l2_session = l2_session
        self._l2_startup = fake_l2_startup if l2_session is None else l2_session
        self._backend_failures = 0
        self._persistence_failures = 0
        self._last_backend_sample_ms = None
        self._clock = clock if l2_session is None else l2_session.clock
        self._latch_unreadable = False                         # the file itself, not a LATCH_STATE_INVALID restored from a good one
        super().__init__(boot_id or secrets.token_hex(16),
                         sid_source or iter(lambda: secrets.token_hex(16), None),
                         backend='vendor-private' if self.has_backend else 'sim',
                         mode='BENCH' if self.has_backend else 'SIM')
        if l2_session is not None:
            self.telemetry_ops += ('stop',)           # P32: stop stays available, and L2 has no control sessions
        self.lock = threading.RLock()
        #: Shared secret for arm-class grants. In the sim it is injected or random per process (never real).
        self.grant_key = grant_key if grant_key is not None else secrets.token_bytes(32)
        self.shutting_down = False
        self.estop_epoch = 0                      # fence epoch: advances on every E-stop and lease loss; stamps queued requests
        self.config = config
        # P32 is independent of the socket-controlled P33 profiles, fixed for this boot.
        self._telemetry_only = l2_session is not None or bool(config and config.get("JARVIS_SIM_TELEMETRY_ONLY"))
        self.config_error = config_error
        self.calibration = (None if l2_session is not None else
                            SYNTHETIC_CALIBRATION if calibration is None else calibration)
        self.state_dir = state_dir
        self.output = (BackendOutput(fake_bench_backend, telemetry_only=True)
                       if fake_bench_backend is not None else SimOutput())
        self.events: List[Dict[str, Any]] = []
        self.listeners: List[Callable[[Dict[str, Any]], None]] = []
        self.on_flush: Optional[Callable[[], None]] = None
        self._received_ms: Optional[int] = None
        self.on_void: Optional[Callable[[], None]] = None   # queued arm/clear/motion voided by a fence
        self._eseq = 0
        self.started = False
        # machine state
        self.armed = False
        self.arm_epoch = 0
        self.lease_deadline_ms: Optional[int] = None
        self.estop = False
        self.estop_key_pressed = False
        self.estop_key_id = estop_key_id
        self.key_release_debounce_ms = key_release_debounce_ms
        self._key_release_at: Optional[int] = None
        self.faults: Dict[str, Optional[int]] = {}   # code -> time its condition has been absent since
        self.link_healthy = True
        self.crc_errors = 0
        self._crc_streak = 0
        self._head_from = (0.0, 0.0)
        self._head_to = (0.0, 0.0)
        self._head_start_ms = 0
        self._head_duration_ms = 0
        self.target_duty: Tuple[float, ...] = (0.0, 0.0, 0.0, 0.0)
        self._last_output_ms: Optional[int] = None
        self._state = 'BOOT'
        self._battery_latch_code: Optional[str] = None
        self._alarm_state: Optional[str] = None
        self.battery = None
        self.battery_source = None
        self.config_errors: List[str] = []
        self.battery_profile = battery_profile
        self.hold_period_ms = HOLD_PERIOD_MS

    # ------------------------------------------------------------------ time and events
    def now_ms(self) -> int:
        return int(self._clock() * 1000)

    def _emit(self, name: str, **fields) -> Dict[str, Any]:
        self._eseq += 1
        event = {'v': 1, 'event': name, 'eseq': self._eseq, **fields}
        self.events.append(event)
        for listener in list(self.listeners):
            listener(event)
        return event

    # ------------------------------------------------------------------ BOOT (section 2)
    @property
    def l2_startup(self):
        return self._l2_startup

    def _initialize_l2_backend(self) -> None:
        """Called by the exclusive server after the socket, state and device claims succeed."""
        if self._l2_startup is None or self._backend is not None:
            raise RuntimeError('E_STATE: invalid L2 initialization')
        if self._l2_session is not None:
            self._l2_session.check_live()                      # refused before the adapter runs: nothing to latch
        try:
            backend = self._l2_startup.create_backend()
        except BaseException:
            if self._l2_session is not None:
                # Adapter code may have run and no zero was ever confirmed: keep that across the release of the claims.
                self._restore_latches()
                self.faults['BACKEND_ZERO_UNCONFIRMED'] = None
                self._persist_safety_latch()
            raise
        if type(backend) is not (FakeBackend if self._l2_session is None else ProcessBackend):
            raise BackendError('E_BACKEND: unexpected L2 backend type')
        self._backend = backend
        self.output = BackendOutput(backend, telemetry_only=True)

    def start(self) -> None:
        """Startup sequence: validate, zero output, restore latches, read telemetry, then DISARMED or FAULT."""
        with self.lock:
            if self._l2_startup is not None and self._backend is None:
                raise BackendError('E_STATE: L2 requires exclusive backend initialization')
            now = self.now_ms()
            problems: List[str] = []
            if self._l2_session is None:                       # an L2 session has neither: nothing it allows uses them
                if self.config is None:
                    problems.append(self.config_error or 'E_CONFIG: no configuration')
                problems += [f'E_CONFIG: {e}' for e in validate_calibration(self.calibration)]
            self.config_errors = problems
            try:
                self.output.zero(now, 'boot')                  # step 3: all-zero output; step 4: no servo output
            except BackendError:
                # Preserve existing E-stop/faults even when boot cannot confirm
                # zero. No socket is exposed and the next boot restores the latch.
                self._restore_latches()
                self.faults['BACKEND_ZERO_UNCONFIRMED'] = None
                self._persist_safety_latch()
                raise
            if self._l2_session is not None:
                self.battery = UncalibratedTelemetryMonitor(clock=self._clock)
            elif self.config is not None:
                thresholds = BatteryThresholds.from_config(self.config)
                self.battery = (UncalibratedTelemetryMonitor(clock=self._clock) if self._telemetry_only
                                else BatteryMonitor(thresholds, clock=self._clock))
                if thresholds is not None and not problems and self._backend is None:
                    self.battery_source = SimulatedBatterySource(
                        thresholds, profile=self.battery_profile or self.config['BATTERY_SIM_PROFILE'], clock=self._clock)
            if problems:
                self.faults['E_CONFIG'] = None                 # recomputed each boot; clears only by restart
            self._restore_latches()
            self.started = True
            self._state = 'BOOT'
            if self.estop_key_pressed:                         # key already held at boot: ESTOP before anything is accepted
                self._latch_key_estop()
            if self._l2_session is not None:
                self._l2_session.check_live()                  # zero is always allowed; further I/O only while authorized
            self._housekeeping(now)                            # step 5: first telemetry
            if self._l2_startup is not None and (
                    problems or self.fault_codes() or self.estop
                    or self.battery.snapshot(self.now_ms())['mv'] is None):
                # Do not expose a session when boot safety or the initial
                # raw observation is unavailable. No physical thresholds.
                raise BackendError('E_STATE: L2 boot prerequisites not confirmed')
            if self._l2_session is not None:
                self._l2_session.check_live()                  # never expose a socket for a session that expired meanwhile
            self._sync_state('boot_complete')

    def _latch_path(self) -> Optional[str]:
        return os.path.join(self.state_dir, 'latched') if self.state_dir else None

    def _restore_latches(self) -> None:
        path = self._latch_path()
        if not path:
            return
        try:
            with os.fdopen(open_regular(path), encoding='utf-8') as fh:
                self._latch_unreadable = True                  # until it is fully read: whatever goes wrong, L2 never overwrites it
                data = checked_latches(json.load(fh))
        except FileNotFoundError:
            return                                             # nothing was ever latched (a dangling symlink is not this case)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            self._latch_unreadable = True
            self.faults['LATCH_STATE_INVALID'] = None          # fail closed on an unreadable or malformed file
            return
        self._latch_unreadable = False
        self.estop = data['estop']
        for code in data['faults']:
            if code not in RECOMPUTED_FAULTS:
                self.faults[code] = None

    def _persist(self) -> None:
        path = self._latch_path()
        if not path:
            return
        if self._l2_session is not None and self._latch_unreadable:
            return                                             # keep the malformed evidence: it refuses every session as it is
        codes = sorted((set(self.faults) | set(self._battery_codes())) - set(RECOMPUTED_FAULTS))
        tmp = path + '.tmp'
        fd = create_or_open_regular(tmp, os.O_WRONLY)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid() or st.st_nlink != 1:
                raise OSError('the latch save file is not ours alone')
            os.ftruncate(fd, 0)                                # a leftover of an interrupted save
            json.dump({'estop': self.estop, 'faults': codes}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(dir_fd)                                   # or a power loss could bring the previous latch file back
        finally:
            os.close(dir_fd)

    def _persist_safety_latch(self) -> None:
        """Keep the in-memory safety latch even if durable storage is unavailable."""
        try:
            self._persist()
        except OSError:
            self._persistence_failures += 1
            self.faults['PERSISTENCE_UNCONFIRMED'] = None

    def _safety_failure_counts(self):
        return self._backend_failures, self._persistence_failures

    def _safety_failure_message(self, before):
        zero_failed = self._backend_failures != before[0]
        persist_failed = self._persistence_failures != before[1]
        if zero_failed and persist_failed:
            return 'backend zero and latch persistence NOT confirmed'
        if zero_failed:
            return 'backend zero NOT confirmed'
        if persist_failed:
            return 'latch persistence NOT confirmed'
        return None

    # ------------------------------------------------------------------ derived state
    def _battery_codes(self) -> List[str]:
        if self.battery is not None and self.battery.latched is not None:
            return ['BATTERY_' + self.battery.latched.value]
        return []

    def fault_codes(self) -> List[str]:
        return sorted(set(self.faults) | set(self._battery_codes()))

    def _derive(self) -> str:
        if not self.started:
            return 'BOOT'
        if self.estop:
            return 'ESTOP'                                      # ESTOP > FAULT > DISARMED > ARMED
        if self.fault_codes():
            return 'FAULT'
        return 'ARMED' if self.armed else 'DISARMED'

    def _sync_state(self, reason: str) -> None:
        new = self._derive()
        if new != self._state:
            old, self._state = self._state, new
            self._emit('state_changed', **{'from': old, 'to': new, 'reason': reason})

    @property
    def state(self) -> str:
        return self._derive()

    # ------------------------------------------------------------------ output, head and leaving ARMED
    def _zero(self, tag: str) -> None:
        now = self.now_ms()
        self.target_duty = (0.0, 0.0, 0.0, 0.0)
        try:
            self.output.zero(now, tag)
        except BackendError:
            # Never recurse through _latch_fault (it attempts another zero).
            # The failure is latched even if a later zero succeeds.
            self._record_backend_zero_failure()
        self._last_output_ms = now

    def _record_backend_zero_failure(self) -> None:
        self._backend_failures += 1
        self.faults['BACKEND_ZERO_UNCONFIRMED'] = None
        self.armed = False
        self.arm_epoch += 1
        self.lease_deadline_ms = None
        self.estop_epoch += 1
        if self.on_void:
            self.on_void()
        self._persist_safety_latch()
        self._sync_state('backend_zero_failed')

    def _head_at(self, now: int) -> Tuple[float, float]:
        if self._head_duration_ms <= 0 or now >= self._head_start_ms + self._head_duration_ms:
            return self._head_to
        f = max(0.0, (now - self._head_start_ms) / self._head_duration_ms)
        return tuple(a + (b - a) * f for a, b in zip(self._head_from, self._head_to))

    @property
    def head(self) -> Tuple[float, float]:
        return self._head_at(self.now_ms())

    def _freeze_head(self, now: int) -> None:
        """Cancel any timed head movement where it stands."""
        here = self._head_at(now)
        self._head_from = self._head_to = here
        self._head_duration_ms = 0

    def _slew_to_target(self, now: int) -> None:
        """Move output toward the target by at most SIM_SLEW_PER_S x the real elapsed time (never per message)."""
        last = self._last_output_ms if self._last_output_ms is not None else now
        step = SIM_SLEW_PER_S * max(0, now - last) / 1000.0
        new = [round(max(c - step, min(c + step, t)), 6) for c, t in zip(self.output.duty, self.target_duty)]
        if tuple(new) != self.output.duty or self._last_output_ms != now:
            self.output.set(now, new, 'slew')
        self._last_output_ms = now

    def _leave_armed(self, reason: str) -> None:
        """Invariant 1: zero first. Then DISARMED, new epoch, queue flushed, lease void."""
        self._freeze_head(self.now_ms())
        self._zero(reason)
        if self.armed:
            self.armed = False
            self.arm_epoch += 1
            self.lease_deadline_ms = None
            if self.on_flush:
                self.on_flush()

    def _latch_fault(self, code: str, reason: str) -> None:
        self._leave_armed(reason)
        newly = code not in self.faults
        self.faults[code] = None                  # every occurrence restarts the recovery dwell
        if newly:
            self._persist()
            self._emit('fault_latched', codes=[code])
        self._sync_state(reason)

    # ------------------------------------------------------------------ housekeeping (control tick)
    def tick(self) -> None:
        """One control-loop period: battery, lease expiry, fault dwell, output re-send while leased."""
        with self.lock:
            if not self.started or self.shutting_down:
                return
            now = self.now_ms()
            self._housekeeping(now)
            if self.armed and self.lease_deadline_ms is not None:
                self._slew_to_target(now)                          # re-sent only while the lease is valid

    def _housekeeping(self, now: int) -> None:
        self._settle_key_release(now)
        self._poll_battery(now)
        self._expire_lease(now)
        self._track_fault_conditions(now)
        self._sync_state('housekeeping')

    def _expire_lease(self, now: int) -> None:
        if self.armed and self.lease_deadline_ms is not None and now >= self.lease_deadline_ms:
            epoch = self.arm_epoch
            self.estop_epoch += 1                 # fence: requests queued before the loss cannot re-arm
            self._leave_armed('lease_lost')
            if self.on_void:
                self.on_void()
            self._emit('lease_lost', arm_epoch=epoch)
            self._sync_state('lease_lost')

    def _poll_battery(self, now: int) -> None:
        if self.battery is None:
            return
        if (self._backend is not None and (self._last_backend_sample_ms is None or now > self._last_backend_sample_ms)
                and (self._l2_session is None or self._l2_session.read_permitted())):
            self._last_backend_sample_ms = now
            try:
                mv = self._backend.read_battery_mv()
            except Exception:
                self.battery.on_sample(None, now, error=True)
                if getattr(self._backend, 'lost', False) and 'BACKEND_ZERO_UNCONFIRMED' not in self.faults:
                    self._zero('backend_lost')          # cannot succeed any more: latches and persists the fault
            else:
                self.battery.on_sample(mv, now)
        if self.battery_source is not None:
            for t_ms, mv in self.battery_source.poll(now):
                self.battery.on_sample(mv, t_ms, armed=self.armed)
                self._apply_battery_policy()
        self.battery.tick(self.armed, now)
        self._apply_battery_policy()

    def _apply_battery_policy(self) -> None:
        codes = self._battery_codes()
        code = codes[0] if codes else None
        if code != self._battery_latch_code:
            self._battery_latch_code = code
            if code is not None:                    # a new latch, or a superseding one (CRITICAL -> SENSOR_FAULT)
                self._leave_armed('battery_fault')
                self._persist()
                self._emit('fault_latched', codes=[code])
        action = self.battery.required_action(self.armed)
        if action == BatteryAction.FAULT and self.armed:
            self._leave_armed('battery_fault')
        elif action == BatteryAction.DISARM:
            self._leave_armed('battery_low')
        alarm = self.battery.state.value if action == BatteryAction.ALARM else None
        if alarm != self._alarm_state:
            self._alarm_state = alarm
            if alarm:
                self._emit('battery_alarm', state=alarm)

    def _condition_absent(self, code: str) -> bool:
        if code == 'LINK_LOST':
            return self.link_healthy
        if code == 'CRC_STORM':
            return self._crc_streak == 0
        if code in ('BOARD_RESET', 'LATCH_STATE_INVALID'):
            return True            # event-based, or an operator-confirmed reset of an unreadable latch file
        if code.startswith('BATTERY_') and self.battery is not None:
            return self.battery.state == BatteryState.OK and self.battery.latched is None
        return False   # E_CONFIG and unreadable latch state: only a restart with valid inputs helps

    def _track_fault_conditions(self, now: int) -> None:
        for code in self.faults:
            if self._condition_absent(code):
                if self.faults[code] is None:
                    self.faults[code] = now
            else:
                self.faults[code] = None

    # ------------------------------------------------------------------ request handling
    def handle(self, obj: Dict[str, Any], now_ms: Optional[int] = None,
               admitted_epoch: Optional[int] = None, received_ms: Optional[int] = None) -> Dict[str, Any]:
        """``admitted_epoch`` is the E-stop epoch when the request was queued: arm, clear and motion
        requests that predate an E-stop are refused, so recovery needs fresh operator actions."""
        with self.lock:
            if not self.started:
                raise RuntimeError('BoardCore.start() has not completed')
            now = self.now_ms() if now_ms is None else now_ms
            if not self.shutting_down:
                self._housekeeping(now)
            self.last_error_message = ''
            op = obj.get('op') if isinstance(obj, dict) else None
            if self.shutting_down and op != 'estop':
                return {'ok': False, 'error': 'E_STATE', 'message': 'board is shutting down'}
            if admitted_epoch is not None and admitted_epoch != self.estop_epoch and op in ESTOP_VOIDED_OPS:
                return {'ok': False, 'error': 'E_SESSION', 'message': 'request predates an E-stop'}
            failures = self._safety_failure_counts()
            self._received_ms = received_ms     # consumed by apply(), after session/seq/grant validation
            try:
                out = super().handle(obj, now)
            finally:
                self._received_ms = None
            self._sync_state('request')
            if message := self._safety_failure_message(failures):
                return {'ok': False, 'error': 'E_FAULT', 'message': message}
            if not out.get('ok'):
                out['message'] = self.last_error_message[:200] or out['error']
            return out

    def shutdown(self) -> Dict[str, Any]:
        """Zero-first shutdown (interface 2): refuse further commands and zero and disarm atomically."""
        with self.lock:
            self.shutting_down = True
            failures = self._safety_failure_counts()
            self._leave_armed('shutdown')
            self._sync_state('shutdown')
            return {'ok': self._safety_failure_counts() == failures}

    @property
    def has_backend(self) -> bool:
        return self._backend is not None or self._l2_startup is not None

    def close_backend(self) -> None:
        if self._backend is not None:
            with self.lock:
                try:
                    self.output.close()
                except Exception:
                    # No more writes after close: persist refusal/fault directly.
                    self._record_backend_zero_failure()
                    raise
                if self._l2_session is not None:
                    if self.estop or self.faults:
                        self._persist()                        # an earlier save may have failed: the marker outlives that
                    self._l2_session.mark_closed()

    def telemetry_event(self, now: int) -> Dict[str, Any]:
        with self.lock:
            self._eseq += 1
            return {'v': 1, 'event': 'telemetry', 'eseq': self._eseq, 'snapshot': self.snapshot(now)}

    def verify_grant_mac(self, grant: Dict[str, Any]) -> bool:
        return hmac.compare_digest(grant['mac'], grant_mac(self.grant_key, grant))

    def sign_grant(self, grant: Dict[str, Any]) -> Dict[str, Any]:
        """Sim helper standing in for jarvis-api (which shares the key in the real system)."""
        return dict(grant, mac=grant_mac(self.grant_key, grant))

    def session_closed(self, sid: str) -> None:
        """Socket close or client death on a session: it ends. A control session ends ARMED to DISARMED."""
        with self.lock:
            session = self.sessions.get(sid)
            if session is None or session['ended']:
                return
            session['ended'] = True
            if sid == self.control_sid:
                self.control_sid = None
            self.session_ended(sid, 'closed')

    def session_ended(self, sid: str, reason: str) -> None:
        if sid == self.control_sid or reason == 'closed':
            was_control = self.sessions[sid]['role'] == 'control'
            if was_control and self.armed:
                self._leave_armed('session_end')
        self._emit('session_ended', sid=sid, reason=reason)
        self._sync_state('session_end')

    def _hello(self, req):
        if self._l2_session is not None:
            if req.get('attest') != L2_ATTEST or req.get('role') != 'telemetry':
                raise ProtocolError('E_MODE', 'L2 session: telemetry role and attestation request required')
            try:
                self._l2_session.check_live()
            except BackendError:
                raise ProtocolError('E_MODE', 'L2 session is no longer valid') from None
            return super()._hello(req)
        # The BENCH-shaped fake wire endpoint is a test fixture, not a board
        # that an API/HAL/evidence collector may negotiate with.
        if self.has_backend and (req['client'] != FAKE_BENCH_TEST_CLIENT or 'attest' in req):
            raise ProtocolError('E_MODE', 'synthetic BENCH fixture is test-only')
        return super()._hello(req)

    def hello_result(self, sid: str, role: str) -> Dict[str, Any]:
        self.sessions[sid]['subs'] = None
        board_id = ('l2-telemetry-board' if self._l2_session is not None else
                    FAKE_BENCH_BOARD_ID if self._backend is not None else 'synthetic-sim-board')
        extra = {} if self._l2_session is None else {'attestation': self._l2_session.attestation()}
        return {'ok': True, 'sid': sid, 'result': {
            **extra, 'sid': sid, 'role': role, 'proto': 1, 'board_id': board_id, 'hw_rev': None,
            'backend': self.backend, 'mode': self.mode, 'policy_profile': self.policy_profile,
            'limits': {'lease_max_ms': self.lease_max_ms(), 'hold_period_ms': self.hold_period_ms},
            'config_hash': self._config_hash(), 'calibration_hash': self._calibration_hash(),
            'evidence_ids': []}}

    def lease_max_ms(self) -> int:
        return int(self.config['CONTROL_LEASE_MS']) if self.config is not None else 1

    def _calibration_hash(self) -> str:
        return calibration_hash(self.calibration) if self.calibration is not None else '0' * 64

    def _config_hash(self) -> str:
        return self.config.config_hash.split(':')[-1] if self.config is not None else '0' * 64

    # ------------------------------------------------------------------ op semantics
    def apply(self, req: Dict[str, Any], now_ms: int) -> Dict[str, Any]:
        op = req['op']
        failures = self._safety_failure_counts()
        # Positive allowlist: future actuator operations default to refusal too.
        # Protocol/session/grant checks have already run. No lease can be minted.
        if self._telemetry_only:
            if op == 'stop':
                self._leave_armed('telemetry_only_stop')
                if message := self._safety_failure_message(failures):
                    raise ProtocolError('E_FAULT', message)
                return {'ok': True}
            if op not in ('get_state', 'subscribe', 'disarm', 'estop'):
                raise ProtocolError('E_MODE', 'boot-fixed telemetry-only policy refuses this operation')
        handler = getattr(self, '_op_' + op)
        received = self._received_ms
        lease = req.get('lease_ms') if op in LEASE_OPS else None
        if isinstance(lease, float) and lease.is_integer():
            lease = int(lease)                      # 100.0 and 1e2 are valid integers under the protocol
        if received is not None and isinstance(lease, int) and not isinstance(lease, bool):
            if received + lease <= now_ms:          # protocol checks have passed: now the queued-expiry check
                raise ProtocolError('E_LEASE', 'lease deadline passed while queued')
        result = handler(req, now_ms)
        if message := self._safety_failure_message(failures):
            raise ProtocolError('E_FAULT', message)
        if (received is not None and isinstance(lease, int) and not isinstance(lease, bool)
                and self.lease_deadline_ms is not None):
            self.lease_deadline_ms = min(self.lease_deadline_ms, received + lease)   # §3.1: from receipt
        out: Dict[str, Any] = {'ok': True}
        if result is not None:
            out['result'] = result
        return out

    def _require_state(self, *allowed: str) -> None:
        state = self._derive()
        if state in allowed:
            return
        code = {'ESTOP': 'E_ESTOP', 'FAULT': 'E_FAULT'}.get(state, 'E_STATE')
        raise ProtocolError(code, f'not allowed in {state}')

    def _op_get_state(self, req, now):
        return {'snapshot': self.snapshot(now)}

    def _op_subscribe(self, req, now):
        self.sessions[req['sid']]['subs'] = (tuple(req['topics']), int(req['hz']))

    def _op_set_mode(self, req, now):
        self._require_state('DISARMED')                       # section 3.3: only while DISARMED
        self.mode = req['mode']
        self.policy_profile = req.get('policy_profile', 'none')

    def _arm_refusal(self, req, now) -> None:
        self._require_state('DISARMED')
        if self.config is None or self.config_errors:
            raise ProtocolError('E_CONFIG', 'configuration or calibration invalid')
        if req['lease_ms'] > self.lease_max_ms():
            raise ProtocolError('E_LIMIT', 'lease_ms above lease_max_ms')
        if not self.link_healthy:
            raise ProtocolError('E_LINK', 'link unhealthy')
        ok, reason = self.battery.arm_permitted(now)
        if not ok:
            state = self.battery.state
            if self.battery.latched is not None or state in (BatteryState.SENSOR_FAULT, BatteryState.CRITICAL):
                raise ProtocolError('E_BATT_FAULT', reason)
            if state in (BatteryState.UNKNOWN, BatteryState.STALE) or reason == 'battery_stale':
                raise ProtocolError('E_BATT_STALE', reason)
            raise ProtocolError('E_BATT_LOW', reason)

    def _op_arm(self, req, now):
        self._arm_refusal(req, now)
        self.armed = True
        self.arm_epoch += 1
        self.lease_deadline_ms = now + req['lease_ms']       # a zero-motion lease starts at arm
        self._zero('arm')
        self._sync_state('arm')
        return {'arm_epoch': self.arm_epoch, 'lease_ms': req['lease_ms']}

    def _op_disarm(self, req, now):
        if self.armed:
            self._leave_armed('disarm')                       # latches are preserved, never cleared here
        else:
            self._zero('disarm')

    def _op_estop(self, req, now):
        if req['source'] == 'key':
            # The key is a physical input, never a claim a client can make: a spoofed 'key' would pin the E-stop latched.
            raise ProtocolError('E_PROTO', "source 'key' is reserved for the physical E-stop input")
        self._latch_estop(req['source'])

    def _latch_estop(self, source: str) -> None:
        self._leave_armed('estop')
        newly = not self.estop
        self.estop = True
        self.estop_epoch += 1
        if newly or 'PERSISTENCE_UNCONFIRMED' in self.faults:
            self._persist_safety_latch()
        if newly:
            self._emit('estop_latched', source=source)
        self._sync_state('estop')

    def _latch_key_estop(self) -> None:
        self.estop_key_pressed = True
        self._key_release_at = None
        self._latch_estop('key')

    # ------------------------------------------------------------------ physical E-stop key (E4.9)
    def key_event(self, key_id: str, pressed: bool) -> None:
        """Physical input path (hardware backend or sim injector); not reachable from the socket."""
        with self.lock:
            if key_id != self.estop_key_id:
                return                                         # any other key can never latch or release the E-stop
            if pressed:
                if self.shutting_down:
                    return
                if not self.started:
                    self.estop_key_pressed = True              # start() latches it before accepting anything
                    return
                self._latch_key_estop()
                if self.on_void:
                    self.on_void()                             # queued arm/clear/motion requests are voided, like any E-stop
            elif self.estop_key_pressed and self._key_release_at is None:
                self._key_release_at = self.now_ms() + self.key_release_debounce_ms

    def _settle_key_release(self, now: int) -> None:
        if self._key_release_at is not None and now >= self._key_release_at:
            self._key_release_at = None
            self.estop_key_pressed = False                     # released and stable: clear_estop may now be granted

    def release_estop_key(self) -> None:
        """Test helper: a stable release (sim)."""
        self.key_event(self.estop_key_id, False)
        with self.lock:
            self._key_release_at = None
            self.estop_key_pressed = False

    def _op_clear_estop(self, req, now):
        if not self.estop:
            raise ProtocolError('E_STATE', 'no E-stop latched')
        if self.estop_key_pressed:
            raise ProtocolError('E_ESTOP', 'E-stop key still pressed')
        self.estop = False                                    # to FAULT if a fault is latched, else DISARMED
        self._persist()
        self._emit('estop_cleared')
        self._sync_state('estop_cleared')

    def _op_clear_fault(self, req, now):
        if self.estop:
            raise ProtocolError('E_ESTOP', 'clear E-stop first')
        latched = set(self.fault_codes())
        if not latched:
            raise ProtocolError('E_STATE', 'no fault latched')
        cleared: List[str] = []
        for code in req['codes']:
            if code not in latched:
                continue
            if code in self._battery_codes():            # the live monitor decides first, then any restored copy
                ok, _reason = self.battery.clear_fault(now)
                if ok:
                    self._battery_latch_code = None
                    self.faults.pop(code, None)
                    cleared.append(code)
            elif code in self.faults:
                since = self.faults[code]
                if since is not None and now - since >= SIM_FAULT_DWELL_MS:
                    del self.faults[code]
                    cleared.append(code)
        if not cleared:
            raise ProtocolError('E_FAULT', 'fault conditions still present or dwell not elapsed')
        self._persist()
        self._emit('fault_cleared', codes=sorted(cleared))
        self._sync_state('fault_cleared')   # FAULT -> DISARMED only when none remain

    def _armed_op(self, req, now) -> None:
        self._require_state('ARMED')
        if req['arm_epoch'] != self.arm_epoch:
            raise ProtocolError('E_SESSION', 'stale arm_epoch')
        if self.lease_deadline_ms is None or now >= self.lease_deadline_ms:
            raise ProtocolError('E_LEASE', 'lease expired')

    def _renew(self, req, now) -> None:
        if req['lease_ms'] > self.lease_max_ms():
            raise ProtocolError('E_LIMIT', 'lease_ms above lease_max_ms')
        self.lease_deadline_ms = now + req['lease_ms']

    def _mix(self, vx: float, vy: float, wz: float) -> List[float]:
        raw = [vx - vy - wz, vx + vy + wz, vx + vy - wz, vx - vy + wz]       # FL FR RL RR
        peak = max(1.0, max(abs(v) for v in raw))
        cap = self.config['HAL_MOTOR_MAX_DUTY'] / 100.0
        w = self.calibration['wheels']
        return [cap * v / peak * w['sign'][i] * w['scale'][i] for i, v in enumerate(raw)]

    def _op_drive(self, req, now):
        self._armed_op(req, now)
        if req['source'] not in SOURCE_POLICY[self.policy_profile]:
            raise ProtocolError('E_MODE', f'source {req["source"]} rejected by {self.policy_profile} policy')
        duty = self._mix(req['vx'], req['vy'], req['wz'])
        faulted = open_fault_channels(self.calibration)
        if any(abs(duty[ch - 1]) > 0 for ch in faulted):
            raise ProtocolError('E_CALIB', 'non-zero output on a channel with an open wheel fault')
        self._renew(req, now)
        self.target_duty = tuple(round(d, 6) for d in duty)
        self._slew_to_target(now)                  # bounded by real elapsed time: a burst gains nothing

    def _op_hold(self, req, now):
        self._armed_op(req, now)
        self._renew(req, now)
        self._zero('hold')

    def _op_stop(self, req, now):
        self._armed_op(req, now)
        self._zero('stop')                                    # stays ARMED; the current lease continues

    def _op_head(self, req, now):
        self._armed_op(req, now)
        lim = SIM_HEAD_LIMIT_DEG
        self._head_from = self._head_at(now)
        self._head_to = (max(-lim, min(lim, float(req['pan_deg']))), max(-lim, min(lim, float(req['tilt_deg']))))
        self._head_start_ms = now
        self._head_duration_ms = int(req['duration_ms'])     # timed: interpolated on the injected clock

    def _op_indicator(self, req, now):
        if self._derive() == 'ESTOP':
            raise ProtocolError('E_ESTOP', 'E-stop latched')

    # ------------------------------------------------------------------ snapshot
    def snapshot(self, now: Optional[int] = None) -> Dict[str, Any]:
        if now is None or self._l2_session is not None:       # L2 reads block: an earlier timestamp would understate the age
            now = self.now_ms()
        b = self.battery.snapshot(now) if self.battery is not None else {
            'state': 'UNKNOWN', 'mv': None, 'age_ms': None, 'threshold_provenance': 'null'}
        left = 0
        if self.armed and self.lease_deadline_ms is not None:
            left = max(0, min(5000, self.lease_deadline_ms - now))
        return {
            'mode': self.mode, 'policy_profile': self.policy_profile, 'state': self._derive(),
            'faults': self.fault_codes(), 'estop': self.estop, 'lease_ms_left': left, 'arm_epoch': self.arm_epoch,
            'boot_id': self.boot_id,
            'battery': {'state': b['state'], 'mv': b['mv'], 'age_ms': b['age_ms'],
                        'thresholds_provenance': _provenance(b['threshold_provenance'])},
            'link': {'healthy': self.link_healthy, 'rx_age_ms': 0 if self.link_healthy else None,
                     'crc_errors': self.crc_errors},
            'duty': list(self.output.duty), 'head': {'pan_deg': self._head_at(now)[0], 'tilt_deg': self._head_at(now)[1]},
            'config_hash': self._config_hash(), 'calibration_hash': self._calibration_hash(),
            'backend': self.backend}

    # ------------------------------------------------------------------ sim fault injection (SIM only)
    def inject_link_loss(self) -> None:
        with self.lock:
            self.link_healthy = False
            self._latch_fault('LINK_LOST', 'link_lost')

    def inject_link_restore(self) -> None:
        with self.lock:
            self.link_healthy = True
            self._emit('link_restored')            # clears nothing by itself

    def inject_board_reset(self) -> None:
        with self.lock:
            self._latch_fault('BOARD_RESET', 'board_reset')

    def inject_crc_error(self, n: int = 1) -> None:
        with self.lock:
            self.crc_errors += n
            self._crc_streak += n
            if self._crc_streak >= SIM_CRC_STORM_STREAK:
                self._latch_fault('CRC_STORM', 'crc_storm')

    def inject_valid_frame(self) -> None:
        with self.lock:
            self._crc_streak = 0
