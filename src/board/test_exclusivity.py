"""E4.4: OS-enforced exclusivity of the (simulated) board daemon. L1: temp dirs, a pty and regular files only;
no device, network or hardware path. Not evidence of physical safety (ADR-0004/0005)."""
import fcntl
import os
import pty
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from board import exclusivity as ex
from board.server import BoardServer
from board.test_sim_board import make_core


def sock_dir():
    d = tempfile.mkdtemp(prefix='jx')
    os.chmod(d, 0o700)
    return d


class TestInstanceLock(unittest.TestCase):
    def test_second_instance_refuses_and_never_touches_the_live_socket(self):
        d = sock_dir()
        path = os.path.join(d, 'c.sock')
        core, _ = make_core()
        first = BoardServer(core, path)
        first.start()
        self.addCleanup(first.stop)
        inode = os.stat(path).st_ino
        second = BoardServer(make_core()[0], path)
        with self.assertRaises(ex.BoardBusy):
            second.start()
        self.assertEqual(os.stat(path).st_ino, inode)                       # the live socket was not unlinked or replaced
        c = socket.socket(socket.AF_UNIX)
        c.connect(path)                                                      # and it still serves
        c.close()
        second.stop()                                                        # a refused instance's stop must not remove it
        self.assertTrue(os.path.exists(path))

    def test_lock_is_released_on_stop_and_a_stale_socket_is_replaced(self):
        d = sock_dir()
        path = os.path.join(d, 'c.sock')
        a = BoardServer(make_core()[0], path)
        a.start()
        a.stop()
        leftover = socket.socket(socket.AF_UNIX)                             # a stale socket: bound, nobody listening (crash leftover)
        leftover.bind(path)
        leftover.close()
        self.assertTrue(os.path.exists(path))
        b = BoardServer(make_core()[0], path)
        b.start()
        self.addCleanup(b.stop)
        c = socket.socket(socket.AF_UNIX)
        c.connect(path)
        c.close()

    def test_only_a_stale_socket_is_ever_removed(self):
        d = sock_dir()
        path = os.path.join(d, 'c.sock')
        with open(path, 'w') as fh:                                           # an unrelated file at the endpoint
            fh.write('precious')
        with self.assertRaises(ex.ExclusivityError):
            BoardServer(make_core()[0], path).start()
        with open(path) as fh:
            self.assertEqual(fh.read(), 'precious')                           # untouched, and the lock was released again
        os.unlink(path)
        os.mkdir(path)
        with self.assertRaises(ex.ExclusivityError):
            BoardServer(make_core()[0], path).start()
        self.assertTrue(os.path.isdir(path))
        os.rmdir(path)
        BoardServer(make_core()[0], path).start()                              # lock not leaked by the failures

    def test_a_socket_with_a_live_listener_is_never_removed_even_without_our_lock(self):
        d = sock_dir()
        path = os.path.join(d, 'c.sock')
        live = socket.socket(socket.AF_UNIX)
        live.bind(path)
        live.listen(1)
        self.addCleanup(live.close)
        with self.assertRaises(ex.BoardBusy):
            ex.remove_stale_socket(path)
        self.assertTrue(os.path.exists(path))

    def test_same_state_directory_is_exclusive_even_on_a_different_endpoint(self):
        from board.core import BoardCore
        from board.test_sim_board import BOOT, FakeClock
        from config import validate
        d = sock_dir()
        state = os.path.join(d, 'state')
        os.mkdir(state, 0o700)
        core1, _ = make_core(state_dir=state)
        first = BoardServer(core1, os.path.join(d, 'a.sock'))
        first.start()
        self.addCleanup(first.stop)
        core1.key_event(core1.estop_key_id, True)                              # persists a latch in the shared state
        latch = os.path.join(state, 'latched')
        before = open(latch, 'rb').read()
        sock_a = os.stat(os.path.join(d, 'a.sock')).st_ino
        core2 = BoardCore(clock=FakeClock(), config=validate({}), state_dir=state, boot_id=BOOT)      # not started: it must not read state
        second = BoardServer(core2, os.path.join(d, 'b.sock'))                 # alternate endpoint, same state
        with self.assertRaises(ex.BoardBusy):
            second.claim()
        self.assertFalse(core2.started)
        self.assertFalse(os.path.exists(os.path.join(d, 'b.sock')))
        self.assertEqual(open(latch, 'rb').read(), before)                     # shared state untouched
        self.assertEqual(os.stat(os.path.join(d, 'a.sock')).st_ino, sock_a)    # live socket untouched
        second.stop()
        self.assertEqual(core1.state, 'ESTOP')

    def test_state_lock_is_released_with_the_instance(self):
        d = sock_dir()
        state = os.path.join(d, 'state')
        os.mkdir(state, 0o700)
        a = BoardServer(make_core(state_dir=state)[0], os.path.join(d, 'a.sock'))
        a.start()
        a.stop()
        b = BoardServer(make_core(state_dir=state)[0], os.path.join(d, 'b.sock'))
        b.start()
        b.stop()

    def test_daemon_process_refuses_a_second_instance_before_reading_state(self):
        d = sock_dir()
        env = dict(os.environ, PYTHONPATH=os.path.join(os.path.dirname(os.path.dirname(__file__))), PYTHONDONTWRITEBYTECODE='1')
        args = [sys.executable, '-m', 'board', '--socket', os.path.join(d, 'c.sock'), '--state-dir', d]
        first = subprocess.Popen(args, env=env, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (first.terminate(), first.wait(5), first.stderr.close()))
        end = time.time() + 10
        while not os.path.exists(os.path.join(d, 'c.sock')) and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(os.path.join(d, 'c.sock')))
        second = subprocess.run(args, env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn('refuses to start', second.stderr + second.stdout)
        alt = [sys.executable, '-m', 'board', '--socket', os.path.join(d, 'other.sock'), '--state-dir', d]   # other endpoint, same state
        third = subprocess.run(alt, env=env, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(third.returncode, 0)
        self.assertIn('refuses to start', third.stderr + third.stdout)
        self.assertFalse(os.path.exists(os.path.join(d, 'other.sock')))
        self.assertIsNone(first.poll())                                       # the first is untouched


class TestSocketPermissions(unittest.TestCase):
    def test_socket_is_created_with_exact_mode_and_dir_must_be_closed_to_others(self):
        d = sock_dir()
        path = os.path.join(d, 'c.sock')
        srv = BoardServer(make_core()[0], path)
        srv.start()
        self.addCleanup(srv.stop)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        d2 = tempfile.mkdtemp(prefix='jx')
        os.chmod(d2, 0o755)
        with self.assertRaises(ex.InsecureSocketDir):
            BoardServer(make_core()[0], os.path.join(d2, 'c.sock')).start()
        os.chmod(d2, 0o750)                                                  # group access is allowed, "other" is not
        s = BoardServer(make_core()[0], os.path.join(d2, 'c.sock'), socket_mode=0o660)
        s.start()
        self.addCleanup(s.stop)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d2, 'c.sock')).st_mode), 0o660)
        with self.assertRaises(ValueError):
            ex.bind_unix_socket(socket.socket(socket.AF_UNIX), os.path.join(d2, 'x.sock'), 0o666)

    def test_symlinked_socket_directory_is_refused(self):
        d = sock_dir()
        link = d + '-link'
        os.symlink(d, link)
        self.addCleanup(os.unlink, link)
        with self.assertRaises(ex.InsecureSocketDir):
            ex.check_socket_dir(os.path.join(link, 'c.sock'))

    def test_peer_uid_is_the_kernel_attested_uid_and_foreign_users_are_dropped(self):
        a, b = socket.socketpair(socket.AF_UNIX)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.assertEqual(ex.peer_uid(a), os.getuid())
        self.assertTrue(ex.peer_allowed(a, {os.getuid()}))
        self.assertFalse(ex.peer_allowed(a, {os.getuid() + 1}))
        self.assertFalse(ex.peer_allowed(a, set()))

    def test_server_closes_connections_from_users_outside_the_allow_list(self):
        d = sock_dir()
        path = os.path.join(d, 'c.sock')
        srv = BoardServer(make_core()[0], path, allowed_uids={os.getuid() + 1})   # we are not on the list
        srv.start()
        self.addCleanup(srv.stop)
        c = socket.socket(socket.AF_UNIX)
        c.connect(path)
        c.settimeout(3)
        c.sendall(b'{"v":1,"seq":1,"op":"hello","client":"synthetic-client","proto":[1],"role":"control"}\n')
        try:
            data = c.recv(4096)
        except ConnectionResetError:
            data = b''
        c.close()
        self.assertEqual(data, b'')                                                 # no answer, no session
        self.assertGreaterEqual(srv.rejected_peers, 1)

    def test_unknown_credentials_fail_closed(self):
        from unittest.mock import patch
        a, b = socket.socketpair(socket.AF_UNIX)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        with patch.object(ex, 'peer_uid', return_value=None):
            self.assertFalse(ex.peer_allowed(a, {os.getuid()}))


