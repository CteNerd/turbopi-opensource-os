#!/usr/bin/env python3
"""JARVIS Vision (MVP 1): read-only, authenticated MJPEG camera service.

Scope: GET/HEAD of the camera only. No actuator, board, arbiter or control route exists in this
process. Auth: one shared access token (file, mode 600, never in the repo). Browsers log in once
at /login and receive an HttpOnly, SameSite=Strict session cookie (ADR-0006 viewer role); scripts
may send ``Authorization: Bearer <token>``. Binds to loopback unless --allow-lan is given, and
only the owner may approve that (network exposure), and it requires TLS (--tls-cert/--tls-key).
"""

import argparse
import hmac
import logging
import os
import secrets
import socket
import ssl
import stat
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from hal.camera import CameraCalibration, CameraError, FakeCameraHAL, OpenCVCameraHAL  # noqa: E402

BOUNDARY = 'jarvisframe'
MIN_TOKEN_LEN = 24
SESSION_TTL_S = 8 * 3600
MAX_STREAMS = 4
STALE_S = 3.0          # a frame older than this is never served as live
IO_TIMEOUT_S = 15      # finite socket timeout: stalled peers cannot hold a worker or viewer slot
MAX_STREAM_SECONDS = 4 * 3600
AUTH_FAIL_LIMIT, AUTH_FAIL_WINDOW_S = 5, 60.0
COOKIE = 'jarvis_vision'
# Minimal valid JPEG used only by the SIM source (clearly labelled SIMULATED in the UI and /status).
SIM_JPEG = bytes.fromhex(
    'ffd8ffe000104a46494600010100000100010000ffdb004300' + 'ff' * 64 +
    'ffc0000b080001000101011100ffc4001f0000010501010101010100000000000000000102030405060708090a0b'
    'ffda0008010100003f00' + '00' + 'ffd9')

LOGIN_PAGE = b"""<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>JARVIS Vision</title><body style="font-family:sans-serif;max-width:22em;margin:3em auto">
<h2>JARVIS Vision</h2><form method=post action=/login>
<input type=password name=token placeholder="Access token" autofocus required style="width:100%;padding:.6em">
<button style="margin-top:1em;padding:.6em 1em">View camera</button></form>"""

