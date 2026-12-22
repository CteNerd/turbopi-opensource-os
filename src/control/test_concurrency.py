"""S1-4 (#93): arbiter concurrency, precedence, epoch fencing and fault injection.

Logic verification only (ADR-0005). Simulated HAL and synthetic battery values;
nothing here is evidence of physical safety.

The interleaving tests are deterministic: a HAL hook parks one thread inside a
critical operation while another thread attempts a conflicting one. They fail on
an arbiter without a lock.
"""

import os
import random
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import validate  # noqa: E402
from control.battery import BatteryMonitor, BatteryThresholds  # noqa: E402
from control.test_support_concurrency import (  # noqa: E402
    MarkedArbiter,
    RecordingMotorHAL,
    check_log,
    check_snapshot,
)
from control.websocket_control import ControlWebSocketBridge  # noqa: E402


class FakeClock:
    def __init__(self, start=5000.0):
        self.t = start

    def __call__(self):
        return self.t

    def advance_ms(self, ms):
        self.t += ms / 1000.0

    @property
    def ms(self):
        return int(self.t * 1000)


class ScheduledSource:
    """Deterministic battery telemetry: (start_ms, end_ms, kind) phases on a fake clock.

    kinds: 'ok' (synthetic nominal), 'critical', 'dropout' (no samples), 'error'
    (parse/CRC error samples). Values are synthetic and non-physical.
    """

    def __init__(self, clock, phases, period_ms=100):
        self.clock, self.phases, self.period = clock, phases, period_ms
        self._next = clock.ms - 400
        self._k = 0

    def _kind(self, t):
        for start, end, kind in self.phases:
            if start <= t - self.t0 < end:
                return kind
        return 'ok'

    def poll(self, now_ms):
        out = []
        while self._next <= now_ms:
            self._k += 1
            kind = self._kind(self._next)
            if kind == 'ok':
                out.append((self._next, 3600 + (self._k % 3) - 1))
            elif kind == 'critical':
                out.append((self._next, 900 + (self._k % 3) - 1))
            elif kind == 'error':
                out.append((self._next, None))  # parse/CRC failure: no value
            self._next += self.period
        return out


def make_arbiter(clock=None, source=None, hal=None):
    cfg = validate({})
    clock = clock or FakeClock()
    thr = BatteryThresholds.from_config(cfg)
    if source is None:
        source = ScheduledSource(clock, [])
    source.t0 = clock.ms
    hal = hal or RecordingMotorHAL()
    arbiter = MarkedArbiter(motor_hal=hal, config=cfg,
                            battery_monitor=BatteryMonitor(thr, clock=clock), battery_source=source)
    return arbiter, hal, clock


def run_thread(target):
    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t


class TestSerializedCriticalSections(unittest.TestCase):
    def test_estop_cannot_interleave_inside_a_drive_output(self):
        arbiter, hal, _ = make_arbiter()
        self.assertEqual(arbiter.arm()['status'], 'armed')
        release = threading.Event()
        hal.block_nonzero = release
        drive = run_thread(lambda: arbiter.apply_drive(0.2, 0.0))
        self.assertTrue(hal.entered_nonzero.wait(5))
        estop_done = threading.Event()
        estop = run_thread(lambda: (arbiter.engage_estop(), estop_done.set()))
        # E-stop must wait for the in-flight output to finish, then win.
        self.assertFalse(estop_done.wait(0.3), 'E-stop ran concurrently with a drive output')
        release.set()
        drive.join(5)
        estop.join(5)
        self.assertTrue(estop_done.is_set())
        check_log(hal.log)
        self.assertEqual(hal.log[-1][0], 'disarm')
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))
        state = arbiter.get_state()
        self.assertTrue(state.estop_latched)
        self.assertEqual((state.linear_mps, state.angular_rps), (0.0, 0.0))

    def test_state_read_never_sees_a_half_applied_estop(self):
        arbiter, hal, _ = make_arbiter()
        arbiter.arm()
        arbiter.apply_drive(0.2, 0.1)
        release = threading.Event()
        hal.block_disarm = release
        estop = run_thread(arbiter.engage_estop)
        self.assertTrue(hal.entered_disarm.wait(5))
        snapshots = []
        reader = run_thread(lambda: snapshots.append(arbiter.get_state()))
        reader.join(0.3)
        self.assertEqual(snapshots, [], 'state was read in the middle of an E-stop')
        release.set()
        estop.join(5)
        reader.join(5)
        self.assertEqual(len(snapshots), 1)
        check_snapshot(snapshots[0])
        self.assertTrue(snapshots[0].estop_latched)


