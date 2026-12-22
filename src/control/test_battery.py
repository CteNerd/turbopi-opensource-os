"""Tests for the simulated battery monitor (S1-3, E4.8s; R14, R17).

Logic verification only. Passing these tests is NOT evidence of physical battery
protection (R18). All thresholds are synthetic and deliberately non-physical.
"""

import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import ConfigError, validate  # noqa: E402
from control.arbiter import ControlArbiter  # noqa: E402
from control.battery import (  # noqa: E402
    BatteryAction,
    BatteryMonitor,
    BatteryState,
    BatteryThresholds,
    SimulatedBatterySource,
)
from hal.motor import SimulatedMotorHAL  # noqa: E402

S = BatteryState


def synthetic_thresholds(**overrides):
    values = dict(
        warn_mv=3000, low_mv=2000, critical_mv=1000, hysteresis_mv=100, stale_ms=1000,
        telemetry_period_ms=100, confirm_samples=3, dwell_ms=500, plausible_min_mv=500,
        plausible_max_mv=5000, max_slew_mv_per_s=50000, stuck_samples=50, error_streak=5,
        provenance='synthetic-test',
    )
    values.update(overrides)
    return BatteryThresholds(**values)


class FakeClock:
    """Monotonic test clock in seconds."""

    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance_ms(self, ms):
        self.t += ms / 1000.0

    @property
    def ms(self):
        return int(self.t * 1000)


