"""E4.8: forward the BOARD's battery report to the arbiter and UI (L1: exercised against the simulated board only).

With a non-simulated board backend the API has no local telemetry source, and it must not invent one or classify raw
voltages itself: the board owns battery policy (interface section 8). ``BoardBatteryMirror`` carries the board's reported
state, latch and raw reading, and refuses arming whenever the report is missing, stale, not OK or latched. It holds no
thresholds, so it can never approve anything the board would refuse. Fresh simulated values prove only the plumbing;
nothing here validates any pack or protects the battery (ADR-0012 R18).
"""
from typing import Callable, Optional

from control.battery import BatteryAction, BatteryMonitor, BatteryState

_FAULT_PREFIX = 'BATTERY_'
_FAULTING = (BatteryState.CRITICAL, BatteryState.STALE, BatteryState.SENSOR_FAULT)


class BoardBatteryMirror(BatteryMonitor):
    def __init__(self, source: Callable[[], Optional[dict]], stale_ms: int, **kwargs):
        super().__init__(None, **kwargs)
        if type(stale_ms) is not int or stale_ms <= 0:
            raise ValueError('stale_ms must be a positive integer')
        self._source = source
        self._stale_ms = stale_ms
        self._report: Optional[dict] = None
        self._report_ms: Optional[int] = None
        self._malformed = False

    # The arbiter feeds samples to local monitors; this one only reads the board's report.
    def on_sample(self, mv, t_ms=None, error=False, armed=False):
        return None

    def tick(self, armed: bool, t_ms: Optional[int] = None) -> None:
        now = self.now_ms() if t_ms is None else t_ms
        try:
            snap = self._source()
        except Exception:
            snap = None                                      # transport failure: keep the last report, it ages out
        # Absent (None) is a transport failure. Anything else that is not a well-formed report is an explicitly
        # malformed response and fails closed at once, even if an earlier OK report is still fresh.
        if snap is None:
            pass
        elif not (isinstance(snap, dict) and isinstance(snap.get('battery'), dict)):
            self._malformed = True
        # Freshness is judged from when a NEW report arrived. Re-reading the same cached object never renews it.
        elif snap is not self._report:
            self._report, self._report_ms, self._malformed = snap, now, False
        self._classify_report(now)

    def _classify_report(self, now: int) -> None:
        if self._malformed:
            self.state, self.latched, self.reason = BatteryState.SENSOR_FAULT, BatteryState.SENSOR_FAULT, 'board_report_malformed'
            self.last_mv = None
            return
        if self._report is None:
            self.state, self.latched, self.reason = BatteryState.UNKNOWN, None, 'no_board_report'
            return
        battery = self._report['battery']
        faults = self._report.get('faults')
        age = battery.get('age_ms')
        # The sample was already this old when the report arrived; add the time it has waited here.
        sample_age_ms = (age if type(age) is int and age >= 0 else 0) + (now - self._report_ms)
        if now - self._report_ms > self._stale_ms or sample_age_ms > self._stale_ms:
            self.state, self.reason = BatteryState.STALE, 'board_report_stale'
        else:
            try:
                self.state = BatteryState(battery.get('state'))
                self.reason = 'board_report'
            except ValueError:
                self.state, self.reason = BatteryState.SENSOR_FAULT, 'board_report_malformed'
            if self.state == BatteryState.OK and not self._complete(battery, faults):
                self.state, self.reason = BatteryState.SENSOR_FAULT, 'board_report_incomplete'
        self.latched = None
        for code in faults if isinstance(faults, list) else ():
            if isinstance(code, str) and code.startswith(_FAULT_PREFIX):
                try:
                    self.latched = BatteryState(code[len(_FAULT_PREFIX):])
                except ValueError:
                    self.latched = BatteryState.SENSOR_FAULT
                break
        if self.state in _FAULTING and self.latched is None:
            self.latched = self.state                    # fail closed even before the board's fault list catches up
        mv = self._report['battery'].get('mv')
        self.last_mv = mv if type(mv) is int else None

    @staticmethod
    def _complete(battery: dict, faults) -> bool:
        """An OK report must carry the raw sample, its age, its provenance and a well-formed fault list."""
        mv, age = battery.get('mv'), battery.get('age_ms')
        return (type(mv) is int and 0 <= mv <= 100000 and type(age) is int and age >= 0
                and isinstance(battery.get('thresholds_provenance'), str)
                and isinstance(faults, list) and all(isinstance(f, str) for f in faults))

    def arm_permitted(self, t_ms: Optional[int] = None):
        now = self.now_ms() if t_ms is None else t_ms
        self._classify_report(now)
        if self.latched is not None:
            return False, f'battery_fault_latched:{self.latched.value}'
        if self.state != BatteryState.OK:
            return False, f'battery_{self.state.value.lower()}'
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
        if self.state in (BatteryState.UNKNOWN,):
            return BatteryAction.DISARM
        return BatteryAction.NONE

    def clear_fault(self, t_ms=None):
        return False, 'board_owned'                      # only the board clears its latch (E4.11)

    def snapshot(self, t_ms: Optional[int] = None):
        now = self.now_ms() if t_ms is None else t_ms
        self._classify_report(now)
        b = (self._report or {}).get('battery') or {}
        age = b.get('age_ms')
        return {
            'state': self.state.value, 'latched': self.latched is not None, 'reason': self.reason,
            'mv': self.last_mv,
            'age_ms': None if self._report_ms is None else max(now - self._report_ms, 0) + (age if isinstance(age, int) else 0),
            'arm_permitted': self.arm_permitted(now)[0], 'rejected_samples': 0,
            'thresholds': None, 'threshold_provenance': b.get('thresholds_provenance') if isinstance(b.get('thresholds_provenance'), str) else None,
            'source': 'board', 'physical_protection_verified': False,
        }
