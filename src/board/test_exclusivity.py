"""E4.4: OS-enforced exclusivity of the (simulated) board daemon. L1: temp dirs, a pty and regular files only;
no device, network or hardware path. Not evidence of physical safety (ADR-0004/0005)."""
import os
import pty
import socket
import stat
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
        open(path, 'w').close()                                              # stale leftover (e.g. after a crash)
        b = BoardServer(make_core()[0], path)
        b.start()
        self.addCleanup(b.stop)
        c = socket.socket(socket.AF_UNIX)
        c.connect(path)
        c.close()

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


class TestDeviceLock(unittest.TestCase):
    """The hardware backend must open the board only through acquire_device. Stand-ins only; no real device exists here."""

    def test_second_opener_is_refused_while_the_board_holds_the_device(self):
        d = sock_dir()
        node = os.path.join(d, 'ttyFAKE')
        with open(os.open(node, os.O_WRONLY | os.O_CREAT, 0o600), 'w'):
            pass
        fd = ex.acquire_device(node)
        self.addCleanup(os.close, fd)
        with self.assertRaises(ex.DeviceBusy):
            ex.acquire_device(node)

    def test_world_accessible_device_node_is_refused(self):
        d = sock_dir()
        node = os.path.join(d, 'ttyFAKE')
        with open(os.open(node, os.O_WRONLY | os.O_CREAT, 0o666), 'w'):
            pass
        os.chmod(node, 0o666)
        with self.assertRaises(ex.ExclusivityError):
            ex.acquire_device(node)

    def test_released_device_can_be_acquired_again(self):
        d = sock_dir()
        node = os.path.join(d, 'ttyFAKE')
        with open(os.open(node, os.O_WRONLY | os.O_CREAT, 0o600), 'w'):
            pass
        os.close(ex.acquire_device(node))
        os.close(ex.acquire_device(node))

    def test_tiocexcl_on_a_pty_blocks_other_opens(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        name = os.ttyname(slave)
        os.close(slave)
        try:
            os.chmod(name, 0o600)
        except OSError:
            self.skipTest('cannot restrict the pty node here')
        fd = ex.acquire_device(name)
        self.addCleanup(os.close, fd)
        if os.geteuid() == 0:
            self.skipTest('root bypasses TIOCEXCL')
        with self.assertRaises(OSError):
            os.close(os.open(name, os.O_RDWR | os.O_NOCTTY))                    # EBUSY: exclusive mode


if __name__ == '__main__':
    unittest.main()
