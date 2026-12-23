"""E5.2-E5.4 integration: authN/authZ on every route, cookie+CSRF, tickets, WS validation, revocation, TLS.

L1 simulation: real loopback HTTP/WS servers against a simulated arbiter. No hardware, no external network."""
import asyncio
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from config import validate  # noqa: E402
from control import ControlArbiter, ControlWebSocketBridge  # noqa: E402
from main import APIHandler, build_ws_handler  # noqa: E402
from security import pairing, policy  # noqa: E402
from security.auth import ClientStore  # noqa: E402
from security.service import AuthService  # noqa: E402
from security.tls import make_http_server, require_transport, server_context  # noqa: E402


class Clock:
    t = 5000.0

    def __call__(self):
        return self.t


class AuthRig(unittest.TestCase):
    secure_cookie = False

    def setUp(self):
        # The route origin checks read the process-wide startup config; never leak a snapshot into other modules.
        from config import runtime
        saved = dict(runtime._active)
        runtime._active.update(fingerprint=None, config=None, error=None, startup=None, restart=())
        self.addCleanup(lambda: (runtime._active.clear(), runtime._active.update(saved)))
        self.dir = tempfile.mkdtemp(prefix='jauth')
        self.clock = Clock()
        self.store = ClientStore(os.path.join(self.dir, 'clients.json'), clock=self.clock)
        self.auth = AuthService(self.store, self.dir, secure_cookie=self.secure_cookie)
        self.arbiter = ControlArbiter(config=validate({}))
        self.bridge = ControlWebSocketBridge(self.arbiter)
        for p in (patch.object(APIHandler, '_auth', self.auth), patch.object(APIHandler, '_control_arbiter', self.arbiter)):
            p.start()
            self.addCleanup(p.stop)
        self.server = self.make_server()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self._stop_http)
        self.port = self.server.server_address[1]
        self.tokens = {}
        for role in ('viewer', 'operator', 'admin'):
            self.tokens[role] = self.store.issue(role, role, 3600)[1]

    def make_server(self):
        return make_http_server('127.0.0.1', 0, APIHandler, None)

    def _stop_http(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, token=None, headers=None, body=None, conn=None):
        h = dict(headers or {})
        if token:
            h['Authorization'] = f'Bearer {token}'
        if method == 'POST':
            h.setdefault('Origin', f'http://127.0.0.1:{self.port}')     # same-origin UI; origin checks stay on
        if body is not None:
            body = json.dumps(body)
            h['Content-Type'] = 'application/json'
        c = conn or http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        try:
            payload = json.loads(data) if data else {}
        except ValueError:
            payload = {}
        return r.status, payload, r

    def arm(self, token, key='arm-key-0001'):
        _, c, _ = self.request('POST', '/control/confirm', token, body={'action': '/control/arm'})
        return self.request('POST', '/control/arm', token,
                            {'X-Confirm-Token': c['confirm_token'], 'Idempotency-Key': key})


MUTATING = [r for r in policy.ROLES if r[0] == 'POST' and r[1] not in ('/auth/logout',)]


