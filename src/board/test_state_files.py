"""#170: the daemon pins and checks its own state files before opening them. L1: temporary files and a pty stand-in."""
import json
import os
import unittest
from unittest.mock import patch

from board import test_l2_recovery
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


if __name__ == '__main__':
    unittest.main()
