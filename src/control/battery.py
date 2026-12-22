"""Battery monitor state machine (S1-3, E4.8s; interface section 8; R14, R17).

THIS IS NOT VERIFIED PHYSICAL BATTERY PROTECTION. It verifies state-machine
logic against simulated telemetry only (R18). Thresholds are configuration and
none are validated for any pack yet (E1.1 battery triage pending).

States and effects (interface 8):

=============  ==========================================  ==============================
State          Condition                                   Effect
=============  ==========================================  ==============================
UNKNOWN        no confirmed samples yet                    arm refused
OK             fresh samples >= warn (with hysteresis)     arm allowed
WARN           low <= mv < warn                            arm refused; armed: alarm only
LOW            critical <= mv < low                        arm refused; armed: zero, DISARMED
CRITICAL       mv < critical                               zero, latched FAULT
STALE          no valid sample for stale_ms                disarmed: arm refused (not latched)
                                                           armed: zero, latched FAULT
SENSOR_FAULT   out of range, impossible slew, stuck value, zero, latched FAULT
               parse/CRC error streak
=============  ==========================================  ==============================

All time arithmetic uses the injected monotonic clock (milliseconds). Wall-clock
time is never consulted.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, fields
from enum import Enum
from typing import Callable, Deque, Dict, Optional, Tuple


class BatteryState(str, Enum):
    UNKNOWN = 'UNKNOWN'
    OK = 'OK'
    WARN = 'WARN'
    LOW = 'LOW'
    CRITICAL = 'CRITICAL'
    STALE = 'STALE'
    SENSOR_FAULT = 'SENSOR_FAULT'


class BatteryAction(str, Enum):
    NONE = 'none'
    ALARM = 'alarm'      # stay armed, warn the operator
    DISARM = 'disarm'    # zero output, DISARMED, not latched
    FAULT = 'fault'      # zero output, latched FAULT


_LEVEL_RANK = {BatteryState.OK: 0, BatteryState.WARN: 1, BatteryState.LOW: 2}

#: Field name -> config key.
_FIELD_KEYS = {
    'warn_mv': 'BATTERY_WARN_MV',
    'low_mv': 'BATTERY_LOW_MV',
    'critical_mv': 'BATTERY_CRITICAL_MV',
    'hysteresis_mv': 'BATTERY_HYSTERESIS_MV',
    'stale_ms': 'BATTERY_STALE_MS',
    'telemetry_period_ms': 'BATTERY_TELEMETRY_PERIOD_MS',
    'confirm_samples': 'BATTERY_CONFIRM_SAMPLES',
    'dwell_ms': 'BATTERY_DWELL_MS',
    'plausible_min_mv': 'BATTERY_PLAUSIBLE_MIN_MV',
    'plausible_max_mv': 'BATTERY_PLAUSIBLE_MAX_MV',
    'max_slew_mv_per_s': 'BATTERY_MAX_SLEW_MV_PER_S',
    'stuck_samples': 'BATTERY_STUCK_SAMPLES',
    'error_streak': 'BATTERY_ERROR_STREAK',
}


@dataclass(frozen=True)
class BatteryThresholds:
    """A validated threshold set. Construction fails on any R17 rule violation."""

    warn_mv: int
    low_mv: int
    critical_mv: int
    hysteresis_mv: int
    stale_ms: int
    telemetry_period_ms: int
    confirm_samples: int
    dwell_ms: int
    plausible_min_mv: int
    plausible_max_mv: int
    max_slew_mv_per_s: int
    stuck_samples: int
    error_streak: int
    provenance: str = 'unspecified'

    def __post_init__(self):
        from config.validate import battery_threshold_violations

        values = {key: getattr(self, name) for name, key in _FIELD_KEYS.items()}
        problems = [f'{key} must be >= 1' for key, value in values.items()
                    if value is None or value < (0 if key == 'BATTERY_PLAUSIBLE_MIN_MV' else 1)]
        problems += [str(v) for v in battery_threshold_violations(values)]
        if problems:
            raise ValueError('E_BATTERY_THRESHOLDS: ' + '; '.join(problems))

    @classmethod
    def from_config(cls, cfg) -> Optional['BatteryThresholds']:
        """Thresholds from the validated config, or None when any value is null."""
        values = {name: cfg[key] for name, key in _FIELD_KEYS.items()}
        if any(v is None for v in values.values()):
            return None
        synthetic = any(key in cfg.synthetic_keys for key in _FIELD_KEYS.values())
        provenance = 'synthetic-sim-default' if synthetic else f'config:{cfg.provenance["BATTERY_WARN_MV"]}'
        return cls(provenance=provenance, **values)

    def as_dict(self) -> Dict[str, object]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


class BatteryMonitor:
    """Battery state machine fed with (mv, monotonic receipt time) samples."""

    LATCHING = frozenset({BatteryState.CRITICAL, BatteryState.SENSOR_FAULT, BatteryState.STALE})

    def __init__(self, thresholds: Optional[BatteryThresholds], clock: Callable[[], float] = time.monotonic):
        self.thresholds = thresholds
        self._clock = clock
        self.state = BatteryState.UNKNOWN
        self.latched: Optional[BatteryState] = None
        self.reason: Optional[str] = 'no_samples' if thresholds else 'thresholds_null'
        self.last_mv: Optional[int] = None
        self._last_valid_ms: Optional[int] = None
        self._prev_mv: Optional[int] = None
        self._prev_ms: Optional[int] = None
        self._same_count = 0
        self._error_count = 0
        self._recent: Deque[BatteryState] = deque(maxlen=thresholds.confirm_samples if thresholds else 1)
        self._down_count = 0
        self._down_levels: Deque[BatteryState] = deque(maxlen=thresholds.confirm_samples if thresholds else 1)
        self._up_count = 0
        self._up_since: Optional[int] = None
        self._mid_count = 0
        self._absent_since: Optional[int] = None
        self.transitions = 0
        # CR-06: timestamp of the last accepted sample (valid or error). Sample
        # timestamps must strictly increase and may not lie in the future.
        self._last_sample_ms: Optional[int] = None
        self.rejected_samples = 0
        self.last_rejection: Optional[str] = None

    # ------------------------------------------------------------------ time
    def now_ms(self) -> int:
        return int(self._clock() * 1000)

    # --------------------------------------------------------------- samples
    def on_sample(self, mv: Optional[int], t_ms: Optional[int] = None, error: bool = False,
                  armed: bool = False) -> None:
        """Feed one telemetry sample. ``error`` marks a parse or CRC failure.

        Staleness is evaluated at the sample's own timestamp *before* the sample is
        used, so a telemetry gap is never hidden by buffered samples drained later
        (PR #99 review): an armed gap still latches STALE when data resumes.
        """
        thr = self.thresholds
        if thr is None:
            return
        now = self.now_ms()
        t = now if t_ms is None else t_ms
        # CR-06: ordering is checked before the sample is used in any way. A duplicate,
        # out-of-order or future timestamp never extends freshness, never advances the
        # staleness clock and never contributes to a recovery dwell. It counts toward
        # the error streak, so a persistently misordered stream becomes SENSOR_FAULT.
        rejection = None
        if t > now:
            rejection = 'future_timestamp'
        elif self._last_sample_ms is not None and t == self._last_sample_ms:
            rejection = 'duplicate_timestamp'
        elif self._last_sample_ms is not None and t < self._last_sample_ms:
            rejection = 'out_of_order_timestamp'
        if rejection is not None:
            self.rejected_samples += 1
            self.last_rejection = rejection
            self._reset_confirmation()  # any invalid sample restarts confirmation and dwell
            self._error_count += 1
            if self._error_count >= thr.error_streak:
                self._sensor_fault(self._last_sample_ms if self._last_sample_ms is not None else now,
                                   rejection)
            return
        self._last_sample_ms = t
        self.tick(armed, t)
        if error or mv is None:
            # A parse/CRC error interrupts continuous recovery: the dwell restarts
            # before the error count can be reset by the next valid sample (PR #99 review).
            self._reset_confirmation()
            self._error_count += 1
            if self._error_count >= thr.error_streak:
                self._sensor_fault(t, 'error_streak')
            return
        if not thr.plausible_min_mv <= mv <= thr.plausible_max_mv:
            self._sensor_fault(t, 'out_of_range')
            return
        if self._prev_mv is not None and self._prev_ms is not None:
            dt_ms = max(t - self._prev_ms, 1)
            if abs(mv - self._prev_mv) * 1000.0 / dt_ms > thr.max_slew_mv_per_s:
                self._prev_mv, self._prev_ms = mv, t
                self._sensor_fault(t, 'impossible_slew')
                return
        self._same_count = self._same_count + 1 if mv == self._prev_mv else 1
        self._prev_mv, self._prev_ms = mv, t
        if self._same_count >= thr.stuck_samples:
            self._sensor_fault(t, 'stuck_value')
            return

        self._error_count = 0
        self._last_valid_ms = t
        self.last_mv = mv
        if self.latched is not None:
            if mv < thr.critical_mv and self.latched == BatteryState.STALE:
                # Fresh data below critical supersedes a STALE latch.
                self._latch(BatteryState.CRITICAL, t, 'below_critical')
                return
            self._track_clear_condition(t, mv)
            return
        if mv < thr.critical_mv:
            self._latch(BatteryState.CRITICAL, t, 'below_critical')
            return
        self._evaluate_level(t, mv)

    def tick(self, armed: bool, t_ms: Optional[int] = None) -> None:
        """Advance time: detect staleness (monotonic only)."""
        thr = self.thresholds
        if thr is None or self._last_valid_ms is None:
            return
        t = self.now_ms() if t_ms is None else t_ms
        if t - self._last_valid_ms <= thr.stale_ms:
            return
        # Every telemetry gap longer than stale_ms breaks continuity, including repeated
        # gaps while already STALE: confirmation must restart from consecutive valid samples.
        self._reset_confirmation()
        if self.latched is not None:
            return
        if armed:
            self._latch(BatteryState.STALE, t, 'stale_while_armed')
        elif self.state != BatteryState.STALE:
            self._set(BatteryState.STALE, 'stale')

    # -------------------------------------------------------------- policies
    def arm_permitted(self, t_ms: Optional[int] = None) -> Tuple[bool, str]:
        """Arming is allowed only in OK with fresh data (R17: WARN refuses)."""
        if self.thresholds is None:
            return False, 'battery_thresholds_null'
        if self.latched is not None:
            return False, f'battery_fault_latched:{self.latched.value}'
        if self.state != BatteryState.OK:
            return False, f'battery_{self.state.value.lower()}'
        t = self.now_ms() if t_ms is None else t_ms
        if self._last_valid_ms is None or t - self._last_valid_ms > self.thresholds.stale_ms:
            return False, 'battery_stale'
        return True, 'battery_ok'

    def required_action(self, armed: bool) -> BatteryAction:
        if self.latched is not None:
            return BatteryAction.FAULT
        if not armed:
            return BatteryAction.NONE
        if self.state == BatteryState.LOW:
            return BatteryAction.DISARM
        if self.state == BatteryState.WARN:
            return BatteryAction.ALARM
        return BatteryAction.NONE

    def clear_fault(self, t_ms: Optional[int] = None) -> Tuple[bool, str]:
        """Operator clear of a latched fault. Enforced here, not by the caller (CR-05):

        - fresh telemetry: the last valid sample is no older than stale_ms at ``t``;
        - no fault condition: the most recent sample was valid (no error, rejected or
          implausible sample since) and at or above critical + hysteresis;
        - continuous recovery dwell: that condition held for dwell_ms, measured over
          samples actually received. Gaps longer than stale_ms restart it (on_sample),
          and the dwell is never extrapolated past the last valid sample.
        """
        if self.latched is None:
            return True, 'not_latched'
        thr = self.thresholds
        t = self.now_ms() if t_ms is None else t_ms
        if self._last_valid_ms is None or t - self._last_valid_ms > thr.stale_ms:
            self._absent_since = None  # no fresh data: the dwell must start again
            return False, 'telemetry_stale'
        if self._error_count or self._absent_since is None:
            return False, 'condition_present'
        if self._last_valid_ms - self._absent_since < thr.dwell_ms:
            return False, 'dwell_not_elapsed'
        self.latched = None
        self._reset_tracking()
        self._set(BatteryState.UNKNOWN, 'cleared_reevaluating')
        return True, 'cleared'

    def snapshot(self, t_ms: Optional[int] = None) -> Dict[str, object]:
        """Telemetry block for /health and /control/state (schema in BATTERY.md)."""
        t = self.now_ms() if t_ms is None else t_ms
        thr = self.thresholds
        return {
            'state': self.state.value,
            'latched': self.latched is not None,
            'reason': self.reason,
            'mv': self.last_mv,
            'age_ms': None if self._last_valid_ms is None else max(t - self._last_valid_ms, 0),
            'arm_permitted': self.arm_permitted(t)[0],
            'rejected_samples': self.rejected_samples,
            'thresholds': None if thr is None else {
                'warn_mv': thr.warn_mv, 'low_mv': thr.low_mv, 'critical_mv': thr.critical_mv,
                'hysteresis_mv': thr.hysteresis_mv, 'stale_ms': thr.stale_ms,
            },
            'threshold_provenance': None if thr is None else thr.provenance,
            'physical_protection_verified': False,
        }

    # -------------------------------------------------------------- internals
    def _classify(self, mv: int) -> BatteryState:
        thr = self.thresholds
        if mv < thr.low_mv:
            return BatteryState.LOW
        if mv < thr.warn_mv:
            return BatteryState.WARN
        return BatteryState.OK

    def _evaluate_level(self, t: int, mv: int) -> None:
        thr = self.thresholds
        level = self._classify(mv)
        if self.state in (BatteryState.UNKNOWN, BatteryState.STALE):
            # Re-evaluation: N consecutive valid samples; the worst level wins.
            self._recent.append(level)
            if len(self._recent) >= thr.confirm_samples:
                self._set(max(self._recent, key=_LEVEL_RANK.get), 'confirmed')
            return
        current = self.state
        if _LEVEL_RANK[level] > _LEVEL_RANK[current]:
            # Downward: N consecutive samples worse than the current state. The new
            # state is the least severe level that all N samples support, so one LOW
            # sample after two WARN samples moves to WARN, not LOW (PR #99 review).
            self._up_count, self._up_since, self._mid_count = 0, None, 0
            self._down_count += 1
            self._down_levels.append(level)
            if len(self._down_levels) >= thr.confirm_samples:
                target = min(self._down_levels, key=_LEVEL_RANK.get)
                if _LEVEL_RANK[target] > _LEVEL_RANK[current]:
                    window = list(self._down_levels)
                    self._set(target, 'threshold_crossed')
                    # Keep the window: consecutive samples of a worse level keep counting
                    # toward that level's own confirmation across this transition.
                    self._down_levels.extend(window)
            return
        self._down_count = 0
        self._down_levels.clear()
        if current == BatteryState.OK:
            return
        if mv >= thr.warn_mv + thr.hysteresis_mv:
            # Upward to OK: above warn + hysteresis for dwell_ms and N samples.
            self._mid_count = 0
            self._up_count += 1
            if self._up_since is None:
                self._up_since = t
            if self._up_count >= thr.confirm_samples and t - self._up_since >= thr.dwell_ms:
                self._set(BatteryState.OK, 'recovered')
        elif current == BatteryState.LOW and mv >= thr.low_mv + thr.hysteresis_mv:
            self._up_count, self._up_since = 0, None
            self._mid_count += 1
            if self._mid_count >= thr.confirm_samples:
                self._set(BatteryState.WARN, 'partially_recovered')
        else:
            self._up_count, self._up_since, self._mid_count = 0, None, 0

    def _track_clear_condition(self, t: int, mv: int) -> None:
        thr = self.thresholds
        # Every latch (CRITICAL, STALE, SENSOR_FAULT) needs fresh, valid samples at or
        # above critical + hysteresis for dwell_ms; a plausible-but-critical voltage
        # never makes a STALE or SENSOR_FAULT latch clearable (PR #99 review).
        absent = mv >= thr.critical_mv + thr.hysteresis_mv
        if absent:
            if self._absent_since is None:
                self._absent_since = t
        else:
            self._absent_since = None

    def _sensor_fault(self, t: int, reason: str) -> None:
        if self.latched is not None:
            self._absent_since = None
            if self.latched != BatteryState.SENSOR_FAULT:
                self.latched = BatteryState.SENSOR_FAULT  # a sensor fault supersedes
                self._set(BatteryState.SENSOR_FAULT, reason)
            return
        self._latch(BatteryState.SENSOR_FAULT, t, reason)

    def _latch(self, state: BatteryState, t: int, reason: str) -> None:
        self.latched = state
        self._absent_since = None
        self._set(state, reason)

    def _set(self, state: BatteryState, reason: str) -> None:
        if state != self.state:
            self.transitions += 1
        self.state = state
        self.reason = reason
        self._down_count = self._up_count = self._mid_count = 0
        self._down_levels.clear()
        self._up_since = None
        if state in (BatteryState.UNKNOWN, BatteryState.STALE):
            self._recent.clear()

    def _reset_confirmation(self) -> None:
        """Forget level-confirmation and recovery progress (error counter is kept)."""
        self._absent_since = None
        self._recent.clear()
        self._down_count = self._up_count = self._mid_count = 0
        self._down_levels.clear()
        self._up_since = None

    def _reset_tracking(self) -> None:
        self._error_count = 0  # _last_sample_ms is kept: ordering survives a clear
        self._same_count = 0
        self._absent_since = None
        self._recent.clear()


class SimulatedBatterySource:
    """Deterministic simulated telemetry (SIM only). Not a model of any real pack.

    Profiles are defined relative to the configured thresholds, so no absolute
    voltage appears here. ``poll(now_ms)`` returns every sample due since the
    previous poll, stamped at its nominal time, modelling a telemetry buffer.
    The first poll also delivers a short history, so a fresh SIM arbiter reaches
    OK without waiting.
    """

    PROFILES = ('nominal', 'slow_decay', 'step_drop', 'noisy_threshold', 'dropout', 'stuck')

    def __init__(self, thresholds: BatteryThresholds, profile: str = 'nominal',
                 start_ms: Optional[int] = None, clock: Callable[[], float] = time.monotonic,
                 event_ms: int = 2000, dropout_ms: Optional[int] = None, decay_mv_per_s: Optional[float] = None):
        if profile not in self.PROFILES:
            raise ValueError(f'unknown battery sim profile {profile!r}')
        self.thr = thresholds
        self.profile = profile
        self._clock = clock
        now = int(clock() * 1000)
        history = thresholds.telemetry_period_ms * (thresholds.confirm_samples + 1)
        self.start_ms = (now - history) if start_ms is None else start_ms
        self._next_ms = self.start_ms
        # CR-07: the most history one poll may replay. Anything older is dropped, so a
        # long scheduling delay costs bounded memory and time, and shows up as a gap.
        self.max_backlog_ms = max(thresholds.stale_ms, history)
        self.dropped_samples = 0
        self.event_ms = event_ms                      # profile event offset from start
        self.dropout_ms = dropout_ms if dropout_ms is not None else 2 * thresholds.stale_ms
        # The nominal level sits midway between warn + hysteresis and plausible_max,
        # so every valid threshold set yields plausible samples (PR #99 review).
        headroom = thresholds.plausible_max_mv - (thresholds.warn_mv + thresholds.hysteresis_mv)
        if headroom < 4:
            raise ValueError('battery sim profiles need at least 4 mV between warn + hysteresis '
                             'and plausible_max (synthetic jitter must stay plausible)')
        self.nominal_mv = thresholds.warn_mv + thresholds.hysteresis_mv + headroom // 2
        self.jitter_mv = min(2, headroom // 2)
        span = self.nominal_mv - (thresholds.critical_mv - 200)
        self.decay_mv_per_s = decay_mv_per_s if decay_mv_per_s is not None else span / 20.0

    def value_at(self, t_ms: int) -> Optional[int]:
        thr = self.thr
        k = (t_ms - self.start_ms) // thr.telemetry_period_ms
        elapsed = t_ms - self.start_ms
        nominal = self.nominal_mv
        # Deterministic +/-jitter so a healthy sensor never looks stuck.
        jitter = max(-self.jitter_mv, min(self.jitter_mv, (k % 5) - 2))
        if self.profile == 'nominal':
            return nominal + jitter
        if self.profile == 'slow_decay':
            return int(nominal - self.decay_mv_per_s * elapsed / 1000.0) + jitter
        if self.profile == 'step_drop':
            if elapsed < self.event_ms:
                return nominal + jitter
            return (thr.low_mv + thr.critical_mv) // 2 + jitter
        if self.profile == 'noisy_threshold':
            # Starts OK, then oscillates within +/- (hysteresis/3) around warn.
            if elapsed < self.event_ms:
                return nominal + jitter
            amp = max(thr.hysteresis_mv // 3, 1)
            return thr.warn_mv + (amp if k % 2 == 0 else -amp) + jitter
        if self.profile == 'dropout':
            if self.event_ms <= elapsed < self.event_ms + self.dropout_ms:
                return None  # no sample delivered
            return nominal + jitter
        if self.profile == 'stuck':
            if elapsed < self.event_ms:
                return nominal + jitter
            return nominal
        raise AssertionError(self.profile)

    def poll(self, now_ms: Optional[int] = None):
        """Samples due since the last poll, oldest first, bounded (CR-07).

        If the backlog is older than ``max_backlog_ms`` (a scheduling delay longer
        than the staleness window), it is not replayed: only the newest due sample
        is delivered. The monitor then sees the real gap and goes STALE (latching if
        armed) instead of having it filled in with buffered history. Skipping is
        arithmetic, so neither memory nor time grows with the length of the delay.
        """
        now = int(self._clock() * 1000) if now_ms is None else now_ms
        out = []
        period = self.thr.telemetry_period_ms
        if self._next_ms <= now and now - self._next_ms > self.max_backlog_ms:
            newest = self._next_ms + ((now - self._next_ms) // period) * period
            self.dropped_samples += (newest - self._next_ms) // period
            self._next_ms = newest
        while self._next_ms <= now:
            mv = self.value_at(self._next_ms)
            if mv is not None:
                out.append((self._next_ms, mv))
            self._next_ms += self.thr.telemetry_period_ms
        return out