class TestRouteMatrix(AuthRig):
    def credentials(self):
        _, expired = self.store.issue('old', 'admin', 10)
        revoked_id, revoked = self.store.issue('gone', 'admin', 3600)
        self.store.revoke(revoked_id)
        _, core = self.store.issue('core', 'admin', 3600, audience='core')
        self.clock.t += 11
        return {'none': None, 'garbage': 'jt1.nope.nope', 'expired': expired, 'revoked': revoked, 'core-audience': core}

    def test_every_mutating_route_rejects_missing_expired_revoked_garbage_and_core_credentials(self):
        creds = self.credentials()
        self.tokens = {r: self.store.issue(r, r, 3600)[1] for r in ('viewer', 'operator', 'admin')}   # fresh after clock jump
        for method, path in MUTATING + [('POST', '/not/a/route'), ('POST', '/system/format-everything')]:
            for label, tok in creds.items():
                self.auth.limiter.success('127.0.0.1')                # isolate the matrix from back-off
                status, _, _ = self.request(method, path, tok, body={})
                self.assertEqual(status, 401, f'{method} {path} with {label}')

    def test_every_protected_read_rejects_missing_credentials(self):
        for method, path in [r for r in policy.ROLES if r[0] == 'GET'] + [('GET', '/unlisted/read')]:
            status, _, _ = self.request(method, path)
            self.assertEqual(status, 401, path)

    def test_wrong_role_is_403_and_unknown_mutating_routes_need_admin(self):
        for (method, path), need in policy.ROLES.items():
            for role in ('viewer', 'operator'):
                from security.auth import ROLE_RANK
                if ROLE_RANK[role] >= ROLE_RANK[need] or method != 'POST' or path in ('/auth/logout',):
                    continue
                status, payload, _ = self.request('POST', path, self.tokens[role], body={})
                self.assertEqual(status, 403, f'{role} on {path}')
                self.assertEqual(payload['error'], 'forbidden')
        status, _, _ = self.request('POST', '/brand/new', self.tokens['operator'], body={})
        self.assertEqual(status, 403)

    def test_camera_and_telemetry_need_viewer(self):
        for path in ('/video/stream', '/video/stats', '/control/state'):
            self.assertEqual(self.request('GET', path)[0], 401)
        self.assertEqual(self.request('GET', '/control/state', self.tokens['viewer'])[0], 200)

    def test_health_is_public_liveness_and_default_deny_without_auth_service(self):
        self.assertEqual(self.request('GET', '/health')[0], 200)
        with patch.object(APIHandler, '_auth', None):
            self.assertEqual(self.request('GET', '/control/state', self.tokens['admin'])[0], 503)
            self.assertEqual(self.request('POST', '/control/estop', self.tokens['admin'])[0], 503)
            self.assertEqual(self.request('GET', '/health')[0], 200)


class TestSessionsAndGestures(AuthRig):
    def test_cookie_login_flags_and_csrf(self):
        status, payload, r = self.request('POST', '/auth/login', body={'token': self.tokens['operator']})
        self.assertEqual(status, 200)
        cookie = r.getheader('Set-Cookie')
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        sess = cookie.split(';')[0]
        self.assertEqual(self.request('GET', '/control/state', headers={'Cookie': sess})[0], 200)
        status, body, _ = self.request('POST', '/control/estop', headers={'Cookie': sess})
        self.assertEqual((status, body['error']), (403, 'csrf'))
        status, _, _ = self.request('POST', '/control/estop', headers={'Cookie': sess, 'X-CSRF-Token': payload['csrf']})
        self.assertEqual(status, 200)
        self.assertTrue(self.arbiter.estop_latched)

    def test_session_dies_with_revocation(self):
        cid, token = self.store.issue('x', 'operator', 3600)
        _, _, r = self.request('POST', '/auth/login', body={'token': token})
        sess = r.getheader('Set-Cookie').split(';')[0]
        self.assertEqual(self.request('GET', '/control/state', headers={'Cookie': sess})[0], 200)
        self.store.revoke(cid)
        self.assertEqual(self.request('GET', '/control/state', headers={'Cookie': sess})[0], 401)

    def test_arm_requires_fresh_single_use_confirmation_and_idempotency_key(self):
        op = self.tokens['operator']
        status, body, _ = self.request('POST', '/control/arm', op, {'Idempotency-Key': 'arm-key-0001'})
        self.assertEqual((status, body['error']), (403, 'confirmation_required'))
        _, c, _ = self.request('POST', '/control/confirm', op, body={'action': '/control/arm'})
        status, body, _ = self.request('POST', '/control/arm', op, {'X-Confirm-Token': c['confirm_token']})
        self.assertEqual((status, body['error']), (400, 'idempotency_key_required'))
        status, body, _ = self.arm(op, 'arm-key-0002')
        self.assertEqual((status, body.get('status')), (200, 'armed'))
        status, body, _ = self.arm(op, 'arm-key-0002')                       # replayed idempotency key
        self.assertEqual((status, body['error']), (409, 'replayed'))
        status, body, _ = self.request('POST', '/control/arm', op, {'X-Confirm-Token': c['confirm_token'],
                                                                     'Idempotency-Key': 'arm-key-0003'})
        self.assertEqual((status, body['error']), (403, 'confirmation_required'))   # a used confirmation is dead

    def test_viewer_can_engage_estop_but_not_clear_it(self):
        v = self.tokens['viewer']
        self.assertEqual(self.request('POST', '/control/estop', v)[0], 200)
        self.assertTrue(self.arbiter.estop_latched)
        self.assertEqual(self.request('POST', '/control/estop/reset', v)[0], 403)

    def test_estop_is_never_locked_out_but_everything_else_is(self):
        for _ in range(8):
            self.request('GET', '/control/state', 'jt1.bad.bad')
        status, _, r = self.request('GET', '/control/state', self.tokens['viewer'])
        self.assertEqual(status, 429)
        self.assertIsNotNone(r.getheader('Retry-After'))
        self.assertEqual(self.request('POST', '/auth/login', body={'token': 'x'})[0], 429)
        self.assertEqual(self.request('POST', '/control/estop', self.tokens['viewer'])[0], 200)

    def test_physical_presence_pairing_over_http(self):
        self.assertEqual(self.request('POST', '/auth/pair', body={'code': 'ABCDEFGH', 'name': 'x'})[0], 403)
        code = pairing.open_window(self.dir)
        status, body, _ = self.request('POST', '/auth/pair', body={'code': code, 'name': 'tablet'})
        self.assertEqual((status, body['role']), (200, 'operator'))
        self.assertEqual(self.request('GET', '/control/state', body['token'])[0], 200)
        self.assertEqual(self.request('POST', '/auth/pair', body={'code': code, 'name': 'again'})[0], 403)

    def test_oversized_or_invalid_login_bodies_are_rejected(self):
        self.assertEqual(self.request('POST', '/auth/login', body={'token': 'x' * 5000})[0], 400)
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        c.request('POST', '/auth/login', body='[1]', headers={'Content-Length': '3'})
        self.assertEqual(c.getresponse().status, 400)