class MonitorHarness(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.thr = synthetic_thresholds()
        self.mon = BatteryMonitor(self.thr, clock=self.clock)
        self._k = 0

    def feed(self, mv, n=1, armed=False, step_ms=100):
        """Feed n samples at the telemetry period with a +/-1 mV wobble (not stuck)."""
        for _ in range(n):
            self.clock.advance_ms(step_ms)
            self._k += 1
            wobble = 0 if mv is None else (1 if self._k % 2 else -1)
            self.mon.on_sample(None if mv is None else mv + wobble, self.clock.ms)
            self.mon.tick(armed, self.clock.ms)

    def reach_ok(self):
        self.feed(3600, n=3)
        self.assertEqual(self.mon.state, S.OK)


class TestThresholdValidation(unittest.TestCase):
    def test_valid_synthetic_set(self):
        synthetic_thresholds()

    def test_invalid_sets_rejected(self):
        bad = {
            'ordering': dict(low_mv=3500),
            'critical_not_positive': dict(critical_mv=0),
            'hysteresis_too_large': dict(hysteresis_mv=1000),
            'hysteresis_zero': dict(hysteresis_mv=0),
            'stale_not_above_2x_period': dict(stale_ms=200),
            'stale_above_max': dict(stale_ms=60000),
            'outside_plausible_range': dict(plausible_min_mv=1500),
            'warn_plus_hysteresis_unreachable': dict(plausible_max_mv=3050),
            'confirm_zero': dict(confirm_samples=0),
            'dwell_zero': dict(dwell_ms=0),
        }
        for name, override in bad.items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    synthetic_thresholds(**override)

    def test_invalid_sets_rejected_at_config_load(self):
        for raw in ({'BATTERY_LOW_MV': '3500'}, {'BATTERY_HYSTERESIS_MV': '1000'}, {'BATTERY_STALE_MS': '150'}):
            with self.subTest(raw=raw):
                with self.assertRaises(ConfigError) as ctx:
                    validate(raw)
                self.assertTrue(any(v.code == 'E_BATTERY_THRESHOLDS' for v in ctx.exception.violations))

    def test_sim_profile_is_labelled_synthetic(self):
        thr = BatteryThresholds.from_config(validate({}))
        self.assertEqual(thr.provenance, 'synthetic-sim-default')

    def test_null_thresholds_refuse_arming(self):
        mon = BatteryMonitor(None)
        mon.on_sample(3600)
        self.assertEqual(mon.arm_permitted(), (False, 'battery_thresholds_null'))
        self.assertEqual(mon.state, S.UNKNOWN)


class TestStates(MonitorHarness):
    def test_unknown_until_n_samples(self):
        self.assertEqual(self.mon.arm_permitted()[0], False)
        self.feed(3600, n=2)
        self.assertEqual(self.mon.state, S.UNKNOWN)
        self.feed(3600)
        self.assertEqual(self.mon.state, S.OK)
        self.assertEqual(self.mon.arm_permitted(), (True, 'battery_ok'))

    def test_arming_only_in_ok(self):
        cases = {S.WARN: 2500, S.LOW: 1500}
        for state, mv in cases.items():
            with self.subTest(state=state):
                mon = BatteryMonitor(self.thr, clock=self.clock)
                for i in range(3):
                    self.clock.advance_ms(100)
                    mon.on_sample(mv + i, self.clock.ms)
                self.assertEqual(mon.state, state)
                self.assertFalse(mon.arm_permitted()[0])

    def test_warn_while_armed_alarms_but_stays_armed(self):
        self.reach_ok()
        self.feed(2500, n=3, armed=True)
        self.assertEqual(self.mon.state, S.WARN)
        self.assertEqual(self.mon.required_action(armed=True), BatteryAction.ALARM)
        self.assertFalse(self.mon.arm_permitted()[0])

    def test_low_while_armed_disarms_not_latched(self):
        self.reach_ok()
        self.feed(1500, n=3, armed=True)
        self.assertEqual(self.mon.state, S.LOW)
        self.assertEqual(self.mon.required_action(armed=True), BatteryAction.DISARM)
        self.assertIsNone(self.mon.latched)

    def test_low_recovers_only_above_warn_plus_hysteresis_for_dwell(self):
        self.reach_ok()
        self.feed(1500, n=3)
        self.feed(3050, n=10)  # above warn, below warn + hysteresis
        self.assertNotEqual(self.mon.state, S.OK)
        self.feed(3200, n=4)   # 400 ms: dwell (500 ms) not yet elapsed
        self.assertNotEqual(self.mon.state, S.OK)
        self.feed(3200, n=3)
        self.assertEqual(self.mon.state, S.OK)

    def test_critical_is_immediate_and_latched(self):
        self.reach_ok()
        self.feed(900)
        self.assertEqual((self.mon.state, self.mon.latched), (S.CRITICAL, S.CRITICAL))
        self.assertEqual(self.mon.required_action(armed=False), BatteryAction.FAULT)

    def test_latched_clear_needs_dwell_and_operator(self):
        self.reach_ok()
        self.feed(900)
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'condition_present'))
        self.feed(3600, n=3)  # condition absent for 200 ms
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'dwell_not_elapsed'))
        self.feed(3600, n=4)
        self.assertEqual(self.mon.state, S.CRITICAL, 'never clears itself')
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (True, 'cleared'))
        self.assertEqual(self.mon.state, S.UNKNOWN)
        self.assertFalse(self.mon.arm_permitted()[0])
        self.feed(3600, n=3)
        self.assertTrue(self.mon.arm_permitted()[0])


class TestStaleness(MonitorHarness):
    def test_only_monotonic_time_affects_staleness(self):
        self.reach_ok()
        real_time = time.time
        with patch('time.time', side_effect=lambda: real_time() + 7200):  # wall clock jumps forward
            self.mon.tick(armed=False, t_ms=self.clock.ms)
            self.assertEqual(self.mon.state, S.OK)
        with patch('time.time', side_effect=lambda: real_time() - 7200):  # and backward
            self.mon.tick(armed=False, t_ms=self.clock.ms)
            self.assertEqual(self.mon.state, S.OK)
        self.clock.advance_ms(self.thr.stale_ms + 1)
        self.mon.tick(armed=False)
        self.assertEqual(self.mon.state, S.STALE)

    def test_stale_while_disarmed_is_not_latched_and_recovers(self):
        self.reach_ok()
        self.clock.advance_ms(1100)
        self.mon.tick(armed=False)
        self.assertEqual((self.mon.state, self.mon.latched), (S.STALE, None))
        self.assertFalse(self.mon.arm_permitted()[0])
        self.feed(3600, n=3)
        self.assertEqual(self.mon.state, S.OK)

    def test_stale_while_armed_latches_fault(self):
        self.reach_ok()
        self.clock.advance_ms(1100)
        self.mon.tick(armed=True)
        self.assertEqual((self.mon.state, self.mon.latched), (S.STALE, S.STALE))
        self.assertEqual(self.mon.required_action(armed=True), BatteryAction.FAULT)


