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
            self.assertEqual(s.run_step(step, s.issue_grant(i, 'operator'))['status'], 'done')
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

    def test_stop_disarm_disconnect_and_estop_stay_available_and_abort_the_session(self):
        for name, call in (('stop', self.arbiter.stop), ('disarm', self.arbiter.disarm),
                           ('on_disconnect', self.arbiter.on_disconnect), ('estop', self.arbiter.engage_estop)):
            with self.subTest(name):
                s = self.live()
                result = call()
                if name == 'estop':
                    self.arbiter.clear_estop()
                else:
                    self.assertNotEqual(result.get('code'), 'E_MODE')
                self.assertEqual(s.abort_reason, name)
                self.assertFalse(self.sink.active)
                self.assertIsNone(self.arbiter._characterization)     # released without end()
                self.assertEqual(self.arbiter.arm()['status'], 'armed')
                self.arbiter.disarm()
                s.end()

    def test_reservation_is_released_after_every_session_initiated_abort_without_end(self):
        s = self.live()
        self.sink.fail_apply = True
        self.refused('E_HAL', s.run_step, W1, s.issue_grant(0, 'operator'))
        self.assertIsNone(self.arbiter._characterization)             # sink failure, caller forgot end()
        self.assertEqual(self.arbiter.arm()['status'], 'armed')
        self.arbiter.disarm()
        self.sink.fail_apply = False
        t = self.live(session_ttl_s=1.0)
        g = t.issue_grant(0, 'operator')
        self.now[0] += 2.0
        self.refused('E_SESSION', t.run_step, W1, g)                  # expiry
        self.assertIsNone(self.arbiter._characterization)

    def test_estop_then_clear_then_arm_without_end(self):
        s = self.live()
        self.arbiter.engage_estop()
        self.arbiter.clear_estop()
        self.assertEqual(self.arbiter.arm()['status'], 'armed')
        self.assertEqual(s.abort_reason, 'estop')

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
        g = s.issue_grant(0, 'operator')
        s.run_step(W1, g)
        self.refused('E_AUTH', s.run_step, W1, g)           # now bound to the wrong index; also never reusable

    def test_replayed_grant_for_a_used_index_is_refused(self):
        s = self.live()
        g = s.issue_grant(0, 'operator')
        s.run_step(W1, g)
        s._next = 0                                         # even a forced rewind cannot reuse a spent grant
        self.refused('E_REPLAY', s.run_step, W1, g)

    def test_only_the_operator_may_grant(self):
        s = self.live()
        for source in ('behavior', 'core', 'voice', 'key', ''):
            self.refused('E_MODE', s.issue_grant, 0, source)

    def test_grant_bound_to_step_session_and_mac(self):
        s = self.live()
        g = s.issue_grant(0, 'operator')
        self.refused('E_AUTH', s.run_step, W1, {**g, 'mac': '0' * 64})
        self.refused('E_AUTH', s.run_step, W1, {**g, 'step': Step('wheel', 3, 10, 50).digest()})
        self.refused('E_AUTH', s.run_step, W1, {**g, 'sid': 'x'})
        self.refused('E_AUTH', s.run_step, W1, {k: v for k, v in g.items() if k != 'mac'})
        self.refused('E_AUTH', s.run_step, W1, 'nope')

    def test_grant_from_another_session_is_refused(self):
        a = self.live()
        ga = a.issue_grant(0, 'operator')
        a.end()
        b = self.live()
        self.refused('E_AUTH', b.run_step, W1, ga)

    def test_expired_grant_is_refused(self):
        s = self.live()
        g = s.issue_grant(0, 'operator')
        self.now[0] += 5.0
        self.refused('E_AUTH', s.run_step, W1, g)

    def test_step_must_match_protocol_order(self):
        s = self.live()
        self.refused('E_PROTO', s.run_step, W2, s.issue_grant(1, 'operator'))   # skipping step 0
        self.refused('E_PROTO', s.run_step, Step('wheel', 1, 10, 51), s.issue_grant(0, 'operator'))  # not the protocol's step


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
        self.refused('E_CALIB', s.run_step, W1, s.issue_grant(0, 'operator'))
        self.assertEqual(self.sink.log, [])

    def test_battery_gate_refuses(self):
        s = self.live()
        snap = self.arbiter.get_state().battery
        self.arbiter.battery.snapshot = lambda: {**snap, 'state': 'LOW'}
        self.refused('E_BATTERY', s.run_step, W1, s.issue_grant(0, 'operator'))
        self.assertEqual(self.sink.log, [])

    def test_estop_latched_refuses(self):
        s = self.live()
        g = s.issue_grant(0, 'operator')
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
        self.refused('E_ABORT', s.run_step, W1, s.issue_grant(0, 'operator'))
        self.assertFalse(self.sink.active)
        self.assertEqual(s.abort_reason, 'estop')
        self.refused('E_SESSION', s.run_step, W2, s.issue_grant(1, 'operator') if False else {})   # never resumed

    def test_battery_going_not_ok_mid_step_aborts(self):
        s = self.live()
        snap = self.arbiter.get_state().battery

        def hook():
            self.arbiter.battery.snapshot = lambda: {**snap, 'state': 'CRITICAL'}
        self.hook = hook
        self.refused('E_ABORT', s.run_step, W1, s.issue_grant(0, 'operator'))
        self.assertEqual(s.abort_reason, 'battery')
        self.assertFalse(self.sink.active)

    def test_sink_failure_aborts_at_zero(self):
        s = self.live()
        self.sink.fail_apply = True
        self.refused('E_HAL', s.run_step, W1, s.issue_grant(0, 'operator'))
        self.assertEqual(s.abort_reason, 'sink_failure')

    def test_zero_failure_is_recorded(self):
        s = self.live()
        self.sink.fail_zero = True
        self.refused('E_ABORT', s.run_step, W1, s.issue_grant(0, 'operator'))   # zero not confirmed: the step is an abort
        self.assertEqual(s.abort_reason, 'zero_failed')
        self.refused('E_SESSION', s.run_step, W2, {})               # and the session never resumes

    def test_zero_failure_latches_estop(self):
        s = self.live()
        self.sink.fail_zero = True
        self.refused('E_ABORT', s.run_step, W1, s.issue_grant(0, 'operator'))
        self.assertTrue(self.arbiter.get_state().estop_latched)

    def test_ttl_expiring_during_a_hold_aborts_the_step(self):
        s = self.live(session_ttl_s=1.0)
        g = s.issue_grant(0, 'operator')
        orig = s._sleep
        def jump(dt):
            self.now[0] += 2.0
            orig(dt)
        s._sleep = jump
        self.refused('E_ABORT', s.run_step, W1, g)
        self.assertEqual(s.abort_reason, 'session_expired')
        self.assertFalse(self.sink.active)

    def test_invalid_ttl_is_refused(self):
        for bad in (0, -1, float('nan'), float('inf'), None, True, '5'):
            with self.subTest(ttl=bad):
                self.refused('E_CONFIG', self.session, session_ttl_s=bad)

    def test_expiry_exactly_at_the_deadline_aborts_and_a_hold_never_runs_past_it(self):
        s = self.live(session_ttl_s=1.0)
        g = s.issue_grant(0, 'operator')
        self.now[0] += 1.0                                          # exactly at the deadline
        self.refused('E_SESSION', s.run_step, W1, g)
        self.assertEqual(s.abort_reason, 'session_expired')
        s3 = self.session(limits=LIMITS, session_ttl_s=0.05)
        s3.begin()
        slept = []
        s3._sleep = lambda dt: (slept.append(dt), self.sleep(dt))
        self.refused('E_ABORT', s3.run_step, W1, s3.issue_grant(0, 'operator'))
        self.assertEqual(s3.abort_reason, 'session_expired')
        self.assertLessEqual(sum(slept), 0.05 + 1e-9)               # no slice outlived the deadline
        self.assertFalse(self.sink.active)

    def test_deadline_crossed_after_poll_aborts_before_success(self):
        s = self.live(session_ttl_s=1.0)
        g = s.issue_grant(0, 'operator')
        poll = s._poll_abort_conditions
        def cross_deadline():
            poll()
            self.now[0] = s._deadline
        s._poll_abort_conditions = cross_deadline
        self.refused('E_ABORT', s.run_step, W1, g)
        self.assertEqual(s.abort_reason, 'session_expired')
        self.assertFalse(self.sink.active)
        self.assertIsNone(self.arbiter._characterization)

    def test_expiry_inside_the_output_lock_calls_the_arbiter_only_after_releasing_it(self):
        s = self.live(session_ttl_s=1.0)
        g = s.issue_grant(0, 'operator')
        owned = []
        real_end = self.arbiter.end_characterization
        self.arbiter.end_characterization = lambda owner: (owned.append(s._out_lock._is_owned()), real_end(owner))[1]
        real_static = s._check_static
        s._check_static = lambda step: (self.now.__setitem__(0, self.now[0] + 5.0), real_static(step))[1]   # time passes before the apply
        self.refused('E_SESSION', s.run_step, W1, g)
        self.assertEqual(s.abort_reason, 'session_expired')
        self.assertTrue(owned)
        self.assertFalse(any(owned))

    def test_concurrent_expiry_and_estop_both_complete_and_zero_is_attempted(self):
        s = self.live(session_ttl_s=1.0)
        g = s.issue_grant(0, 'operator')
        at_hold, go = threading.Event(), threading.Event()
        def hook():
            at_hold.set()
            go.wait(3)
        self.hook = hook
        result = {}
        def run():
            try:
                s.run_step(W1, g)
            except CharacterizationRefused as exc:
                result['code'] = exc.code
        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(at_hold.wait(3))
        e = threading.Thread(target=self.arbiter.engage_estop)
        e.start()
        self.now[0] += 5.0                                          # the TTL also expires
        go.set()
        t.join(5); e.join(5)
        self.assertFalse(t.is_alive() or e.is_alive(), 'lock-order inversion: a thread is stuck')
        self.assertIn(s.abort_reason, ('estop', 'session_expired'))
        self.assertEqual(self.sink.log[-1][0], 'zero')
        self.assertTrue(self.arbiter.get_state().estop_latched)

    def test_session_expiry_aborts(self):
        s = self.live(session_ttl_s=1.0)
        g = s.issue_grant(0, 'operator')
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
            s.run_step(W1, s.issue_grant(0, 'operator'))
        except CharacterizationRefused:
            pass


