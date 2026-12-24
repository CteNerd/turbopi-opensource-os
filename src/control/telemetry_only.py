"""P32 read-only synthetic battery observations; not a calibrated monitor."""
from control.battery import BatteryAction, BatteryMonitor


class UncalibratedTelemetryMonitor(BatteryMonitor):
    """Retain raw SIM observations without ever classifying or permitting arm.

    The representable integer range is the existing board wire schema, not a
    pack-specific plausible range or physical operating limit.
    """

    def __init__(self, **kwargs):
        super().__init__(None, **kwargs)
        self._observed_ms = None
        self._observed_mv = None

    def on_sample(self, mv, t_ms=None, error=False, armed=False):
        now = self.now_ms()
        stamp = now if t_ms is None else t_ms
        if type(stamp) is not int or stamp < 0 or stamp > now:
            reason = 'invalid_timestamp'
        elif self._last_sample_ms is not None and stamp <= self._last_sample_ms:
            reason = 'non_monotonic_timestamp'
        elif error or type(mv) is not int or not 0 <= mv <= 100000:
            reason = 'invalid_raw_sample'
            # A malformed observation must not be replaced by an older replay.
            self._last_sample_ms = stamp
        else:
            self._last_sample_ms = self._observed_ms = stamp
            self._observed_mv = mv
            self.last_rejection = None
            return
        self.rejected_samples += 1
        self.last_rejection = reason

    def required_action(self, armed):
        if armed:  # defense in depth if a caller somehow reports ARMED
            return BatteryAction.FAULT if self.latched else BatteryAction.DISARM
        return super().required_action(armed)

    def clear_fault(self, t_ms=None):
        return False, 'telemetry_only'

    def snapshot(self, t_ms=None):
        snap = super().snapshot(t_ms)
        now = self.now_ms() if t_ms is None else t_ms
        snap['mv'] = self._observed_mv
        snap['age_ms'] = None if self._observed_ms is None else max(0, now - self._observed_ms)
        return snap
