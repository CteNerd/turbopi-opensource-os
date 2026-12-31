"""E4.6/P32 L1-only daemon integration; never loads or touches a real adapter."""
import os
import tempfile
import time
import unittest
from unittest.mock import Mock

from board.backend import BackendError, FakeBackend, ZERO
from board.client import BoardClient, BoardPolicyMismatch, BoardRejected, check_hello
from board.core import BoardCore
from board.exclusivity import ExclusivityError
from board.server import BoardServer
from board.test_sim_board import Cli, FakeClock
from config import validate

FLAG = {'JARVIS_SIM_TELEMETRY_ONLY': 'true'}
EXPECTED = {'mode': 'BENCH', 'evidence_ids': [], 'lease_ceiling_ms': 500}


class TestFakeBenchDaemon(unittest.TestCase):
    def make_core(self, fake, clock=None, **kwargs):
        return BoardCore(clock=clock or FakeClock(), config=validate(FLAG),
                         fake_bench_backend=fake, **kwargs)

    def test_non_sim_wire_policy_and_read_only_output(self):
        fake = FakeBackend()
        clock = FakeClock()
        core = self.make_core(fake, clock)
        core.start()
        client = Cli(core)
        self.assertEqual(core.snapshot()['backend'], 'vendor-private')
        self.assertEqual(core.snapshot()['mode'], 'BENCH')
        self.assertEqual(core.snapshot()['battery']['mv'], fake.battery_mv)
        self.assertEqual(core.snapshot()['battery']['state'], 'UNKNOWN')
        self.assertEqual(core.snapshot()['battery']['thresholds_provenance'], 'null')
        self.assertEqual(client.arm()['error'], 'E_MODE')
        for source in ('operator', 'behavior', 'core', 'voice'):
            self.assertEqual(client.drive(epoch=1, source=source)['error'], 'E_MODE')
        self.assertEqual(client.send('head', arm_epoch=1, pan_deg=0, tilt_deg=0, duration_ms=100)['error'], 'E_MODE')
        self.assertEqual(client.send('hold', arm_epoch=1, lease_ms=100)['error'], 'E_MODE')
        self.assertEqual(client.send('indicator', pattern='off')['error'], 'E_MODE')
        for mode in ('SIM', 'BENCH', 'NORMAL', 'AUTONOMY'):
            self.assertEqual(client.send('set_mode', mode=mode)['error'], 'E_MODE')
        self.assertEqual(client.send('set_mode', mode='BENCH', policy_profile='AUTONOMY')['error'], 'E_MODE')
        self.assertTrue(client.send('stop', arm_epoch=1)['ok'])
        self.assertTrue(client.send('disarm')['ok'])
        self.assertTrue(client.send('estop', source='operator')['ok'])
        self.assertEqual(client.clear_estop()['error'], 'E_MODE')
        self.assertTrue(all(d == ZERO for d in fake.duty_log))
        self.assertEqual(fake.head_log, [])
        self.assertIsNone(core.lease_deadline_ms)
        self.assertFalse(core.armed)

    def test_missing_or_wrong_gate_refused_before_output(self):
        fake = FakeBackend()
        with self.assertRaises(ValueError):
            BoardCore(clock=FakeClock(), config=validate({}), fake_bench_backend=fake)
        with self.assertRaises(ValueError):
            self.make_core(object())
        self.assertEqual(fake.duty_log, [])

    def test_failed_read_does_not_refresh_or_classify(self):
        fake = FakeBackend()
        clock = FakeClock()
        core = self.make_core(fake, clock)
        core.start()
        fake.read_battery_mv = Mock(side_effect=OSError('synthetic read failure'))
        clock.t += 1
        core.tick()
        battery = core.snapshot()['battery']
        self.assertEqual(battery['age_ms'], 1000)
        self.assertEqual(battery['state'], 'UNKNOWN')
        self.assertEqual(battery['mv'], fake.battery_mv)

    def test_failed_zero_latches_fault_and_estop_and_refuses_ack(self):
        fake = FakeBackend()
        with tempfile.TemporaryDirectory() as directory:
            core = self.make_core(fake, state_dir=directory)
            core.start()
            client = Cli(core)
            fake.fail_next_duty = True
            self.assertEqual(client.send('estop', source='operator')['error'], 'E_FAULT')
            self.assertEqual(core.sessions[client.sid]['last_seq'], 0)
            self.assertEqual(core.state, 'ESTOP')
            self.assertIn('BACKEND_ZERO_UNCONFIRMED', core.fault_codes())
            self.assertFalse(core.armed)
            replacement = self.make_core(FakeBackend(), state_dir=directory)
            replacement.start()
            self.assertEqual(replacement.state, 'ESTOP')
            self.assertIn('BACKEND_ZERO_UNCONFIRMED', replacement.fault_codes())

    def test_boot_claim_socket_negotiation_and_close(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            key = b'synthetic-only-test-key-not-a-secret'
            core = self.make_core(fake, time.monotonic, state_dir=directory, grant_key=key)
            server = BoardServer(core, path)
            server.boot()
            matching = BoardClient(path, key, expected=EXPECTED)
            mismatched = BoardClient(path, key, expected=dict(EXPECTED, mode='SIM'))
            second = FakeBackend()
            other = BoardServer(self.make_core(second, state_dir=directory), path)
            try:
                self.assertEqual(matching.get_state()['mode'], 'BENCH')
                with self.assertRaises(BoardRejected) as refused:
                    matching.arm(100)
                self.assertEqual(refused.exception.code, 'E_MODE')
                with self.assertRaises(BoardPolicyMismatch):
                    mismatched.get_state()
                with self.assertRaises(ExclusivityError):
                    other.boot()
                self.assertEqual(second.duty_log, [])
                self.assertFalse(second.closed)
            finally:
                matching.close()
                mismatched.close()
                server.shutdown()
            self.assertTrue(fake.closed)
            self.assertTrue(all(d == ZERO for d in fake.duty_log))
            self.assertEqual(fake.head_log, [])
            self.assertFalse(os.path.exists(path))

    def test_boot_zero_failure_never_exposes_socket_and_releases_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            fake.fail_next_duty = True
            server = BoardServer(self.make_core(fake, state_dir=directory), path)
            with self.assertRaises(BackendError):
                server.boot()
            self.assertFalse(os.path.exists(path))
            self.assertTrue(fake.closed)
            next_server = BoardServer(self.make_core(FakeBackend(), state_dir=directory), path)
            next_server.boot()
            self.assertEqual(next_server.core.state, 'FAULT')
            self.assertIn('BACKEND_ZERO_UNCONFIRMED', next_server.core.fault_codes())
            next_server.shutdown()

    def test_direct_stop_zeroes_closes_and_latches_final_close_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            server = BoardServer(self.make_core(fake, state_dir=directory), path)
            server.boot()
            original = fake.write_duty
            # First write (shutdown) succeeds; final close zero raises.
            fake.write_duty = Mock(side_effect=[None, OSError('synthetic final zero failure')])
            with self.assertRaises(BackendError):
                server.stop()
            self.assertEqual(fake.write_duty.call_count, 2)
            self.assertTrue(fake.closed)
            self.assertFalse(os.path.exists(path))
            fake.write_duty = original
            replacement = BoardServer(self.make_core(FakeBackend(), state_dir=directory), path)
            replacement.boot()
            self.assertIn('BACKEND_ZERO_UNCONFIRMED', replacement.core.fault_codes())
            self.assertEqual(replacement.core.state, 'FAULT')
            replacement.shutdown()

    def test_non_sim_negotiation_refuses_duplicate_malformed_and_wrong_backend(self):
        hello = {'mode': 'BENCH', 'backend': 'vendor-private', 'proto': 1,
                 'limits': {'lease_max_ms': 500}, 'evidence_ids': ['synthetic-test']}
        expected = dict(EXPECTED, evidence_ids=['synthetic-test'])
        self.assertEqual(check_hello(hello, expected), [])
        for ids in (['synthetic-test'] * 2, ['synthetic-test '], ['synthetic-test,other'], ['other']):
            self.assertTrue(check_hello(dict(hello, evidence_ids=ids), expected))
        for invalid in ('a:' + 'b', 'a' * 65):
            self.assertTrue(check_hello(dict(hello, evidence_ids=[invalid]), dict(EXPECTED, evidence_ids=[invalid])))
        self.assertTrue(check_hello(dict(hello, backend='unknown'), expected))
        self.assertTrue(check_hello(dict(hello, mode='NORMAL'), dict(expected, mode='NORMAL')))