class TestConfirmationContinuity(MonitorHarness):
    """PR #110 review: confirmation and recovery need consecutive valid samples."""

    def err(self):
        self.clock.advance_ms(100)
        self.mon.on_sample(None, self.clock.ms, error=True)

    def test_interleaved_errors_cannot_confirm_unknown_to_ok(self):
        for _ in range(3):
            self.feed(3600, n=1)
            self.err()
        self.feed(3600, n=1)
        self.assertEqual(self.mon.state, S.UNKNOWN)
        self.feed(3600, n=3)
        self.assertEqual(self.mon.state, S.OK)

    def test_repeated_stale_gaps_do_not_accumulate_confirmation(self):
        self.reach_ok()
        self.clock.advance_ms(self.thr.stale_ms + 100)
        self.mon.tick(armed=False)
        self.assertEqual(self.mon.state, S.STALE)
        for _ in range(3):  # healthy readings each separated by another outage
            self.feed(3600, n=1)
            self.clock.advance_ms(self.thr.stale_ms + 100)
            self.mon.tick(armed=False)
        self.feed(3600, n=1)
        self.assertEqual(self.mon.state, S.STALE)
        self.assertFalse(self.mon.arm_permitted()[0])
        self.feed(3600, n=3)
        self.assertEqual(self.mon.state, S.OK)

    def test_rejected_timestamp_resets_confirmation(self):
        self.feed(3600, n=2)
        self.mon.on_sample(3600, self.clock.ms)  # duplicate timestamp: rejected
        self.feed(3600, n=1)
        self.assertEqual(self.mon.state, S.UNKNOWN)


class TestSensorFaults(MonitorHarness):
    def assertSensorFault(self, reason):
        self.assertEqual((self.mon.state, self.mon.latched, self.mon.reason), (S.SENSOR_FAULT, S.SENSOR_FAULT, reason))

    def test_out_of_range(self):
        self.reach_ok()
        self.feed(6000)
        self.assertSensorFault('out_of_range')

    def test_impossible_slew(self):
        self.reach_ok()
        self.feed(3600 - 2500, step_ms=10)  # 2500 mV in 10 ms = 250000 mV/s > 50000
        self.assertSensorFault('impossible_slew')

    def test_stuck_value(self):
        self.reach_ok()
        for _ in range(self.thr.stuck_samples):
            self.clock.advance_ms(100)
            self.mon.on_sample(3600, self.clock.ms)
        self.assertSensorFault('stuck_value')

    def test_error_streak(self):
        self.reach_ok()
        for _ in range(self.thr.error_streak - 1):
            self.clock.advance_ms(10)  # distinct timestamps (CR-06)
            self.mon.on_sample(None, self.clock.ms, error=True)
        self.assertEqual(self.mon.state, S.OK)
        self.clock.advance_ms(10)
        self.mon.on_sample(None, self.clock.ms, error=True)
        self.assertSensorFault('error_streak')

    def test_isolated_errors_reset_by_valid_samples(self):
        self.reach_ok()
        for _ in range(10):
            for _ in range(self.thr.error_streak - 1):
                self.mon.on_sample(None, self.clock.ms, error=True)
            self.feed(3600)
        self.assertEqual(self.mon.state, S.OK)


