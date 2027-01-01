"""Physical L2 startup path, exercised at L1: a pty stands in for the device, throwaway keys sign, the adapter is synthetic.

Nothing here opens hardware. It proves ordering, deadlines and refusals, never that a real output is zero (ADR-0005)."""
import fcntl
import hashlib
import json
import os
import pty
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tty
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import r21_guard
from board import l2_read, l2_session, process_backend
from board.backend import ZERO, BackendError
from board.client import BoardClient, BoardLinkError, BoardRejected
from board.contract import L2_ATTEST, response_schema_name, schema_id, store
from board.core import BoardCore
from board.exclusivity import DeviceBusy, acquire_device
from board.l2_session import ENTRY_CONDITIONS, L2Session
from board.process_backend import ProcessBackend
from board.schema_check import validate as check_schema
from board.server import BoardServer
from board.test_sim_board import SockClient
from config import validate

ADAPTER = '''
import os, select, time
from board.backend import BoardBackend
class Adapter(BoardBackend):
    def __init__(self, fd):
        self.fd = fd
    def write_duty(self, duty):
        assert duty == (0.0, 0.0, 0.0, 0.0)
        os.write(self.fd, b'Z')
    def write_head(self, pan, tilt):
        raise NotImplementedError
    def read_battery_mv(self):
        os.write(self.fd, b'R')
        if not select.select([self.fd], [], [], 0.2)[0]:
            return None
        return int(os.read(self.fd, 16))
    def close(self):
        os.write(self.fd, b'C')
%s
def create_backend(fd):
    return Adapter(fd)
'''


def setUpModule():
    # The child must run under the same hardware guard as this process (R21).
    global _env
    _env = patch.object(process_backend, 'CHILD_ENV', r21_guard.subprocess_env(process_backend.CHILD_ENV))
    _env.start()


def tearDownModule():
    _env.stop()


class Device:
    """The far end of a pty: answers battery requests and records every byte the adapter sends."""

    def __init__(self, mv=b'7400'):
        self.master, slave = pty.openpty()
        tty.setraw(slave)
        self.path = os.ttyname(slave)
        os.chmod(self.path, 0o600)
        self._slave, self.mv, self.seen = slave, mv, b''
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while True:
            try:
                data = os.read(self.master, 1)
            except OSError:
                return
            self.seen += data
            if data == b'Q':
                return
            if data == b'R' and self.mv is not None:
                os.write(self.master, self.mv)

    def last_close(self):
        """This rig keeps the slave open, so the kernel never sees the last close that ends TIOCEXCL on a real tty. Model it.
        The flock is untouched, so a surviving adapter process still makes the next acquisition fail."""
        fcntl.ioctl(self._slave, termios.TIOCNXCL)

    def close(self):
        os.write(self._slave, b'Q')
        self.thread.join(2)
        os.close(self._slave)
        os.close(self.master)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.plugin_dir = self.root / 'adapter'
        for d in (self.state, self.plugin_dir):
            d.mkdir(mode=0o700)
        self.sock = str(self.state / 'board.sock')
        self.adapter = self.plugin_dir / 'adapter.py'
        self.write_adapter()
        self.device = Device()
        self.addCleanup(self.device.close)
        self.pub, self.sec = self.root / 'owner.pub', self.root / 'owner.sec'
        self.keygen(self.pub, self.sec)

    def keygen(self, pub, sec):
        subprocess.run(['minisign', '-G', '-W', '-p', str(pub), '-s', str(sec)], check=True, capture_output=True)
        pub.chmod(0o644)

    def write_adapter(self, extra=''):
        self.adapter.write_text(ADAPTER % extra)
        self.adapter.chmod(0o600)

    def document(self, **over):
        doc = {'type': 'jarvis-l2-session', 'level': 'L2', 'mode': 'BENCH', 'telemetry_only': True, 'session_id': 'test-session',
               'kernel_boot_id': l2_session.kernel_boot_id(), 'expires_boottime_ms': l2_session.boottime_ms() + 60000,
               'device_path': self.device.path, 'adapter_sha256': hashlib.sha256(self.adapter.read_bytes()).hexdigest(),
               'io_deadline_ms': 500, 'init_deadline_ms': 5000, 'entry_conditions': {c: 'record-1' for c in ENTRY_CONDITIONS}}
        doc.update(over)
        return doc

    def sign(self, doc, sec=None):
        path = self.root / 'session.json'
        path.write_text((doc if isinstance(doc, str) else json.dumps(doc)) + '\n')
        subprocess.run(['minisign', '-S', '-s', str(sec or self.sec), '-x', str(path) + '.minisig', '-t', 'l2', '-m', str(path)],
                       check=True, capture_output=True)
        return path

    def load(self, path, **kw):
        kw = {'owner_key_path': str(self.pub), '_key_owner_uid': os.geteuid(),
              '_pinned_state_dir': str(self.state), **kw}
        return L2Session.load(str(path), str(path) + '.minisig', str(self.adapter), str(self.state), **kw)

    def session(self, **over):
        return self.load(self.sign(self.document(**over)))

    def server(self, session, **kw):
        core = BoardCore(clock=time.monotonic, l2_session=session, state_dir=str(self.state))
        return BoardServer(core, self.sock, **kw)

    def assert_released(self):
        self.device.last_close()
        os.close(acquire_device(self.device.path))
        self.device.last_close()

    def refused(self, text, fn, *a, **kw):
        with self.assertRaisesRegex(BackendError, text):
            fn(*a, **kw)