class TestWebSocket(AuthRig):
    def setUp(self):
        super().setUp()
        from websockets.server import serve
        self.ready = threading.Event()
        self.stop = {}
        handler = build_ws_handler(self.bridge, 8081, auth=self.auth)

        def run():
            async def runner():
                self.stop['ev'] = asyncio.Event()
                self.stop['loop'] = asyncio.get_running_loop()
                async with serve(handler, '127.0.0.1', 0, subprotocols=['jarvis.v1'], max_size=4096) as srv:
                    self.ws_port = srv.sockets[0].getsockname()[1]
                    self.ready.set()
                    await self.stop['ev'].wait()
            asyncio.run(runner())
        self.thread = threading.Thread(target=run)
        self.thread.start()
        self.assertTrue(self.ready.wait(10))
        self.addCleanup(self._stop_ws)
        self.origin = 'http://127.0.0.1:%d' % self.port

    def _stop_ws(self):
        self.stop['loop'].call_soon_threadsafe(self.stop['ev'].set)
        self.thread.join(10)

    def ticket(self, role='operator', origin=None):
        status, body, _ = self.request('POST', '/ws/ticket', self.tokens[role], {'Origin': origin or self.origin,
                                                                                  'Host': f'127.0.0.1:{self.port}'})
        return status, body

    def connect(self, ticket, origin=None):
        from websockets.sync.client import connect
        return connect(f'ws://127.0.0.1:{self.ws_port}/ws/control', origin=origin or self.origin, open_timeout=5,
                       subprotocols=['jarvis.v1', f'ticket.{ticket}'])

    def closed_code(self, ticket, origin=None):
        from websockets.exceptions import ConnectionClosed, InvalidStatus, InvalidHandshake
        try:
            with self.connect(ticket, origin) as ws:
                ws.recv(timeout=3)
        except ConnectionClosed as exc:
            return exc.rcvd.code if exc.rcvd else 1006
        except (InvalidHandshake, InvalidStatus, OSError):
            return 'rejected'
        return None

    def test_ticket_handshake_and_message_flow(self):
        status, body = self.ticket()
        self.assertEqual(status, 200)
        with self.connect(body['ticket']) as ws:
            self.assertEqual(ws.subprotocol, 'jarvis.v1')
            ws.send(json.dumps({'type': 'heartbeat', 'seq': 1}))
            self.assertEqual(json.loads(ws.recv(timeout=3))['status'], 'ok')
            ws.send(json.dumps({'type': 'heartbeat', 'seq': 1}))                      # replayed seq
            self.assertEqual(json.loads(ws.recv(timeout=3))['message'], 'replayed_seq')
            ws.send(json.dumps({'type': 'stop', 'seq': 2, 'surprise': 1}))            # unknown field
            self.assertEqual(json.loads(ws.recv(timeout=3))['message'], 'unknown_field')
            ws.send(json.dumps({'type': 'stop', 'seq': 3}))
            self.assertEqual(json.loads(ws.recv(timeout=3))['status'], 'stopped')

    def test_ticket_is_single_use_and_missing_or_forged_tickets_are_refused(self):
        _, body = self.ticket()
        with self.connect(body['ticket']) as ws:
            ws.send(json.dumps({'type': 'heartbeat', 'seq': 1}))
            ws.recv(timeout=3)
        self.assertIn(self.closed_code(body['ticket']), (1008, 'rejected'))           # replay
        self.assertIn(self.closed_code('wt1.' + 'a' * 32), (1008, 'rejected'))         # forged

    def test_ticket_bound_to_origin_and_role(self):
        _, body = self.ticket()
        self.assertIn(self.closed_code(body['ticket'], origin='http://127.0.0.1:9'), (1008, 'rejected'))
        status, _ = self.ticket('viewer')
        self.assertEqual(status, 403)                                                  # viewers cannot control
        status, _ = self.ticket(origin='http://evil.example')
        self.assertEqual(status, 403)

    def test_revocation_closes_the_socket_within_a_second_and_disarms(self):
        cid, token = self.store.issue('rev', 'operator', 3600)
        self.arm(token)
        self.assertTrue(self.arbiter.get_state().armed)
        _, body, _ = self.request('POST', '/ws/ticket', token, {'Origin': self.origin, 'Host': f'127.0.0.1:{self.port}'})
        from websockets.exceptions import ConnectionClosed
        with self.connect(body['ticket']) as ws:
            ws.send(json.dumps({'type': 'heartbeat', 'seq': 1}))
            ws.recv(timeout=3)
            started = time.monotonic()
            self.store.revoke(cid)
            with self.assertRaises(ConnectionClosed):
                ws.recv(timeout=3)
            self.assertLess(time.monotonic() - started, 1.2)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and self.arbiter.get_state().armed:
            time.sleep(0.02)
        self.assertFalse(self.arbiter.get_state().armed)                               # close while controlling = STOP + DISARM

    def test_handler_refuses_everything_without_auth_unless_a_test_opts_in(self):
        handler = build_ws_handler(self.bridge, 8081)

        class FakeWS:
            request_headers = {'Origin': 'http://localhost:8081', 'Host': 'localhost:8765'}
            path = '/ws/control'
            closed = None

            async def close(self, code, reason):
                self.closed = (code, reason)
        ws = FakeWS()
        asyncio.run(handler(ws))
        self.assertEqual(ws.closed[0], 1008)