class TestShutdown(unittest.TestCase):
    def test_concurrent_arm_and_drive_during_shutdown_cannot_restore_output(self):
        arbiter, hal, _ = make_arbiter()
        arbiter.arm()
        arbiter.apply_drive(0.2, 0.0)
        release = threading.Event()
        hal.block_disarm = release
        shut = run_thread(arbiter.shutdown)
        self.assertTrue(hal.entered_disarm.wait(5))
        hal.block_disarm = None
        results = []
        racer = run_thread(lambda: results.extend([arbiter.arm(), arbiter.apply_drive(0.3, 0.0)]))
        release.set()
        shut.join(5)
        racer.join(5)
        self.assertEqual([r.get('code') for r in results], ['E_SHUTDOWN', 'E_SHUTDOWN'])
        check_log(hal.log)
        state = arbiter.get_state()
        self.assertEqual(state.control_state, 'SHUTDOWN')
        self.assertFalse(state.armed)
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))
        for call in (arbiter.arm, lambda: arbiter.apply_head(5.0, 0.0), arbiter.center_head):
            self.assertEqual(call()['code'], 'E_SHUTDOWN')


class TestProductionLocking(unittest.TestCase):
    PUBLIC = ('arm', 'disarm', 'engage_estop', 'clear_estop', 'clear_battery_fault', 'heartbeat',
              'apply_drive', 'apply_autonomy', 'apply_head', 'center_head', 'stop', 'on_disconnect',
              'check_safety', 'get_state', 'shutdown')

    def test_every_entry_point_is_a_locked_critical_section(self):
        from control.arbiter import ControlArbiter
        for name in self.PUBLIC:
            with self.subTest(name=name):
                self.assertTrue(hasattr(getattr(ControlArbiter, name), '__wrapped__'), f'{name} is not @_locked')

    def test_tests_use_the_unmodified_production_class(self):
        from control.arbiter import ControlArbiter
        arbiter, _, _ = make_arbiter()
        self.assertIs(type(arbiter), ControlArbiter)


