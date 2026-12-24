"""MVP 2 teleoperation interface: static page contract and the exact browser protocol, end to end.

L1 SIMULATION: real loopback HTTP and WebSocket servers, the real auth service, the real arbiter, the board
client and the simulated jarvis-board. It replays the call sequence teleop.js makes. No hardware."""
import asyncio
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from board.core import BoardCore  # noqa: E402
from board.server import BoardServer  # noqa: E402
from config import runtime, validate  # noqa: E402
from control import ControlArbiter, ControlWebSocketBridge  # noqa: E402
from hal.board_hal import reset_board_links  # noqa: E402
from hal.head import create_head_hal_from_env  # noqa: E402
from hal.motor import create_motor_hal_from_env  # noqa: E402
from main import APIHandler, TELEOP_ASSETS, TELEOP_DIR, build_ws_handler  # noqa: E402
from security.auth import ClientStore  # noqa: E402
from security.service import AuthService  # noqa: E402
from security.tls import make_http_server  # noqa: E402

KEY = bytes(range(32))
UI = os.path.abspath(TELEOP_DIR)


class TestStaticContract(unittest.TestCase):
    def read(self, name):
        return open(os.path.join(UI, name), encoding='utf-8').read()

    def test_every_served_asset_exists_and_is_public_policy(self):
        from security import policy
        for path, (name, _) in TELEOP_ASSETS.items():
            self.assertTrue(os.path.isfile(os.path.join(UI, name)), name)
            self.assertTrue(policy.is_public('GET', path), path)

    def test_page_has_the_controls_the_script_binds_and_the_mobile_viewport(self):
        html, js = self.read('index.html'), self.read('teleop.js')
        for ident in set(re.findall(r"\$\('([A-Za-z]+)'\)", js)):
            self.assertIn(f'id="{ident}"', html, f'teleop.js uses #{ident}')
        for needed in ('estopBtn', 'armBtn', 'disarmBtn', 'movePad', 'turnPad', 'headPad', 'stateBadge', 'simBadge',
                       'battery', 'link', 'video', 'tokenInput'):
            self.assertIn(f'id="{needed}"', html)
        self.assertIn('viewport-fit=cover', html)
        self.assertIn('width=device-width', html)
        self.assertIn('aspect-ratio:16/9', self.read('teleop.css').replace(' ', ''))

    def test_no_inline_script_no_external_origin_no_storage_of_credentials(self):
        html, js = self.read('index.html'), self.read('teleop.js')
        self.assertNotRegex(html, r'<script(?![^>]*\bsrc=)[^>]*>')            # CSP: script-src 'self'
        self.assertNotRegex(html.replace('http://www.w3.org', ''), r'https?://')
        self.assertNotIn('onclick=', html)
        for name in ('teleop.js', 'teleop_logic.js'):
            src = self.read(name)
            self.assertNotRegex(src, r'localStorage|sessionStorage|document\.cookie|eval\(|innerHTML')
        self.assertIn('pointercancel', js)                                       # release paths all stop
        self.assertIn('visibilitychange', js)

    @unittest.skipUnless(shutil.which('node'), 'node not available')
    def test_node_logic_tests(self):
        out = subprocess.run(['node', '--test', os.path.join(UI, 'teleop_logic.test.js'), os.path.join(UI, 'teleop_controller.test.js')], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


class Browser(unittest.TestCase):
    """Drives the API exactly as teleop.js does."""

    def setUp(self):
        saved = dict(runtime._active)
        runtime._active.update(fingerprint=None, config=None, error=None, startup=None, restart=())
        self.addCleanup(lambda: (runtime._active.clear(), runtime._active.update(saved)))
        reset_board_links()
        self.dir = tempfile.mkdtemp(prefix='jtu')
        sock, keyfile = os.path.join(self.dir, 'c.sock'), os.path.join(self.dir, 'key')
        with open(os.open(keyfile, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as fh:
            fh.write(KEY.hex())
        self.core = BoardCore(clock=time.monotonic, config=validate({}), state_dir=self.dir, grant_key=KEY)
        self.core.start()
        self.board = BoardServer(self.core, sock)
        self.board.start()
        cfg = validate({'HAL_MOTOR_BACKEND': 'board', 'HAL_HEAD_BACKEND': 'board', 'BOARD_SOCKET': sock,
                        'BOARD_GRANT_KEY_FILE': keyfile})
        self.lease_s = cfg['CONTROL_LEASE_MS'] / 1000.0
        self.arbiter = ControlArbiter(motor_hal=create_motor_hal_from_env(cfg), head_hal=create_head_hal_from_env(cfg),
                                      config=cfg)
        self.bridge = ControlWebSocketBridge(self.arbiter)
        self.store = ClientStore(os.path.join(self.dir, 'clients.json'))
        self.auth = AuthService(self.store, self.dir, secure_cookie=False)
        for p in (patch.object(APIHandler, '_auth', self.auth), patch.object(APIHandler, '_control_arbiter', self.arbiter)):
            p.start()
            self.addCleanup(p.stop)
        self.http = make_http_server('127.0.0.1', 0, APIHandler, None)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.port = self.http.server_address[1]
        self.origin = f'http://127.0.0.1:{self.port}'
        from websockets.server import serve
        ready, self.stop = threading.Event(), {}
        handler = build_ws_handler(self.bridge, 8081, auth=self.auth)

        def run():
            async def runner():
                self.stop['ev'], self.stop['loop'] = asyncio.Event(), asyncio.get_running_loop()
                async with serve(handler, '127.0.0.1', 0, subprotocols=['jarvis.v1'], max_size=4096) as srv:
                    self.ws_port = srv.sockets[0].getsockname()[1]
                    ready.set()
                    while not self.stop['ev'].is_set():
                        self.arbiter.check_safety()          # the production safety loop cadence (main.py)
                        await asyncio.sleep(0.05)
            asyncio.run(runner())
        self.wst = threading.Thread(target=run)
        self.wst.start()
        self.assertTrue(ready.wait(10))
        self.addCleanup(self._down)
        self.token = self.store.issue('demo-operator', 'operator', 3600)[1]
        self.cookie = None
        self.csrf = None

    def _down(self):
        self.stop['loop'].call_soon_threadsafe(self.stop['ev'].set)
        self.wst.join(10)
        self.http.shutdown()
        self.http.server_close()
        reset_board_links()
        self.board.shutdown()

    def call(self, method, path, body=None, headers=None):
        h = {'Origin': self.origin, **(headers or {})}
        if self.cookie:
            h['Cookie'] = self.cookie
        if method != 'GET' and self.csrf:
            h['X-CSRF-Token'] = self.csrf
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        data = r.read()
        return r.status, (json.loads(data) if data and r.getheader('Content-Type', '').startswith('application/json') else data), r

    def login(self, token=None):
        status, _, r = self.call('POST', '/auth/login', {'token': token or self.token})
        self.assertEqual(status, 200)
        self.cookie = r.getheader('Set-Cookie').split(';')[0]
        status, me, _ = self.call('GET', '/auth/me')
        self.csrf = me['csrf']
        return me

    def two_step(self, path, key):
        _, c, _ = self.call('POST', '/control/confirm', {'action': path})
        return self.call('POST', path, headers={'X-Confirm-Token': c['confirm_token'], 'Idempotency-Key': key})

    def connect(self):
        from websockets.sync.client import connect
        _, t, _ = self.call('POST', '/ws/ticket')
        self.assertEqual(t['ws_port'], runtime.startup_config()['API_WS_PORT'])
        ws = connect(f'ws://127.0.0.1:{self.ws_port}/ws/control', origin=self.origin, open_timeout=5,
                     subprotocols=[t['subprotocol'], 'ticket.' + t['ticket']])
        self.seq = 0
        self.addCleanup(ws.close)
        return ws

    def send(self, ws, **msg):
        self.seq += 1
        ws.send(json.dumps({**msg, 'seq': self.seq}))
        return json.loads(ws.recv(timeout=3))

    def state(self):
        return self.call('GET', '/control/state')[1]

    def wait_for(self, cond, timeout=2.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.02)
        return cond()

    def duty(self):
        return tuple(self.core.output.duty)

    def arm(self):
        status, body, _ = self.two_step('/control/arm', 'ui-arm-' + os.urandom(4).hex())
        self.assertEqual((status, body['status']), (200, 'armed'), body)
        return body['arm_epoch']


class TestTeleopFlow(Browser):
    def test_static_page_is_public_with_security_headers_and_api_is_not(self):
        status, body, r = self.call('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(b'JARVIS', body)
        csp = r.getheader('Content-Security-Policy')
        self.assertIn("script-src 'self'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        img_src = [d for d in csp.split(';') if d.strip().startswith('img-src')][0]
        self.assertIn('blob:', img_src)                                     # the page paints camera frames from blob: URLs (real-browser finding)
        self.assertNotIn('*', img_src)
        self.assertEqual(r.getheader('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(r.getheader('Cache-Control'), 'no-store')
        for path in ('/teleop.js', '/teleop_logic.js', '/teleop.css'):
            self.assertEqual(self.call('GET', path)[0], 200)
        self.assertEqual(self.call('GET', '/control/state')[0], 401)           # data is never public
        self.assertEqual(self.call('GET', '/video/stream')[0], 401)

    def test_login_restores_after_reload_and_bad_token_fails(self):
        self.assertEqual(self.call('POST', '/auth/login', {'token': 'jt1.x.y'})[0], 401)
        me = self.login()
        self.assertEqual((me['role'], bool(me['csrf'])), ('operator', True))
        self.csrf = None                                                       # a reload forgets memory, cookie remains
        _, me2, _ = self.call('GET', '/auth/me')
        self.assertEqual(me2['csrf'], me['csrf'])

    def test_state_shows_simulated_backend_and_disarmed_before_arming(self):
        self.login()
        st = self.state()
        self.assertEqual((st['motor_backend'], st['armed'], st['estop_latched']), ('sim', False, False))
        self.assertIn('battery', st)

    def test_hold_to_drive_with_strafe_then_release_stops(self):
        self.login()
        epoch = self.arm()
        ws = self.connect()
        reply = self.send(ws, type='drive', linear=0.0, lateral=0.25, angular=0.0, arm_epoch=epoch)
        self.assertEqual((reply['status'], reply['lateral_mps']), ('ok', 0.25))
        time.sleep(0.4)
        fl, fr, rl, rr = self.duty()
        self.assertTrue(fl < 0 < fr and rl > 0 > rr, self.duty())              # mecanum strafe: diagonal pairs oppose
        self.assertEqual(self.state()['lateral_mps'], 0.25)                    # telemetry carries the accepted strafe
        self.assertEqual(self.send(ws, type='stop')['status'], 'stopped')      # finger lifted
        self.assertTrue(self.wait_for(lambda: self.duty() == (0.0, 0.0, 0.0, 0.0)))
        self.assertEqual(self.state()['lateral_mps'], 0.0)
        self.assertTrue(self.core.armed)                                       # stop keeps ARMED; no auto-disarm surprise

    def test_forward_and_turn_are_distinct_wheel_patterns(self):
        self.login()
        epoch = self.arm()
        ws = self.connect()
        self.send(ws, type='drive', linear=0.25, lateral=0.0, angular=0.0, arm_epoch=epoch)
        time.sleep(0.4)
        fwd = self.duty()
        self.assertTrue(all(d > 0 for d in fwd), fwd)
        self.send(ws, type='stop')
        self.wait_for(lambda: self.duty() == (0.0, 0.0, 0.0, 0.0))
        time.sleep(0.05)
        self.send(ws, type='drive', linear=0.0, lateral=0.0, angular=0.6, arm_epoch=epoch)
        time.sleep(0.4)
        fl, fr, _, _ = self.duty()
        self.assertGreater(fl, fr)                                             # right turn: left side faster

    def test_heartbeats_keep_an_idle_armed_robot_armed_and_silence_disarms_it(self):
        self.login()
        self.arm()
        ws = self.connect()
        end = time.monotonic() + self.lease_s * 2.2
        while time.monotonic() < end:
            self.assertEqual(self.send(ws, type='heartbeat')['status'], 'ok')
            time.sleep(0.2)
        self.assertTrue(self.core.armed)
        self.assertEqual(self.state()['armed'], True)
        time.sleep(self.lease_s + 0.5)                                         # the page died: no heartbeats
        self.assertFalse(self.core.armed)                                      # lease expired at the board
        self.assertEqual(self.duty(), (0.0, 0.0, 0.0, 0.0))
        self.assertTrue(self.wait_for(lambda: self.state()['armed'] is False))  # the UI poll will show DISARMED

    def test_closing_the_control_channel_stops_and_disarms(self):
        self.login()
        epoch = self.arm()
        ws = self.connect()
        self.send(ws, type='drive', linear=0.2, lateral=0.0, angular=0.0, arm_epoch=epoch)
        time.sleep(0.3)
        ws.close()
        self.assertTrue(self.wait_for(lambda: not self.core.armed and self.duty() == (0.0, 0.0, 0.0, 0.0)))
        self.assertTrue(self.wait_for(lambda: self.state()['armed'] is False))
        status, body, _ = self.two_step('/control/arm', 'ui-rearm-0001')       # no auto-resume: explicit re-arm works
        self.assertEqual(body['status'], 'armed')

    def test_estop_from_the_page_latches_everywhere_and_clear_needs_the_two_step(self):
        self.login()
        epoch = self.arm()
        ws = self.connect()
        self.send(ws, type='drive', linear=0.2, lateral=0.0, angular=0.0, arm_epoch=epoch)
        time.sleep(0.2)
        self.send(ws, type='stop')                                             # the page zeroes first, then latches
        status, body, _ = self.call('POST', '/control/estop')
        self.assertEqual((status, body['status']), (200, 'estop_engaged'))
        self.assertTrue(self.core.estop and not self.core.armed)
        st = self.state()
        self.assertEqual((st['estop_latched'], st['armed']), (True, False))
        self.assertEqual(self.two_step('/control/arm', 'ui-arm-estop-1')[1]['status'], 'blocked')
        self.assertEqual(self.call('POST', '/control/estop/reset')[0], 403)    # no confirmation, no clear
        status, body, _ = self.two_step('/control/estop/reset', 'ui-clear-0001')
        self.assertEqual((status, body['status']), (200, 'estop_cleared'))
        self.assertFalse(self.core.estop)

    def test_viewer_sees_telemetry_but_cannot_control(self):
        viewer = self.store.issue('v', 'viewer', 3600)[1]
        self.login(viewer)
        self.assertEqual(self.state()['armed'], False)
        self.assertEqual(self.call('POST', '/ws/ticket')[0], 403)
        self.assertEqual(self.call('POST', '/control/confirm', {'action': '/control/arm'})[0], 403)
        self.assertEqual(self.call('POST', '/control/estop')[0], 200)          # but may always stop

    def test_head_pad_moves_the_camera_head_when_armed(self):
        self.login()
        epoch = self.arm()
        ws = self.connect()
        self.assertEqual(self.send(ws, type='head', pan_deg=20.0, tilt_deg=-10.0)['status'], 'ok')
        self.assertTrue(self.wait_for(lambda: abs(self.core.head[0] - 20.0) < 1.0))
        self.assertEqual(self.send(ws, type='head', center=True)['status'], 'ok')
        self.assertTrue(self.wait_for(lambda: abs(self.core.head[0]) < 1.0))

    def test_revoked_operator_loses_the_page_immediately(self):
        cid, tok = self.store.issue('temp', 'operator', 3600)
        self.login(tok)
        self.store.revoke(cid)
        self.assertEqual(self.call('GET', '/control/state')[0], 401)           # page shows the sign-in screen


if __name__ == '__main__':
    unittest.main()