class TestHardening(Rig):
    def test_abort_landing_before_apply_wins(self):
        s = self.live()
        g = s.issue_grant(0, 'operator')
        real = self.arbiter.get_state

        def get_state():
            st = real()
            s.abort('estop')                     # lands between the dynamic checks and the output
            return st
        self.arbiter.get_state = get_state
        self.refused('E_SESSION', s.run_step, W1, g)
        self.assertEqual([a for a, _ in self.sink.log if a == 'apply'], [])

    def test_a_validated_grant_is_spent_even_when_a_later_gate_refuses(self):
        s = self.live()
        snap = self.arbiter.get_state().battery
        g = s.issue_grant(0, 'operator')
        self.arbiter.battery.snapshot = lambda: {**snap, 'state': 'LOW'}
        self.refused('E_BATTERY', s.run_step, W1, g)
        self.arbiter.battery.snapshot = lambda: snap
        self.refused('E_PROTO', s.run_step, W1, g)       # not retried: the protocol moved on

    def test_malformed_grants_are_clean_refusals(self):
        s = self.live()
        g = s.issue_grant(0, 'operator')
        for bad in ({**g, 'mac': 'é' * 64}, {**g, 'mac': 5}, {**g, 'exp_ms': 'x'}, {**g, 'index': True}, {**g, 'sid': 5},
                    {**g, 'step': ['x']}):
            with self.subTest(bad=bad):
                self.refused('E_AUTH', s.run_step, W1, bad)

    def test_limit_values_must_be_positive_integers(self):
        for lim in (ProtocolLimits(wheel_duty_cap=True, wheel_max_ms=100), ProtocolLimits(wheel_duty_cap=float('inf'), wheel_max_ms=100),
                    ProtocolLimits(wheel_duty_cap=-1, wheel_max_ms=100), ProtocolLimits(wheel_duty_cap=20, wheel_max_ms=0)):
            with self.subTest(lim=lim):
                self.refused('E_LIMIT', self.session(limits=lim).begin)

    def test_only_the_simulated_sink_exists_at_l1(self):
        class Real:
            def apply(self, step): ...
            def zero(self): ...
        with self.assertRaises(CharacterizationRefused):
            CharacterizationSession(self.arbiter, [W1], LIMITS, Real())

    def test_grant_source_has_no_default(self):
        s = self.live()
        with self.assertRaises(TypeError):
            s.issue_grant(0)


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
        s.run_step(W1, s.issue_grant(0, 'operator'))
        self.refused('E_PROTO', s.record_observation, 0, 'raw value 3.7', 'ok')
        s.record_observation(0, 'bench-evidence:test-1', 'ok')
        self.assertEqual(s.observations[0]['evidence'], 'bench-evidence:test-1')

    def test_candidate_is_never_written_inside_the_repository(self):
        cal = build_candidate_calibration('synthetic')
        self.refused('E_PRIVATE', write_candidate, cal, os.path.join(ROOT, 'candidate.json'), ROOT)
        self.refused('E_PRIVATE', write_candidate, cal, os.path.join(ROOT.upper(), 'candidate.json'), ROOT)  # case-insensitive volumes
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'c.json')
            write_candidate(cal, path, ROOT)
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), '0o600')