class TestEpochFencing(unittest.TestCase):
    def test_epoch_advances_on_arm_and_every_exit_from_armed(self):
        arbiter, hal, clock = make_arbiter()
        e0 = arbiter.current_epoch()
        arbiter.arm()
        self.assertEqual(arbiter.current_epoch(), e0 + 1)
        arbiter.disarm()
        self.assertEqual(arbiter.current_epoch(), e0 + 2)
        arbiter.disarm()  # already disarmed: no transition, no change
        self.assertEqual(arbiter.current_epoch(), e0 + 2)
        arbiter.arm()
        arbiter.engage_estop()
        self.assertEqual(arbiter.current_epoch(), e0 + 4)
        arbiter.clear_estop()
        arbiter.arm()
        arbiter.on_disconnect()
        self.assertEqual(arbiter.current_epoch(), e0 + 6)
        self.assertEqual(arbiter.get_state().arm_epoch, e0 + 6)

    def test_stale_command_after_rearm_is_rejected(self):
        arbiter, hal, _ = make_arbiter()
        arbiter.arm()
        stale = arbiter.current_epoch()
        arbiter.disarm()
        arbiter.arm()
        result = arbiter.apply_drive(0.2, 0.0, epoch=stale)
        self.assertEqual(result['code'], 'E_SESSION')
        self.assertEqual(hal.nonzero_outputs(), [])
        self.assertEqual(arbiter.apply_drive(0.2, 0.0, epoch=arbiter.current_epoch())['status'], 'ok')

    def test_queued_commands_never_resume_after_estop_and_rearm(self):
        arbiter, hal, _ = make_arbiter()
        arbiter.arm()
        queue = [(0.1 * (i + 1), 0.0, arbiter.current_epoch()) for i in range(5)]
        arbiter.engage_estop()
        arbiter.clear_estop()
        arbiter.arm()
        marker = len(hal.log)
        results = [arbiter.apply_drive(lin, ang, epoch=ep) for lin, ang, ep in queue]
        self.assertTrue(all(r.get('code') == 'E_SESSION' for r in results), results)
        self.assertEqual([e for e in hal.log[marker:] if e[0] == 'out' and e[1]], [])

    def test_websocket_drive_tagged_before_rearm_is_rejected(self):
        arbiter, hal, _ = make_arbiter()
        bridge = ControlWebSocketBridge(arbiter)
        bridge.connect(1)
        arbiter.arm()
        old = arbiter.current_epoch()
        arbiter.engage_estop()
        arbiter.clear_estop()
        arbiter.arm()
        result = bridge.handle_text(1, f'{{"type":"drive","linear":0.2,"angular":0,"arm_epoch":{old}}}')
        self.assertEqual(result['code'], 'E_SESSION')
        ok = bridge.handle_text(1, '{"type":"drive","linear":0.2,"angular":0}')
        self.assertEqual(ok['status'], 'ok')  # untagged messages use the epoch at receipt
        bad = bridge.handle_text(1, '{"type":"drive","linear":0.2,"angular":0,"arm_epoch":"x"}')
        self.assertEqual(bad['message'], 'invalid_arm_epoch')

    def test_repeated_arm_while_moving_starts_from_zero_output(self):
        arbiter, hal, _ = make_arbiter()
        arbiter.arm()
        self.assertEqual(arbiter.apply_drive(0.3, 0.0)['status'], 'ok')
        self.assertNotEqual(hal.applied_outputs[-1], (0.0, 0.0))
        self.assertEqual(arbiter.arm()['status'], 'armed')
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))
        state = arbiter.get_state()
        self.assertTrue(state.armed)
        self.assertEqual((state.linear_mps, state.angular_rps), (0.0, 0.0))
        check_log(hal.log)

    def test_failed_zero_write_refuses_rearm_and_disarms(self):
        arbiter, hal, _ = make_arbiter()
        arbiter.arm()
        self.assertEqual(arbiter.apply_drive(0.3, 0.0)['status'], 'ok')
        epoch = arbiter.current_epoch()
        hal.fail_zero_next = True
        result = arbiter.arm()  # repeated arm while moving; its zero write fails once
        self.assertEqual((result['status'], result['code']), ('error', 'E_HAL'))
        state = arbiter.get_state()
        self.assertFalse(state.armed)
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))  # the disarm's retry zeroed it
        self.assertEqual(arbiter.current_epoch(), epoch + 1)   # left ARMED once; no new arm epoch
        self.assertNotEqual(arbiter.apply_drive(0.3, 0.0)['status'], 'ok')
        check_log(hal.log)

    def test_future_client_epoch_cannot_pass_behind_a_concurrent_arm(self):
        arbiter, hal, _ = make_arbiter()
        bridge = ControlWebSocketBridge(arbiter)
        bridge.connect(1)
        arbiter.arm()
        future = arbiter.current_epoch() + 1
        # Park an arm() inside the lock (in its stop output), then send the future-epoch drive.
        release = threading.Event()
        entered = threading.Event()
        real_stop = hal.stop

        def parked_stop():
            entered.set()
            release.wait(5)
            real_stop()

        hal.stop = parked_stop
        armer = run_thread(arbiter.arm)
        self.assertTrue(entered.wait(5))
        hal.stop = real_stop
        results = []
        sender = run_thread(lambda: results.append(bridge.handle_text(
            1, '{"type":"drive","linear":0.3,"angular":0,"arm_epoch":%d}' % future)))
        sender.join(0.3)
        release.set()
        armer.join(5)
        sender.join(5)
        self.assertEqual(results[0].get('code'), 'E_SESSION')
        self.assertEqual(arbiter.current_epoch(), future)
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))

    def test_takeover_and_disconnect_disarm(self):
        arbiter, hal, _ = make_arbiter()
        bridge = ControlWebSocketBridge(arbiter)
        bridge.connect(1)
        arbiter.arm()
        bridge.handle_text(1, '{"type":"drive","linear":0.2,"angular":0}')
        bridge.connect(2)  # takeover
        state = arbiter.get_state()
        self.assertFalse(state.armed)
        self.assertEqual((state.linear_mps, state.angular_rps), (0.0, 0.0))
        self.assertEqual(bridge.handle_text(1, '{"type":"drive","linear":0.2,"angular":0}')['status'], 'ignored')
        arbiter.arm()
        bridge.disconnect(2)
        self.assertFalse(arbiter.get_state().armed)
        check_log(hal.log)


class TestPrecedence(unittest.TestCase):
    def latch_battery(self, arbiter, clock, source):
        source.phases = [(0, 10_000_000, 'critical')]
        clock.advance_ms(300)
        arbiter.check_safety()
        self.assertIsNotNone(arbiter.battery.latched)

    def test_control_state_order(self):
        arbiter, hal, clock = make_arbiter()
        self.assertEqual(arbiter.get_state().control_state, 'DISARMED')
        arbiter.arm()
        self.assertEqual(arbiter.get_state().control_state, 'ARMED')
        self.latch_battery(arbiter, clock, arbiter.battery_source)
        self.assertEqual(arbiter.get_state().control_state, 'FAULT')
        arbiter.engage_estop()
        self.assertEqual(arbiter.get_state().control_state, 'ESTOP')

    def test_fault_clear_rejected_while_estop_latched(self):
        arbiter, hal, clock = make_arbiter()
        self.latch_battery(arbiter, clock, arbiter.battery_source)
        arbiter.engage_estop()
        self.assertEqual(arbiter.clear_battery_fault()['code'], 'E_ESTOP')

    def test_noop_clear_without_latched_fault_emits_no_recovery_event(self):
        arbiter, hal, clock = make_arbiter()
        arbiter.clear_battery_fault()
        arbiter.clear_battery_fault()
        self.assertEqual([e for e in hal.log if e[0] == 'battery_clear'], [])

    def test_clearing_estop_with_fault_latched_goes_to_fault(self):
        arbiter, hal, clock = make_arbiter()
        self.latch_battery(arbiter, clock, arbiter.battery_source)
        arbiter.engage_estop()
        self.assertEqual(arbiter.clear_estop()['control_state'], 'FAULT')
        self.assertEqual(arbiter.arm()['status'], 'blocked')