@unittest.skipUnless(shutil.which('openssl'), 'openssl not available')
class TestTLS(AuthRig):
    secure_cookie = True

    def make_server(self):
        self.cert, self.key = os.path.join(self.dir, 'c.pem'), os.path.join(self.dir, 'k.pem')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=localhost',
                        '-addext', 'subjectAltName=DNS:localhost,IP:127.0.0.1', '-keyout', self.key, '-out', self.cert],
                       check=True, capture_output=True)
        return make_http_server('127.0.0.1', 0, APIHandler, server_context(self.cert, self.key))

    def https(self):
        ctx = ssl.create_default_context(cafile=self.cert)
        return http.client.HTTPSConnection('localhost', self.port, timeout=5, context=ctx)

    def test_tls_serves_authenticated_requests_and_cookie_is_secure(self):
        status, _, r = self.request('POST', '/auth/login', body={'token': self.tokens['viewer']}, conn=self.https())
        self.assertEqual(status, 200)
        self.assertIn('Secure', r.getheader('Set-Cookie'))
        self.assertEqual(self.request('GET', '/control/state', self.tokens['viewer'], conn=self.https())[0], 200)

    def test_plaintext_on_the_tls_port_gets_nothing(self):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        with self.assertRaises((http.client.HTTPException, OSError)):
            c.request('GET', '/health')
            c.getresponse().read()

    def test_silent_client_cannot_block_accept(self):
        import socket
        s = socket.create_connection(('127.0.0.1', self.port))
        self.addCleanup(s.close)
        self.assertEqual(self.request('GET', '/control/state', self.tokens['viewer'], conn=self.https())[0], 200)


class TestTransportPolicy(unittest.TestCase):
    def test_plaintext_only_on_loopback(self):
        self.assertIsNone(require_transport('127.0.0.1', '', ''))
        for host in ('0.0.0.0', '192.0.2.10', 'robot.local'):
            with self.assertRaises(PermissionError):
                require_transport(host, '', '')
        with self.assertRaises(PermissionError):
            require_transport('127.0.0.1', '/x.pem', '')


if __name__ == '__main__':
    unittest.main()
