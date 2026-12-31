"""E4.6/P32 L1-only daemon integration; never loads or touches a real adapter."""
import os
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from board.backend import BackendError, FakeBackend, ZERO
from board.client import BoardClient, BoardRejected, check_hello
from board.core import BoardCore
from board.contract import FAKE_BENCH_BOARD_ID, FAKE_BENCH_TEST_CLIENT
from board.exclusivity import ExclusivityError
from board.server import BoardServer
from board.test_sim_board import Cli, FakeClock, SockClient
from hal.board_hal import board_link, reset_board_links
from hal.motor import MotorSafetyError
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
        client = Cli(core, client_name=FAKE_BENCH_TEST_CLIENT)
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
            client = Cli(core, client_name=FAKE_BENCH_TEST_CLIENT)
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

    def fixture_socket(self, path):
        sock = SockClient(path)
        self.addCleanup(sock.close)
        sock.send({'v': 1, 'seq': 1, 'op': 'hello', 'client': FAKE_BENCH_TEST_CLIENT,
                   'proto': [1], 'role': 'control'})
        hello = sock.recv()
        self.assertTrue(hello['ok'], hello)
        self.assertEqual(hello['result']['board_id'], FAKE_BENCH_BOARD_ID)
        return sock, hello['result']['sid']

    def test_boot_claim_socket_negotiation_and_close(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            key = b'synthetic-only-test-key-not-a-secret'
            core = self.make_core(fake, time.monotonic, state_dir=directory, grant_key=key)
            server = BoardServer(core, path)
            server.boot()
            self.addCleanup(server.shutdown)
            # Normal checked BENCH and SIM clients cannot negotiate, even if
            # someone supplies the fixture's special name or unchecked mode.
            for expected, name, unchecked in (
                    (EXPECTED, 'jarvis-api', False),
                    (dict(EXPECTED, mode='SIM'), 'jarvis-api', False),
                    (EXPECTED, FAKE_BENCH_TEST_CLIENT, False),
                    (None, FAKE_BENCH_TEST_CLIENT, True)):
                client = BoardClient(path, key, expected=expected, client_name=name, allow_unchecked=unchecked)
                try:
                    with self.assertRaises(BoardRejected):
                        client.get_state()
                    self.assertFalse(client.connected)
                    self.assertIsNone(client.backend)
                finally:
                    client.close()

            # The actual HAL factory cannot supply the fixture name. This
            # deliberately synthetic config object tests downstream exclusion
            # without enabling real non-SIM configuration.
            keyfile = os.path.join(directory, 'synthetic-key')
            with os.fdopen(os.open(keyfile, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as fh:
                fh.write(key.hex())
            class BenchExpectation(dict):
                mode = 'BENCH'
            try:
                with self.assertRaises(MotorSafetyError):
                    board_link(BenchExpectation(BOARD_SOCKET=path, BOARD_GRANT_KEY_FILE=keyfile))
            finally:
                reset_board_links()

            # Only the explicit raw test fixture can exercise BENCH-shaped
            # messages. No ordinary BoardClient returns its samples.
            sock, sid = self.fixture_socket(path)
            sock.send({'v': 1, 'seq': 2, 'op': 'get_state', 'sid': sid})
            snap = sock.recv()['result']['snapshot']
            self.assertEqual(snap['mode'], 'BENCH')
            self.assertEqual(snap['battery']['state'], 'UNKNOWN')
            self.assertEqual(snap['battery']['thresholds_provenance'], 'null')
            sock.send({'v': 1, 'seq': 3, 'op': 'estop', 'source': 'operator', 'sid': sid})
            self.assertTrue(sock.recv()['ok'])
            sock.close()
            latch = os.path.join(directory, 'latched')
            with open(latch, 'rb') as fh:
                owner_latch = fh.read()

            second = FakeBackend()
            other = BoardServer(self.make_core(second, state_dir=directory), path)
            with self.assertRaises(ExclusivityError):
                other.boot()
            other.shutdown()
            other.stop()
            self.assertEqual(second.duty_log, [])
            self.assertFalse(second.closed)
            self.assertFalse(other.core.started)
            self.assertFalse(other.core.shutting_down)
            self.assertFalse(core.shutting_down)
            self.assertEqual(core.state, 'ESTOP')
            with open(latch, 'rb') as fh:
                self.assertEqual(fh.read(), owner_latch)
            self.assertTrue(os.path.exists(path))
            server.shutdown()
            writes = list(fake.duty_log)
            server.shutdown()
            server.stop()
            self.assertEqual(fake.duty_log, writes)
            self.assertTrue(fake.closed)
            self.assertTrue(all(d == ZERO for d in fake.duty_log))
            self.assertEqual(fake.head_log, [])
            self.assertFalse(os.path.exists(path))

    def test_backend_public_start_cannot_bypass_exclusive_boot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            server = BoardServer(self.make_core(fake, state_dir=directory), path)
            with self.assertRaises(RuntimeError):
                server.start()
            server.shutdown()
            self.assertFalse(os.path.exists(path))
            self.assertEqual(fake.duty_log, [])
            self.assertFalse(fake.closed)
            server.claim()
            server.shutdown()  # mere claim is not initialized backend ownership
            self.assertEqual(fake.duty_log, [])
            self.assertFalse(fake.closed)
            replacement = BoardServer(self.make_core(FakeBackend(), state_dir=directory), path)
            replacement.boot()
            replacement.shutdown()

    def test_unlink_failure_still_closes_sink_and_releases_both_locks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            server = BoardServer(self.make_core(fake, state_dir=directory), path)
            server.boot()
            real_unlink = os.unlink
            def fail_endpoint(p, *args, **kwargs):
                if p == path:
                    raise PermissionError('synthetic unlink refusal')
                return real_unlink(p, *args, **kwargs)
            with patch('board.server.os.unlink', side_effect=fail_endpoint):
                with self.assertRaisesRegex(PermissionError, 'synthetic unlink refusal'):
                    server.shutdown()
            self.assertTrue(fake.closed)
            self.assertTrue(os.path.exists(path))  # stale, never still listening
            server.shutdown()  # repeated teardown cannot close twice
            replacement = BoardServer(self.make_core(FakeBackend(), state_dir=directory), path)
            replacement.boot()
            replacement.shutdown()
            self.assertFalse(os.path.exists(path))

    def test_post_bind_failure_removes_owned_socket_and_preserves_original(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            server = BoardServer(self.make_core(fake, state_dir=directory), path)
            real_stat = os.stat
            def fail_endpoint(p, *args, **kwargs):
                if p == path:
                    raise PermissionError('synthetic post-bind refusal')
                return real_stat(p, *args, **kwargs)
            with patch('board.exclusivity.os.stat', side_effect=fail_endpoint):
                with self.assertRaisesRegex(PermissionError, 'synthetic post-bind refusal'):
                    server.boot()
            self.assertTrue(fake.closed)
            self.assertFalse(os.path.exists(path))
            replacement = BoardServer(self.make_core(FakeBackend(), state_dir=directory), path)
            replacement.boot()
            replacement.shutdown()

    def test_failed_lock_metadata_write_does_not_leak_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            server = BoardServer(self.make_core(fake, state_dir=directory), path)
            with patch('board.exclusivity.os.ftruncate', side_effect=OSError('synthetic lock write failure')):
                with self.assertRaisesRegex(OSError, 'synthetic lock write failure'):
                    server.boot()
            self.assertEqual(fake.duty_log, [])
            self.assertFalse(fake.closed)
            replacement = BoardServer(self.make_core(FakeBackend(), state_dir=directory), path)
            replacement.boot()
            replacement.shutdown()

    def test_original_boot_failure_not_masked_by_backend_close_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            original_close = fake.close
            def fail_close():
                original_close()
                raise OSError('synthetic close failure')
            fake.close = fail_close
            server = BoardServer(self.make_core(fake, state_dir=directory), path)
            with patch('board.exclusivity.remove_stale_socket', side_effect=PermissionError('synthetic startup failure')):
                with self.assertRaisesRegex(PermissionError, 'synthetic startup failure') as failure:
                    server.boot()
            self.assertTrue(fake.closed)
            self.assertTrue(failure.exception.__notes__)
            self.assertFalse(os.path.exists(path))
            replacement = BoardServer(self.make_core(FakeBackend(), state_dir=directory), path)
            replacement.boot()
            self.assertIn('BACKEND_ZERO_UNCONFIRMED', replacement.core.fault_codes())
            replacement.shutdown()

    def test_combined_zero_persistence_failure_keeps_estop_and_transport_alive(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'board.sock')
            fake = FakeBackend()
            core = self.make_core(fake, time.monotonic, state_dir=directory)
            server = BoardServer(core, path)
            server.boot()
            self.addCleanup(server.shutdown)
            sock, sid = self.fixture_socket(path)
            with patch.object(core, '_persist', side_effect=OSError('synthetic persistence failure')):
                fake.fail_next_duty = True
                sock.send({'v': 1, 'seq': 2, 'op': 'estop', 'source': 'operator', 'sid': sid})
                denied = sock.recv()
                self.assertFalse(denied['ok'])
                self.assertEqual(denied['error']['code'], 'E_FAULT')
                self.assertIn('persistence NOT confirmed', denied['error']['message'])
                self.assertEqual(core.sessions[sid]['last_seq'], 0)
                sock.send({'v': 1, 'seq': 3, 'op': 'get_state', 'sid': sid})
                snap = sock.recv()['result']['snapshot']
                self.assertEqual(snap['state'], 'ESTOP')
                self.assertIn('BACKEND_ZERO_UNCONFIRMED', snap['faults'])
                self.assertIn('PERSISTENCE_UNCONFIRMED', snap['faults'])
                self.assertFalse(core.armed)
                self.assertIsNone(core.lease_deadline_ms)
                self.assertFalse(os.path.exists(os.path.join(directory, 'latched')))
            sock.close()
            server.shutdown()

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