class TestSimProfiles(unittest.TestCase):
    def run_profile(self, profile, seconds, armed_after_ok=False, **kw):
        clock = FakeClock()
        thr = synthetic_thresholds()
        mon = BatteryMonitor(thr, clock=clock)
        src = SimulatedBatterySource(thr, profile=profile, clock=clock, **kw)
        states = []
        for _ in range(int(seconds * 20)):  # 50 ms control ticks
            clock.advance_ms(50)
            for t_ms, mv in src.poll(clock.ms):
                mon.on_sample(mv, t_ms)
            armed = armed_after_ok and mon.state == S.OK
            mon.tick(armed, clock.ms)
            if not states or states[-1] != mon.state:
                states.append(mon.state)
        return mon, states

    def test_nominal_reaches_ok_and_stays(self):
        mon, states = self.run_profile('nominal', 10)
        self.assertEqual(states, [S.OK])

    def test_slow_decay_degrades_in_order(self):
        mon, states = self.run_profile('slow_decay', 21)
        self.assertEqual(states, [S.OK, S.WARN, S.LOW, S.CRITICAL])
        self.assertEqual(mon.latched, S.CRITICAL)

    def test_step_drop_reaches_low(self):
        mon, states = self.run_profile('step_drop', 5)
        self.assertEqual(states, [S.OK, S.LOW])
        self.assertEqual(mon.required_action(armed=True), BatteryAction.DISARM)

    def test_noisy_near_threshold_does_not_flap(self):
        mon, states = self.run_profile('noisy_threshold', 20)
        self.assertLessEqual(len(states), 2, states)

    def test_dropout_goes_stale_and_latches_when_armed(self):
        mon, states = self.run_profile('dropout', 5)
        self.assertIn(S.STALE, states)
        self.assertIsNone(mon.latched)
        mon, states = self.run_profile('dropout', 5, armed_after_ok=True)
        self.assertEqual(mon.latched, S.STALE)

    def test_stuck_value_detected(self):
        mon, states = self.run_profile('stuck', 10)
        self.assertEqual(states[-1], S.SENSOR_FAULT)


class ScriptedSource:
    """Test source that delivers a scripted mV level at the telemetry period."""

    def __init__(self, clock, mv, period_ms=100):
        self.clock, self.mv, self.period, self._next, self._k = clock, mv, period_ms, clock.ms - 400, 0

    def poll(self, now_ms):
        out = []
        while self._next <= now_ms:
            self._k += 1
            if self.mv is not None:
                out.append((self._next, self.mv + (self._k % 3) - 1))
            self._next += self.period
        return out


class TestArbiterIntegration(unittest.TestCase):
    def make(self, mv):
        clock = FakeClock()
        cfg = validate({})
        thr = BatteryThresholds.from_config(cfg)
        source = ScriptedSource(clock, mv)
        arbiter = ControlArbiter(motor_hal=SimulatedMotorHAL(), config=cfg,
                                 battery_monitor=BatteryMonitor(thr, clock=clock), battery_source=source)
        return arbiter, clock, source

    def step(self, clock, arbiter, ms=100, n=1):
        for _ in range(n):
            clock.advance_ms(ms)
            arbiter.heartbeat()
            arbiter.check_safety()

    def test_arm_only_in_ok(self):
        for mv, expected in ((3600, 'armed'), (2500, 'blocked'), (1500, 'blocked'), (None, 'blocked')):
            with self.subTest(mv=mv):
                arbiter, clock, _ = self.make(mv)
                self.assertEqual(arbiter.arm()['status'], expected)

    def test_low_while_armed_zeroes_and_disarms(self):
        arbiter, clock, source = self.make(3600)
        self.assertEqual(arbiter.arm()['status'], 'armed')
        arbiter.apply_drive(0.2, 0.0)
        source.mv = 1500
        self.step(clock, arbiter, n=4)
        state = arbiter.get_state()
        self.assertFalse(state.armed)
        self.assertEqual((state.linear_mps, state.angular_rps), (0.0, 0.0))
        self.assertEqual(state.battery['state'], 'LOW')
        self.assertFalse(state.battery['latched'])

    def test_critical_while_armed_latches_fault_and_blocks_rearm(self):
        arbiter, clock, source = self.make(3600)
        arbiter.arm()
        arbiter.apply_drive(0.2, 0.0)
        source.mv = 900
        self.step(clock, arbiter)
        self.assertFalse(arbiter.get_state().armed)
        self.assertIn('battery_fault_latched', arbiter.arm()['message'])
        source.mv = 3600
        self.step(clock, arbiter, n=2)
        self.assertEqual(arbiter.clear_battery_fault()['status'], 'blocked')
        self.step(clock, arbiter, n=6)
        self.assertEqual(arbiter.clear_battery_fault()['status'], 'cleared')
        self.step(clock, arbiter, n=3)
        self.assertEqual(arbiter.arm()['status'], 'armed')

    def test_warn_while_armed_alarms(self):
        arbiter, clock, source = self.make(3600)
        arbiter.arm()
        source.mv = 2500
        self.step(clock, arbiter, n=4)
        state = arbiter.get_state()
        self.assertTrue(state.armed)
        self.assertTrue(state.battery_alarm)

    def test_control_state_exposes_battery_block(self):
        arbiter, clock, _ = self.make(3600)
        block = arbiter.get_state().to_dict()['battery']
        for key in ('state', 'latched', 'reason', 'mv', 'age_ms', 'arm_permitted', 'thresholds',
                    'threshold_provenance', 'physical_protection_verified'):
            self.assertIn(key, block)
        self.assertFalse(block['physical_protection_verified'])

    def test_non_sim_backend_has_no_battery_source(self):
        class VendorLike(SimulatedMotorHAL):
            def backend_name(self):
                return 'vendor'
        arbiter = ControlArbiter(motor_hal=VendorLike(), config=validate({}))
        self.assertIsNone(arbiter.battery_source)
        self.assertEqual(arbiter.arm()['status'], 'blocked')


