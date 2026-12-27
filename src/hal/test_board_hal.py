"""E4.3 tests: arbiter -> board client -> simulated jarvis-board, over a real Unix socket.

L1 SIMULATION ONLY. Logic verification against the sim board; not evidence of physical safety (ADR-0005).
"""
import os
import sys
import tempfile
import time
import unittest

from board.client import BoardClient, BoardLinkError, BoardRejected, load_grant_key
from board.core import BoardCore
from board.server import BoardServer
from config import validate
from control import ControlArbiter
from hal.board_hal import BoardHeadHAL, BoardMotorHAL, board_link, reset_board_links
from hal.head import create_head_hal_from_env
from hal.motor import MotorSafetyError, create_motor_hal_from_env

KEY = bytes(range(32))


class BoardRig(unittest.TestCase):
    def setUp(self):
        reset_board_links()
        self.dir = tempfile.mkdtemp(prefix='jb')
        self.sock = os.path.join(self.dir, 'c.sock')
        self.keyfile = os.path.join(self.dir, 'key')
        with open(os.open(self.keyfile, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as fh:
            fh.write(KEY.hex())
        self.core = BoardCore(clock=time.monotonic, config=validate({}), state_dir=self.dir, grant_key=KEY)
        self.core.start()
        self.server = BoardServer(self.core, self.sock)
        self.server.start()
        self.cfg = validate({'HAL_MOTOR_BACKEND': 'board', 'HAL_HEAD_BACKEND': 'board',
                             'BOARD_SOCKET': self.sock, 'BOARD_GRANT_KEY_FILE': self.keyfile})
        self.addCleanup(self._down)

    def _down(self):
        reset_board_links()
        self.server.shutdown()

    def arbiter(self):
        return ControlArbiter(motor_hal=create_motor_hal_from_env(self.cfg),
                              head_hal=create_head_hal_from_env(self.cfg), config=self.cfg)

    def duty(self):
        return tuple(self.core.output.duty)


class TestArbiterOverBoard(BoardRig):
    def test_arm_drive_stop_goes_through_the_board(self):
        arb = self.arbiter()
        self.assertEqual(arb.arm()['status'], 'armed')
        self.assertEqual(arb.apply_drive(0.25, 0.0)['status'], 'ok')
        time.sleep(0.3)                         # the sim board slews toward the target
        self.assertTrue(any(d != 0 for d in self.duty()))
        arb.stop()
        self.assertEqual(self.duty(), (0.0, 0.0, 0.0, 0.0))
        self.assertTrue(self.core.armed)        # stop keeps ARMED (interface 4)

    def test_turn_sign_convention_matches_existing_hal(self):
        arb = self.arbiter()
        arb.arm()
        arb.apply_drive(0.0, 0.6)               # positive angular_rps = turn right: left wheels faster
        time.sleep(0.3)
        fl, fr, _, _ = self.duty()
        self.assertGreater(fl, fr)

    def test_head_through_board(self):
        arb = self.arbiter()
        arb.arm()
        self.assertEqual(arb.apply_head(20.0, -10.0)['status'], 'ok')
        time.sleep(0.4)
        pan, tilt = self.core.head
        self.assertAlmostEqual(pan, 20.0, delta=1.0)
        self.assertAlmostEqual(tilt, -10.0, delta=1.0)

    def test_head_refused_while_disarmed(self):
        arb = self.arbiter()
        self.assertEqual(arb.apply_head(5.0, 5.0)['status'], 'error')

    def test_estop_latches_on_the_board_and_needs_a_board_grant_to_clear(self):
        arb = self.arbiter()
        arb.arm()
        arb.apply_drive(0.25, 0.0)
        arb.engage_estop()
        self.assertTrue(self.core.estop)
        self.assertFalse(self.core.armed)
        self.assertEqual(self.duty(), (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(arb.arm()['status'], 'blocked')
        self.assertEqual(arb.clear_estop()['status'], 'estop_cleared')
        self.assertFalse(self.core.estop)
        self.assertEqual(arb.get_state().control_state, 'DISARMED')

    def test_board_refusal_leaves_arbiter_disarmed(self):
        self.core.estop = True                  # board already holds an E-stop (e.g. latched earlier)
        arb = self.arbiter()
        result = arb.arm()
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('Cannot arm', result['message'])
        self.assertFalse(self.core.armed)

    def test_arbiter_clear_estop_stays_latched_if_board_refuses(self):
        arb = self.arbiter()
        arb.arm()
        arb.engage_estop()
        self.core.estop_key_pressed = True      # physical key still pressed on the board
        out = arb.clear_estop()
        self.assertEqual(out['status'], 'blocked')
        self.assertTrue(arb.estop_latched)

    def test_killing_the_api_connection_zeroes_output_and_disarms(self):
        arb = self.arbiter()
        arb.arm()
        arb.apply_drive(0.5, 0.0)
        time.sleep(0.3)
        self.assertTrue(any(d != 0 for d in self.duty()))
        arb.motor_hal.client._sock.close()      # API process dies: the socket just closes
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and (self.core.armed or any(self.duty())):
            time.sleep(0.02)
        self.assertEqual(self.duty(), (0.0, 0.0, 0.0, 0.0))
        self.assertFalse(self.core.armed)

    def test_lease_expiry_disarms_without_heartbeat(self):
        arb = self.arbiter()
        arb.arm()
        arb.apply_drive(0.25, 0.0)
        time.sleep(self.cfg['CONTROL_LEASE_MS'] / 1000.0 + 0.4)
        self.assertFalse(self.core.armed)
        self.assertEqual(self.duty(), (0.0, 0.0, 0.0, 0.0))

    def test_no_auto_resume_after_link_loss(self):
        arb = self.arbiter()
        arb.arm()
        arb.motor_hal.client._sock.close()
        self.assertEqual(arb.apply_drive(0.25, 0.0)['status'], 'error')       # board link failed
        self.assertFalse(arb.motor_hal.get_state().armed)
        self.assertEqual(arb.apply_drive(0.25, 0.0)['status'], 'ignored')     # still disarmed on the next call
        self.assertFalse(self.core.armed)

    def test_heartbeat_keeps_an_idle_operator_armed(self):
        arb = self.arbiter()
        arb.arm()
        arb.apply_drive(0.0, 0.0)
        end = time.monotonic() + self.cfg['CONTROL_LEASE_MS'] / 1000.0 * 2.5
        while time.monotonic() < end:
            arb.heartbeat()
            time.sleep(0.02)
        self.assertTrue(self.core.armed)


class TestClient(BoardRig):
    def client(self, key=KEY):
        return BoardClient(self.sock, key)

    def test_wrong_grant_key_cannot_arm(self):
        c = self.client(key=bytes(32))
        c.connect()
        with self.assertRaises(BoardRejected) as ctx:
            c.arm(300)
        self.assertEqual(ctx.exception.code, 'E_AUTH')
        self.assertFalse(self.core.armed)

    def test_second_control_session_takes_over_and_fences_the_first(self):
        a, b = self.client(), self.client()
        a.connect()
        a.arm(300)
        b.connect()
        with self.assertRaises(BoardRejected) as ctx:
            a.drive(0.1, 0, 0, 300)
        self.assertEqual(ctx.exception.code, 'E_SESSION')
        self.assertIsNone(a.arm_epoch)
        self.assertFalse(self.core.armed)

    def test_unreachable_board_is_a_link_error_and_the_factory_refuses(self):
        os.unlink(self.sock)
        with self.assertRaises(BoardLinkError):
            self.client().connect()
        reset_board_links()
        with self.assertRaises(MotorSafetyError):
            create_motor_hal_from_env(self.cfg)

    def test_grant_key_file_must_be_owner_only(self):
        os.chmod(self.keyfile, 0o644)
        with self.assertRaises(ValueError):
            load_grant_key(self.keyfile)

    def test_board_backend_needs_socket_and_key(self):
        cfg = validate({'HAL_MOTOR_BACKEND': 'board'})
        with self.assertRaises(MotorSafetyError):
            create_motor_hal_from_env(cfg)


class TestVendorRemoved(unittest.TestCase):
    def test_api_factories_refuse_the_vendor_backend_and_never_load_the_sdk(self):
        from hal.head import HeadSafetyError
        from config import ConfigError
        for key, factory, exc in (('HAL_MOTOR_BACKEND', create_motor_hal_from_env, MotorSafetyError),
                                  ('HAL_HEAD_BACKEND', create_head_hal_from_env, HeadSafetyError)):
            with self.assertRaises((exc, ConfigError)):
                factory(validate({key: 'vendor'}))
        self.assertNotIn('HiwonderSDK', sys.modules)

    def test_api_module_has_no_vendor_hal_construction(self):
        src = open(os.path.join(os.path.dirname(__file__), '..', 'api', 'main.py')).read()
        self.assertNotIn('HiwonderTurboPi', src)
        self.assertNotIn('HiwonderSDK', src)


class TestPhysicalKeyMirror(BoardRig):
    def test_physical_key_press_becomes_an_api_estop_and_clear_needs_release(self):
        arb = self.arbiter()
        arb.arm()
        arb.apply_drive(0.2, 0.0)
        for _ in range(5):
            time.sleep(0.03)
            self.core.tick()
        self.assertTrue(any(self.duty()))
        self.core.key_event(self.core.estop_key_id, True)           # the physical key, on the board
        self.assertEqual(self.duty(), (0.0,) * 4)
        deadline = time.time() + 2
        while not arb.estop_latched and time.time() < deadline:
            arb.check_safety()
            time.sleep(0.05)
        self.assertTrue(arb.estop_latched)
        self.assertEqual(arb.get_state().to_dict()['control_state'], 'ESTOP')
        self.assertEqual(arb.apply_drive(0.2, 0.0)['status'], 'blocked')
        self.assertEqual(arb.clear_estop()['status'], 'blocked')    # key still pressed: the board refuses, the latch stays
        self.assertTrue(arb.estop_latched)
        self.core.key_event(self.core.estop_key_id, False)
        time.sleep(0.15)
        self.core.tick()
        self.assertEqual(arb.clear_estop()['status'], 'estop_cleared')
        self.assertFalse(arb.get_state().armed)                      # never re-arms by itself


class TestMirrorCacheAfterClear(BoardRig):
    """A cleared E-stop must not be re-latched from a stale cached 'still latched' read (deterministic clock)."""

    def test_clear_is_not_relatched_by_the_cache_and_a_fresh_press_latches_again(self):
        arb = self.arbiter()
        clock = [1000.0]
        arb.motor_hal._clock = lambda: clock[0]
        arb.arm()
        self.core.key_event(self.core.estop_key_id, True)
        arb.check_safety()                                           # t=1000: positive read cached, mirrored
        self.assertTrue(arb.estop_latched)
        self.core.release_estop_key()
        clock[0] += 0.05                                             # still inside the cache age
        self.assertEqual(arb.clear_estop()['status'], 'estop_cleared')
        clock[0] += 0.05                                             # poll again WITHIN the old cache window
        arb.check_safety()
        self.assertFalse(arb.estop_latched, 'a stale positive read re-latched a cleared E-stop')
        self.assertFalse(self.core.estop)                            # and the board was not re-latched either
        self.assertEqual(arb.get_state().to_dict()['control_state'], 'DISARMED')
        self.core.key_event(self.core.estop_key_id, True)            # a NEW physical press
        clock[0] += 0.30                                             # past the cache age: fresh read
        arb.check_safety()
        self.assertTrue(arb.estop_latched and self.core.estop)

    def test_unreachable_board_keeps_the_last_known_state_and_motion_stays_refused(self):
        arb = self.arbiter()
        arb.arm()
        self.core.key_event(self.core.estop_key_id, True)
        arb.check_safety()
        self.assertTrue(arb.estop_latched)
        self.server.stop()                                           # board gone: link errors during the poll
        arb.check_safety()
        self.assertTrue(arb.estop_latched)                           # never silently drops the latch
        self.assertEqual(arb.apply_drive(0.2, 0.0)['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()


class TestBoardSnapshot(BoardRig):
    def test_snapshot_forwards_the_boards_battery_report_and_is_rate_limited(self):
        link = board_link(self.cfg)
        hal = BoardMotorHAL(link, config=self.cfg)
        snap = hal.board_snapshot()
        self.assertIn('state', snap['battery'])
        from control.board_battery import BoardBatteryMirror
        m = BoardBatteryMirror(lambda: snap, stale_ms=1000)             # the simulated board's real report satisfies the contract
        m.tick(False)
        self.assertEqual(m.reason, 'board_report', m.snapshot())
        self.assertIs(hal.board_snapshot(), snap)                 # cached inside the rate limit
        self.server.shutdown()
        hal._snapshot_at = 0.0                                    # cache expired and the link is gone
        self.assertIsNone(hal.board_snapshot())                   # a dead link is None, never a stale approval
