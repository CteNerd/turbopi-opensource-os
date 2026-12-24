"""E4.9: the physical E-stop key reaches the board only through its input path (L1 SIMULATION; not physical-safety evidence).

The key id is a symbol: mapping it to a real key/GPIO needs hardware evidence (E1.1, E4.6) and is not asserted here."""
import os
import socket
import tempfile
import time
import unittest

from board.core import KEY_RELEASE_DEBOUNCE_MS
from board.server import BoardServer
from board.test_sim_board import Cli, advance, make_core


class TestEstopKey(unittest.TestCase):
    def setUp(self):
        self.core, self.clock = make_core()
        self.cli = Cli(self.core)
        self.key = self.core.estop_key_id

    def armed(self):
        self.assertTrue(self.cli.arm()['ok'])
        self.cli.send('drive', arm_epoch=self.cli.epoch, vx=0.5, vy=0.0, wz=0.0, lease_ms=500, source='operator')

    def test_press_while_armed_and_driving_zeroes_output_and_latches_with_source_key(self):
        self.armed()
        advance(self.core, self.clock, 200)
        self.assertTrue(any(d != 0 for d in self.core.output.duty))
        self.core.key_event(self.key, True)
        self.assertEqual(self.core.state, 'ESTOP')
        self.assertEqual(list(self.core.output.duty), [0.0] * 4)
        self.assertFalse(self.core.armed)
        self.assertEqual([e['source'] for e in self.core.events if e['event'] == 'estop_latched'], ['key'])
        self.assertEqual(self.cli.send('drive', arm_epoch=self.cli.epoch, vx=0.5, vy=0.0, wz=0.0, lease_ms=500, source='operator')['ok'], False)

    def test_no_clear_while_pressed_nor_inside_the_release_debounce_then_clear_needs_a_fresh_grant(self):
        self.core.key_event(self.key, True)
        self.assertEqual(self.cli.clear_estop()['error'], 'E_ESTOP')
        self.core.key_event(self.key, False)                                   # released, but not yet stable
        self.assertEqual(self.cli.clear_estop()['error'], 'E_ESTOP')
        advance(self.core, self.clock, KEY_RELEASE_DEBOUNCE_MS + 40)
        self.assertTrue(self.cli.clear_estop()['ok'])                          # still needs the operator's grant
        self.assertEqual(self.core.state, 'DISARMED')                          # never re-arms by itself
        self.assertFalse(self.core.armed)

    def test_contact_bounce_cannot_allow_a_clear(self):
        self.core.key_event(self.key, True)
        for _ in range(5):
            self.core.key_event(self.key, False)
            advance(self.core, self.clock, KEY_RELEASE_DEBOUNCE_MS // 2)       # less than the debounce window
            self.core.key_event(self.key, True)                                # bounces back down
        self.assertEqual(self.cli.clear_estop()['error'], 'E_ESTOP')
        self.core.key_event(self.key, False)
        advance(self.core, self.clock, KEY_RELEASE_DEBOUNCE_MS + 40)
        self.assertTrue(self.cli.clear_estop()['ok'])

    def test_press_is_not_debounced(self):
        self.armed()
        self.core.key_event(self.key, True)
        self.assertEqual(self.core.state, 'ESTOP')                             # latched with no clock advance

    def test_other_keys_never_latch_or_release(self):
        self.core.key_event('some_other_key', True)
        self.assertEqual(self.core.state, 'DISARMED')
        self.core.key_event(self.key, True)
        self.core.key_event('some_other_key', False)
        advance(self.core, self.clock, 200)
        self.assertEqual(self.cli.clear_estop()['error'], 'E_ESTOP')

    def test_client_cannot_claim_the_key_source(self):
        out = self.cli.send('estop', source='key')
        self.assertEqual((out['ok'], out['error']), (False, 'E_PROTO'))
        self.assertEqual(self.core.state, 'DISARMED')
        self.assertFalse(self.core.estop_key_pressed)                          # a spoof cannot pin the E-stop latched
        self.assertTrue(self.cli.send('estop', source='operator')['ok'])
        self.assertTrue(self.cli.clear_estop()['ok'])                          # software E-stop clears without any key

    def test_key_held_at_boot_latches_estop_before_anything_is_accepted(self):
        from board.core import BoardCore
        from board.test_sim_board import BOOT, FakeClock
        from config import validate
        clock = FakeClock()
        core = BoardCore(clock=clock, config=validate({}), boot_id=BOOT)
        core.key_event(core.estop_key_id, True)                                # sampled before start
        core.start()
        self.assertEqual(core.state, 'ESTOP')
        cli = Cli(core)
        self.assertEqual(cli.arm()['error'], 'E_ESTOP')
        self.assertEqual(cli.clear_estop()['error'], 'E_ESTOP')

    def test_latch_survives_restart_while_the_key_is_pressed_or_not(self):
        with tempfile.TemporaryDirectory() as d:
            core, clock = make_core(state_dir=d)
            core.key_event(core.estop_key_id, True)
            core2, _ = make_core(state_dir=d)
            self.assertEqual(core2.state, 'ESTOP')                             # persisted, no auto-resume

    def test_key_press_latches_even_with_the_control_worker_stalled(self):
        with tempfile.TemporaryDirectory() as d:
            core, clock = make_core(state_dir=d)
            path = os.path.join(d, 'c.sock')
            srv = BoardServer(core, path, run_loop=False)
            srv.start()
            self.addCleanup(srv.stop)
            srv.paused.set()                                                   # worker held: the queue cannot drain
            s = socket.socket(socket.AF_UNIX)
            s.connect(path)
            self.addCleanup(s.close)
            s.sendall(b'{"v":1,"seq":1,"op":"hello","client":"synthetic-client","proto":[1],"role":"control"}\n')
            time.sleep(0.1)
            srv.paused.clear()
            time.sleep(0.2)
            srv.paused.set()
            core.key_event(core.estop_key_id, True)                            # works with the worker stalled
            self.assertEqual(core.state, 'ESTOP')
            self.assertEqual(list(core.output.duty), [0.0] * 4)


if __name__ == '__main__':
    unittest.main()
