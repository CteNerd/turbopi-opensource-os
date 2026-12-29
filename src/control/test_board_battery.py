"""E4.8 board-battery forwarding tests. L1 SIMULATION ONLY: fake board reports, the simulated board and a stub HAL.

Nothing here validates a pack or battery protection (ADR-0012 R18); it proves the API only carries the board's report."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import validate  # noqa: E402
from control import ControlArbiter  # noqa: E402
from control.battery import BatteryAction, BatteryState  # noqa: E402
from control.board_battery import BoardBatteryMirror  # noqa: E402
from hal.head import SimulatedHeadHAL  # noqa: E402
from hal.motor import SimulatedMotorHAL  # noqa: E402


def report(state='OK', mv=1234, faults=(), prov='synthetic'):
    return {'battery': {'state': state, 'mv': mv, 'age_ms': 10, 'thresholds_provenance': prov}, 'faults': list(faults)}


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Rig(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.rep = report()
        self.mirror = BoardBatteryMirror(lambda: self.rep, stale_ms=1000, clock=self.clock)


class TestMirror(Rig):
    def test_no_report_is_unknown_and_refuses_arming(self):
        self.rep = None
        self.mirror.tick(False)
        self.assertEqual(self.mirror.state, BatteryState.UNKNOWN)
        self.assertFalse(self.mirror.arm_permitted()[0])

    def test_ok_report_permits_arming_until_it_goes_stale(self):
        self.mirror.tick(False)
        self.assertTrue(self.mirror.arm_permitted()[0])
        self.rep = None                                   # the link fails: the last report ages out
        self.clock.t += 0.5
        self.mirror.tick(False)
        self.assertTrue(self.mirror.arm_permitted()[0])
        self.clock.t += 0.6
        self.mirror.tick(False)
        self.assertEqual(self.mirror.state, BatteryState.STALE)
        self.assertFalse(self.mirror.arm_permitted()[0])
        self.assertIsNotNone(self.mirror.latched)         # fail closed

    def test_actions_follow_the_board_state(self):
        for state, armed, expected in (('LOW', True, BatteryAction.DISARM), ('LOW', False, BatteryAction.NONE),
                                       ('WARN', True, BatteryAction.ALARM), ('OK', True, BatteryAction.NONE),
                                       ('CRITICAL', True, BatteryAction.FAULT), ('CRITICAL', False, BatteryAction.FAULT),
                                       ('SENSOR_FAULT', True, BatteryAction.FAULT)):
            with self.subTest(state=state, armed=armed):
                self.rep = report(state)
                self.mirror.tick(armed)
                self.assertEqual(self.mirror.required_action(armed), expected)

    def test_non_ok_states_refuse_arming(self):
        for state in ('UNKNOWN', 'WARN', 'LOW', 'CRITICAL', 'STALE', 'SENSOR_FAULT'):
            with self.subTest(state=state):
                self.rep = report(state)
                self.mirror.tick(False)
                self.assertFalse(self.mirror.arm_permitted()[0])

    def test_board_fault_list_latches_and_only_the_board_clears_it(self):
        self.rep = report('OK', faults=['BATTERY_CRITICAL'])
        self.mirror.tick(False)
        self.assertEqual(self.mirror.latched, BatteryState.CRITICAL)
        self.assertFalse(self.mirror.arm_permitted()[0])
        self.assertEqual(self.mirror.clear_fault()[0], False)
        self.rep = report('OK', faults=['BATTERY_BOGUS'])
        self.mirror.tick(False)
        self.assertEqual(self.mirror.latched, BatteryState.SENSOR_FAULT)    # an unknown code is not ignored

    def test_malformed_reports_never_approve(self):
        for bad in ({'battery': {'state': 'FINE'}}, {'battery': {'state': None}}, {'battery': 5}, {}, 'x', [], 7):
            with self.subTest(bad=bad):
                m = BoardBatteryMirror(lambda bad=bad: bad, stale_ms=1000, clock=self.clock)
                m.tick(False)
                self.assertFalse(m.arm_permitted()[0])

    def test_source_exception_never_approves_and_keeps_only_a_fresh_report(self):
        def boom():
            raise RuntimeError('link')
        m = BoardBatteryMirror(boom, stale_ms=1000, clock=self.clock)
        m.tick(False)
        self.assertEqual(m.state, BatteryState.UNKNOWN)

    def test_snapshot_is_board_sourced_and_carries_no_thresholds(self):
        self.rep = report('OK', mv=4242, prov='bench-evidence:x1')
        self.mirror.tick(False)
        snap = self.mirror.snapshot()
        self.assertEqual((snap['source'], snap['mv'], snap['state']), ('board', 4242, 'OK'))
        self.assertIsNone(snap['thresholds'])
        self.assertEqual(snap['threshold_provenance'], 'bench-evidence:x1')
        self.assertFalse(snap['physical_protection_verified'])

    def test_ok_report_missing_or_malformed_required_fields_is_never_arm_permitted(self):
        good = report('OK')
        cases = {
            'no mv': {**good, 'battery': {k: v for k, v in good['battery'].items() if k != 'mv'}},
            'null mv': {**good, 'battery': {**good['battery'], 'mv': None}},
            'bool mv': {**good, 'battery': {**good['battery'], 'mv': True}},
            'huge mv': {**good, 'battery': {**good['battery'], 'mv': 10 ** 7}},
            'no age': {**good, 'battery': {k: v for k, v in good['battery'].items() if k != 'age_ms'}},
            'negative age': {**good, 'battery': {**good['battery'], 'age_ms': -1}},
            'no provenance': {**good, 'battery': {k: v for k, v in good['battery'].items() if k != 'thresholds_provenance'}},
            'no faults': {'battery': good['battery']},
            'faults not a list': {**good, 'faults': 'none'},
            'fault entry not a string': {**good, 'faults': [3]},
        }
        for name, rep in cases.items():
            with self.subTest(name):
                self.rep = rep
                self.mirror = BoardBatteryMirror(lambda: self.rep, stale_ms=1000, clock=self.clock)
                self.mirror.tick(False)
                self.assertFalse(self.mirror.arm_permitted()[0])
                self.assertIsNotNone(self.mirror.latched)
        self.rep = good
        self.mirror = BoardBatteryMirror(lambda: self.rep, stale_ms=1000, clock=self.clock)
        self.mirror.tick(False)
        self.assertTrue(self.mirror.arm_permitted()[0])                      # the control: a complete report is accepted

    def test_the_boards_own_sample_age_counts_toward_staleness(self):
        self.rep = report('OK')
        self.rep['battery']['age_ms'] = 5000                                 # the board's sample was already old on arrival
        self.mirror.tick(False)
        self.assertEqual(self.mirror.state, BatteryState.STALE)
        self.assertFalse(self.mirror.arm_permitted()[0])

    def test_rereading_the_same_cached_report_does_not_renew_freshness(self):
        cached = report('OK')                                                # the same object each time, like a HAL cache hit
        m = BoardBatteryMirror(lambda: cached, stale_ms=1000, clock=self.clock)
        m.tick(False)
        self.assertTrue(m.arm_permitted()[0])
        for _ in range(3):
            self.clock.t += 0.4
            m.tick(False)                                                    # polled again, but no new report ever arrived
        self.assertEqual(m.state, BatteryState.STALE)
        self.assertFalse(m.arm_permitted()[0])
        self.clock.t += 0.1
        cached2 = report('OK')                                               # a genuinely new report renews it
        m._source = lambda: cached2
        m.tick(False)
        self.assertTrue(m.arm_permitted()[0])

    def test_arm_is_refused_when_time_steps_past_stale_between_tick_and_arm(self):
        self.mirror.tick(False)
        self.clock.t += 1.5
        self.assertFalse(self.mirror.arm_permitted()[0])

    def test_prior_fresh_ok_then_malformed_new_report_fails_closed_immediately(self):
        for bad in ({}, {'battery': None}, {'battery': 'OK'}, {'battery': []}, 'garbage', 7, [], {'faults': []}):
            with self.subTest(bad=bad):
                m = BoardBatteryMirror(lambda: self.rep, stale_ms=1000, clock=self.clock)
                self.rep = report('OK')
                m.tick(False)
                self.assertTrue(m.arm_permitted()[0])                    # a fresh OK report is in hand
                self.rep = bad                                           # then an explicitly malformed response arrives
                m.tick(False)
                self.assertFalse(m.arm_permitted()[0])                   # not permitted, though the old report is fresh
                self.assertEqual(m.latched, BatteryState.SENSOR_FAULT)
                self.assertEqual(m.required_action(True), BatteryAction.FAULT)
                self.rep = report('OK')                                  # a genuinely new valid report recovers it
                m.tick(False)
                self.assertTrue(m.arm_permitted()[0])

    def test_absent_report_is_not_treated_as_malformed(self):
        self.mirror.tick(False)
        self.rep = None                                                  # transport failure: the last report simply ages out
        self.mirror.tick(False)
        self.assertTrue(self.mirror.arm_permitted()[0])
        self.assertIsNone(self.mirror.latched)

    def test_invalid_stale_ms_is_rejected(self):
        for bad in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                BoardBatteryMirror(lambda: None, stale_ms=bad)


class StubBoardHAL(SimulatedMotorHAL):
    """A motor HAL that looks like a non-simulated board: it forwards a board report."""

    def __init__(self, backend='native'):
        super().__init__()
        self.backend = backend
        self.rep = report()

    def backend_name(self):
        return self.backend

    def board_snapshot(self, max_age_s=0.25):
        return self.rep


class TestArbiterIntegration(unittest.TestCase):
    def make(self, hal, **cfg):
        arb = ControlArbiter(motor_hal=hal, head_hal=SimulatedHeadHAL(), config=validate(cfg))
        self.addCleanup(arb.shutdown)
        return arb

    def test_non_sim_board_uses_the_mirror_and_the_ui_sees_the_board_report(self):
        hal = StubBoardHAL()
        arb = self.make(hal)
        self.assertIsInstance(arb.battery, BoardBatteryMirror)
        self.assertEqual(arb.get_state().battery['source'], 'board')
        self.assertEqual(arb.arm()['status'], 'armed')

    def test_board_low_refuses_arming_and_disarms_an_armed_arbiter(self):
        hal = StubBoardHAL()
        arb = self.make(hal)
        self.assertEqual(arb.arm()['status'], 'armed')
        hal.rep = report('LOW')
        arb.check_safety()
        self.assertFalse(arb.get_state().armed)                           # zero output, disarmed
        self.assertEqual(arb.arm()['status'], 'blocked')

    def test_missing_board_report_refuses_arming(self):
        hal = StubBoardHAL()
        hal.rep = None
        arb = self.make(hal)
        self.assertEqual(arb.arm()['status'], 'blocked')

    def test_armed_with_unknown_or_lost_report_zeroes_and_disarms(self):
        hal = StubBoardHAL()
        arb = self.make(hal)
        self.assertEqual(arb.arm()['status'], 'armed')
        hal.rep = report('UNKNOWN')
        arb.check_safety()
        self.assertFalse(arb.get_state().armed)
        hal2 = StubBoardHAL()
        arb2 = self.make(hal2)
        self.assertEqual(arb2.arm()['status'], 'armed')
        hal2.rep = None
        arb2.battery._stale_ms = 1                       # let the last report age out quickly
        import time as _t
        _t.sleep(0.05)
        arb2.check_safety()
        self.assertFalse(arb2.get_state().armed)

    def test_boolean_mv_is_not_a_reading(self):
        m = BoardBatteryMirror(lambda: report('OK', mv=True), stale_ms=1000)
        m.tick(False)
        self.assertIsNone(m.last_mv)

    def test_armed_arbiter_is_zeroed_and_disarmed_by_a_malformed_board_report(self):
        hal = StubBoardHAL()
        arb = self.make(hal)
        self.assertEqual(arb.arm()['status'], 'armed')
        hal.rep = {'battery': 'garbage'}
        arb.check_safety()
        self.assertFalse(arb.get_state().armed)
        self.assertEqual(arb.arm()['status'], 'blocked')

    def test_sim_backend_keeps_the_local_simulated_source(self):
        arb = self.make(StubBoardHAL(backend='sim'))
        self.assertNotIsInstance(arb.battery, BoardBatteryMirror)

    def test_telemetry_only_policy_never_uses_the_mirror(self):
        arb = self.make(StubBoardHAL(), JARVIS_SIM_TELEMETRY_ONLY='true')
        self.assertNotIsInstance(arb.battery, BoardBatteryMirror)

    def test_plain_sim_motor_has_no_mirror(self):
        arb = ControlArbiter(config=validate({}))
        self.addCleanup(arb.shutdown)
        self.assertNotIsInstance(arb.battery, BoardBatteryMirror)


if __name__ == '__main__':
    unittest.main()
