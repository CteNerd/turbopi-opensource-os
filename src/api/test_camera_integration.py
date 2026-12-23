"""MVP 2 camera integration: the MVP 1 camera service relayed through the API behind the single operator login.

L1 SIMULATION of the robot; the camera service is the real MVP 1 code over loopback with a stub camera (a
non-Fake HAL reports ``source: camera`` exactly like the real device would). No hardware, no robot, no network."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))

import camera.server as cs  # noqa: E402
from camera.upstream import CameraUpstream  # noqa: E402
from config import runtime, validate  # noqa: E402
from control import ControlArbiter  # noqa: E402
from hal.camera import BaseCameraHAL, CameraCalibration, CameraError, CameraFrame, FakeCameraHAL  # noqa: E402
from main import APIHandler  # noqa: E402
from security.auth import ClientStore  # noqa: E402
from security.service import AuthService  # noqa: E402
from security.tls import make_http_server  # noqa: E402

CAM_TOKEN = 'camera-service-token-0123456789abcdef'


class StubCamera(BaseCameraHAL):
    """Not a FakeCameraHAL, so the camera service labels it ``camera`` (real). ``fail`` simulates an unplug."""
    fail = False

    def get_frame(self):
        if StubCamera.fail:
            raise CameraError('simulated unplug')
        return CameraFrame(cs.SIM_JPEG, 1, 1, 'jpeg', 'now')


class Rig(unittest.TestCase):
    live = True

    def setUp(self):
        StubCamera.fail = False
        saved = dict(runtime._active)
        runtime._active.update(fingerprint=None, config=None, error=None, startup=None, restart=())
        self.addCleanup(lambda: (runtime._active.clear(), runtime._active.update(saved)))
        cal = CameraCalibration(16, 16, 30)
        self.source = cs.FrameSource(StubCamera(calibration=cal) if self.live else FakeCameraHAL(calibration=cal))
        self.source.start()
        self.cam_srv = cs.create_server('127.0.0.1', 0, self.source, cs.Auth(CAM_TOKEN))
        threading.Thread(target=self.cam_srv.serve_forever, daemon=True).start()
        self.cam_port = self.cam_srv.server_address[1]
        self.addCleanup(self._stop_camera)
        self.dir = tempfile.mkdtemp(prefix='jcam')
        self.store = ClientStore(os.path.join(self.dir, 'clients.json'))
        self.auth = AuthService(self.store, self.dir, secure_cookie=False)
        self.viewer = self.store.issue('v', 'viewer', 3600)[1]
        self.arbiter = ControlArbiter(config=validate({}))
        for p in (patch.object(APIHandler, '_auth', self.auth), patch.object(APIHandler, '_control_arbiter', self.arbiter),
                  patch.object(APIHandler, '_camera_upstream', CameraUpstream(f'http://127.0.0.1:{self.cam_port}', CAM_TOKEN, timeout=3))):
            p.start()
            self.addCleanup(p.stop)
        self.http = make_http_server('127.0.0.1', 0, APIHandler, None)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.port = self.http.server_address[1]
        self.addCleanup(lambda: (self.http.shutdown(), self.http.server_close()))

    def _stop_camera(self):
        try:
            self.cam_srv.shutdown()
            self.cam_srv.server_close()
        except OSError:
            pass
        self.source.stop()

    def get(self, path, token='viewer'):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=8)
        c.request('GET', path, headers={'Authorization': f'Bearer {self.viewer}'} if token == 'viewer' else {})
        r = c.getresponse()
        body = r.read()
        return r.status, body, r


class TestLiveCamera(Rig):
    def wait_frame(self):
        end = time.time() + 5
        while (self.source.latest()[1] is None or self.source.fps() <= 0) and time.time() < end:
            time.sleep(0.05)

    def test_video_needs_the_operator_login_not_the_camera_token(self):
        self.wait_frame()
        for path in ('/video/source', '/video/stream?frames=1'):
            self.assertEqual(self.get(path, token=None)[0], 401, path)

    def test_source_is_live_camera_while_motion_telemetry_stay_simulated(self):
        self.wait_frame()
        status, body, r = self.get('/video/source')
        info = json.loads(body)
        self.assertEqual((status, info['source'], info['available'], info['via']), (200, 'camera', True, 'camera-service'))
        self.assertGreater(info['fps'], 0)
        state = json.loads(self.get('/control/state')[1])
        self.assertEqual(state['motor_backend'], 'sim')                       # real picture, simulated robot: reported separately
        self.assertEqual(r.getheader('Cache-Control'), 'no-store')

    def test_stream_is_relayed_as_mjpeg_and_the_camera_token_never_reaches_the_browser(self):
        self.wait_frame()
        status, body, r = self.get('/video/stream?frames=3')
        self.assertEqual(status, 200)
        self.assertTrue(r.getheader('Content-Type').startswith('multipart/x-mixed-replace'))
        self.assertGreaterEqual(body.count(b'\xff\xd8'), 3)
        wire = repr(r.getheaders()).encode() + body + json.dumps(json.loads(self.get('/video/source')[1])).encode()
        self.assertNotIn(CAM_TOKEN.encode(), wire)

    def test_status_is_whitelisted_and_typed(self):
        self.wait_frame()
        with patch.object(CameraUpstream, '_get') as g:
            class R:
                status = 200
                def read(self, n): return json.dumps({'source': 'camera', 'available': True, 'fps': 9, 'error': 'x' * 500,
                                                      'token': CAM_TOKEN, 'extra': {'a': 1}}).encode()
            class C:
                def close(self): pass
            g.return_value = (C(), R())
            info = self.get('/video/source')[1]
        parsed = json.loads(info)
        self.assertEqual(set(parsed), {'source', 'available', 'fps', 'error', 'via'})
        self.assertEqual(len(parsed['error']), 120)
        self.assertNotIn(CAM_TOKEN.encode(), info)

    def test_unplugged_camera_becomes_unavailable_not_live(self):
        self.wait_frame()
        with patch.object(cs, 'STALE_S', 0.4):
            StubCamera.fail = True
            end = time.time() + 6
            info = {}
            while time.time() < end:
                info = json.loads(self.get('/video/source')[1])
                if not info['available']:
                    break
                time.sleep(0.2)
        self.assertFalse(info['available'])
        self.assertIn(info['source'], ('camera', 'unknown'))

    def test_service_down_or_refusing_is_reported_and_stream_is_502(self):
        self.wait_frame()
        with patch.object(APIHandler, '_camera_upstream', CameraUpstream(f'http://127.0.0.1:{self.cam_port}', 'x' * 30, timeout=3)):
            info = json.loads(self.get('/video/source')[1])
            self.assertEqual((info['available'], info['source']), (False, 'unknown'))
            self.assertIn('refused', info['error'])
            self.assertEqual(self.get('/video/stream?frames=1')[0], 502)
        self._stop_camera()
        info = json.loads(self.get('/video/source')[1])
        self.assertEqual((info['available'], info['source']), (False, 'unknown'))
        status, body, _ = self.get('/video/stream?frames=1')
        self.assertEqual((status, json.loads(body)['error']), (502, 'camera_unavailable'))

    def test_viewer_slots_are_bounded(self):
        import threading as t
        with patch.object(APIHandler, '_stream_slots', t.BoundedSemaphore(1)):
            APIHandler._stream_slots.acquire()
            status, _, r = self.get('/video/stream?frames=1')
        self.assertEqual((status, r.getheader('Retry-After')), (503, '5'))


class BigFrameCamera(BaseCameraHAL):
    """~256 KiB frames: a viewer that stops reading fills the socket buffers within a second or two."""
    def get_frame(self):
        return CameraFrame(b'\xff\xd8' + b'\0' * 262144 + b'\xff\xd9', 1, 1, 'jpeg', 'now')


class TestRelayBounds(Rig):
    """Relay lifetime and resources (ADR-0006): stalled or vanished viewers and a stalled upstream always release the
    upstream connection and the viewer slot; the control path is unaffected."""

    def setUp(self):
        super().setUp()
        self.slots = threading.BoundedSemaphore(1)
        for p in (patch.object(APIHandler, '_stream_slots', self.slots), patch.object(APIHandler, 'RELAY_IO_TIMEOUT_S', 0.6)):
            p.start()
            self.addCleanup(p.stop)

    def free(self, within=6.0):
        end = time.time() + within
        while time.time() < end:
            if self.slots.acquire(blocking=False):
                self.slots.release()
                return True
            time.sleep(0.05)
        return False

    def fresh_viewer_works(self):
        status, body, _ = self.get('/video/stream?frames=2')
        return status == 200 and body.count(b'\xff\xd8') >= 2

    def raw(self, rcvbuf=None):
        import socket
        c = socket.socket()
        if rcvbuf:
            c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        c.connect(('127.0.0.1', self.port))
        c.sendall(f'GET /video/stream?seconds=600 HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {self.viewer}\r\n\r\n'.encode())
        return c

    def state_ok(self):
        return json.loads(self.get('/control/state')[1])['armed'] is False

    def test_viewer_that_stops_reading_releases_slot_and_capacity_returns(self):
        self.source.stop()
        self.source = cs.FrameSource(BigFrameCamera(calibration=CameraCalibration(16, 16, 30)))
        self.cam_srv.RequestHandlerClass  # same service; swap its source via a fresh one below
        self.cam_srv.shutdown(); self.cam_srv.server_close()
        self.source.start()
        self.cam_srv = cs.create_server('127.0.0.1', 0, self.source, cs.Auth(CAM_TOKEN))
        threading.Thread(target=self.cam_srv.serve_forever, daemon=True).start()
        APIHandler._camera_upstream = CameraUpstream(f'http://127.0.0.1:{self.cam_srv.server_address[1]}', CAM_TOKEN, timeout=3)
        time.sleep(0.5)
        c = self.raw(rcvbuf=4096)
        c.settimeout(3)
        c.recv(1024)                                   # take the headers, then stop reading
        self.assertFalse(self.slots.acquire(blocking=False), 'viewer holds the only slot while connected')
        self.assertTrue(self.free(), 'a stalled viewer must not pin the slot')
        c.close()
        self.assertTrue(self.fresh_viewer_works(), 'reconnect gets a slot')
        self.assertTrue(self.state_ok())

    def test_viewer_disconnect_releases_slot(self):
        self.wait = time.sleep(0.4)
        c = self.raw()
        c.recv(4096)
        c.close()
        self.assertTrue(self.free())
        self.assertTrue(self.fresh_viewer_works())

    def test_upstream_stall_releases_slot_and_ends_the_response(self):
        import socket
        stall = socket.socket(); stall.bind(('127.0.0.1', 0)); stall.listen(4)
        self.addCleanup(stall.close)
        held = []

        def accept():
            while True:
                try:
                    conn, _ = stall.accept()
                except OSError:
                    return
                conn.recv(4096)
                conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=b\r\n\r\n')   # then silence
                held.append(conn)
        threading.Thread(target=accept, daemon=True).start()
        with patch.object(APIHandler, '_camera_upstream', CameraUpstream(f'http://127.0.0.1:{stall.getsockname()[1]}', CAM_TOKEN, timeout=3)):
            t0 = time.time()
            c = self.raw()
            c.settimeout(8)
            data = b''
            while True:                                # the relay must end the response itself
                chunk = c.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.assertLess(time.time() - t0, 6, 'bounded by the relay I/O timeout, not the 600 s stream length')
            self.assertTrue(data.startswith(b'HTTP/1.0 200') or data.startswith(b'HTTP/1.1 200'))
            c.close()
            self.assertTrue(self.free())
        for h in held:
            h.close()
        self.assertTrue(self.fresh_viewer_works())    # real service again
        self.assertTrue(self.state_ok())

    def test_repeated_reconnects_do_not_exhaust_slots(self):
        time.sleep(0.4)
        for _ in range(6):
            c = self.raw()
            c.recv(1024)
            c.close()
            self.assertTrue(self.free(), 'slot returned after each viewer')
        self.assertTrue(self.fresh_viewer_works())


class TestSimulatedCamera(Rig):
    live = False

    def test_service_in_sim_mode_is_labelled_sim(self):
        time.sleep(0.3)
        info = json.loads(self.get('/video/source')[1])
        self.assertEqual((info['source'], info['available']), ('sim', True))


class TestInProcessFallback(unittest.TestCase):
    def test_without_an_upstream_the_in_process_camera_is_reported_as_sim(self):
        saved = dict(runtime._active)
        runtime._active.update(fingerprint=None, config=None, error=None, startup=None, restart=())
        self.addCleanup(lambda: (runtime._active.clear(), runtime._active.update(saved)))
        d = tempfile.mkdtemp(prefix='jcam')
        store = ClientStore(os.path.join(d, 'c.json'))
        tok = store.issue('v', 'viewer', 3600)[1]
        with patch.object(APIHandler, '_auth', AuthService(store, d, secure_cookie=False)), \
                patch.object(APIHandler, '_camera_upstream', None):
            srv = make_http_server('127.0.0.1', 0, APIHandler, None)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection('127.0.0.1', srv.server_address[1], timeout=5)
                c.request('GET', '/video/source', headers={'Authorization': f'Bearer {tok}'})
                info = json.loads(c.getresponse().read())
            finally:
                srv.shutdown()
                srv.server_close()
        self.assertEqual((info['source'], info['via']), ('sim', 'in-process'))


class TestUpstreamConfig(unittest.TestCase):
    def test_url_and_token_validation(self):
        good = 'x' * 30
        CameraUpstream('http://127.0.0.1:8090', good)
        CameraUpstream('https://robot.example:8090', good)
        for bad in ('http://robot.example:8090', 'ftp://127.0.0.1', 'http://127.0.0.1:8090/stream', 'robot', ''):
            with self.assertRaises(ValueError, msg=bad):
                CameraUpstream(bad, good)
        with self.assertRaises(ValueError):
            CameraUpstream('http://127.0.0.1:8090', 'short')


if __name__ == '__main__':
    unittest.main()