class TestReviewRegressions(MonitorHarness):
    """Scenarios from the PR #99 review; each failed before the fix."""

    def test_buffered_dropout_still_latches_when_armed(self):
        self.reach_ok()
        t0 = self.clock.ms
        # Polling paused for 3.8 s; the buffer holds samples before and after a 1.9 s gap.
        times = [t0 + d for d in range(100, 600, 100)] + [t0 + d for d in range(2600, 3900, 100)]
        self.clock.advance_ms(3800)  # the buffer is drained afterwards: samples are in the past
        for i, ts in enumerate(times):
            self.mon.on_sample(3600 + (i % 3) - 1, ts, armed=True)
        self.mon.tick(True, self.clock.ms)
        self.assertEqual(self.mon.latched, S.STALE)
        self.assertEqual(self.mon.required_action(armed=True), BatteryAction.FAULT)

    def test_buffered_dropout_when_disarmed_is_not_latched(self):
        self.reach_ok()
        t0 = self.clock.ms
        self.clock.advance_ms(2900)  # drained after the fact (CR-06: no future samples)
        for i, ts in enumerate([t0 + 100] + [t0 + d for d in range(2600, 3000, 100)]):
            self.mon.on_sample(3600 + (i % 3) - 1, ts, armed=False)
        self.assertIsNone(self.mon.latched)

    def test_each_severity_confirmed_independently(self):
        self.reach_ok()
        t = self.clock.ms
        self.clock.advance_ms(500)  # samples are drained after they were taken (CR-06)
        for i, mv in enumerate((2500, 2501, 1500), start=1):
            self.mon.on_sample(mv, t + 100 * i)
        self.assertEqual(self.mon.state, S.WARN)  # only one sample supports LOW
        self.assertEqual(self.mon.required_action(armed=True), BatteryAction.ALARM)
        for i, mv in enumerate((1501, 1500), start=4):
            self.mon.on_sample(mv, t + 100 * i)
        self.assertEqual(self.mon.state, S.LOW)  # three consecutive LOW samples

    def test_stale_latch_not_clearable_below_critical(self):
        self.reach_ok()
        self.clock.advance_ms(1500)
        self.mon.tick(True, self.clock.ms)
        self.assertEqual(self.mon.latched, S.STALE)
        for i in range(10):  # plausible but at/under critical + hysteresis for > dwell
            self.clock.advance_ms(100)
            self.mon.on_sample(1050 + (i % 2), self.clock.ms)
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'condition_present'))

    def test_stale_latch_escalates_to_critical(self):
        self.reach_ok()
        self.clock.advance_ms(1500)
        self.mon.tick(True, self.clock.ms)
        self.clock.advance_ms(100)
        self.mon.on_sample(900, self.clock.ms)
        self.assertEqual(self.mon.latched, S.CRITICAL)

    def test_sensor_fault_latch_needs_recovery_above_critical(self):
        self.reach_ok()
        for _ in range(self.thr.error_streak):
            self.clock.advance_ms(100)
            self.mon.on_sample(None, self.clock.ms, error=True)
        self.assertEqual(self.mon.latched, S.SENSOR_FAULT)
        for i in range(10):
            self.clock.advance_ms(100)
            self.mon.on_sample(900 + (i % 2), self.clock.ms)
        self.assertFalse(self.mon.clear_fault(self.clock.ms)[0])
        for i in range(10):
            self.clock.advance_ms(100)
            self.mon.on_sample(3600 + (i % 2), self.clock.ms)
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (True, 'cleared'))


