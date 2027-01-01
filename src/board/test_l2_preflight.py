"""L2 preflight: metadata checks only, against a pty stand-in. L1; no hardware."""
import os
import stat
import sys
from unittest.mock import patch

from board import l2_preflight, l2_session
from board.exclusivity import acquire_device
from board.test_l2_session import Base


class TestPreflight(Base):
    def setUp(self):
        super().setUp()

    def report(self, doc=None, **kw):
        kw = {'state_dir': str(self.state), 'owner_key_path': str(self.pub), '_key_owner_uid': os.geteuid(), **kw}
        rows = l2_preflight.report(str(self.adapter), kw.pop('device', self.device.path), doc, **kw)
        return {name: (status, detail) for name, status, detail in rows}

    def test_ready_target_passes_without_opening_the_device_or_running_the_adapter(self):
        self.write_adapter('raise SystemExit("adapter code must not run")')
        doc = str(self.sign(self.document()))
        real, real_open, opened = os.open, open, []

        def spy(path, *a, **kw):
            opened.append(path)
            return real(path, *a, **kw)

        def spy_open(path, *a, **kw):
            opened.append(path)
            return real_open(path, *a, **kw)
        before = sorted(os.listdir(self.state))
        with patch.object(os, 'open', spy), patch('builtins.open', spy_open):
            out = self.report(doc)
        holders = out.pop('device holders')                                    # the rig itself holds the pty open
        self.assertIn(holders[0], ('FAIL', 'OWNER'))
        self.assertEqual({s for s, _d in out.values()}, {'PASS'}, out)
        self.assertIn(l2_preflight.TTY_DRIVERS, opened)                        # the spy does see plain open()
        self.assertNotIn(self.device.path, opened)
        self.assertEqual(self.device.seen, b'')
        self.assertEqual(sorted(os.listdir(self.state)), before)               # the authorization was not used up
        (self.state / ('l2-used-' + l2_session.hashlib.sha256(open(doc, 'rb').read()).hexdigest())).touch()
        self.assertEqual(self.report(doc)['authorization'], ('FAIL', 'already used'))

    def test_authorization_must_match_the_node_and_leave_time_to_start(self):
        doc = str(self.sign(self.document()))
        self.assertIn('different device', self.report(doc, device='/dev/null')['authorization'][1])
        doc = str(self.sign(self.document(expires_boottime_ms=l2_session.boottime_ms() + 900, init_deadline_ms=5000)))
        self.assertIn('too little time', self.report(doc)['authorization'][1])

    def test_adapter_entry_point_is_checked_from_source(self):
        for source, ok in (('def create_backend(fd): pass', True), ('def create_backend(fd, x=1): pass', True),
                           ('def create_backend(*a): pass', True), ('def create_backend(): pass', False),
                           ('def create_backend(a, b): pass', False), ('def create_backend(fd, *, k): pass', False),
                           ('x = 1', False), ('def create_backend(f): pass\nreturn', False),
                           ('def create_backend(f, f): pass', False), ('x = ' + '(' * 5000 + ')' * 5000, False), ('def (', False), ('def create_backend(f): pass\n' * 2, False)):
            self.adapter.write_text(source)
            self.assertEqual(self.report()['adapter'][0], 'PASS' if ok else 'FAIL', source)
        self.adapter.chmod(0o644)
        self.assertEqual(self.report()['adapter'][0], 'FAIL')

    def test_earlier_faults_and_unsafe_state_are_reported(self):
        latch = self.state / 'latched'
        for text, ok in (('{"estop": false, "faults": []}', True), ('{"estop": true, "faults": []}', False),
                         ('{"estop": false, "faults": ["X"]}', False), ('{"estop": false, "faults": [], "x": 1}', False), ('{}', False), ('[]', False), ('nonsense', False)):
            latch.write_text(text)
            self.assertEqual(self.report()['state directory'][0], 'PASS' if ok else 'FAIL', text)
        latch.unlink()
        for name, why in (('l2-open', 'confirmed zero'), ('latched.tmp', 'not completely saved'),
                          ('l2-recovery-pending', 'not confirmed complete')):
            (self.state / name).touch()
            status, detail = self.report()['state directory']
            self.assertEqual(status, 'FAIL')
            self.assertIn(why, detail)
            (self.state / name).unlink()
        self.state.chmod(0o755)
        self.assertEqual(self.report()['state directory'][0], 'FAIL')

    def test_inputs_that_are_not_regular_files_are_never_opened(self):
        doc = self.sign(self.document())
        sig = self.root / 'session.json.minisig'
        latch = self.state / 'latched'
        good = {p: p.read_bytes() for p in (doc, sig)}
        real, opened = os.open, []

        def spy(path, flags, *a, **kw):
            if not flags & os.O_PATH:                                          # pinning opens nothing
                opened.append(str(path))
            return real(path, flags, *a, **kw)
        for path, row in ((latch, 'state directory'), (doc, 'authorization'), (sig, 'authorization')):
            for make in (lambda p: os.mkfifo(p, 0o600), lambda p: os.symlink(self.device.path, p)):
                with self.subTest(path=path.name):
                    path.unlink(missing_ok=True)
                    make(path)
                    opened.clear()
                    with patch.object(os, 'open', spy):
                        self.assertEqual(self.report(str(doc))[row][0], 'FAIL')    # and it returned: no FIFO hang
                    self.assertFalse({str(path), self.device.path} & set(opened))
                    path.unlink()
            if path in good:
                path.write_bytes(good[path])

    def test_a_path_that_changes_during_validation_opens_nothing_else(self):
        """Swap each input for a FIFO or a link to the device just before and just after it is first opened."""
        doc = self.sign(self.document())
        latch = self.state / 'latched'
        latch.write_text('{"estop": false, "faults": []}')
        latch.chmod(0o600)
        for path, row in ((latch, 'state directory'), (doc, 'authorization'), (self.root / 'session.json.minisig', 'authorization'),
                          (self.adapter, 'adapter')):
            for make in (lambda p: os.mkfifo(p, 0o600), lambda p: os.symlink(self.device.path, p)):
                for when in ('before', 'after'):
                    with self.subTest(path=path.name, when=when):
                        aside = self.root / 'aside'
                        real, swapped, special = os.open, [], []

                        def swap():
                            swapped.append(1)
                            os.rename(path, aside)
                            make(path)

                        def spy(name, flags, *a, **kw):
                            hit = str(name) == str(path) and not swapped
                            if hit and when == 'before':
                                swap()
                            fd = real(name, flags, *a, **kw)
                            if hit and when == 'after':
                                swap()
                            mode = os.fstat(fd).st_mode
                            if not flags & os.O_PATH and name != os.devnull and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                                special.append(str(name))
                            return fd
                        with patch.object(os, 'open', spy):
                            status = self.report(str(doc))[row][0]
                        path.unlink()
                        os.rename(aside, path)
                        self.assertEqual((swapped, special), ([1], []))        # nothing but regular files was ever opened
                        self.assertEqual(status, 'FAIL' if when == 'before' else 'PASS')   # after: the pinned original was read
        self.assertEqual(self.report(str(doc))['authorization'][0], 'PASS')
        self.assertEqual(self.load(doc).doc['session_id'], 'test-session')

    def test_entry_point_that_cannot_be_read_from_source_is_left_to_the_owner(self):
        for source in ('import functools\n@functools.cache\ndef create_backend(fd): pass', 'def create_backend(fd): pass\ncreate_backend = None',
                       'def create_backend(fd): pass\ndel create_backend'):
            self.adapter.write_text(source)
            self.assertEqual(self.report()['adapter'][0], 'OWNER', source)

    def test_verifier_must_be_executable(self):
        self.assertEqual(self.report()['signature verifier'][0], 'PASS')
        with patch.object(os, 'access', return_value=False):
            self.assertEqual(self.report()['signature verifier'][0], 'FAIL')

    def test_device_metadata(self):
        os.chmod(self.device.path, 0o660)
        self.assertEqual(self.report()['device node'][0], 'FAIL')
        link = self.root / 'node'
        link.symlink_to(self.device.path)
        for path in (str(link), str(self.adapter), 'relative', str(self.root / 'absent')):
            self.assertEqual(self.report(device=path)['device node'][0], 'FAIL', path)

    def test_only_serial_devices_pass(self):
        rdev = os.lstat(self.device.path).st_rdev
        self.assertTrue(l2_preflight._is_tty(rdev))
        self.assertFalse(l2_preflight._is_tty(os.stat('/dev/null').st_rdev))
        with patch.object(l2_preflight, 'TTY_DRIVERS', str(self.root / 'absent')):
            self.assertEqual(self.report()['device node'][0], 'OWNER')

    def test_holders_fail_when_seen_and_are_never_claimed_absent(self):
        fd = acquire_device(self.device.path)
        self.assertEqual(self.report()['device holders'], ('FAIL', 'another process holds the device'))
        os.close(fd)
        with patch.object(os, 'listdir', return_value=['self']):               # hidepid: other processes are simply missing
            self.assertEqual(self.report()['device holders'][0], 'OWNER')
        link = self.root / 'held'
        link.symlink_to(self.device.path)
        self.assertEqual(self.report(device=str(link))['device holders'][0], 'FAIL')

    def test_command_exits_nonzero_on_any_failure(self):
        argv = ['l2_preflight', '--adapter', str(self.adapter), '--device', self.device.path]
        with patch.object(sys, 'argv', argv), patch('builtins.print'), self.assertRaises(SystemExit) as ctx:
            l2_preflight.main()                                                # no owner key or pinned state directory here
        self.assertEqual(ctx.exception.code, 1)
