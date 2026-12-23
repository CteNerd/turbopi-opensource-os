"""Client for the MVP 1 camera service (src/camera/server.py), used by jarvis-api to put the real camera in the
unified teleoperation page behind the *one* operator login (E5.4).

The camera service stays the only process that opens the camera. The API holds its access token (a mode-600
file, never sent to browsers) and relays the MJPEG stream to authenticated viewers. The upstream URL comes only
from configuration: no request can choose where the API connects (no SSRF). Read-only: GET /status, GET /stream.
"""
import http.client
import json
import ssl
import urllib.parse
from typing import Optional, Tuple

LOOPBACK = ('127.0.0.1', 'localhost', '::1')
UNAVAILABLE = {'source': 'unknown', 'available': False, 'fps': 0.0, 'error': 'camera service unreachable'}


class UpstreamError(Exception):
    pass


class CameraUpstream:
    def __init__(self, url: str, token: str, ca_file: str = '', timeout: float = 5.0):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.path not in ('', '/'):
            raise ValueError('E_CONFIG: CAMERA_SERVICE_URL must be http(s)://host[:port]')
        if parsed.scheme == 'http' and parsed.hostname not in LOOPBACK:
            raise ValueError('E_CONFIG: plaintext camera upstream is allowed on loopback only; use https')
        if len(token) < 24:
            raise ValueError('E_CONFIG: camera service token too short')
        self.scheme, self.host, self.port = parsed.scheme, parsed.hostname, parsed.port
        self._token, self.timeout = token, timeout
        self._ctx: Optional[ssl.SSLContext] = None
        if self.scheme == 'https':
            self._ctx = ssl.create_default_context(cafile=ca_file or None)    # verify the service; pin with a CA file

    def _get(self, path: str) -> Tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        try:
            if self.scheme == 'https':
                conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=self._ctx)
            else:
                conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            conn.request('GET', path, headers={'Authorization': f'Bearer {self._token}', 'Accept': '*/*'})
            return conn, conn.getresponse()
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise UpstreamError(f'camera service unreachable: {type(exc).__name__}') from exc

    def status(self) -> dict:
        """Sanitised /status: only whitelisted, typed fields ever reach the browser."""
        try:
            conn, resp = self._get('/status')
        except UpstreamError:
            return dict(UNAVAILABLE)
        try:
            if resp.status != 200:
                return dict(UNAVAILABLE, error=f'camera service refused the request ({resp.status})')
            data = json.loads(resp.read(4096))
            source = data.get('source')
            return {'source': source if source in ('camera', 'sim') else 'unknown',
                    'available': data.get('available') is True,
                    'fps': float(data.get('fps', 0.0)) if isinstance(data.get('fps'), (int, float)) else 0.0,
                    'error': str(data.get('error', ''))[:120]}
        except (OSError, ValueError, http.client.HTTPException):
            return dict(UNAVAILABLE)
        finally:
            conn.close()

    def open_stream(self, frames: int = 0) -> Tuple[http.client.HTTPConnection, http.client.HTTPResponse, str]:
        path = '/stream' + (f'?frames={int(frames)}' if frames > 0 else '')
        conn, resp = self._get(path)
        ctype = resp.getheader('Content-Type', '')
        if resp.status != 200 or not ctype.startswith('multipart/x-mixed-replace'):
            conn.close()
            raise UpstreamError(f'camera stream refused ({resp.status})')
        return conn, resp, ctype