class TestSimProfileHeadroom(unittest.TestCase):
    def test_nominal_profile_stays_plausible_with_tight_plausible_max(self):
        clock = FakeClock()
        thr = synthetic_thresholds(plausible_max_mv=3110)
        src = SimulatedBatterySource(thr, profile='nominal', clock=clock)
        mon = BatteryMonitor(thr, clock=clock)
        for _ in range(100):
            clock.advance_ms(50)
            for t_ms, mv in src.poll(clock.ms):
                self.assertLessEqual(mv, thr.plausible_max_mv)
                mon.on_sample(mv, t_ms)
            mon.tick(False, clock.ms)
        self.assertEqual(mon.state, S.OK)
        self.assertIsNone(mon.latched)

    def test_profile_without_headroom_rejected_and_arbiter_fails_closed(self):
        with self.assertRaises(ValueError):
            SimulatedBatterySource(synthetic_thresholds(plausible_max_mv=3100), clock=FakeClock())
        cfg = validate({'BATTERY_PLAUSIBLE_MAX_MV': '3100'})
        arbiter = ControlArbiter(motor_hal=SimulatedMotorHAL(), config=cfg)
        self.assertIsNone(arbiter.battery_source)
        self.assertEqual(arbiter.arm()['status'], 'blocked')


class TestPolicyPerBufferedSample(unittest.TestCase):
    """LOW confirmed inside a drained buffer must disarm even if later samples recover (PR #99 review)."""

    class BufferedSource:
        def __init__(self):
            self.queue = []

        def poll(self, now_ms):
            due = [s for s in self.queue if s[0] <= now_ms]
            self.queue = [s for s in self.queue if s[0] > now_ms]
            return due

    def test_low_then_recovery_inside_one_poll_still_disarms(self):
        clock = FakeClock()
        cfg = validate({})
        thr = BatteryThresholds.from_config(cfg)
        src = self.BufferedSource()
        t0 = clock.ms
        src.queue = [(t0 - 300 + 100 * i, 3600 + (i % 3) - 1) for i in range(3)]  # primes OK
        arbiter = ControlArbiter(motor_hal=SimulatedMotorHAL(), config=cfg,
                                 battery_monitor=BatteryMonitor(thr, clock=clock), battery_source=src)
        self.assertEqual(arbiter.arm()['status'], 'armed')
        arbiter.apply_drive(0.2, 0.0)
        # Buffer: 3 LOW samples (confirms LOW), then 3 samples above low + hysteresis (back to WARN).
        levels = [1500, 1501, 1500, 2300, 2301, 2300]
        src.queue = [(t0 + 100 * (i + 1), mv) for i, mv in enumerate(levels)]
        for _ in range(len(levels)):
            clock.advance_ms(100)
            arbiter.heartbeat()  # keeps the deadman fresh; does not poll the battery
        arbiter.check_safety()  # one poll drains the whole buffer
        state = arbiter.get_state()
        self.assertFalse(state.armed)
        self.assertEqual((state.linear_mps, state.angular_rps), (0.0, 0.0))
        self.assertIn(('battery_low_disarm', 'LOW'), arbiter.battery_events)