def pty_node(mode=0o600):
    """A real character device (pty slave) as a stand-in; returns (master_fd, path)."""
    master, slave = pty.openpty()
    name = os.ttyname(slave)
    os.close(slave)
    os.chmod(name, mode)
    return master, name


class TestDeviceContract(unittest.TestCase):
    """acquire_device fails closed unless the node is a 0600 character-device tty owned by the caller and both exclusion
    mechanisms work. Stand-ins only (pty, temp files); no physical device exists or is opened here."""

    def test_valid_node_is_acquired_second_opener_refused_and_tiocexcl_blocks_others(self):
        master, name = pty_node()
        self.addCleanup(os.close, master)
        fd = ex.acquire_device(name)
        self.addCleanup(os.close, fd)
        with self.assertRaises(ex.DeviceBusy):
            ex.acquire_device(name)
        if os.geteuid() != 0:
            with self.assertRaises(OSError):
                os.close(os.open(name, os.O_RDWR | os.O_NOCTTY))                # EBUSY: exclusive mode

    def test_exact_mode_is_required(self):
        for mode in (0o620, 0o660, 0o666, 0o640, 0o400):
            master, name = pty_node(mode)
            self.addCleanup(os.close, master)
            with self.assertRaises(ex.ExclusivityError, msg=oct(mode)):
                ex.acquire_device(name)

    def test_wrong_type_is_refused_without_the_test_double_flag(self):
        d = sock_dir()
        node = os.path.join(d, 'ttyFAKE')
        with open(os.open(node, os.O_WRONLY | os.O_CREAT, 0o600), 'w'):
            pass
        with self.assertRaises(ex.ExclusivityError):                              # a regular file is not a device
            ex.acquire_device(node)
        os.close(ex.acquire_device(node, _test_double=True))                      # only the explicit test double accepts it

    def test_foreign_owner_is_refused(self):
        from unittest.mock import patch
        master, name = pty_node()
        self.addCleanup(os.close, master)
        with patch.object(ex.os, 'geteuid', return_value=os.getuid() + 1):
            with self.assertRaises(ex.ExclusivityError):
                ex.acquire_device(name)

    def test_missing_tiocexcl_support_fails_closed(self):
        from unittest.mock import patch
        master, name = pty_node()
        self.addCleanup(os.close, master)
        with patch.object(ex, 'termios', None):
            with self.assertRaises(ex.ExclusivityError):
                ex.acquire_device(name)
        with patch.object(ex.fcntl, 'ioctl', side_effect=OSError(25, 'not a tty')):
            with self.assertRaises(ex.ExclusivityError):
                ex.acquire_device(name)

    def test_failed_claim_leaves_the_existing_owners_two_exclusions_intact(self):
        from unittest.mock import patch
        master, name = pty_node()
        self.addCleanup(os.close, master)
        pre = os.open(name, os.O_RDWR | os.O_NOCTTY)                        # a second open file description, opened before exclusivity
        self.addCleanup(os.close, pre)
        owner = ex.acquire_device(name)                                     # the existing owner: flock + TIOCEXCL
        self.addCleanup(os.close, owner)
        TIOCGEXCL = 0x80045440                                              # Linux: query the tty-exclusive flag

        def exclusive():
            try:
                return bool(fcntl.ioctl(owner, TIOCGEXCL, struct.pack('i', 0)) and struct.unpack('i', fcntl.ioctl(owner, TIOCGEXCL, struct.pack('i', 0)))[0])
            except OSError:
                return None

        before = exclusive()
        if before is None:
            self.skipTest('TIOCGEXCL not available on this platform')
        self.assertTrue(before)
        # a claimant that gets past open (as root would, or a racing process) must lose on the lock WITHOUT touching TIOCEXCL
        with patch.object(ex.os, 'open', return_value=os.dup(pre)):
            with self.assertRaises(ex.DeviceBusy):
                ex.acquire_device(name)
        self.assertTrue(exclusive(), "a failed claim cleared the owner's TIOCEXCL")
        other = os.open(name + '', os.O_RDWR | os.O_NOCTTY) if os.geteuid() == 0 else None
        if other is not None:
            os.close(other)
        else:
            with self.assertRaises(OSError):                                # non-root opens still get EBUSY
                os.close(os.open(name, os.O_RDWR | os.O_NOCTTY))
        probe = os.dup(pre)                                                  # and the advisory lock is still the owner's
        self.addCleanup(os.close, probe)
        with self.assertRaises(OSError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_claimant_never_sets_exclusivity_before_it_owns_the_lock(self):
        from unittest.mock import patch
        master, name = pty_node()
        self.addCleanup(os.close, master)
        calls = []
        real_ioctl, real_flock = ex.fcntl.ioctl, ex.fcntl.flock
        with patch.object(ex.fcntl, 'ioctl', side_effect=lambda *a, **k: (calls.append('ioctl'), real_ioctl(*a, **k))[1]), \
                patch.object(ex.fcntl, 'flock', side_effect=lambda *a, **k: (calls.append('flock'), real_flock(*a, **k))[1]):
            os.close(ex.acquire_device(name))
        self.assertEqual(calls[:2], ['flock', 'ioctl'])

    def test_flock_failure_other_than_contention_fails_closed_and_fd_is_closed(self):
        from unittest.mock import patch
        master, name = pty_node()
        self.addCleanup(os.close, master)
        with patch.object(ex.fcntl, 'flock', side_effect=OSError(38, 'ENOSYS')):
            with self.assertRaises(ex.ExclusivityError):
                ex.acquire_device(name)
        os.close(ex.acquire_device(name))                                          # nothing was left held

    def test_double_flag_still_enforces_owner_and_mode(self):
        d = sock_dir()
        node = os.path.join(d, 'ttyFAKE')
        with open(os.open(node, os.O_WRONLY | os.O_CREAT, 0o666), 'w'):
            pass
        os.chmod(node, 0o666)
        with self.assertRaises(ex.ExclusivityError):
            ex.acquire_device(node, _test_double=True)


if __name__ == '__main__':
    unittest.main()
