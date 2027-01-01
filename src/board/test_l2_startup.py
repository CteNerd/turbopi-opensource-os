"""L1-only lifecycle rehearsal; all directories, adapter code and samples are synthetic."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from board.backend import BackendError, FakeBackend, ZERO, load_private_backend
from board.contract import FAKE_BENCH_TEST_CLIENT
from board.core import BoardCore
from board.exclusivity import ExclusivityError
from board.l2_startup import FakeL2Startup
from board.server import BoardServer
from board.test_sim_board import Cli, FakeClock
from config import validate


class TestL2Startup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.device = self.root / 'synthetic-device'
        self.device.mkdir(mode=0o700)
        self.startup = FakeL2Startup('BENCH', True, True, str(self.device))

    def server(self, name='first', **kwargs):
        state = self.root / name
        state.mkdir(mode=0o700, exist_ok=True)
        core = BoardCore(clock=kwargs.pop('clock', FakeClock()),
                         config=validate({'JARVIS_SIM_TELEMETRY_ONLY': 'true'}),
                         state_dir=str(state), fake_l2_startup=self.startup)
        return BoardServer(core, str(state / 'board.sock'), run_loop=False, **kwargs)

    def test_explicit_flags_and_owner_only_endpoint(self):
        for args in [('SIM', True, True), ('BENCH', False, True),
                     ('BENCH', True, False), ('BENCH', 1, True)]:
            with self.assertRaises(ValueError):
                FakeL2Startup(*args, str(self.device))
        with self.assertRaises(ValueError):
            self.server(socket_mode=0o660)
        with self.assertRaises(ValueError):
            self.server(allowed_uids={os.geteuid(), os.geteuid() + 1})
        self.device.chmod(0o755)
        with self.assertRaises(ValueError):
            self.server()

    def test_unsafe_ancestors_refused_for_each_directory_before_claim(self):
        # Each leaf stays owner-only; only its parent is changed.
        for role in ('state', 'socket', 'device'):
            for mode in (0o770, 0o707):
                with self.subTest(role=role, mode=oct(mode)):
                    parent = self.root / role
                    parent.mkdir(mode=0o700, exist_ok=True)
                    directories = {}
                    for name in ('state', 'socket', 'device'):
                        base = parent if role == name else self.root
                        leaf = base / (role + '-' + name)
                        leaf.mkdir(mode=0o700, exist_ok=True)
                        directories[name] = leaf
                    startup = FakeL2Startup('BENCH', True, True, str(directories['device']))
                    core = BoardCore(clock=FakeClock(),
                                     config=validate({'JARVIS_SIM_TELEMETRY_ONLY': 'true'}),
                                     state_dir=str(directories['state']), fake_l2_startup=startup)
                    path = str(directories['socket'] / 'board.sock')
                    server = BoardServer(core, path, run_loop=False)
                    parent.chmod(mode)
                    try:
                        with patch.object(FakeL2Startup, 'create_backend') as create:
                            with self.assertRaisesRegex(ValueError, 'unsafe ancestor'):
                                BoardServer(core, path, run_loop=False)
                            with self.assertRaisesRegex(ValueError, 'unsafe ancestor'):
                                server.boot()
                            create.assert_not_called()
                        self.assertFalse(os.path.exists(path))
                        self.assertIsNone(server._instance._fd)
                        self.assertIsNone(server._state_lock._fd)
                        self.assertIsNone(server._device_lock._fd)
                    finally:
                        parent.chmod(0o700)
                    # The same server can boot after the unsafe parent is fixed.
                    server.boot()
                    server.shutdown()

    def test_no_direct_start_and_all_claims_before_private_loader(self):
        one, two = self.server(), self.server('second')
        with self.assertRaises(BackendError):
            one.core.start()
        with self.assertRaises(RuntimeError):
            one.start()
        # Exercise the existing private loader with a synthetic plugin only.
        plugin_dir = self.root / 'fake-plugin'
        plugin_dir.mkdir(mode=0o700)
        plugin = plugin_dir / 'adapter.py'
        plugin.write_text('from board.backend import FakeBackend\ndef create_backend():\n    return FakeBackend()\n')
        plugin.chmod(0o600)
        calls = []
        def load():
            self.assertFalse(os.path.exists(one.path))
            self.assertIsNotNone(one._instance._fd)
            self.assertIsNotNone(one._state_lock._fd)
            self.assertIsNotNone(one._device_lock._fd)
            fake = load_private_backend(str(plugin), mode='BENCH', enabled=True)
            calls.append(fake)
            return fake
        with patch.object(FakeL2Startup, 'create_backend', side_effect=load):
            one.boot()
            self.addCleanup(one.shutdown)
            self.assertEqual(len(calls), 1)
            with self.assertRaises(ExclusivityError):
                two.boot()
            two.shutdown()
            self.assertEqual(len(calls), 1)
            self.assertFalse(calls[0].closed)
        client = Cli(one.core, client_name=FAKE_BENCH_TEST_CLIENT)
        self.assertEqual(client.arm()['error'], 'E_MODE')
        self.assertEqual(client.drive(epoch=1)['error'], 'E_MODE')
        self.assertEqual(one.core.snapshot()['battery']['state'], 'UNKNOWN')
        self.assertEqual(one.core.snapshot()['battery']['thresholds_provenance'], 'null')
        one.shutdown()
        self.assertTrue(calls[0].closed)
        self.assertTrue(all(duty == ZERO for duty in calls[0].duty_log))
        self.assertEqual(calls[0].head_log, [])
        two.boot()
        two.shutdown()

    def test_initialization_failure_releases_every_claim(self):
        one = self.server()
        with patch.object(FakeL2Startup, 'create_backend', side_effect=BackendError('synthetic init failure')):
            with self.assertRaises(BackendError):
                one.boot()
        self.assertFalse(os.path.exists(one.path))
        replacement = self.server()
        replacement.boot()
        replacement.shutdown()

    def test_missing_or_invalid_first_sample_never_exposes_socket(self):
        for n, bad in enumerate((None, True, -1, 100001, '7400')):
            one = self.server(str(n))
            fake = FakeBackend()
            fake.battery_mv = bad
            with patch.object(FakeL2Startup, 'create_backend', return_value=fake):
                with self.assertRaises(BackendError):
                    one.boot()
            self.assertFalse(os.path.exists(one.path))
            self.assertTrue(fake.closed)
            self.assertTrue(all(duty == ZERO for duty in fake.duty_log))
            replacement = self.server(str(n))
            replacement.boot()
            replacement.shutdown()

    def test_failed_zero_and_persisted_fault_refuse_reboot(self):
        one = self.server()
        fake = FakeBackend()
        fake.fail_next_duty = True
        with patch.object(FakeL2Startup, 'create_backend', return_value=fake):
            with self.assertRaises(BackendError):
                one.boot()
        self.assertTrue(fake.closed)
        self.assertFalse(os.path.exists(one.path))
        replacement = self.server()
        with self.assertRaises(BackendError):
            replacement.boot()
        self.assertFalse(os.path.exists(replacement.path))

    def test_hardlinked_lock_refused_without_truncating_target(self):
        one = self.server()
        target = self.root / 'sentinel'
        target.write_text('preserve')
        target.chmod(0o600)
        os.link(target, self.device / '.synthetic-device.lock')
        with patch.object(FakeL2Startup, 'create_backend') as create:
            with self.assertRaises(ExclusivityError):
                one.boot()
            create.assert_not_called()
        self.assertEqual(target.read_text(), 'preserve')
        (self.device / '.synthetic-device.lock').unlink()
        replacement = self.server()
        replacement.boot()
        replacement.shutdown()

    def test_delayed_read_retains_conservative_age_and_no_classification(self):
        clock = FakeClock()
        one = self.server(clock=clock)
        fake = FakeBackend()
        def delayed():
            clock.t += 2
            return fake.battery_mv
        with patch.object(FakeL2Startup, 'create_backend', return_value=fake), \
                patch.object(fake, 'read_battery_mv', side_effect=delayed):
            one.boot()
            self.addCleanup(one.shutdown)
            snap = one.core.snapshot()['battery']
            self.assertEqual(snap['age_ms'], 2000)
            self.assertEqual(snap['state'], 'UNKNOWN')
            self.assertEqual(snap['thresholds_provenance'], 'null')
        one.shutdown()
