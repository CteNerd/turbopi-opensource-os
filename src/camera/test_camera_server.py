"""Tests for the read-only camera service (simulated source only; never opens a device)."""
import http.client
import os
import sys
import threading
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import server as cs  # noqa: E402
from hal.camera import CameraCalibration, FakeCameraHAL  # noqa: E402

TOKEN = 'x' * 32


@pytest.fixture()
def svc():
    src = cs.FrameSource(FakeCameraHAL(calibration=CameraCalibration(16, 16, 30)))
    src.start()
    auth = cs.Auth(TOKEN)
    srv = cs.create_server('127.0.0.1', 0, src, auth)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown(); srv.server_close(); src.stop()


def req(port, method, path, headers=None, body=None):
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    return r, data


BEARER = {'Authorization': 'Bearer ' + TOKEN}


def test_unauthenticated_routes_denied(svc):
    for p in ('/stream?frames=1', '/snapshot.jpg', '/status'):
        assert req(svc, 'GET', p)[0].status == 401
    r, _ = req(svc, 'GET', '/')
    assert r.status == 302 and r.getheader('Location') == '/login'


def test_wrong_token_denied_and_lockout(svc):
    for _ in range(4):
        assert req(svc, 'GET', '/status', {'Authorization': 'Bearer wrong'})[0].status == 401
    assert req(svc, 'GET', '/status', {'Authorization': 'Bearer wrong'})[0].status == 429
    assert req(svc, 'GET', '/status', BEARER)[0].status == 429


def test_bearer_stream_is_mjpeg(svc):
    r, body = req(svc, 'GET', '/stream?frames=2', BEARER)
    assert r.status == 200 and 'multipart/x-mixed-replace' in r.getheader('Content-Type')
    assert body.count(b'\xff\xd8') >= 2


def test_login_cookie_flow(svc):
    r, _ = req(svc, 'POST', '/login', {'Content-Type': 'application/x-www-form-urlencoded'},
               urllib.parse.urlencode({'token': TOKEN}))
    assert r.status == 302
    cookie = r.getheader('Set-Cookie')
    assert 'HttpOnly' in cookie and 'SameSite=Strict' in cookie
    r, body = req(svc, 'GET', '/', {'Cookie': cookie.split(';')[0]})
    assert r.status == 200 and b'SIMULATED VIDEO' in body  # sim can never pass as the real camera
    assert req(svc, 'GET', '/snapshot.jpg', {'Cookie': cookie.split(';')[0]})[0].status == 200


def test_status_reports_sim_and_read_only(svc):
    import json
    _, body = req(svc, 'GET', '/status', BEARER)
    s = json.loads(body)
    assert s['source'] == 'sim' and s['read_only'] is True


@pytest.mark.parametrize('m', ['POST', 'PUT', 'DELETE', 'PATCH'])
def test_no_mutating_routes(svc, m):
    assert req(svc, m, '/drive', BEARER)[0].status == 405


def test_lan_bind_requires_explicit_flag():
    src = cs.FrameSource(FakeCameraHAL(calibration=CameraCalibration(16, 16, 30)))
    with pytest.raises(PermissionError):
        cs.create_server('0.0.0.0', 0, src, cs.Auth(TOKEN))


def test_short_token_rejected():
    with pytest.raises(ValueError):
        cs.Auth('short')


def test_token_file_permissions(tmp_path):
    f = tmp_path / 't'
    f.write_text(TOKEN)
    f.chmod(0o644)
    with pytest.raises(PermissionError):
        cs.load_token(str(f))
    f.chmod(0o600)
    assert cs.load_token(str(f)) == TOKEN


def test_no_actuator_modules_loaded():
    assert not any(m in sys.modules for m in ('smbus', 'smbus2', 'serial', 'board.sdk', 'ros_robot_controller_sdk'))


