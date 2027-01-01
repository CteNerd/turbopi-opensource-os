"""#170: the daemon pins and checks its own state files before opening them. L1: temporary files and a pty stand-in."""
import io
import json
import os
import stat
import sys
import unittest
from unittest.mock import patch

from board import __main__ as board_main, core as board_core, l2_preflight, l2_session, test_l2_recovery
from board.backend import BackendError, create_or_open_regular
from board.exclusivity import BoardBusy, ExclusivityError, InstanceLock
from board.test_l2_session import Base
from board.test_sim_board import make_core

KINDS = ('before', 'after')


class TestDaemonStateFiles(Base):
    watching = test_l2_recovery.TestRecovery.watching
    special_entries = test_l2_recovery.TestRecovery.special_entries

    def core(self):
        core, _clock = make_core(state_dir=str(self.state))
        return core

    def clear(self):
        for name in os.listdir(self.state):
            (self.state / name).unlink()

    def test_latch_restore_opens_only_a_regular_file(self):
        latch = self.state / 'latched'
        for make in self.special_entries():
            for when in (None,) + KINDS:                                       # None: there all along
                with self.subTest(when=when):
                    core = self.core()                                         # starts (and restores) before the file is planted
                    self.clear()
                    if when is None:
                        make(latch)
                    else:
                        latch.write_text('{"estop": true, "faults": ["A"]}')
                    with patch.object(os, 'fsync'), self.watching(*((latch, make, when) if when else ())) as (_s, special):
                        core.estop, core.faults = False, {}
                        core._restore_latches()
                    self.assertEqual(special, [])
                    if when == 'after':                                        # the pinned original was read
                        self.assertEqual((core.estop, list(core.faults)), (True, ['A']))
                    else:
                        self.assertEqual(list(core.faults), ['LATCH_STATE_INVALID'])

    def test_dangling_link_and_deeply_nested_latch_are_faults_not_a_clean_start(self):
        latch = self.state / 'latched'
        for make in (lambda: latch.symlink_to(self.root / 'absent'), lambda: latch.write_text('[' * 200000)):
            self.clear()
            make()
            core = self.core()
            core.faults = {}
            core._restore_latches()
            self.assertEqual(list(core.faults), ['LATCH_STATE_INVALID'])

    def test_latch_save_writes_only_to_its_own_regular_file(self):
        tmp, other = self.state / 'latched.tmp', self.root / 'precious'
        makes = self.special_entries() + (lambda p: os.symlink(other, p), lambda p: os.link(other, p))
        for make in makes:
            for when in (None,) + KINDS:
                with self.subTest(when=when):
                    self.clear()
                    other.write_text('precious')
                    core = self.core()
                    core.estop = True
                    if when is None:
                        make(tmp)
                    else:
                        tmp.write_text('leftover of an interrupted save, longer than the record that replaces it')
                    with self.watching(*((tmp, make, when) if when else ())) as (_s, special):
                        core._persist_safety_latch()
                    self.assertEqual(special, [])
                    self.assertEqual(other.read_text(), 'precious')
                    self.assertTrue(core.estop)                                # memory keeps the latch whatever the disk does
                    if when is None:
                        self.assertIn('PERSISTENCE_UNCONFIRMED', core.faults)
                        self.assertFalse((self.state / 'latched').exists())
        self.clear()
        tmp.write_text('x' * 500)                                              # an ordinary leftover is reused and truncated
        core = self.core()
        core.estop = True
        core._persist()
        self.assertEqual(json.loads((self.state / 'latched').read_text())['estop'], True)
        self.assertFalse(tmp.exists())

    def test_instance_lock_opens_only_a_regular_file(self):
        path = self.state / 'x.lock'
        for make in self.special_entries():
            for when in (None, 'before'):
                with self.subTest(when=when):
                    self.clear()
                    if when is None:
                        make(path)
                    else:
                        path.touch(mode=0o600)
                    with self.watching(*((path, make, when) if when else ())) as (_s, special), \
                            self.assertRaises(ExclusivityError):
                        InstanceLock(str(path)).acquire()
                    self.assertEqual(special, [])
        self.clear()
        first, second = InstanceLock(str(path)), InstanceLock(str(path))
        first.acquire()                                                        # created
        with self.assertRaises(BoardBusy):
            second.acquire()                                                   # the same file, reopened
        first.release()
        second.acquire()
        second.release()

    def test_l2_keeps_malformed_evidence_and_stays_refused(self):
        """Every kind of malformed record refuses each start, is never changed, and nothing clears it."""
        latch = self.state / 'latched'
        for n, text in enumerate(('', '{"estop": tr', '[]', '{"estop": false, "faults": [], "x": 1}', '[' * 200000)):
            self.clear()
            latch.write_text(text)
            latch.chmod(0o600)
            for attempt in range(2):
                with self.subTest(text=text[:20], attempt=attempt):
                    with self.assertRaises(Exception):
                        self.server(self.session(session_id='s-%d-%d' % (n, attempt))).boot()
                    self.device.last_close()
                    self.assertEqual(latch.read_text(), text)


    def test_malformed_evidence_survives_a_failed_zero(self):
        """The failed zero saves a fault of its own: that save must not replace a latch file nobody could read."""
        latch = self.state / 'latched'
        self.write_adapter('    def write_duty(self, duty):\n        raise OSError("link lost")\n')
        for n, text in enumerate(('{"estop": tr', '[' * 200000)):
            self.clear()
            latch.write_text(text)
            latch.chmod(0o600)
            with self.assertRaises(Exception):
                self.server(self.session(session_id='z-%d' % n)).boot()
            self.device.last_close()
            self.assertEqual(latch.read_text(), text)

    def test_an_unexpected_read_error_also_keeps_the_evidence(self):
        latch = self.state / 'latched'
        latch.write_text('{"estop": true, "faults": []}')
        latch.chmod(0o600)
        core = self.server(self.session()).core
        with patch.object(board_core, 'checked_latches', side_effect=MemoryError), self.assertRaises(MemoryError):
            core._restore_latches()
        core._persist()
        self.assertEqual(latch.read_text(), '{"estop": true, "faults": []}')

    def test_preflight_reports_a_deeply_nested_latch(self):
        latch = self.state / 'latched'
        latch.write_text('[' * 4000)
        latch.chmod(0o600)
        with self.assertRaisesRegex(ValueError, 'malformed'):
            l2_preflight.check_state(str(self.state))

    def test_owner_key_opens_only_a_regular_file(self):
        key = self.state / 'owner.pub'
        for make in self.special_entries():
            for when in KINDS:
                with self.subTest(when=when):
                    self.clear()
                    key.write_text('key text')
                    key.chmod(0o600)
                    with self.watching(key, make, when) as (swaps, special):
                        with self.assertRaises((OSError, BackendError)):       # a key replaced meanwhile is never trusted
                            l2_session._read_owner_key(str(key), os.geteuid())
                    self.assertEqual((swaps, special), ([1], []))


    def test_a_file_that_cannot_be_reopened_is_not_an_absent_one(self):
        latch = self.state / 'latched'
        core = self.core()
        latch.write_text('{"estop": true, "faults": ["A"]}')
        core.faults, real = {}, os.open

        def no_proc(name, *a, **kw):
            if str(name).startswith('/proc/self/fd/'):
                raise FileNotFoundError(2, 'no /proc')
            return real(name, *a, **kw)
        with patch.object(os, 'open', no_proc):
            core._restore_latches()
        self.assertEqual(list(core.faults), ['LATCH_STATE_INVALID'])

    def test_path_replaced_right_after_the_type_check_opens_nothing_else(self):
        path = self.state / 'x'
        for make in self.special_entries():
            self.clear()
            path.write_text('original')
            real_open, real_isreg, swapped = os.open, stat.S_ISREG, []

            def swap(mode):
                if not swapped:
                    swapped.append(1)
                    path.unlink()
                    make(path)
                return real_isreg(mode)
            opened = []

            def spy(name, flags, *a, **kw):
                if swapped and str(name) == str(path):
                    opened.append(flags)                                       # the path is never used again after the check
                    raise OSError('opened the replacement')
                return real_open(name, flags, *a, **kw)
            with patch.object(stat, 'S_ISREG', swap), patch.object(os, 'open', spy):
                with os.fdopen(create_or_open_regular(str(path), os.O_RDWR)) as fh:
                    self.assertEqual(fh.read(), 'original')
            self.assertEqual((swapped, opened), ([1], []))

    def test_simulated_daemon_refuses_the_l2_state_directory(self):
        link = self.root / 'alias'
        link.symlink_to(l2_session.STATE_DIR)
        for path in (l2_session.STATE_DIR, str(link)):
            with patch.object(sys, 'argv', ['board', '--socket', self.sock, '--state-dir', path]), \
                    patch.object(board_main, 'BoardServer', side_effect=AssertionError('started')) as server, patch.object(sys, 'stderr', io.StringIO()) as err, \
                    self.assertRaises(SystemExit):
                board_main.main()
            server.assert_not_called()
            self.assertIn('L2 state directory', err.getvalue())


if __name__ == '__main__':
    unittest.main()