class TestHealthEndpointBlock(unittest.TestCase):
    def test_health_includes_battery(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'api'))
        import importlib
        main = importlib.import_module('main')
        with patch.object(main.APIHandler, '_control_arbiter', None):
            self.assertEqual(main._battery_health()['state'], 'UNKNOWN')
        arbiter = ControlArbiter(motor_hal=SimulatedMotorHAL(), config=validate({}))
        with patch.object(main.APIHandler, '_control_arbiter', arbiter):
            block = main._battery_health()
        self.assertEqual(block['state'], 'OK')
        self.assertFalse(block['physical_protection_verified'])


if __name__ == '__main__':
    unittest.main()


class TestCRFindings(MonitorHarness):
    """CR-05, CR-06 and CR-07 (#104). Synthetic values; logic verification only."""

    def latch_and_recover(self):
        """Latch CRITICAL, then deliver a full dwell of recovered samples."""
        self.reach_ok()
        self.feed(900)
        self.assertEqual(self.mon.latched, S.CRITICAL)
        self.feed(3600, n=7)  # 600 ms above critical + hysteresis (dwell 500)

    # ---------------------------------------------------------------- CR-05
    def test_clear_refused_after_telemetry_goes_stale(self):
        self.latch_and_recover()
        # No caller polling at all: telemetry simply stops, then an operator clears.
        self.clock.advance_ms(self.thr.stale_ms + 1)
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'telemetry_stale'))
        self.assertEqual(self.mon.latched, S.CRITICAL)
        # The dwell restarts once data resumes: one fresh sample is not enough.
        self.feed(3600)
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'dwell_not_elapsed'))

    def test_dwell_is_not_extrapolated_past_the_last_sample(self):
        self.reach_ok()
        self.feed(900)
        self.feed(3600, n=2)                      # 100 ms of observed recovery
        self.clock.advance_ms(self.thr.dwell_ms)  # time passes, but no samples arrive
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'dwell_not_elapsed'))

    def test_clear_refused_when_latest_sample_is_an_error(self):
        self.latch_and_recover()
        self.clock.advance_ms(10)
        self.mon.on_sample(None, self.clock.ms, error=True)
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'condition_present'))

    def test_error_then_valid_restarts_the_dwell(self):
        # PR #99 review: alternating valid and invalid samples must not satisfy the dwell.
        self.reach_ok()
        self.feed(900)
        for _ in range(6):  # 600 ms of valid samples interleaved with errors
            self.feed(3600)
            self.clock.advance_ms(10)
            self.mon.on_sample(None, self.clock.ms, error=True)
        self.feed(3600, n=2)  # 200 ms after the last error
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'dwell_not_elapsed'))
        self.feed(3600, n=4)  # now 600 ms continuous
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (True, 'cleared'))

    def test_rejected_sample_restarts_the_dwell(self):
        self.reach_ok()
        self.feed(900)
        self.feed(3600, n=5)
        self.mon.on_sample(3600, self.clock.ms)  # duplicate timestamp
        self.feed(3600, n=2)
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (False, 'dwell_not_elapsed'))

    def test_clear_still_succeeds_with_fresh_continuous_recovery(self):
        self.latch_and_recover()
        self.assertEqual(self.mon.clear_fault(self.clock.ms), (True, 'cleared'))

    # ---------------------------------------------------------------- CR-06
    def test_future_timestamp_rejected_without_extending_freshness(self):
        self.reach_ok()
        last_valid = self.mon._last_valid_ms
        self.mon.on_sample(3600, self.clock.ms + 10_000)
        self.assertEqual(self.mon.last_rejection, 'future_timestamp')
        self.assertEqual(self.mon._last_valid_ms, last_valid)
        self.clock.advance_ms(self.thr.stale_ms + 1)
        self.mon.tick(True, self.clock.ms)
        self.assertEqual(self.mon.latched, S.STALE)  # the future sample did not keep it fresh

    def test_duplicate_and_out_of_order_rejected(self):
        self.reach_ok()
        t = self.clock.ms
        before = self.mon.snapshot(t)['rejected_samples']
        self.mon.on_sample(3601, t)          # duplicate of the last timestamp
        self.assertEqual(self.mon.last_rejection, 'duplicate_timestamp')
        self.mon.on_sample(3602, t - 50)     # out of order
        self.assertEqual(self.mon.last_rejection, 'out_of_order_timestamp')
        self.assertEqual(self.mon.snapshot(t)['rejected_samples'], before + 2)
        self.assertEqual(self.mon.state, S.OK)

    def test_misordered_samples_never_satisfy_recovery(self):
        self.reach_ok()
        self.feed(900)
        t = self.clock.ms
        # A burst of "recovered" samples, all stamped in the past or duplicated.
        for i in range(10):
            self.mon.on_sample(3600 + (i % 2), t - 1 - i)
        self.clock.advance_ms(self.thr.dwell_ms + 100)
        self.assertFalse(self.mon.clear_fault(self.clock.ms)[0])

    def test_persistently_misordered_stream_becomes_sensor_fault(self):
        self.reach_ok()
        t = self.clock.ms
        for i in range(self.thr.error_streak):
            self.mon.on_sample(3600, t - 1 - i)
        self.assertEqual(self.mon.latched, S.SENSOR_FAULT)

    # ---------------------------------------------------------------- CR-07
    def test_backlog_is_bounded_and_long_delay_surfaces_as_stale(self):
        clock = FakeClock()
        thr = self.thr
        src = SimulatedBatterySource(thr, profile='nominal', clock=clock)
        mon = BatteryMonitor(thr, clock=clock)
        for t_ms, mv in src.poll(clock.ms):
            mon.on_sample(mv, t_ms, armed=True)
        self.assertEqual(mon.state, S.OK)
        # A one-hour scheduling delay while armed.
        clock.advance_ms(3_600_000)
        batch = src.poll(clock.ms)
        self.assertLessEqual(len(batch), src.max_backlog_ms // thr.telemetry_period_ms + 1)
        self.assertGreater(src.dropped_samples, 30_000)
        for t_ms, mv in batch:
            mon.on_sample(mv, t_ms, armed=True)
        self.assertEqual(mon.latched, S.STALE, 'the gap was hidden by replayed history')

    def test_short_delay_within_window_is_replayed_in_full(self):
        clock = FakeClock()
        thr = self.thr
        src = SimulatedBatterySource(thr, profile='nominal', clock=clock)
        src.poll(clock.ms)
        clock.advance_ms(thr.stale_ms // 2)
        batch = src.poll(clock.ms)
        self.assertEqual(len(batch), (thr.stale_ms // 2) // thr.telemetry_period_ms)
        self.assertEqual(src.dropped_samples, 0)


class TestApiContract(unittest.TestCase):
    """PR #99 review: the OpenAPI contract documents battery clear and telemetry."""

    def test_openapi_documents_battery(self):
        path = os.path.join(os.path.dirname(__file__), '..', '..', 'docs', 'api', 'OPENAPI.yaml')
        with open(path, encoding='utf-8') as fh:
            spec = fh.read()
        clear = spec[spec.index('  /control/battery/clear:'):spec.index('  /control/state:')]
        for code in ("'200'", "'403'", "'409'"):
            self.assertIn(code, clear)
        self.assertIn('BatteryTelemetry:', spec)
        self.assertGreaterEqual(spec.count("$ref: '#/components/schemas/BatteryTelemetry'"), 2)
        self.assertIn('battery_alarm:', spec)
        block = BatteryMonitor(synthetic_thresholds(), clock=FakeClock()).snapshot()
        schema = spec[spec.index('    BatteryTelemetry:'):]
        for field in block:
            self.assertIn(f'        {field}:', schema, field)
