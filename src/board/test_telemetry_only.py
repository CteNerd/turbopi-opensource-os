"""P32: simulated telemetry-only policy, not physical safety evidence."""
import tempfile
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from board.client import BoardClient, BoardRejected
from board.core import BoardCore
from board.server import BoardServer
from board.test_sim_board import Cli, FakeClock
from config import ConfigError, validate
from config.schema import restart_required
from control import ControlArbiter
from control.telemetry_only import UncalibratedTelemetryMonitor
from control.behavior import BehaviorCommand
from hal.head import SimulatedHeadHAL
from hal.motor import SimulatedMotorHAL

FLAG = {'JARVIS_SIM_TELEMETRY_ONLY': 'true'}


class TestTelemetryOnlyBoard(unittest.TestCase):
    def make_board(self, directory=None):
        clock = FakeClock()
        board = BoardCore(clock=clock, config=validate(FLAG), state_dir=directory)
        board.start()
        return board, clock

    def test_every_output_op_refused_even_with_control_session_and_valid_grant(self):
        board, clock = self.make_board()
        client = Cli(board)
        self.assertEqual(board.snapshot()['state'], 'DISARMED')
        self.assertEqual(client.arm()['error'], 'E_MODE')
        for source in ('operator', 'behavior', 'core', 'voice'):
            for vx, vy, wz in ((0.5, 0, 0), (0, -0.5, 0), (0, 0, 0.5), (0, 0, 0)):
                self.assertEqual(client.drive(vx=vx, vy=vy, wz=wz, epoch=1, source=source)['error'], 'E_MODE')
        for pan, tilt in ((0, 0), (10, 0), (0, -10)):
            self.assertEqual(client.send('head', arm_epoch=1, pan_deg=pan, tilt_deg=tilt, duration_ms=100)['error'], 'E_MODE')
        self.assertEqual(client.send('hold', arm_epoch=1, lease_ms=100)['error'], 'E_MODE')
        board._op_indicator = Mock(side_effect=AssertionError('indicator reached'))
        self.assertEqual(client.send('indicator', pattern='off')['error'], 'E_MODE')
        board._op_indicator.assert_not_called()
        for profile in ('none', 'BENCH', 'AUTONOMY'):
            self.assertEqual(client.send('set_mode', mode='SIM', policy_profile=profile)['error'], 'E_MODE')
        self.assertTrue(client.send('stop', arm_epoch=1)['ok'])
        self.assertTrue(client.send('disarm')['ok'])
        self.assertTrue(client.send('get_state')['ok'])
        clock.t += 1
        board.tick()
        self.assertFalse(board.armed)
        self.assertIsNone(board.lease_deadline_ms)
        self.assertEqual(board.head, (0, 0))
        self.assertEqual(board._head_duration_ms, 0)
        self.assertTrue(all(not any(duty) for _, duty, _ in board.output.log))

    def test_unknown_thresholds_never_allow_arm_and_telemetry_still_readable(self):
        board, clock = self.make_board()
        client = Cli(board)
        snap = client.send('get_state')['result']['snapshot']
        self.assertEqual(snap['battery']['state'], 'UNKNOWN')
        self.assertEqual(snap['battery']['thresholds_provenance'], 'null')
        self.assertIsNotNone(snap['battery']['mv'])
        self.assertIsNotNone(snap['battery']['age_ms'])
        self.assertFalse(board.battery.arm_permitted()[0])
        self.assertEqual(client.arm()['error'], 'E_MODE')
        self.assertFalse(board.armed)
        # A stopped stream reports its last observation, but its age grows and
        # it never becomes a classified or calibrated battery reading.
        board.battery_source = None
        clock.t += 2
        board.tick()
        later = client.send('get_state')['result']['snapshot']['battery']
        self.assertEqual(later['state'], 'UNKNOWN')
        self.assertEqual(later['mv'], snap['battery']['mv'])
        self.assertGreaterEqual(later['age_ms'], snap['battery']['age_ms'] + 2000)

    def test_raw_monitor_rejects_invalid_and_replayed_samples_without_refresh(self):
        clock = FakeClock()
        monitor = UncalibratedTelemetryMonitor(clock=clock)
        stamp = monitor.now_ms()
        # Synthetic arbitrary wire value; not a real pack reading.
        monitor.on_sample(123, stamp)
        for value, when in ((999, stamp), (999, stamp-1), (999, stamp+1), (True, stamp)):
            monitor.on_sample(value, when)
        clock.t += 1
        monitor.on_sample('invalid', monitor.now_ms())
        monitor.on_sample(999, stamp + 10)  # older than malformed latest observation
        snap = monitor.snapshot()
        self.assertEqual(snap['mv'], 123)
        self.assertEqual(snap['age_ms'], 1000)
        self.assertEqual(snap['rejected_samples'], 6)
        self.assertEqual(snap['state'], 'UNKNOWN')
        self.assertIsNone(snap['thresholds'])
        self.assertFalse(snap['arm_permitted'])
        self.assertFalse(snap['physical_protection_verified'])

    def test_socket_client_cannot_bypass_board_policy(self):
        with tempfile.TemporaryDirectory(prefix='p32') as directory:
            key = b'synthetic-regression-key-only-123'
            path = os.path.join(directory, 'board.sock')
            board = BoardCore(clock=time.monotonic, config=validate(FLAG),
                              state_dir=directory, grant_key=key)
            board.start()
            server = BoardServer(board, path)
            server.start()
            client = BoardClient(path, key, allow_unchecked=True)
            try:
                self.assertEqual(client.get_state()['mode'], 'SIM')
                with self.assertRaises(BoardRejected) as ctx:
                    client.arm(100)
                self.assertEqual(ctx.exception.code, 'E_MODE')
                with self.assertRaises(BoardRejected) as ctx:
                    client.request('drive', arm_epoch=1, vx=0.5, vy=0, wz=0,
                                   lease_ms=100, source='operator')
                self.assertEqual(ctx.exception.code, 'E_MODE')
                client.estop()
                self.assertTrue(client.get_state()['estop'])
                self.assertTrue(all(not any(duty) for _, duty, _ in board.output.log))
            finally:
                client.close()
                server.shutdown()

    def test_takeover_replay_estop_restart_and_parallel_attempts(self):
        with tempfile.TemporaryDirectory() as directory:
            board, _ = self.make_board(directory)
            old = Cli(board)
            client = Cli(board)
            self.assertEqual(old.arm()['error'], 'E_SESSION')
            # Concurrent independent messages: all valid ordering or replay failures
            # must leave the zero-output invariant intact.
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda n: board.handle({
                    'v': 1, 'sid': client.sid, 'seq': n, 'op': 'drive',
                    'arm_epoch': 1, 'vx': 0.5, 'vy': 0, 'wz': 0,
                    'lease_ms': 100, 'source': 'operator'}), range(2, 18)))
            self.assertTrue(all(not r['ok'] for r in results))
            self.assertTrue(client.send('get_state')['ok'])
            self.assertEqual(client.send('get_state', seq=2)['error'], 'E_REPLAY')
            self.assertTrue(client.send('estop', source='api')['ok'])
            self.assertEqual(client.clear_estop()['error'], 'E_MODE')
            board.session_closed(client.sid)
            restored, _ = self.make_board(directory)
            self.assertTrue(restored.estop)
            self.assertEqual(Cli(restored).arm()['error'], 'E_MODE')
            self.assertTrue(all(not any(duty) for _, duty, _ in board.output.log))
            self.assertTrue(all(not any(duty) for _, duty, _ in restored.output.log))