VIEW_PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>JARVIS Vision</title><body style="margin:0;background:#111;color:#eee;font-family:sans-serif">
<div id=banner style="padding:.4em .8em;background:%(bg)s">%(label)s &middot; read-only &middot; <span id=st>connecting</span></div>
<div style="width:100%%;aspect-ratio:16/9;max-height:calc(100vh - 2.4em);background:#000"><img id=v src="/stream" style="width:100%%;height:100%%;object-fit:contain;display:block" alt="Live camera"></div>
<script>
const v=document.getElementById('v'),st=document.getElementById('st'),bn=document.getElementById('banner');
const base=bn.style.background;
function down(msg){st.textContent='UNAVAILABLE: '+msg;bn.style.background='#900'}
v.onerror=()=>{down('stream lost, reconnecting');setTimeout(()=>{v.src='/stream?t='+Date.now()},1500)};
setInterval(()=>fetch('/status').then(r=>r.ok?r.json():Promise.reject()).then(s=>{
  if(!s.available){down(s.error||'no recent frames')}else{bn.style.background=base;st.textContent='live '+s.fps+' fps'}
}).catch(()=>down('service unreachable')),2000);
</script>"""


class FrameSource:
    """Single shared capture thread so any number of viewers use one camera open."""

    def __init__(self, camera):
        self.camera = camera
        self.simulated = isinstance(camera, FakeCameraHAL)
        self.fps_target = max(camera.calibration.fps, 1)
        self._lock = threading.Lock()
        self._jpeg: Optional[bytes] = None
        self._seq = 0
        self._ts = 0.0
        self._times = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.last_error = ''

    def start(self):
        self.camera.open()
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=3)
        self.camera.close()

    def _run(self):
        while not self._stop.is_set():
            try:
                frame = self.camera.get_frame()
                data = frame.data
                jpeg = data if data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9') else SIM_JPEG
                now = time.monotonic()
                with self._lock:
                    self._jpeg, self._ts = jpeg, now
                    self._seq += 1
                    self._times = [t for t in self._times if now - t < 3.0] + [now]
                    self.last_error = ''
            except CameraError as exc:
                self.last_error = str(exc)
                try:
                    self.camera.close()
                    time.sleep(1.0)
                    self.camera.open()
                except CameraError as exc2:
                    self.last_error = str(exc2)
            self._stop.wait(1.0 / self.fps_target)

    def latest(self):
        """(seq, jpeg, ts); jpeg is None when no frame arrived within STALE_S (frozen images are never live)."""
        with self._lock:
            fresh = self._jpeg is not None and (time.monotonic() - self._ts) < STALE_S
            return self._seq, (self._jpeg if fresh else None), self._ts

    def fps(self) -> float:
        now = time.monotonic()
        with self._lock:
            t = [x for x in self._times if now - x < STALE_S]
            return round((len(t) - 1) / (t[-1] - t[0]), 1) if len(t) > 1 and t[-1] > t[0] else 0.0


class Auth:
    def __init__(self, token: str):
        if len(token) < MIN_TOKEN_LEN:
            raise ValueError(f'access token must be at least {MIN_TOKEN_LEN} characters')
        self._token = token.encode()
        self._sessions = {}
        self._fails = {}
        self._lock = threading.Lock()

    def locked_out(self, ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            fails = [t for t in self._fails.get(ip, []) if now - t < AUTH_FAIL_WINDOW_S]
            self._fails[ip] = fails
            return len(fails) >= AUTH_FAIL_LIMIT

    def check_token(self, candidate: str, ip: str) -> bool:
        ok = hmac.compare_digest(candidate.encode(), self._token)
        if not ok:
            with self._lock:
                self._fails.setdefault(ip, []).append(time.monotonic())
        return ok

    def new_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock:
            now = time.monotonic()
            self._sessions = {k: v for k, v in self._sessions.items() if v > now}
            self._sessions[sid] = now + SESSION_TTL_S
        return sid

    def valid_session(self, sid: str) -> bool:
        with self._lock:
            return self._sessions.get(sid, 0) > time.monotonic()


def load_token(path: str) -> str:
    mode = os.stat(path).st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(f'token file {path} must not be group/world accessible (chmod 600)')
    with open(path, 'r', encoding='utf-8') as fh:
        return fh.read().strip()


def make_handler(source: FrameSource, auth: Auth, secure_cookie: bool = False):
    streams = threading.BoundedSemaphore(MAX_STREAMS)

    class Handler(BaseHTTPRequestHandler):
        server_version = 'JarvisVision/1'
        sys_version = ''
        timeout = IO_TIMEOUT_S      # every read and write on the connection is bounded

        def log_message(self, fmt, *args):  # never log query strings, cookies or tokens
            logging.info('%s %s', self.client_address[0], self.command + ' ' + self.path.split('?')[0])

        def _send(self, code, body=b'', ctype='text/plain; charset=utf-8', extra=()):
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; form-action 'self'")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if body and self.command != 'HEAD':
                self.wfile.write(body)

        def _authed(self) -> bool:
            ip = self.client_address[0]
            if auth.locked_out(ip):
                return False
            bearer = self.headers.get('Authorization', '')
            if bearer.startswith('Bearer '):
                return auth.check_token(bearer[7:].strip(), ip)
            cookie = self.headers.get('Cookie', '')
            for part in cookie.split(';'):
                k, _, v = part.strip().partition('=')
                if k == COOKIE and auth.valid_session(v):
                    return True
            return False

        def _deny(self, browser_path: bool):
            if auth.locked_out(self.client_address[0]):
                return self._send(429, b'Too many failed attempts', extra=[('Retry-After', '60')])
            if browser_path:
                return self._send(302, b'', extra=[('Location', '/login')])
            self._send(401, b'Unauthorized', extra=[('WWW-Authenticate', 'Bearer')])

        def do_HEAD(self):
            self.do_GET()                   # /stream returns headers only for HEAD (see _stream)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path == '/login':
                return self._send(200, LOGIN_PAGE, 'text/html; charset=utf-8')
            if path == '/healthz':
                return self._send(200, b'ok')
            if path not in ('/', '/stream', '/snapshot.jpg', '/status'):
                return self._send(404, b'Not found')
            if not self._authed():
                return self._deny(browser_path=(path == '/'))
            if path == '/':
                label, bg = (('SIMULATED VIDEO - NOT REAL CAMERA', '#a40') if source.simulated
                             else ('LIVE CAMERA', '#063'))
                return self._send(200, (VIEW_PAGE % {'label': label, 'bg': bg}).encode(), 'text/html; charset=utf-8')
            if path == '/status':
                import json
                seq, jpeg, _ = source.latest()
                available = jpeg is not None
                body = json.dumps({'source': 'sim' if source.simulated else 'camera', 'fps': source.fps(),
                                   'frames': seq, 'available': available,
                                   'error': source.last_error or ('' if available else 'no recent frames'),
                                   'read_only': True}).encode()
                return self._send(200, body, 'application/json')
            if path == '/snapshot.jpg':
                _, jpeg, _ = source.latest()
                return self._send(200, jpeg, 'image/jpeg') if jpeg else self._send(503, b'No frame yet')
            self._stream()

        def do_POST(self):
            if urllib.parse.urlparse(self.path).path != '/login':
                return self._send(405, b'Read-only service', extra=[('Allow', 'GET, HEAD')])
            ip = self.client_address[0]
            if auth.locked_out(ip):
                return self._send(429, b'Too many failed attempts', extra=[('Retry-After', '60')])
            try:
                n = int(self.headers.get('Content-Length', ''))
            except ValueError:
                return self._send(411, b'Content-Length required')
            if n < 0 or n > 1024:
                return self._send(413 if n > 1024 else 400, b'Invalid Content-Length')
            form = urllib.parse.parse_qs(self.rfile.read(n).decode('utf-8', 'ignore'))
            if not auth.check_token(form.get('token', [''])[0], ip):
                return self._send(401, b'Invalid token')
            cookie = f'{COOKIE}={auth.new_session()}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL_S}'
            if secure_cookie:
                cookie += '; Secure'
            self._send(302, b'', extra=[('Location', '/'), ('Set-Cookie', cookie)])

        do_PUT = do_DELETE = do_PATCH = do_POST

        def _stream(self):
            if not streams.acquire(blocking=False):
                return self._send(503, b'Too many viewers', extra=[('Retry-After', '5')])
            try:
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    max_frames = max(int(q.get('frames', ['0'])[0]), 0)
                except ValueError:
                    max_frames = 0
                self.send_response(200)
                self.send_header('Content-Type', f'multipart/x-mixed-replace; boundary={BOUNDARY}')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.end_headers()
                if self.command == 'HEAD':
                    return
                started, last_seq, sent = time.monotonic(), -1, 0
                while time.monotonic() - started < MAX_STREAM_SECONDS:
                    seq, jpeg, ts = source.latest()
                    if jpeg is None or seq == last_seq:
                        time.sleep(0.02)
                        continue
                    last_seq = seq
                    self.wfile.write((f'--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n'
                                      f'Content-Length: {len(jpeg)}\r\n\r\n').encode() + jpeg + b'\r\n')
                    self.wfile.flush()
                    sent += 1
                    if max_frames and sent >= max_frames:
                        break
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            finally:
                streams.release()

    return Handler


def build_camera(backend: str, device: int, cal: CameraCalibration):
    if backend == 'opencv':
        return OpenCVCameraHAL(calibration=cal, device_index=device)  # no silent sim fallback
    return FakeCameraHAL(calibration=cal)


class _Server(ThreadingHTTPServer):
    pass


class _TLSServer(ThreadingHTTPServer):
    """TLS is negotiated in the per-connection worker thread, never in accept(), so a silent client
    cannot block the accept loop; the handshake is bounded by IO_TIMEOUT_S."""
    tls_context = None

    def finish_request(self, request, client_address):
        try:
            request.settimeout(IO_TIMEOUT_S)
            request = self.tls_context.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        super().finish_request(request, client_address)


def create_server(host, port, source, auth, allow_lan=False, tls=None):
    if host not in ('127.0.0.1', 'localhost', '::1') and not allow_lan:
        raise PermissionError('non-loopback bind requires --allow-lan (owner-approved network exposure)')
    cls = _TLSServer if tls else _Server
    cls.address_family = socket.AF_INET6 if ':' in host else socket.AF_INET
    server = cls((host, port), make_handler(source, auth, secure_cookie=bool(tls)))
    server.daemon_threads = True
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(*tls)
        server.tls_context = ctx
    return server


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--backend', choices=('opencv', 'sim'), default='sim')
    p.add_argument('--device', type=int, default=-1)
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8090)
    p.add_argument('--allow-lan', action='store_true')
    p.add_argument('--tls-cert', default='')
    p.add_argument('--tls-key', default='')
    p.add_argument('--token-file', default=os.environ.get('JARVIS_CAMERA_TOKEN_FILE', ''))
    p.add_argument('--width', type=int, default=640)
    p.add_argument('--height', type=int, default=480)
    p.add_argument('--fps', type=int, default=15)
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    if not a.token_file:
        p.error('--token-file (or JARVIS_CAMERA_TOKEN_FILE) is required')
    auth = Auth(load_token(a.token_file))
    source = FrameSource(build_camera(a.backend, a.device, CameraCalibration(a.width, a.height, a.fps)))
    source.start()
    if a.allow_lan and not (a.tls_cert and a.tls_key):
        p.error('--allow-lan requires --tls-cert and --tls-key (no cleartext on the LAN)')
    server = create_server(a.host, a.port, source, auth, a.allow_lan,
                           (a.tls_cert, a.tls_key) if a.tls_cert else None)
    logging.info('JARVIS Vision (%s, read-only) on %s:%s', a.backend, *server.server_address[:2])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        source.stop()


if __name__ == '__main__':
    main()