def test_tls_serves_https_with_secure_cookie(tmp_path):
    import shutil, ssl, subprocess
    if not shutil.which('openssl'):
        pytest.skip('openssl not available')
    crt, key = tmp_path / 'c.pem', tmp_path / 'k.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=localhost',
                    '-keyout', str(key), '-out', str(crt)], check=True, capture_output=True)
    src = cs.FrameSource(FakeCameraHAL(calibration=CameraCalibration(16, 16, 30)))
    src.start()
    srv = cs.create_server('127.0.0.1', 0, src, cs.Auth(TOKEN), tls=(str(crt), str(key)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ctx = ssl.create_default_context(cafile=str(crt))
        c = http.client.HTTPSConnection('localhost', srv.server_address[1], timeout=5, context=ctx)
        c.request('POST', '/login', body=urllib.parse.urlencode({'token': TOKEN}),
                  headers={'Content-Type': 'application/x-www-form-urlencoded'})
        assert '; Secure' in c.getresponse().getheader('Set-Cookie')
    finally:
        srv.shutdown(); srv.server_close(); src.stop()


def test_negative_or_oversized_login_length_is_rejected(svc):
    for n, want in (('-1', 400), ('999999', 413)):
        r, _ = req(svc, 'POST', '/login', {'Content-Length': n}, None)
        assert r.status == want


def test_head_stream_returns_headers_only(svc):
    r, body = req(svc, 'HEAD', '/stream', BEARER)
    assert r.status == 200 and body == b''


def test_stale_frames_are_unavailable(svc, monkeypatch):
    import json, time
    monkeypatch.setattr(cs, 'STALE_S', -1.0)       # every frame is already stale
    assert req(svc, 'GET', '/snapshot.jpg', BEARER)[0].status == 503
    s = json.loads(req(svc, 'GET', '/status', BEARER)[1])
    assert s['available'] is False and s['fps'] == 0.0 and s['error']


def test_fps_ages_out_when_capture_stops():
    src = cs.FrameSource(FakeCameraHAL(calibration=CameraCalibration(16, 16, 30)))
    now = cs.time.monotonic()
    src._times = [now - 10.0, now - 9.9, now - 9.8]
    assert src.fps() == 0.0


def test_ipv6_loopback_binds():
    import socket as so
    if not so.has_ipv6:
        pytest.skip('no ipv6')
    src = cs.FrameSource(FakeCameraHAL(calibration=CameraCalibration(16, 16, 30)))
    try:
        srv = cs.create_server('::1', 0, src, cs.Auth(TOKEN))
    except OSError:
        pytest.skip('ipv6 loopback unavailable in this environment')
    srv.server_close()


def test_silent_tcp_client_cannot_block_tls_accept(tmp_path):
    import shutil, socket as so, ssl, subprocess
    crt, key = tmp_path / 'c.pem', tmp_path / 'k.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=localhost',
                    '-keyout', str(key), '-out', str(crt)], check=True, capture_output=True)
    src = cs.FrameSource(FakeCameraHAL(calibration=CameraCalibration(16, 16, 30)))
    src.start()
    srv = cs.create_server('127.0.0.1', 0, src, cs.Auth(TOKEN), tls=(str(crt), str(key)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    silent = so.create_connection(('127.0.0.1', srv.server_address[1]))   # connects, sends nothing
    try:
        ctx = ssl.create_default_context(cafile=str(crt))
        c = http.client.HTTPSConnection('localhost', srv.server_address[1], timeout=5, context=ctx)
        c.request('GET', '/healthz')
        assert c.getresponse().status == 200
    finally:
        silent.close(); srv.shutdown(); srv.server_close(); src.stop()


def test_viewer_is_responsive_16_9_without_stretching(svc):
    _, body = req(svc, 'GET', '/', BEARER)
    assert b'aspect-ratio:16/9' in body and b'object-fit:contain' in body


def test_source_recovers_after_camera_failure(monkeypatch):
    import time
    from hal.camera import BaseCameraHAL, CameraError, CameraFrame

    class Flaky(BaseCameraHAL):
        fails = 3

        def get_frame(self):
            if Flaky.fails > 0:
                Flaky.fails -= 1
                raise CameraError('simulated unplug')
            return CameraFrame(cs.SIM_JPEG, 1, 1, 'jpeg', 'now')

    monkeypatch.setattr(cs, 'STALE_S', 0.5)
    src = cs.FrameSource(Flaky(calibration=CameraCalibration(16, 16, 30)))
    src.start()
    try:
        deadline = time.time() + 8
        while src.latest()[1] is None and time.time() < deadline:
            time.sleep(0.1)
        assert src.latest()[1] is not None and src.last_error == ''      # recovered without a restart
    finally:
        src.stop()
