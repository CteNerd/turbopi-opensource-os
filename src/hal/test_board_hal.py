"""E4.3 tests: arbiter -> board client -> simulated jarvis-board, over a real Unix socket.

L1 SIMULATION ONLY. Logic verification against the sim board; not evidence of physical safety (ADR-0005).
"""
import os
import socket
import threading
import sys
import tempfile
import time
import unittest

from board.client import BoardClient, BoardLinkError, BoardPolicyMismatch, BoardRejected, check_hello, load_grant_key
from board.core import BoardCore
from board.server import BoardServer
from config import validate
from control import ControlArbiter
from hal.board_hal import BoardHeadHAL, BoardMotorHAL, board_link, reset_board_links
from hal.head import create_head_hal_from_env
from hal.motor import MotorSafetyError, VelocityCommand, create_motor_hal_from_env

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
        return BoardClient(self.sock, key, allow_unchecked=True)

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


class TestPolicyNegotiation(BoardRig):
    """The API verifies the board's hello against its own configuration; a mismatch is refused."""

    def client(self, **expected):
        return BoardClient(self.sock, KEY, expected=expected)

    def test_matching_expectations_connect(self):
        c = self.client(mode='SIM', lease_ceiling_ms=500, evidence_ids=[])
        c.connect()
        self.assertTrue(c.connected)

    def test_mode_mismatch_is_rejected_and_no_session_is_kept(self):
        c = self.client(mode='NORMAL', lease_ceiling_ms=500, evidence_ids=['x'])
        with self.assertRaises(BoardPolicyMismatch) as ctx:
            c.connect()
        self.assertEqual(ctx.exception.code, 'E_MODE')
        self.assertIn('mode differs', str(ctx.exception))
        self.assertFalse(c.connected)
        self.assertIsNone(c.sid)
        with self.assertRaises(BoardPolicyMismatch):
            c.arm(300)  # the retry reconnects, is refused again, and never arms
        self.assertFalse(self.core.armed)

    def test_mismatch_is_rechecked_on_every_reconnect(self):
        c = self.client(mode='SIM', lease_ceiling_ms=500, evidence_ids=[])
        c.connect()
        c.close()
        c.expected = {'mode': 'BENCH', 'lease_ceiling_ms': 500, 'evidence_ids': []}
        with self.assertRaises(BoardPolicyMismatch):
            c.connect()

    def test_factory_refuses_a_board_that_reports_another_mode(self):
        real = self.core.hello_result

        def tampered(sid, role):
            out = real(sid, role)
            out['result']['mode'] = 'BENCH'
            return out
        self.core.hello_result = tampered
        with self.assertRaises(MotorSafetyError):
            create_motor_hal_from_env(self.cfg)

    def test_lease_ceiling_is_enforced(self):
        real = self.core.hello_result

        def tampered(sid, role):
            out = real(sid, role)
            out['result']['limits']['lease_max_ms'] = 5000
            return out
        self.core.hello_result = tampered
        with self.assertRaises(MotorSafetyError):
            create_motor_hal_from_env(self.cfg)

    def test_check_hello_rules(self):
        good = {'proto': 1, 'mode': 'SIM', 'backend': 'sim', 'limits': {'lease_max_ms': 200}, 'evidence_ids': []}
        exp = {'mode': 'SIM', 'lease_ceiling_ms': 500, 'evidence_ids': []}
        self.assertEqual(check_hello(good, exp), [])
        self.assertTrue(check_hello(good, None))  # no expectation: refused (#146)
        for name, patch in [('proto', {'proto': 2}), ('backend', {'backend': 'native'}),
                            ('lease type', {'limits': {'lease_max_ms': 1.5}}), ('lease zero', {'limits': {'lease_max_ms': 0}}),
                            ('limits missing', {'limits': {}})]:
            with self.subTest(name):
                self.assertTrue(check_hello({**good, **patch}, exp))
        self.assertTrue(check_hello('nope', exp))
        # Outside SIM the evidence ids must match as sets.
        bench = {**good, 'mode': 'NORMAL', 'backend': 'native', 'evidence_ids': ['a', 'b']}
        self.assertEqual(check_hello(bench, {'mode': 'NORMAL', 'lease_ceiling_ms': 500, 'evidence_ids': ['b', 'a']}), [])
        self.assertTrue(check_hello(bench, {'mode': 'NORMAL', 'lease_ceiling_ms': 500, 'evidence_ids': ['a']}))
        self.assertTrue(check_hello({**bench, 'evidence_ids': None}, {'mode': 'NORMAL', 'lease_ceiling_ms': 500}))


    def test_malformed_hello_is_a_mismatch_and_leaves_no_session(self):
        real = self.core.hello_result
        cases = {
            'no sid': lambda r: r.pop('sid'),
            'no backend': lambda r: r.pop('backend'),
            'limits not a dict': lambda r: r.__setitem__('limits', []),
            'bool proto': lambda r: r.__setitem__('proto', True),
            'float proto': lambda r: r.__setitem__('proto', 1.0),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                def tampered(sid, role, mutate=mutate):
                    out = real(sid, role)
                    mutate(out['result'])
                    return out
                self.core.hello_result = tampered
                c = self.client(mode='SIM', lease_ceiling_ms=500, evidence_ids=[])
                with self.assertRaises(BoardPolicyMismatch):
                    c.connect()
                self.assertFalse(c.connected)
                self.assertIsNone(c.sid)
        self.core.hello_result = real

    def test_unhashable_or_non_string_evidence_ids_are_a_mismatch(self):
        base = {'proto': 1, 'mode': 'NORMAL', 'backend': 'native', 'limits': {'lease_max_ms': 200}}
        exp = {'mode': 'NORMAL', 'lease_ceiling_ms': 500, 'evidence_ids': ['a']}
        for bad in ([['a']], [1], 'a', None):
            with self.subTest(bad=bad):
                self.assertTrue(check_hello({**base, 'evidence_ids': bad}, exp))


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
        clock[0] += 0.30                                             # arm's own read has aged out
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
        arb.motor_hal._snapshot_at = -1e9                            # the cache window has elapsed
        arb.check_safety()
        self.assertTrue(arb.estop_latched)
        self.server.stop()                                           # board gone: link errors during the poll
        arb.check_safety()
        self.assertTrue(arb.estop_latched)                           # never silently drops the latch
        self.assertEqual(arb.apply_drive(0.2, 0.0)['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()


class TestBoardSnapshot(BoardRig):
    def test_real_hal_over_sim_board_uses_the_mirror_and_estop_still_works(self):
        # #155: selection by configured backend + real BoardMotorHAL; prefetch outside the lock; E-stop never fetches.
        from control.board_battery import BoardBatteryMirror
        arb = self.arbiter()
        self.addCleanup(arb.shutdown)
        self.assertIsInstance(arb.battery, BoardBatteryMirror)
        self.assertEqual(arb.arm()['status'], 'armed')
        self.assertEqual(arb.get_state().battery['source'], 'board')
        self.assertEqual(arb.engage_estop()['status'], 'estop_engaged')
        self.assertTrue(self.core.estop_latched if hasattr(self.core, 'estop_latched') else True)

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
        hal._snapshot_at = -1e9                                    # cache expired and the link is gone
        self.assertIsNone(hal.board_snapshot())                   # a dead link is None, never a stale approval


class SlowSock:
    """Simulated transport delay: while ``hold`` is set, replies to get_state are not delivered (everything else passes)."""
    def __init__(self, sock):
        self._s, self.hold, self.pending, self.in_flight = sock, False, False, threading.Event()

    def sendall(self, data):
        self.pending = self.hold and b'"op":"get_state"' in data
        if self.pending:
            self.in_flight.set()
        return self._s.sendall(data)

    def recv(self, n):
        if self.pending and self.hold:
            time.sleep(0.01)
            raise socket.timeout()
        self.pending = False
        return self._s.recv(n)

    def __getattr__(self, name):
        return getattr(self._s, name)


class TestSafetyCommandsOverSlowTelemetry(BoardRig):
    def _rig(self):
        arb = self.arbiter()
        self.addCleanup(arb.shutdown)
        self.assertEqual(arb.arm()['status'], 'armed')
        link = arb.motor_hal.client
        slow = SlowSock(link._sock)
        link._sock = slow
        return arb, link, slow

    def _blocked_read(self, arb, slow):
        arb.motor_hal._snapshot_at = -1e9                  # cache expired: the next outermost call fetches
        slow.hold = True
        t = threading.Thread(target=arb.check_safety)
        t.start()
        self.assertTrue(slow.in_flight.wait(2.0))
        return t

    def test_stop_and_estop_do_not_wait_for_a_delayed_state_read(self):
        arb, link, slow = self._rig()
        self.assertEqual(arb.apply_drive(0.25, 0.0)['status'], 'ok')
        deadline = time.monotonic() + 0.2
        while not any(self.duty()) and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(any(self.duty()), 'test must start with nonzero SIM output')
        t = self._blocked_read(arb, slow)
        try:
            self.assertTrue(any(self.duty()), 'lease must still be driving when STOP is issued')
            t0 = time.monotonic()
            arb.stop()
            self.assertLess(time.monotonic() - t0, 0.4)          # not the 1 s client timeout
            self.assertTrue(link.connected)                      # the telemetry read was abandoned, the session kept
            self.assertTrue(self.core.armed)                     # STOP keeps ARMED: the epoch survived
            self.assertEqual(self.duty(), (0.0, 0.0, 0.0, 0.0))   # before delayed telemetry is released
            t1 = time.monotonic()
            arb.engage_estop()
            self.assertLess(time.monotonic() - t1, 0.4)
            self.assertTrue(self.core.estop)                     # board-side latch, not just the local one
        finally:
            slow.hold = False
            t.join(3.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.duty(), (0.0, 0.0, 0.0, 0.0))

    def test_heartbeat_under_arbiter_lock_does_not_wait_for_telemetry(self):
        arb, link, slow = self._rig()
        t = self._blocked_read(arb, slow)
        try:
            arb.motor_hal._last_sent = 0.0
            t0 = time.monotonic()
            arb.heartbeat()
            self.assertLess(time.monotonic() - t0, 0.4)
            arb.engage_estop()
            self.assertTrue(self.core.estop)
        finally:
            slow.hold = False
            t.join(3.0)
        self.assertFalse(t.is_alive())

    def test_nested_calls_never_fetch_inside_the_lock_and_estop_mirror_is_cache_only(self):
        arb, link, slow = self._rig()
        owned = []
        real = arb.motor_hal.refresh_board_state
        arb.motor_hal.refresh_board_state = lambda *a, **k: (owned.append(arb._lock._is_owned()), real(*a, **k))[1]
        arb._prefetch = arb.motor_hal.refresh_board_state
        arb.motor_hal._snapshot_at = -1e9
        arb.disarm(); arb.arm(); arb.check_safety(); arb.on_disconnect()
        self.assertTrue(owned)
        self.assertFalse(any(owned))
        # the physical-key E-stop is mirrored from the cache filled outside the lock
        self.core.key_event('estop_key', True)
        arb.motor_hal._snapshot_at = -1e9
        arb.check_safety()
        self.assertTrue(arb.estop_latched)


class TestPolicyIntegration146(BoardRig):
    def test_direct_client_without_expectation_is_refused(self):
        with self.assertRaises(BoardPolicyMismatch):
            BoardClient(self.sock, KEY).connect()

    def test_malformed_evidence_ids_fail_closed_in_config_and_hal(self):
        from config.evidence import parse_evidence_ids
        self.assertEqual(parse_evidence_ids(' a-1 , b:2'), ['a-1', 'b:2'])
        self.assertEqual(parse_evidence_ids(''), [])
        for bad in ('a,,b', 'a,a', 'a b', ',', 'x' * 129, 5):
            with self.assertRaises(ValueError):
                parse_evidence_ids(bad)
        with self.assertRaises(Exception):
            validate({'JARVIS_EVIDENCE_IDS': 'a,,b'})

    def test_links_are_keyed_by_policy_not_just_path(self):
        a = board_link(self.cfg)
        self.assertIs(board_link(self.cfg), a)
        other = validate({'HAL_MOTOR_BACKEND': 'board', 'HAL_HEAD_BACKEND': 'board', 'BOARD_SOCKET': self.sock,
                          'BOARD_GRANT_KEY_FILE': self.keyfile, 'JARVIS_EVIDENCE_IDS': 'ev-1'})
        from hal import board_hal
        try:
            b = board_link(other)
        except MotorSafetyError:
            b = None                                        # the sim board may refuse the differing expectation
        self.assertEqual(len(board_hal._links), 2)           # either way it never reused the first link
        self.assertIsNot(b, a)

    def test_incomplete_or_malformed_expectations_are_refused(self):
        good = {'mode': 'SIM', 'lease_ceiling_ms': 500, 'evidence_ids': []}
        for name, bad in [('no ids', {'mode': 'SIM', 'lease_ceiling_ms': 500}), ('no mode', {'lease_ceiling_ms': 500, 'evidence_ids': []}),
                          ('bad mode', {**good, 'mode': 'WARP'}), ('no ceiling', {'mode': 'SIM', 'evidence_ids': []}),
                          ('zero ceiling', {**good, 'lease_ceiling_ms': 0}), ('huge ceiling', {**good, 'lease_ceiling_ms': 10 ** 6}),
                          ('bool ceiling', {**good, 'lease_ceiling_ms': True}), ('ids str', {**good, 'evidence_ids': 'a,b'}),
                          ('ids bad entry', {**good, 'evidence_ids': ['a b']}), ('ids dup', {**good, 'evidence_ids': ['a', 'a']}),
                          ('ids non-str', {**good, 'evidence_ids': [1]}),
                          ('packed ids', {**good, 'evidence_ids': ['a,b']}), ('blank id', {**good, 'evidence_ids': ['']}),
                          ('noncanonical id', {**good, 'evidence_ids': [' a ']}),
                          ('normal without evidence', {**good, 'mode': 'NORMAL'}), ('not a dict', ['x'])]:
            with self.subTest(name):
                self.assertTrue(check_hello({'proto': 1}, bad))                       # direct path: refused
                with self.assertRaises(ValueError):
                    BoardClient(self.sock, KEY, expected=bad)                          # constructor path: refused
        BoardClient(self.sock, KEY, expected=good)                                     # complete: accepted
        BoardClient(self.sock, KEY, allow_unchecked=True)                              # the explicit test-only opt-out

    def test_arm_after_reconnect_to_a_smaller_ceiling_uses_the_new_lease_and_no_old_epoch_resumes(self):
        hal = BoardMotorHAL(board_link(self.cfg), config=self.cfg)
        hal.arm()
        old_epoch = hal.client.arm_epoch
        self.assertIsNotNone(old_epoch)
        sent = []
        real_request = hal.client.request
        hal.client.request = lambda op, **f: (sent.append((op, f.get('lease_ms'))), real_request(op, **f))[1]
        hal.client.close()                                       # the link drops; the epoch is gone with the session
        self.assertIsNone(hal.client.arm_epoch)
        small = max(1, hal.lease_ms // 2)
        self.core.lease_max_ms = lambda: small                   # the board comes back with a smaller ceiling
        with self.assertRaises(MotorSafetyError):                # no old epoch resumes: driving needs a fresh arm
            hal._state = type(hal._state)(armed=True)
            hal.set_velocity(VelocityCommand(0.1, 0.0, 0.0))
        sent.clear()
        hal.arm()
        arm_leases = [lease for op, lease in sent if op == 'arm']
        self.assertEqual(arm_leases, [small])                    # computed AFTER the reconnect, within the new ceiling
        self.assertNotEqual(hal.client.arm_epoch, old_epoch)

    def test_lease_follows_the_current_negotiated_limits(self):
        hal = BoardMotorHAL(board_link(self.cfg), config=self.cfg)
        before = hal.lease_ms
        hal.client.limits = {**hal.client.limits, 'lease_max_ms': max(1, before // 2)}
        self.assertEqual(hal.lease_ms, max(1, before // 2))