class TestAuthorization(Base):
    def test_every_document_deviation_is_refused_even_when_signed(self):
        good = self.document()
        records = good['entry_conditions']
        cases = [dict(good, level='L3'), dict(good, mode='NORMAL'), dict(good, telemetry_only=False), dict(good, telemetry_only=1),
                 dict(good, type='jarvis-release'), dict(good, extra=1), {k: v for k, v in good.items() if k != 'session_id'},
                 dict(good, device_path='relative'), dict(good, device_path='/dev/../x'), dict(good, session_id='a b'),
                 dict(good, io_deadline_ms=0), dict(good, io_deadline_ms=1001), dict(good, io_deadline_ms=True),
                 dict(good, io_deadline_ms=5.0), dict(good, init_deadline_ms=10001), dict(good, expires_boottime_ms='9'),
                 dict(good, expires_boottime_ms=10 ** 400), dict(good, expires_boottime_ms=1 << 53),
                 dict(good, kernel_boot_id='0' * 8 + '-0000-0000-0000-' + '0' * 12), dict(good, adapter_sha256='0' * 64),
                 dict(good, expires_boottime_ms=l2_session.boottime_ms() - 1),
                 dict(good, entry_conditions={k: v for k, v in records.items() if k != 'battery_triage_go'}),
                 dict(good, entry_conditions=dict(records, other='record-1')),
                 dict(good, entry_conditions=dict(records, battery_triage_go='')),
                 dict(good, entry_conditions=dict(records, battery_triage_go='synthetic-1')),
                 dict(good, entry_conditions=dict(records, battery_triage_go=True))]
        for doc in cases:
            with self.subTest(doc=doc):
                self.refused('E_AUTH', self.load, self.sign(doc))
        self.refused('E_AUTH', self.load, self.sign(json.dumps(good)[:-1] + ',"level":"L2"}'))      # duplicate key
        self.assertEqual(self.device.seen, b'')

    def test_signature_and_key_trust(self):
        path = self.sign(self.document())
        self.load(path)
        path.write_text(path.read_text().replace('"io_deadline_ms": 500', '"io_deadline_ms": 501'))
        self.refused('bad signature', self.load, path)
        other = self.root / 'other.sec'
        self.keygen(self.root / 'other.pub', other)
        self.refused('not pinned', self.load, self.sign(self.document(), sec=other))
        path = self.sign(self.document())
        self.refused('E_', self.load, path, _key_owner_uid=0)                          # the daemon user cannot own the trust anchor
        self.refused('unreadable|E_PLUGIN', self.load, path, owner_key_path=l2_session.OWNER_KEY_PATH)
        self.pub.chmod(0o666)
        self.refused('not trusted', self.load, path)
        self.pub.chmod(0o644)
        os.link(self.pub, self.root / 'alias.pub')
        self.refused('not trusted', self.load, path)
        os.unlink(self.root / 'alias.pub')
        os.symlink(self.pub, self.root / 'link.pub')
        self.refused('symlinks', self.load, path, owner_key_path=str(self.root / 'link.pub'))
        with patch.object(l2_session, 'MINISIGN', '/usr/bin/absent-minisign'):
            self.refused('verifier', self.load, path)

    def test_verifier_never_comes_from_the_callers_path(self):
        fake_dir = self.root / 'bin'
        fake_dir.mkdir(mode=0o755)
        fake = fake_dir / 'minisign'
        fake.write_text('#!/bin/sh\nexit 0\n')
        fake.chmod(0o755)
        path = self.sign(self.document())
        path.write_text(path.read_text().replace('test-session', 'never-signed'))
        with patch.dict(os.environ, {'PATH': str(fake_dir) + ':' + os.environ['PATH']}):
            self.refused('bad signature', self.load, path)
            with patch.object(l2_session, 'MINISIGN', str(fake)):              # not root-owned
                self.refused('verifier', self.load, path)

    def test_state_directory_is_pinned(self):
        self.refused('state directory', self.load, self.sign(self.document()), _pinned_state_dir=l2_session.STATE_DIR)
        unit = Path(__file__).resolve().parents[2] / 'system' / 'board' / 'jarvis-board-l2.service.in'
        self.assertIn('--state-dir ' + l2_session.STATE_DIR + ' ', unit.read_text())

    def test_changed_adapter_and_forged_session_are_refused(self):
        path = self.sign(self.document())
        self.write_adapter('# changed after review')
        self.refused('not the reviewed one', self.load, path)
        self.refused('verified authorization', L2Session, {}, '0' * 64, b'', str(self.state))

    def test_core_accepts_no_simulation_inputs_next_to_a_session(self):
        session = self.session()
        for kw in ({'config': validate({})}, {'calibration': {}}, {'grant_key': b'x' * 32}, {'config_error': 'x'},
                   {'state_dir': str(self.root)}):
            with self.assertRaises(ValueError):
                BoardCore(**{'clock': time.monotonic, 'l2_session': session, 'state_dir': str(self.state), **kw})
        with self.assertRaises(ValueError):
            self.server(session, socket_mode=0o660)
        with self.assertRaises(ValueError):
            self.server(session, allowed_uids={os.geteuid(), 12345})

    def test_draft_tool_output_is_accepted_once_signed(self):
        argv = ['l2_session', '--session-id', 'drafted', '--adapter', str(self.adapter), '--device', self.device.path, '--minutes', '5',
                '--io-deadline-ms', '200', '--init-deadline-ms', '3000']
        records = [x for c in ENTRY_CONDITIONS for x in ('--record', c + '=record-2')]
        with patch.object(sys, 'argv', argv + records), patch('builtins.print') as out:
            l2_session.main()
        self.assertEqual(self.load(self.sign(out.call_args.args[0])).doc['session_id'], 'drafted')
        with patch.object(sys, 'argv', argv + records[2:]), self.assertRaises(SystemExit):
            l2_session.main()