class TestTelemetryOnlyArbiter(unittest.TestCase):
    def test_restriction_prevents_hal_calls_even_if_board_policy_not_present(self):
        cfg = validate(FLAG)
        motor = SimulatedMotorHAL()
        head = SimulatedHeadHAL()
        arbiter = ControlArbiter(motor_hal=motor, head_hal=head, config=cfg)
        snap = arbiter.get_state().to_dict()
        self.assertTrue(snap['arbiter_telemetry_only'])
        self.assertEqual(snap['battery']['state'], 'UNKNOWN')
        self.assertFalse(snap['battery']['arm_permitted'])
        motor.arm = Mock(side_effect=AssertionError('arm reached'))
        motor.set_velocity = Mock(side_effect=AssertionError('drive reached'))
        motor.renew_lease = Mock(side_effect=AssertionError('renew reached'))
        head.set_position = Mock(side_effect=AssertionError('head reached'))
        head.center = Mock(side_effect=AssertionError('center reached'))
        results = [arbiter.arm(), arbiter.apply_drive(0.5, 0.5, lateral_mps=0.5),
                   arbiter.apply_drive(0, 0), arbiter.apply_autonomy(BehaviorCommand('synthetic', 0.5, 0)),
                   arbiter.apply_head(0, 0), arbiter.apply_head(10, 0), arbiter.center_head()]
        self.assertTrue(all(r.get('code') == 'E_MODE' for r in results))
        arbiter.heartbeat()
        self.assertEqual(arbiter.stop()['status'], 'stopped')
        self.assertEqual(arbiter.disarm()['status'], 'disarmed')
        self.assertEqual(arbiter.engage_estop()['status'], 'estop_engaged')
        self.assertEqual(arbiter.clear_estop()['code'], 'E_MODE')
        for method in (motor.arm, motor.set_velocity, motor.renew_lease, head.set_position, head.center):
            method.assert_not_called()
        self.assertFalse(motor.get_state().armed)

    def test_board_backed_api_does_not_invent_a_local_sample(self):
        cfg = validate({**FLAG, 'HAL_MOTOR_BACKEND': 'board', 'HAL_HEAD_BACKEND': 'board',
                        'BOARD_SOCKET': 'synthetic-board.sock', 'BOARD_GRANT_KEY_FILE': 'synthetic-key'})
        # Inject simulators, never open the configured (dummy) socket or key file.
        arbiter = ControlArbiter(motor_hal=SimulatedMotorHAL(), head_hal=SimulatedHeadHAL(), config=cfg)
        snap = arbiter.get_state().to_dict()
        self.assertTrue(snap['arbiter_telemetry_only'])
        self.assertIsNone(snap['battery']['mv'])
        self.assertIsNone(snap['battery']['age_ms'])
        self.assertFalse(snap['battery']['arm_permitted'])

    def test_flag_is_restart_required_and_refused_for_hardware(self):
        self.assertTrue(restart_required('JARVIS_SIM_TELEMETRY_ONLY'))
        for mode in ('BENCH', 'NORMAL', 'AUTONOMY'):
            with self.assertRaises(ConfigError):
                validate({**FLAG, 'JARVIS_MODE': mode})
        with self.assertRaises(ConfigError):
            validate({**FLAG, 'HAL_MOTOR_BACKEND': 'vendor'})
