"""P34 (#105) tests: simulated BENCH characterization flow. L1 SIMULATION ONLY.

All numbers are synthetic. Passing proves the enforcement logic, not any physical limit or safety (ADR-0005).
"""
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from board.calibration import validate_calibration  # noqa: E402
from config import validate  # noqa: E402
from control import ControlArbiter  # noqa: E402
from control.characterization import (CharacterizationRefused, CharacterizationSession, ProtocolLimits, SimSink, Step,  # noqa: E402
                                      build_candidate_calibration, write_candidate)

LIMITS = ProtocolLimits(wheel_duty_cap=20, wheel_max_ms=100, servo_pulse_min=1000, servo_pulse_max=2000, servo_max_ms=100)
W1 = Step('wheel', 1, 10, 50)
W2 = Step('wheel', 2, -10, 50)
PAN = Step('servo', 'pan', 1500, 50)
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


class Rig(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.arbiter = ControlArbiter(config=validate({}))
        self.sink = SimSink()
        self.hook = lambda: None
        self.addCleanup(self.arbiter.shutdown)

    def clock(self):
        return self.now[0]

    def sleep(self, s):
        self.now[0] += s
        self.hook()

    def session(self, protocol=(W1, W2, PAN), limits=LIMITS, **kw):
        return CharacterizationSession(self.arbiter, protocol, limits, self.sink, clock=self.clock, sleep=self.sleep, **kw)

    def live(self, **kw):
        s = self.session(**kw)
        s.begin()
        return s

    def refused(self, code, fn, *a, **kw):
        with self.assertRaises(CharacterizationRefused) as ctx:
            fn(*a, **kw)
        self.assertEqual(ctx.exception.code, code, ctx.exception.message)


class TestHappyPath(Rig):
    def test_steps_run_in_order_and_end_at_zero(self):
        s = self.live()
        for i, step in enumerate((W1, W2, PAN)):
            self.assertEqual(s.run_step(step, s.issue_grant(i))['status'], 'done')
            self.assertFalse(self.sink.active)           # zero after every step
        self.assertEqual([a for a, _ in self.sink.log], ['apply', 'zero'] * 3)
        s.end()
        self.assertIsNone(self.arbiter._characterization)
        self.assertEqual(self.arbiter.arm()['status'], 'armed')   # released: ordinary control works again


class TestArbiterReservation(Rig):
    def test_ordinary_control_is_blocked_while_reserved(self):
        s = self.live()
        for result in (self.arbiter.arm(), self.arbiter.apply_drive(0.1, 0.0), self.arbiter.apply_head(1.0, 1.0),
                       self.arbiter.center_head()):
            self.assertEqual((result['status'], result.get('code')), ('blocked', 'E_MODE'))
        s.end()

    def test_stop_disarm_and_estop_stay_available(self):
        s = self.live()
        self.assertNotEqual(self.arbiter.stop().get('code'), 'E_MODE')
        self.assertNotEqual(self.arbiter.disarm().get('code'), 'E_MODE')
        self.assertTrue(self.arbiter.engage_estop())
        s.end()

    def test_refused_when_armed_estopped_telemetry_only_or_reserved(self):
        self.assertEqual(self.arbiter.arm()['status'], 'armed')
        self.refused('E_MODE', self.session().begin)
        self.arbiter.disarm()
        first = self.live()
        self.refused('E_MODE', self.session().begin)     # second concurrent session
        first.end()
        self.arbiter.engage_estop()
        self.refused('E_MODE', self.session().begin)
        telem = ControlArbiter(config=validate({'JARVIS_SIM_TELEMETRY_ONLY': 'true'}))
        self.addCleanup(telem.shutdown)
        s = CharacterizationSession(telem, [W1], LIMITS, SimSink())
        self.refused('E_MODE', s.begin)

    def test_non_sim_mode_is_refused(self):
        arb = ControlArbiter(config=validate({}))
        self.addCleanup(arb.shutdown)
        arb.config = type('C', (), {'mode': 'BENCH', 'get': lambda self, k, d=None: d})()
        self.assertEqual(arb.begin_characterization(object())['code'], 'E_MODE')


class TestGrants(Rig):
    def test_grant_is_single_use(self):
        s = self.live(protocol=(W1, W1))
        g = s.issue_grant(0)
        s.run_step(W1, g)
        self.refused('E_AUTH', s.run_step, W1, g)           # now bound to the wrong index; also never reusable

    def test_replayed_grant_for_a_used_index_is_refused(self):
        s = self.live()
        g = s.issue_grant(0)
        s.run_step(W1, g)
        s._next = 0                                         # even a forced rewind cannot reuse a spent grant
        self.refused('E_REPLAY', s.run_step, W1, g)

    def test_only_the_operator_may_grant(self):
        s = self.live()
        for source in ('behavior', 'core', 'voice', 'key', ''):
            self.refused('E_MODE', s.issue_grant, 0, source)

    def test_grant_bound_to_step_session_and_mac(self):
        s = self.live()
        g = s.issue_grant(0)
        self.refused('E_AUTH', s.run_step, W1, {**g, 'mac': '0' * 64})
        self.refused('E_AUTH', s.run_step, W1, {**g, 'step': Step('wheel', 3, 10, 50).digest()})
        self.refused('E_AUTH', s.run_step, W1, {**g, 'sid': 'x'})
        self.refused('E_AUTH', s.run_step, W1, {k: v for k, v in g.items() if k != 'mac'})
        self.refused('E_AUTH', s.run_step, W1, 'nope')

    def test_grant_from_another_session_is_refused(self):
        a = self.live()
        ga = a.issue_grant(0)
        a.end()
        b = self.live()
        self.refused('E_AUTH', b.run_step, W1, ga)

    def test_expired_grant_is_refused(self):
        s = self.live()
        g = s.issue_grant(0)
        self.now[0] += 5.0
        self.refused('E_AUTH', s.run_step, W1, g)

    def test_step_must_match_protocol_order(self):
        s = self.live()
        self.refused('E_PROTO', s.run_step, W2, s.issue_grant(1))   # skipping step 0
        self.refused('E_PROTO', s.run_step, Step('wheel', 1, 10, 51), s.issue_grant(0))  # not the protocol's step


class TestLimitsAndGates(Rig):
    def test_missing_limits_refuse_the_whole_protocol_before_reservation(self):
        for limits in (ProtocolLimits(), ProtocolLimits(wheel_duty_cap=20), ProtocolLimits(servo_pulse_min=1, servo_pulse_max=2)):
            with self.subTest(limits=limits):
                s = self.session(limits=limits)
                self.refused('E_LIMIT', s.begin)
                self.assertIsNone(self.arbiter._characterization)

    def test_out_of_range_steps_are_refused(self):
        for step in (Step('wheel', 1, 21, 50), Step('wheel', 1, -21, 50), Step('wheel', 1, 0, 50), Step('wheel', 1, 10, 101),
                     Step('servo', 'pan', 999, 50), Step('servo', 'pan', 2001, 50),
                     Step('servo', 'tilt', 1500, 101)):
            with self.subTest(step=step):
                self.refused('E_LIMIT', self.session(protocol=(step,)).begin)

    def test_malformed_steps_are_refused(self):
        for step in (Step('wheel', 0, 10, 50), Step('wheel', 5, 10, 50), Step('wheel', True, 10, 50), Step('wheel', 1, 10.0, 50),
                     Step('wheel', 1, True, 50), Step('wheel', 1, 10, 0), Step('servo', 'roll', 1500, 50), Step('arm', 1, 1, 1), Step('wheel', '1', 10, 50)):
            with self.subTest(step=step):
                self.refused('E_PROTO', self.session(protocol=(step,)).begin)

    def test_compiled_ceiling_bounds_the_protocol_cap(self):
        s = self.session(protocol=(Step('wheel', 1, 101, 50),), limits=ProtocolLimits(wheel_duty_cap=500, wheel_max_ms=100))
        self.refused('E_LIMIT', s.begin)

    def test_disabled_channel_is_refused_at_run_time(self):
        s = self.live()
        self.arbiter.motor_hal.disabled_channels = lambda: [1]
        self.refused('E_CALIB', s.run_step, W1, s.issue_grant(0))
        self.assertEqual(self.sink.log, [])

    def test_battery_gate_refuses(self):
        s = self.live()
        snap = self.arbiter.get_state().battery
        self.arbiter.battery.snapshot = lambda: {**snap, 'state': 'LOW'}
        self.refused('E_BATTERY', s.run_step, W1, s.issue_grant(0))
        self.assertEqual(self.sink.log, [])

    def test_estop_latched_refuses(self):
        s = self.live()
        g = s.issue_grant(0)
        self.arbiter.engage_estop()
        self.refused('E_SESSION', s.run_step, W1, g)       # estop aborted the session
        self.assertEqual(s.abort_reason, 'estop')


class TestAbort(Rig):
    def test_estop_during_a_step_cuts_output_and_ends_the_session(self):
        s = self.live()
        fired = []

        def hook():
            if not fired:
                fired.append(1)
                self.arbiter.engage_estop()
        self.hook = hook
        self.refused('E_ABORT', s.run_step, W1, s.issue_grant(0))
        self.assertFalse(self.sink.active)
        self.assertEqual(s.abort_reason, 'estop')
        self.refused('E_SESSION', s.run_step, W2, s.issue_grant(1) if False else {})   # never resumed

    def test_battery_going_not_ok_mid_step_aborts(self):
        s = self.live()
        snap = self.arbiter.get_state().battery

        def hook():
            self.arbiter.battery.snapshot = lambda: {**snap, 'state': 'CRITICAL'}
        self.hook = hook
        self.refused('E_ABORT', s.run_step, W1, s.issue_grant(0))
        self.assertEqual(s.abort_reason, 'battery')
        self.assertFalse(self.sink.active)

    def test_sink_failure_aborts_at_zero(self):
        s = self.live()
        self.sink.fail_apply = True
        self.refused('E_HAL', s.run_step, W1, s.issue_grant(0))
        self.assertEqual(s.abort_reason, 'sink_failure')

    def test_zero_failure_is_recorded(self):
        s = self.live()
        self.sink.fail_zero = True
        self.refused('E_ABORT', s.run_step, W1, s.issue_grant(0))   # zero not confirmed: the step is an abort
        self.assertEqual(s.abort_reason, 'zero_failed')
        self.refused('E_SESSION', s.run_step, W2, {})               # and the session never resumes

    def test_session_expiry_aborts(self):
        s = self.live(session_ttl_s=1.0)
        g = s.issue_grant(0)
        self.now[0] += 2.0
        self.refused('E_SESSION', s.run_step, W1, g)

    def test_shutdown_aborts_the_session(self):
        s = self.live()
        self.arbiter.shutdown()
        self.assertEqual(s.abort_reason, 'shutdown')
        self.assertFalse(self.sink.active)

    def test_abort_from_the_arbiter_thread_does_not_deadlock_a_running_step(self):
        s = self.live()
        started, done = threading.Event(), threading.Event()

        def hook():
            started.set()
            done.wait(2.0)                                    # the step is mid-hold while estop arrives
        self.hook = hook
        t = threading.Thread(target=lambda: self.refused_quiet(s))
        t.start()
        self.assertTrue(started.wait(2.0))
        self.arbiter.engage_estop()                           # takes the arbiter lock, calls abort() lock-free
        done.set()
        t.join(5.0)
        self.assertFalse(t.is_alive(), 'deadlock between arbiter and session locks')
        self.assertEqual(s.abort_reason, 'estop')

    def refused_quiet(self, s):
        try:
            s.run_step(W1, s.issue_grant(0))
        except CharacterizationRefused:
            pass


class TestResults(Rig):
    def test_candidate_calibration_is_valid_synthetic_and_never_applied(self):
        cal = build_candidate_calibration('synthetic', wheel_sign=[1, -1, 1, -1])
        self.assertEqual(validate_calibration(cal), [])
        self.assertEqual(cal['provenance'], 'synthetic')
        self.assertEqual(cal['limits']['duty_cap'], {'BENCH': None, 'NORMAL': None, 'AUTONOMY': None})  # no invented caps
        self.assertIsNone(cal['battery']['thresholds_mv']['warn'])

    def test_bad_provenance_or_structure_is_refused(self):
        self.refused('E_PROTO', build_candidate_calibration, 'measured')
        self.refused('E_CALIB', build_candidate_calibration, 'synthetic', wheel_sign=[1, 1])

    def test_observation_needs_a_run_step_and_evidence_reference(self):
        s = self.live()
        self.refused('E_PROTO', s.record_observation, 0, 'synthetic', 'ok')
        s.run_step(W1, s.issue_grant(0))
        self.refused('E_PROTO', s.record_observation, 0, 'raw value 3.7', 'ok')
        s.record_observation(0, 'bench-evidence:test-1', 'ok')
        self.assertEqual(s.observations[0]['evidence'], 'bench-evidence:test-1')

    def test_candidate_is_never_written_inside_the_repository(self):
        cal = build_candidate_calibration('synthetic')
        self.refused('E_PRIVATE', write_candidate, cal, os.path.join(ROOT, 'candidate.json'), ROOT)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'c.json')
            write_candidate(cal, path, ROOT)
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), '0o600')


if __name__ == '__main__':
    unittest.main()