class TestSessionLifecycle(Base):
    def test_attested_read_only_session_end_to_end(self):
        session = self.session()
        server = self.server(session)
        server.boot()
        self.addCleanup(server.stop)
        with self.assertRaises(DeviceBusy):                                    # exclusive: nobody else can claim the device
            acquire_device(self.device.path)
        rows = list(l2_read.observe(self.sock, session.digest, count=3, period_s=0.05, max_age_ms=2000))
        self.assertEqual([r['mv_raw'] for r in rows], [7400] * 3)
        self.assertTrue(all(r['duty'] == list(ZERO) and r['state'] == 'DISARMED' for r in rows))
        with self.assertRaisesRegex(l2_read.Abort, 'attest'):
            list(l2_read.observe(self.sock, '0' * 64, count=1, period_s=0, max_age_ms=2000))
        snap = server.core.snapshot()
        self.assertEqual((snap['config_hash'], snap['calibration_hash']), ('0' * 64, '0' * 64))      # nothing synthetic is presented
        server.shutdown()
        time.sleep(0.05)
        self.assertEqual(set(self.device.seen), set(b'ZRC'))
        self.assertEqual(self.device.seen[:1], b'Z')                           # zero is the first thing the device ever hears
        self.assertEqual(self.device.seen[-2:], b'ZC')
        self.assertFalse(os.path.exists(self.sock))
        self.assert_released()

    def test_wire_refuses_everything_but_an_attested_telemetry_session(self):
        server = self.server(self.session())
        server.boot()
        self.addCleanup(server.stop)
        hello = {'v': 1, 'seq': 1, 'op': 'hello', 'client': 'c', 'proto': [1]}
        for extra in ({}, {'role': 'telemetry'}, {'attest': L2_ATTEST}, {'attest': L2_ATTEST, 'role': 'control'}):
            c = SockClient(self.sock)
            c.send({**hello, **extra})
            self.assertEqual(c.recv()['error']['code'], 'E_MODE', extra)
            c.close()
        client = BoardClient(self.sock, b'k' * 32, allow_unchecked=True)       # the API's client cannot attach at all
        with self.assertRaises((BoardRejected, BoardLinkError)):
            client.get_state()
        c = SockClient(self.sock)
        self.addCleanup(c.close)
        c.send({**hello, 'attest': L2_ATTEST, 'role': 'telemetry'})
        reply = c.recv()
        self.assertEqual(check_schema(store(), schema_id('responses', response_schema_name('hello', True)), reply), [])
        sid = reply['result']['sid']
        zeros = self.device.seen.count(b'Z')
        c.send({'v': 1, 'sid': sid, 'seq': 1, 'op': 'stop', 'arm_epoch': 1})   # P32: stop stays available and commands zero
        self.assertTrue(c.recv()['ok'])
        time.sleep(0.05)
        self.assertGreater(self.device.seen.count(b'Z'), zeros)
        for n, op in enumerate(({'op': 'drive', 'arm_epoch': 1, 'vx': 0, 'vy': 0, 'wz': 0, 'lease_ms': 100, 'source': 'operator'},
                                {'op': 'head', 'arm_epoch': 1, 'pan_deg': 0, 'tilt_deg': 0, 'duration_ms': 100},
                                {'op': 'set_mode', 'mode': 'BENCH'}, {'op': 'indicator', 'pattern': 'off'}), 2):
            c.send({'v': 1, 'sid': sid, 'seq': n, **op})
            self.assertEqual(c.recv()['error']['code'], 'E_SESSION', op)        # refused by policy, not by the schema
        c.send({'v': 1, 'sid': sid, 'seq': 9, 'op': 'estop', 'source': 'operator'})
        self.assertTrue(c.recv()['ok'])
        with self.assertRaisesRegex(l2_read.Abort, 'ESTOP'):
            list(l2_read.observe(self.sock, server.core.l2_startup.digest, count=1, period_s=0, max_age_ms=2000))

    def test_sim_board_refuses_to_attest(self):
        core = BoardCore(clock=time.monotonic, config=validate({}))
        core.start()
        out = core.handle({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'c', 'proto': [1], 'role': 'telemetry', 'attest': L2_ATTEST})
        self.assertEqual(out['error'], 'E_MODE')

    def test_authorization_is_single_use_even_after_a_failed_start(self):
        path = self.sign(self.document())
        self.device.mv = None                                                  # no first sample: never exposed
        server = self.server(self.load(path))
        self.refused('prerequisites', server.boot)
        self.assertFalse(os.path.exists(self.sock))
        self.assertEqual(self.device.seen[-2:], b'ZC')
        self.device.mv = b'7400'
        self.device.last_close()
        before = self.device.seen
        self.refused('already used', self.server(self.load(path)).boot)
        self.device.last_close()
        self.assertEqual(self.device.seen, before)                             # refused before any adapter I/O
        fresh = self.server(self.session(session_id='second'))
        fresh.boot()
        fresh.shutdown()

    def test_busy_device_does_not_consume_or_start_the_adapter(self):
        fd = acquire_device(self.device.path)
        path = self.sign(self.document())
        with patch.object(ProcessBackend, '__init__') as init, self.assertRaises(DeviceBusy):
            self.server(self.load(path)).boot()
        init.assert_not_called()
        os.close(fd)
        self.device.last_close()
        server = self.server(self.load(path))
        server.boot()
        server.shutdown()

    def test_expiry_and_reboot_are_rechecked_at_boot_and_hello(self):
        server = self.server(self.session())
        with patch.object(l2_session, 'kernel_boot_id', return_value='other'):
            self.refused('another boot', server.boot)
        self.assertEqual(self.device.seen, b'')
        server.boot()
        self.addCleanup(server.stop)
        with patch.object(l2_session, 'boottime_ms', return_value=1 << 60), self.assertRaisesRegex(l2_read.Abort, 'E_MODE'):
            list(l2_read.observe(self.sock, server.core.l2_startup.digest, count=1, period_s=0, max_age_ms=2000))

    def test_expiry_during_initialization_is_bounded_by_the_session(self):
        self.write_adapter('time.sleep(60)')
        server = self.server(self.session(expires_boottime_ms=l2_session.boottime_ms() + 1000))
        started = time.monotonic()
        self.refused('deadline', server.boot)                                  # init deadline alone would allow 5 s
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(os.path.exists(self.sock))

    def test_expiry_after_zero_or_first_read_never_exposes_a_socket(self):
        real = l2_session.boottime_ms
        for n, trigger in enumerate((b'Z', b'R')):
            with self.subTest(trigger=trigger):
                server = self.server(self.session(session_id='s%d' % n))
                self.device.seen = b''

                def clock(trigger=trigger):
                    time.sleep(0.02)                                           # let the rig record what was just sent
                    return 1 << 60 if trigger in self.device.seen else real()
                with patch.object(l2_session, 'boottime_ms', side_effect=clock):
                    self.refused('expired', server.boot)
                time.sleep(0.05)
                self.assertEqual(self.device.seen, b'ZZC' if trigger == b'Z' else b'ZRZC')
                self.assertFalse(os.path.exists(self.sock))
                self.device.last_close()

    def test_failed_initialization_latches_unconfirmed_zero(self):
        (self.state / 'latched').write_text('{"estop": true, "faults": ["LINK_LOST"]}')
        self.write_adapter('raise OSError')
        self.refused('initialization failed', self.server(self.session()).boot)
        self.assertEqual(json.loads((self.state / 'latched').read_text()),
                         {'estop': True, 'faults': ['BACKEND_ZERO_UNCONFIRMED', 'LINK_LOST']})
        self.device.last_close()
        (self.state / 'latched').write_text('{"estop": false, "faults": ["BACKEND_ZERO_UNCONFIRMED"]}')
        self.write_adapter()
        self.refused('confirmed zero', self.server(self.session(session_id='next')).boot)
        (self.state / 'l2-open').unlink()                                      # the latch refuses on its own as well
        self.refused('prerequisites', self.server(self.session(session_id='next')).boot)

    def test_crashed_daemon_leaves_a_durable_refusal(self):
        server = self.server(self.session())
        server.boot()
        self.assertTrue((self.state / 'l2-open').exists())
        server.core._backend._abandon()                                        # the adapter dies, and nothing can confirm zero
        with self.assertRaises(RuntimeError):
            server.shutdown()
        (self.state / 'latched').unlink(missing_ok=True)                       # as if the daemon died before persisting a fault
        self.device.last_close()
        seen = self.device.seen
        self.refused('confirmed zero', self.server(self.session(session_id='next')).boot)
        self.assertEqual(self.device.seen, seen)                               # refused before any adapter runs

    def test_estop_that_could_not_be_saved_keeps_the_marker(self):
        server = self.server(self.session())
        server.boot()
        c = SockClient(self.sock)
        self.addCleanup(c.close)
        c.send({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'c', 'proto': [1], 'role': 'telemetry', 'attest': L2_ATTEST})
        sid = c.recv()['result']['sid']
        with patch.object(server.core, '_persist', side_effect=OSError):
            c.send({'v': 1, 'sid': sid, 'seq': 2, 'op': 'estop', 'source': 'operator'})
            self.assertEqual(c.recv()['error']['code'], 'E_FAULT')
            with self.assertRaises(OSError):
                server.shutdown()
        self.assertEqual(self.device.seen[-2:], b'ZC')                         # zero and close were confirmed all the same
        self.assertTrue((self.state / 'l2-open').exists())
        self.assertFalse((self.state / 'latched').exists())
        self.device.last_close()
        self.refused('confirmed zero', self.server(self.session(session_id='next')).boot)

    def test_estop_saved_late_at_shutdown_replaces_the_marker(self):
        server = self.server(self.session())
        server.boot()
        with patch.object(server.core, '_persist', side_effect=OSError):
            server.core._latch_estop('operator')
        server.shutdown()
        self.assertTrue(json.loads((self.state / 'latched').read_text())['estop'])
        self.assertFalse((self.state / 'l2-open').exists())

    def test_confirmed_shutdown_clears_the_open_marker(self):
        server = self.server(self.session())
        server.boot()
        server.shutdown()
        self.assertFalse((self.state / 'l2-open').exists())

    def test_age_counts_time_suspended(self):
        self.write_adapter('''
    def read_battery_mv(self):
        self.n = getattr(self, 'n', 0) + 1
        return 7400 if self.n == 1 else None
''')
        session = self.session()
        server = self.server(session, run_loop=False)
        server.boot()
        self.addCleanup(server.stop)
        real = time.clock_gettime(time.CLOCK_BOOTTIME)
        with patch.object(l2_session, 'boottime_s', return_value=real + 30):   # resumed 30 s later; CLOCK_MONOTONIC would not move
            self.assertGreater(server.core.snapshot()['battery']['age_ms'], 29000)

    def test_age_includes_the_time_spent_in_a_blocking_read(self):
        self.write_adapter('''
    def read_battery_mv(self):
        self.n = getattr(self, 'n', 0) + 1
        if self.n > 1:
            time.sleep(0.4)
            return None
        return 7400
''')
        session = self.session()
        server = self.server(session, run_loop=False)
        server.boot()
        self.addCleanup(server.stop)
        c = SockClient(self.sock)
        self.addCleanup(c.close)
        c.send({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'c', 'proto': [1], 'role': 'telemetry', 'attest': L2_ATTEST})
        c.send({'v': 1, 'sid': c.recv()['result']['sid'], 'seq': 2, 'op': 'get_state'})
        # hello's read makes the sample about 400 ms old, get_state's read about 800. Ignoring the second reports about 400.
        self.assertGreater(c.recv()['result']['snapshot']['battery']['age_ms'], 600)

    def test_recorder_stops_at_the_signed_expiry(self):
        session = self.session()
        server = self.server(session)
        server.boot()
        self.addCleanup(server.stop)
        real, offset = l2_read.boottime_s, [0]
        rows = l2_read.observe(self.sock, session.digest, count=5, period_s=0, max_age_ms=10 ** 9)
        with patch.object(l2_read, 'boottime_s', lambda: real() + offset[0]):
            next(rows)
            offset[0] = 30                                                     # the document allows 60 s
            next(rows)
            offset[0] = 61                                                     # the daemon still answers from its last sample
            with self.assertRaisesRegex(l2_read.Abort, 'has ended'):
                next(rows)

    def test_recorder_end_allows_for_the_rounded_attestation(self):
        session = self.session()
        server = self.server(session)
        server.boot()
        self.addCleanup(server.stop)
        now = [1000.0]
        real = l2_read._Link.request

        def attest(link, op, **kw):
            reply = real(link, op, **kw)
            if op == 'hello':
                reply['attestation']['expires_in_ms'] = 60000                  # floored: the true end may be 1 ms earlier
            return reply
        with patch.object(l2_read, 'boottime_s', lambda: now[0]), patch.object(l2_read._Link, 'request', attest):
            rows = l2_read.observe(self.sock, session.digest, count=2, period_s=0, max_age_ms=10 ** 9)
            next(rows)
            now[0] = 1059.9995
            with self.assertRaisesRegex(l2_read.Abort, 'has ended'):
                next(rows)

    def test_recorder_counts_reply_delay_as_sample_age(self):
        session = self.session()
        server = self.server(session)
        server.boot()
        self.addCleanup(server.stop)
        real = l2_read._Link.request

        def delayed(link, op, **fields):
            reply = real(link, op, **fields)
            if op == 'get_state':
                time.sleep(0.5)
            return reply
        with patch.object(l2_read._Link, 'request', delayed):
            with self.assertRaisesRegex(l2_read.Abort, 'stale'):
                list(l2_read.observe(self.sock, session.digest, count=1, period_s=0, max_age_ms=400))
            row, = l2_read.observe(self.sock, session.digest, count=1, period_s=0, max_age_ms=3000)
        self.assertGreaterEqual(row['age_ms'], 500)

    def test_no_read_starts_unless_it_can_finish_before_expiry(self):
        session = self.session()                                               # io deadline 500 ms
        server = self.server(session, run_loop=False)
        server.boot()
        for remaining in (499, 1, 0):
            reads = self.device.seen.count(b'R')
            with patch.object(L2Session, 'remaining_ms', return_value=remaining):
                time.sleep(0.01)
                server.core.tick()
            time.sleep(0.05)
            self.assertEqual(self.device.seen.count(b'R'), reads, remaining)
        with patch.object(L2Session, 'remaining_ms', return_value=500):
            server.core.tick()
        time.sleep(0.05)
        self.assertEqual(self.device.seen.count(b'R'), reads + 1)
        with patch.object(L2Session, 'remaining_ms', return_value=0):
            server.shutdown()                                                  # zero and close stay available after expiry
        time.sleep(0.05)
        self.assertEqual(self.device.seen[-2:], b'ZC')
        self.assertEqual(server.core.fault_codes(), [])

    def test_daemon_zeroes_and_closes_even_if_its_wait_fails(self):
        from board import __main__ as entry
        args = Mock(l2_authorization='x', l2_adapter='y', state_dir=str(self.state), socket=self.sock)
        session = self.session()
        with patch.object(L2Session, 'load', return_value=session), patch.object(entry, 'stop_event') as stop:
            stop.return_value.wait.side_effect = OverflowError
            with self.assertRaises(OverflowError):
                entry.run_l2(args)
        time.sleep(0.05)
        self.assertEqual(self.device.seen[-2:], b'ZC')
        self.assertFalse(os.path.exists(self.sock))

    def test_device_open_cannot_block_and_returns_a_blocking_descriptor(self):
        flags = []
        real = os.open

        def spy(path, flag, *a, **kw):
            if path == self.device.path:
                flags.append(flag)
            return real(path, flag, *a, **kw)
        with patch.object(os, 'open', spy):
            fd = acquire_device(self.device.path)
        self.addCleanup(os.close, fd)
        self.assertTrue(flags and all(f & os.O_NONBLOCK for f in flags))
        self.assertTrue(os.get_blocking(fd))

    def test_daemon_entry_point_ends_at_the_time_limit_and_zeroes(self):
        from board import __main__ as entry
        path = self.sign(self.document(expires_boottime_ms=l2_session.boottime_ms() + 2500))
        real = L2Session.load
        load = lambda *a: real(*a, owner_key_path=str(self.pub), _key_owner_uid=os.geteuid(),     # noqa: E731
                                _pinned_state_dir=str(self.state))
        argv = ['board', '--socket', self.sock, '--state-dir', str(self.state), '--l2-authorization', str(path),
                '--l2-adapter', str(self.adapter)]
        for extra in (['--telemetry-only'], ['--allow-user', 'root'], ['--socket-mode', '0660'], ['--grant-key-file', 'x']):
            with patch.object(sys, 'argv', argv + extra), patch('sys.stderr'), self.assertRaises(SystemExit):
                entry.main()
        old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        try:
            with patch.object(sys, 'argv', argv), self.assertRaisesRegex(SystemExit, 'refuses to start'):
                entry.main()                                                   # no owner key is installed
            with patch.object(sys, 'argv', argv), patch.object(L2Session, 'load', side_effect=load):
                started = time.monotonic()
                entry.main()
                self.assertLess(time.monotonic() - started, 5)
        finally:
            for s, h in old.items():
                signal.signal(s, h)
        time.sleep(0.05)
        self.assertEqual(self.device.seen[-2:], b'ZC')
        self.assertFalse(os.path.exists(self.sock))