class TestHalFailure(unittest.TestCase):
    def test_hal_error_mid_drive_zeroes_and_disarms(self):
        arbiter, hal, _ = make_arbiter()
        arbiter.arm()
        self.assertEqual(arbiter.apply_drive(0.2, 0.0)['status'], 'ok')
        hal.fail_next = True
        result = arbiter.apply_drive(0.3, 0.0)
        self.assertEqual(result['action'], 'zeroed_and_disarmed')
        state = arbiter.get_state()
        self.assertFalse(state.armed)
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))  # the earlier 0.2 is not left running


class TestDeterministicFaultInjection(unittest.TestCase):
    """Seeded single-threaded sequence; invariants checked after every step."""

    SEED = 20261221
    STEPS = 3000

    def test_invariants_hold_under_injected_faults(self):
        clock = FakeClock()
        source = ScheduledSource(clock, [
            (5_000, 5_600, 'critical'),
            (12_000, 14_500, 'dropout'),
            (20_000, 21_000, 'error'),
            (30_000, 30_400, 'critical'),
        ])
        arbiter, hal, clock = make_arbiter(clock=clock, source=source)
        bridge = ControlWebSocketBridge(arbiter)
        bridge.connect(1)
        rng = random.Random(self.SEED)
        conn = 1
        seen = {k: 0 for k in ('estop', 'hal_fault', 'stale', 'takeover', 'battery_latched', 'drive_ok')}
        ops = ['arm', 'drive', 'drive', 'drive', 'stale_drive', 'stop', 'estop', 'clear_estop',
               'clear_fault', 'heartbeat', 'safety', 'takeover', 'hal_fault', 'disarm', 'advance', 'advance']
        with patch('control.arbiter.time.monotonic', clock):
            for step in range(self.STEPS):
                op = rng.choice(ops)
                if op == 'arm':
                    arbiter.arm()
                elif op == 'drive':
                    r = bridge.handle_text(conn, '{"type":"drive","linear":%.2f,"angular":%.2f}'
                                           % (rng.uniform(-0.5, 0.5), rng.uniform(-1, 1)))
                    seen['drive_ok'] += r.get('status') == 'ok'
                elif op == 'stale_drive':
                    r = arbiter.apply_drive(0.3, 0.0, epoch=arbiter.current_epoch() - 1)
                    seen['stale'] += r.get('code') == 'E_SESSION'
                elif op == 'stop':
                    bridge.handle_text(conn, '{"type":"stop"}')
                elif op == 'estop':
                    arbiter.engage_estop()
                    seen['estop'] += 1
                elif op == 'clear_estop':
                    arbiter.clear_estop()
                elif op == 'clear_fault':
                    arbiter.clear_battery_fault()
                elif op == 'heartbeat':
                    bridge.handle_text(conn, '{"type":"heartbeat"}')
                elif op == 'safety':
                    arbiter.check_safety()
                elif op == 'takeover':
                    conn += 1
                    bridge.connect(conn)
                    seen['takeover'] += 1
                    self.assertFalse(arbiter.get_state().armed)
                elif op == 'hal_fault':
                    hal.fail_next = True
                elif op == 'disarm':
                    arbiter.disarm()
                elif op == 'advance':
                    clock.advance_ms(rng.choice((20, 50, 100, 300, 700)))
                check_log(hal.log)
                check_snapshot(arbiter.get_state())
                if hal.log and hal.log[-1][0] == 'hal_fault':
                    self.fail('HAL fault was not followed by zero and disarm')
        seen['hal_fault'] = sum(1 for e in hal.log if e[0] == 'hal_fault')
        seen['battery_latched'] = sum(1 for e in hal.log if e[0] == 'battery_latched')
        # CR-04: only a clear that follows a battery_latched event is a genuine recovery;
        # no-op clears before any fault must not satisfy the coverage check.
        latched_open, recoveries = False, 0
        for e in hal.log:
            if e[0] == 'battery_latched':
                latched_open = True
            elif e[0] == 'battery_clear' and latched_open:
                recoveries += 1
                latched_open = False
        seen['battery_clear'] = recoveries
        for key, count in seen.items():
            self.assertGreater(count, 0, f'fault/scenario never exercised: {key} ({seen})')


if __name__ == '__main__':
    unittest.main()
