"""Offline L2 fault recovery (#165 option B). L1: temporary directories and a pty stand-in; no hardware."""
import json
import os
import stat
import sys
import time
from unittest.mock import patch

from board import l2_recovery, l2_session
from board.exclusivity import BoardBusy, InstanceLock
from board.test_l2_session import Base


class TestRecovery(Base):
    def latch(self, estop=True, faults=('BACKEND_ZERO_UNCONFIRMED',), marker=True):
        path = self.state / 'latched'
        path.write_text(json.dumps({'estop': estop, 'faults': list(faults)}))
        path.chmod(0o600)
        if marker:
            (self.state / 'l2-open').touch(mode=0o600)

    def draft(self, **over):
        return {**l2_recovery.draft(str(self.state), 'recovery-1', 5, 'record-7', 'link lost at the cutoff'), **over}

    def recover(self, doc, sec=None, **kw):
        kw = {'owner_key_path': str(self.pub), '_key_owner_uid': os.geteuid(), '_pinned_state_dir': str(self.state), **kw}
        return l2_recovery.recover(str(self.sign(doc, sec)), str(self.state), **kw)

    def names(self):
        return sorted(n for n in os.listdir(self.state) if n != '.jarvis-board.lock')

    def assert_untouched(self, text, doc, error=None, **kw):
        before = {n: (self.state / n).read_bytes() for n in self.names()}
        with self.assertRaisesRegex(error or l2_recovery.BackendError, text):
            self.recover(doc, **kw)
        self.assertEqual({n: (self.state / n).read_bytes() for n in self.names()}, before)

    def test_recovery_retires_the_state_and_keeps_the_evidence(self):
        self.latch()
        latch = (self.state / 'latched').read_bytes()
        doc = self.draft()
        with patch.object(l2_session, 'acquire_device', side_effect=AssertionError), \
                patch.object(l2_session, 'ProcessBackend', side_effect=AssertionError):
            digest = self.recover(doc)
        self.assertEqual(self.names(), sorted(['l2-recovered-%s-latched' % digest, 'l2-recovered-%s-l2-open' % digest,
                                               'l2-recovery-used-' + digest]))
        self.assertEqual((self.state / ('l2-recovered-%s-latched' % digest)).read_bytes(), latch)
        self.assertEqual(json.loads((self.state / ('l2-recovery-used-' + digest)).read_text()), doc)
        self.assertEqual(self.device.seen, b'')
        self.latch()                                                           # the very same state again needs a new signature
        self.assert_untouched('already used', doc)

    def test_a_real_lost_session_needs_recovery_and_then_its_own_authorization(self):
        self.write_adapter('    def write_duty(self, duty):\n        raise OSError\n')
        with self.assertRaises(Exception):
            self.server(self.session()).boot()                                 # no confirmed zero: latched and marked open
        self.device.last_close()
        self.write_adapter()
        self.refused('confirmed zero', self.server(self.session(session_id='second')).boot)
        self.device.last_close()
        found = self.draft()
        self.assertTrue(found['open_marker'])
        self.assertIn('BACKEND_ZERO_UNCONFIRMED', found['faults'])
        self.recover(found)
        server = self.server(self.session(session_id='third'))
        server.boot()
        self.assertEqual(server.core.snapshot()['state'], 'DISARMED')
        server.shutdown()
        self.assertEqual(self.device.seen[-2:], b'ZC')

    def test_every_document_deviation_is_refused(self):
        self.latch()
        good = self.draft()
        for over in ({'type': 'jarvis-l2-session'}, {'extra': 1}, {'estop': 1}, {'estop': False}, {'faults': []},
                     {'faults': ['BACKEND_ZERO_UNCONFIRMED', 'OTHER']}, {'faults': ['BACKEND_ZERO_UNCONFIRMED'] * 2},
                     {'faults': 'BACKEND_ZERO_UNCONFIRMED'}, {'faults': [None]}, {'open_marker': False}, {'open_marker': 1},
                     {'latch_sha256': None}, {'latch_sha256': '0' * 64}, {'latch_sha256': 5}, {'history_sha256': '0' * 64},
                     {'unsaved_latch': {'sha256': '0' * 64, 'content': None}}, {'reason': ''}, {'reason': ' '},
                     {'reason': 'a\nb'}, {'reason': 'x' * 201}, {'physical_check': 'todo'}, {'physical_check': ''},
                     {'recovery_id': 'a b'}, {'kernel_boot_id': '00000000-0000-0000-0000-' + '0' * 12},
                     {'expires_boottime_ms': l2_session.boottime_ms() - 1}, {'expires_boottime_ms': True},
                     {'expires_boottime_ms': 1 << 53}):
            with self.subTest(over=over):
                self.assert_untouched('refused', {**good, **over})
        for key in good:
            self.assert_untouched('refused', {k: v for k, v in good.items() if k != key})
        self.assert_untouched('refused', self.document())                      # a session document is never a recovery
        self.refused('unknown or missing', self.load, self.sign(good))         # and a recovery never starts a session
        self.recover(good)

    def test_only_the_pinned_key_and_directory_count(self):
        self.latch()
        pub, sec = self.root / 'other.pub', self.root / 'other.sec'
        self.keygen(pub, sec)
        self.assert_untouched('refused', self.draft(), sec=sec)
        self.assert_untouched('state directory must be', self.draft(), _pinned_state_dir='/var/lib/other')
        doc = self.draft()
        self.state.chmod(0o755)
        self.assert_untouched('private', doc, error=ValueError)
        with self.assertRaisesRegex(ValueError, 'private'):
            self.draft()

    def test_refused_while_a_daemon_holds_the_state(self):
        self.latch()
        lock = InstanceLock(str(self.state / '.jarvis-board.lock'))
        doc = self.draft()
        lock.acquire()
        self.assert_untouched('holds', doc, error=BoardBusy)
        with self.assertRaises(BoardBusy):
            self.draft()                                                       # a live session's marker is not a failure
        lock.release()
        self.recover(doc)

    def test_state_lock_is_the_one_the_daemon_takes(self):
        server = self.server(self.session())
        self.assertEqual(server._state_lock.path, str(self.state / l2_recovery.STATE_LOCK))

    def test_malformed_or_unsafe_state_is_refused(self):
        self.latch()
        good = self.draft()
        path = self.state / 'latched'
        for text in ('', 'x', '[]', '{}', 'null', '[' * 4000, '{"estop": true, "faults": ["BACKEND_ZERO_UNCONFIRMED"]}\n',
                     '{"estop": 1, "faults": []}', '{"estop": true, "faults": ["B", "A"]}', '{"estop": true, "faults": [[]]}',
                     '{"estop": true, "faults": [], "x": 1}'):
            path.write_text(text)
            self.assert_untouched('malformed', good)
            with self.assertRaisesRegex(l2_recovery.BackendError, 'malformed'):
                self.draft()
        path.unlink()
        path.symlink_to(self.adapter)
        self.assert_untouched('unreadable', good)
        path.unlink()
        self.assert_untouched('not the one', good)
        (self.state / 'l2-open').unlink()
        self.assert_untouched('nothing is latched', good)

    def test_state_that_changed_after_signing_is_refused(self):
        self.latch(estop=False)
        doc = self.draft()
        self.latch(estop=True)
        self.assert_untouched('not the one', doc)

    def test_estop_caught_in_an_unfinished_save_is_shown_signed_and_archived(self):
        for text, content in (('{"estop": true, "faults": []}', {'estop': True, 'faults': []}), ('{"est', None), ('', None)):
            for marker in (True, False):
                with self.subTest(text=text, marker=marker):
                    if marker:
                        (self.state / 'l2-open').touch(mode=0o600)
                    blind = self.draft() if marker else None
                    tmp = self.state / 'latched.tmp'
                    tmp.write_text(text)
                    tmp.chmod(0o600)
                    self.refused('confirmed zero|not completely saved', self._boot_refused)
                    if blind:
                        self.assert_untouched('not the one', blind)
                    doc = self.draft()
                    self.assertEqual(doc['unsaved_latch']['content'], content)
                    digest = self.recover(doc)
                    self.assertEqual((self.state / ('l2-recovered-%s-latched.tmp' % digest)).read_text(), text)
                    self.assertFalse(tmp.exists())

    def test_a_spare_signature_cannot_clear_a_later_incident(self):
        self.latch()
        first, spare = self.draft(), self.draft(recovery_id='spare')
        self.recover(first)
        self.latch()                                                           # the next failure leaves identical files
        self.assert_untouched('not the one', spare)
        early = self.draft()
        (self.state / ('l2-used-' + '0' * 64)).touch(mode=0o600)               # another session was started since
        self.assert_untouched('not the one', early)

    def test_unsafe_state_files_are_refused(self):
        self.latch()
        good = self.draft()
        for name in ('latched', 'l2-open'):
            (self.state / name).chmod(0o644)
            self.assert_untouched('not a private', good)
            (self.state / name).chmod(0o600)
            os.link(self.state / name, self.root / 'second-link')
            self.assert_untouched('not a private', good)
            (self.root / 'second-link').unlink()
        self.recover(good)

    def test_saving_a_latch_syncs_the_directory_after_the_rename(self):
        core, log = self.server(self.session()).core, []
        core.estop = True
        fsync, replace = os.fsync, os.replace

        def spy_sync(fd):
            log.append('dir' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file')
            return fsync(fd)
        with patch.object(os, 'fsync', spy_sync), \
                patch.object(os, 'replace', lambda a, b: (log.append('replace'), replace(a, b))[1]):
            core._persist()
        self.assertEqual(log, ['file', 'replace', 'dir'])

    def test_daemon_keeps_a_malformed_latch_file(self):
        path = self.state / 'latched'
        path.write_text('{"estop": tr')
        path.chmod(0o600)
        with self.assertRaises(Exception):
            self._boot_refused()
        self.assertEqual(path.read_text(), '{"estop": tr')

    def test_a_restored_invalid_latch_code_does_not_stop_later_saves(self):
        self.latch(estop=False, faults=['LATCH_STATE_INVALID'], marker=False)  # well formed: an earlier daemon wrote it
        core = self.server(self.session()).core
        core._restore_latches()
        core.estop = True
        core._persist()
        self.assertEqual(self.draft()['estop'], True)

    def test_oversized_state_files_are_refused(self):
        self.latch()
        good = self.draft()
        tmp = self.state / 'latched.tmp'
        tmp.write_bytes(b'x' * 4097)
        tmp.chmod(0o600)
        self.assert_untouched('too large', good)
        with self.assertRaisesRegex(l2_recovery.BackendError, 'too large'):
            self.draft()

    def test_steps_are_durable_and_in_order(self):
        self.latch()
        (self.state / 'latched.tmp').touch(mode=0o600)
        doc, log = self.draft(), []
        fsync, rename = os.fsync, os.rename

        def spy_rename(src, dst):
            log.append(os.path.basename(src))
            return rename(src, dst)
        with patch.object(os, 'fsync', lambda fd: (log.append('sync'), fsync(fd))[1]), patch.object(os, 'rename', spy_rename):
            self.recover(doc)
        self.assertEqual(log, ['sync', 'sync', 'sync', 'latched', 'sync', 'sync', 'latched.tmp', 'sync', 'sync', 'l2-open', 'sync'])

    def test_marker_alone_and_latch_alone(self):
        (self.state / 'l2-open').touch(mode=0o600)
        self.recover(self.draft())
        self.latch(marker=False)
        self.recover(self.draft())
        self.assertFalse({'latched', 'l2-open'} & set(self.names()))

    def test_interruption_at_any_step_still_refuses_the_next_session(self):
        """Fail each durable step in turn: what is left must still refuse a session, and a new document must still recover it."""
        for name in ('fsync', 'rename'):
            for nth in range(1, 9):
                self.latch()
                real, calls = getattr(os, name), []

                def failing(*a, **kw):
                    calls.append(1)
                    if len(calls) == nth:
                        raise OSError('power lost')
                    return real(*a, **kw)
                doc = self.draft()
                with patch.object(os, name, failing):
                    try:
                        self.recover(doc)
                    except OSError:
                        pass
                if len(calls) < nth:
                    break                                                      # every step of this kind has been failed once
                left = set(self.names()) & {'latched', 'l2-open'}
                with self.subTest(step=name, nth=nth):
                    if name == 'rename' or nth < 6:                            # 6: the marker's own rename already happened
                        self.assertIn('l2-open', left)
                        self.refused('confirmed zero|latched|restored', self._boot_refused)
                        self.assertNotEqual(self.names(), [])
                        self.recover(self.draft(recovery_id='retry-%s-%d' % (name, nth)))
                    self.assertFalse(set(self.names()) & {'latched', 'l2-open'})
            self.assertGreater(nth, 2)

    def _boot_refused(self):
        try:
            self.server(self.session(session_id='s-%d' % time.monotonic_ns())).boot()
        finally:
            self.device.last_close()

    def test_command_line(self):
        self.latch()
        common = ['l2_recovery']
        args = ['draft', '--recovery-id', 'r', '--minutes', '5', '--physical-check', 'record-7', '--reason', 'why']
        with patch.object(l2_session, 'STATE_DIR', str(self.state)), patch.object(sys, 'argv', common + args), \
                patch('builtins.print') as out:
            l2_recovery.main()
        self.assertEqual(json.loads(out.call_args[0][0])['faults'], ['BACKEND_ZERO_UNCONFIRMED'])
        with patch.object(sys, 'argv', common + ['apply', str(self.root / 'absent.json')]), self.assertRaises(SystemExit) as ctx:
            l2_recovery.main()                                                 # the pinned directory does not exist here
        self.assertNotIn(ctx.exception.code, (0, None))
        self.assertTrue((self.state / 'latched').exists())