class TestBoundedIo(Base):
    HANG = '''
    def read_battery_mv(self):
        self.n = getattr(self, 'n', 0) + 1
        if self.n > 1:
            time.sleep(60)
        return 7400
'''

    def backend(self, extra='', source=None, io=300, init=5000):
        fd = acquire_device(self.device.path)
        self.addCleanup(os.close, fd)
        return ProcessBackend(source if source is not None else (ADAPTER % extra).encode(), fd, io_deadline_ms=io, init_deadline_ms=init)

    def test_parent_refuses_motion_before_it_reaches_the_adapter(self):
        b = self.backend()
        self.refused('E_TELEMETRY_ONLY', b.write_duty, (0.1, 0, 0, 0))
        self.refused('E_TELEMETRY_ONLY', b.write_head, 0, 0)
        b.write_duty(ZERO)
        b.close()
        b.close()
        self.assertEqual(b._proc.returncode, 0)
        self.refused('gone', b.write_duty, ZERO)
        time.sleep(0.05)
        self.assertEqual(self.device.seen, b'ZC')

    def test_every_stuck_or_dead_operation_is_bounded_and_terminal(self):
        for extra in ('    def read_battery_mv(self):\n        time.sleep(60)\n',
                      '    def read_battery_mv(self):\n        os._exit(9)\n',
                      '    def read_battery_mv(self):\n        return 10 ** 600\n'):
            with self.subTest(extra=extra):
                fd = acquire_device(self.device.path)
                b = ProcessBackend((ADAPTER % extra).encode(), fd, io_deadline_ms=300, init_deadline_ms=5000)
                started = time.monotonic()
                self.refused('E_BACKEND', b.read_battery_mv)
                self.assertLess(time.monotonic() - started, 1.5)
                self.assertTrue(b.lost)
                self.assertIsNotNone(b._proc.returncode)
                started = time.monotonic()
                self.refused('gone', b.write_duty, ZERO)
                self.assertLess(time.monotonic() - started, 0.1)
                b.close()
                os.close(fd)
                self.assert_released()

    def test_adapter_errors_are_reported_without_their_text(self):
        b = self.backend('    def read_battery_mv(self):\n        raise OSError("private detail")\n')
        with self.assertRaises(BackendError) as ctx:
            b.read_battery_mv()
        self.assertIn('OSError', str(ctx.exception))
        self.assertNotIn('private', str(ctx.exception))
        self.assertFalse(b.lost)                                               # a reported error is not a lost process
        b.write_duty(ZERO)
        b.close()

    def test_bad_initialization_is_bounded_and_leaves_no_process(self):
        for source in (b'syntax error(', b'def create_backend(fd):\n    return 1\n', b'x = 1\n',
                       b'import time\ndef create_backend(fd):\n    time.sleep(60)\n'):
            started = time.monotonic()
            fd = acquire_device(self.device.path)
            self.refused('E_BACKEND', ProcessBackend, source, fd, io_deadline_ms=200, init_deadline_ms=1500)
            self.assertLess(time.monotonic() - started, 4)
            os.close(fd)
            self.assert_released()                                             # the killed child holds nothing

    def test_deadlines_are_mandatory(self):
        for io, init in ((0, 1), (None, 1), (1, True), (1.5, 1)):
            self.refused('deadlines', ProcessBackend, b'', 0, io_deadline_ms=io, init_deadline_ms=init)

    def test_daemon_death_makes_the_adapter_zero_close_and_exit(self):
        b = self.backend()
        b._sock.close()
        self.assertEqual(b._proc.wait(3), 0)
        time.sleep(0.05)
        self.assertEqual(self.device.seen, b'ZC')
        b.lost = True
        stuck = ProcessBackend((ADAPTER % '    def write_duty(self, duty):\n        time.sleep(60)\n').encode(),
                               self._dup(), io_deadline_ms=200, init_deadline_ms=5000)
        stuck._sock.close()
        self.assertEqual(stuck._proc.wait(3), 4)                               # stuck orphan: released anyway

    def test_daemon_death_during_a_read_still_zeroes_and_closes(self):
        b = self.backend('    def read_battery_mv(self):\n        time.sleep(0.15)\n        return 7400\n')
        b._sock.send(json.dumps({'id': 1, 'op': 'read'}).encode())
        time.sleep(0.05)
        b._sock.close()                                                        # the reply now has nowhere to go
        self.assertEqual(b._proc.wait(3), 0)
        time.sleep(0.05)
        self.assertEqual(self.device.seen, b'ZC')

    def test_expiry_is_enforced_by_the_backend_itself(self):
        fd = acquire_device(self.device.path)
        self.addCleanup(os.close, fd)
        b = ProcessBackend((ADAPTER % '').encode(), fd, io_deadline_ms=300, init_deadline_ms=5000, expires_s=process_backend._now() + 60)
        self.assertEqual(b.read_battery_mv(), 7400)
        real = process_backend._now
        with patch.object(process_backend, '_now', lambda: real() + 59.8):     # suspended after the caller's own check
            self.refused('authorization ends', b.read_battery_mv)
            self.assertFalse(b.lost)
            b.write_duty(ZERO)                                                 # zero and close are never cut off
            b.close()
        time.sleep(0.05)
        self.assertEqual(self.device.seen, b'RZC')

    def test_orphan_cleanup_gives_each_operation_its_own_deadline(self):
        b = self.backend('''
    def read_battery_mv(self):
        time.sleep(0.25)
        return 7400
    def write_duty(self, duty):
        time.sleep(0.2)
        os.write(self.fd, b'Z')
    def close(self):
        time.sleep(0.2)
        os.write(self.fd, b'C')
''')                                                                    # every operation is within the 300 ms deadline
        b._sock.send(json.dumps({'id': 1, 'op': 'read'}).encode())
        b._sock.close()
        self.assertEqual(b._proc.wait(3), 0)
        time.sleep(0.05)
        self.assertEqual(self.device.seen, b'ZC')

    def test_no_adapter_code_runs_after_expiry(self):
        fd = acquire_device(self.device.path)
        self.addCleanup(os.close, fd)
        source = b'import os, sys\nos.write(int(sys.argv[2]), b"X")\n' + (ADAPTER % '').encode()
        kw = {'io_deadline_ms': 300, 'init_deadline_ms': 5000}
        real = process_backend._now
        with patch.object(process_backend.subprocess, 'Popen') as popen:       # expired during the disk work before launch
            self.refused('ended before', ProcessBackend, source, fd, expires_s=real() - 1, **kw)
        popen.assert_not_called()
        with patch.object(process_backend, '_now', lambda: real() - 10):       # launched in time, scheduled too late
            self.refused('Expired', ProcessBackend, source, fd, expires_s=real() - 1, **kw)
        time.sleep(0.05)
        self.assertEqual(self.device.seen, b'')
        ProcessBackend(source, fd, expires_s=real() + 60, **kw).close()        # the probe itself works
        time.sleep(0.05)
        self.assertEqual(self.device.seen, b'XC')

    def test_suspend_counts_against_a_pending_deadline(self):
        real = process_backend._now
        for delay in (0.4, 0.0):                                               # still pending at resume; reply already waiting
            with self.subTest(delay=delay):
                fd = acquire_device(self.device.path)
                b = ProcessBackend((ADAPTER % ('    def read_battery_mv(self):\n        time.sleep(%s)\n        return 7400\n' % delay)).encode(),
                                   fd, io_deadline_ms=900, init_deadline_ms=5000)
                calls = []

                def resumed():
                    calls.append(1)
                    return real() + (30 if len(calls) > 2 else 0)              # the machine sleeps 30 s during the first wait
                started = time.monotonic()
                with patch.object(process_backend, '_now', resumed):
                    self.refused('deadline', b.read_battery_mv)
                self.assertLess(time.monotonic() - started, 0.35)              # killed at once, not after the remaining 900 ms
                self.assertTrue(b.lost)
                os.close(fd)
                self.assert_released()

    def _dup(self):
        fd = os.open(os.devnull, os.O_RDWR)
        self.addCleanup(os.close, fd)
        return fd

    def test_signals_to_the_adapter_do_not_preempt_the_daemons_zero(self):
        b = self.backend()
        os.kill(b._proc.pid, signal.SIGTERM)
        os.kill(b._proc.pid, signal.SIGINT)
        b.write_duty(ZERO)
        b.close()
        self.assertEqual(b._proc.returncode, 0)

    def test_hung_adapter_latches_a_persisted_fault_and_estop_stays_responsive(self):
        self.write_adapter(self.HANG)
        session = self.session(io_deadline_ms=300)
        server = self.server(session)
        server.boot()
        c = SockClient(self.sock)
        self.addCleanup(c.close)
        c.send({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'c', 'proto': [1], 'role': 'telemetry', 'attest': L2_ATTEST})
        sid = c.recv()['result']['sid']
        started = time.monotonic()
        c.send({'v': 1, 'sid': sid, 'seq': 2, 'op': 'estop', 'source': 'operator'})
        reply = c.recv()
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(reply['error']['code'], 'E_FAULT')                    # never acknowledges an unconfirmed zero
        self.assertTrue(server.core.estop)
        self.assertIn('BACKEND_ZERO_UNCONFIRMED', server.core.fault_codes())
        with self.assertRaisesRegex(l2_read.Abort, 'BACKEND_ZERO_UNCONFIRMED'):
            list(l2_read.observe(self.sock, session.digest, count=1, period_s=0, max_age_ms=2000))
        with self.assertRaises(Exception):
            server.shutdown()                                                  # reports failure, still releases everything
        self.assertIn('BACKEND_ZERO_UNCONFIRMED', json.loads((self.state / 'latched').read_text())['faults'])
        self.assert_released()
        self.write_adapter()
        self.refused('confirmed zero', self.server(self.session(session_id='next')).boot)    # a new signature does not clear it

    def test_lost_adapter_faults_without_any_client_request(self):
        self.write_adapter(self.HANG)
        server = self.server(self.session(io_deadline_ms=200))
        server.boot()
        end = time.monotonic() + 3
        while not server.core.fault_codes() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(server.core.state, 'FAULT')
        with self.assertRaises(Exception):
            server.shutdown()


if __name__ == '__main__':
    unittest.main()