if __name__ == '__main__':
    unittest.main()


class TestAbortOutputOrdering(Rig):
    """Deterministic interleavings (events, no timing sleeps): nothing is applied after an abort has won."""

    def test_abort_landing_between_the_liveness_check_and_apply_prevents_the_output(self):
        s = self.live()
        grant = s.issue_grant(0, 'operator')
        real = s._check_live

        def check_then_abort(**kw):
            real(**kw)                                 # the check passes ...
            s.abort('estop')                         # ... and the abort wins before the apply
        s._check_live = check_then_abort
        self.refused('E_SESSION', s.run_step, W1, grant)
        self.assertNotIn('apply', [k for k, _ in self.sink.log])
        self.assertEqual(self.sink.log[-1][0], 'zero')
        self.assertIsNone(self.arbiter._characterization)

    def test_abort_during_apply_zeroes_after_it_and_nothing_follows(self):
        s = self.live()
        grant = s.issue_grant(0, 'operator')
        in_apply, release = threading.Event(), threading.Event()
        real_apply = self.sink.apply

        def slow_apply(step):
            real_apply(step)
            in_apply.set()
            self.assertTrue(release.wait(5))
        self.sink.apply = slow_apply
        result = {}
        runner = threading.Thread(target=lambda: result.update(e=self._run(s, grant)))
        runner.start()
        self.assertTrue(in_apply.wait(5))
        aborter = threading.Thread(target=lambda: s.abort('stop'))
        aborter.start()
        while not s._ended:                          # abort has taken effect (set before it queues behind the apply)
            pass
        release.set()
        runner.join(5)
        aborter.join(5)
        kinds = [k for k, _ in self.sink.log]
        self.assertEqual(kinds[0], 'apply')
        self.assertEqual(kinds[-1], 'zero')
        self.assertEqual(kinds.count('apply'), 1)
        self.assertIsNotNone(result.get('e'))

    def _run(self, s, grant):
        try:
            s.run_step(W1, grant)
        except CharacterizationRefused as exc:
            return exc

    def test_a_second_step_after_abort_never_applies(self):
        s = self.live()
        s.abort('disconnect')
        self.refused('E_SESSION', s.issue_grant, 0, 'operator')
        self.assertEqual([k for k, _ in self.sink.log if k == 'apply'], [])
