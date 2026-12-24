#!/usr/bin/env python3
"""MVP 2 local demonstration: unified teleoperation UI against the SIMULATED board. L1 only.

Starts, in one process tree: the simulated jarvis-board, jarvis-api (board backend, auth, sim camera) and,
when --relay is given, TCP relays so a container's published loopback ports reach the loopback-only servers.
No hardware, no robot, no deployment. Plaintext is used only on loopback.
Run via tools/demo/teleop_demo.sh (approved container) or directly where `websockets` is installed.
"""
import argparse
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'src'))
from security.auth import ClientStore  # noqa: E402


def wait_port(port, proc, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            raise SystemExit(f'process exited early ({proc.returncode})')
        try:
            socket.create_connection(('127.0.0.1', port), timeout=0.5).close()
            return
        except OSError:
            time.sleep(0.2)
    raise SystemExit(f'port {port} did not open')


def relay(listen_ip, port):
    """Raw TCP relay listen_ip:port -> 127.0.0.1:port (only for container port publishing)."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((listen_ip, port))
    srv.listen(32)

    def pump(a, b):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def accept():
        while True:
            c, _ = srv.accept()
            try:
                u = socket.create_connection(('127.0.0.1', port), timeout=3)
                u.settimeout(None)               # the connect timeout must not become an idle timeout (it dropped idle sockets at 3 s)
            except OSError:
                c.close()
                continue
            threading.Thread(target=pump, args=(c, u), daemon=True).start()
            threading.Thread(target=pump, args=(u, c), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()


def own_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('192.0.2.1', 9))      # TEST-NET: no packet is sent; selects the outbound interface address
        return s.getsockname()[0]
    finally:
        s.close()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--port', type=int, default=8088)
    p.add_argument('--ws-port', type=int, default=8766)
    p.add_argument('--live-camera-url', default='', help='use the owner-started MVP 1 camera service instead of the simulated one (https://host:port)')
    p.add_argument('--live-camera-token-file', default='')
    p.add_argument('--live-camera-ca-file', default='')
    p.add_argument('--relay', action='store_true', help='relay the two ports on the container interface (docker -p 127.0.0.1:...)')
    a = p.parse_args()

    work = tempfile.mkdtemp(prefix='jd')
    os.chmod(work, 0o700)
    key, sock, auth = os.path.join(work, 'grant.key'), os.path.join(work, 'c.sock'), os.path.join(work, 'auth')
    with open(os.open(key, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as fh:
        fh.write(secrets.token_hex(32))
    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, 'src'), PYTHONDONTWRITEBYTECODE='1')
    procs = []
    try:
        board = subprocess.Popen([sys.executable, '-m', 'board', '--socket', sock, '--state-dir', work,
                                  '--grant-key-file', key], env=env)
        procs.append(board)
        for _ in range(100):
            if os.path.exists(sock):
                break
            time.sleep(0.1)
        store = ClientStore(os.path.join(auth, 'clients.json'))
        _, operator = store.issue('demo-operator', 'operator', 8 * 3600)
        _, viewer = store.issue('demo-viewer', 'viewer', 8 * 3600)
        cam_url, cam_token, cam_ca = a.live_camera_url, a.live_camera_token_file, a.live_camera_ca_file
        if not cam_url:                                   # the real MVP 1 camera service code, with its SIMULATED source
            cam_token = os.path.join(work, 'camera.token')
            with open(os.open(cam_token, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as fh:
                fh.write(secrets.token_urlsafe(32))
            cam = subprocess.Popen([sys.executable, os.path.join(ROOT, 'src', 'camera', 'server.py'), '--backend', 'sim',
                                    '--host', '127.0.0.1', '--port', '8090', '--token-file', cam_token], env=env)
            procs.append(cam)
            wait_port(8090, cam)
            cam_url = 'http://127.0.0.1:8090'
        api_env = dict(env, CAMERA_SERVICE_URL=cam_url, CAMERA_SERVICE_TOKEN_FILE=cam_token, CAMERA_SERVICE_CA_FILE=cam_ca, API_HOST='127.0.0.1', API_PORT=str(a.port), API_WS_PORT=str(a.ws_port), AUTH_STATE_DIR=auth,
                       HAL_MOTOR_BACKEND='board', HAL_HEAD_BACKEND='board', BOARD_SOCKET=sock, BOARD_GRANT_KEY_FILE=key,
                       HAL_CAMERA_BACKEND='sim', JARVIS_MODE='SIM', LOG_LEVEL='INFO')
        api = subprocess.Popen([sys.executable, os.path.join(ROOT, 'src', 'api', 'main.py')], env=api_env)
        procs.append(api)
        wait_port(a.port, api)
        wait_port(a.ws_port, api)
        if a.relay:
            ip = own_ip()
            relay(ip, a.port)
            relay(ip, a.ws_port)
        print('\n=== JARVIS teleoperation demo: SIMULATION ONLY (no hardware, no robot) ===')
        print(f'Open:     http://127.0.0.1:{a.port}/')
        print(f'Operator token (drive):  {operator}')
        print(f'Viewer token (watch):    {viewer}')
        print('Tokens are for this run only. Ctrl-C stops everything.\n', flush=True)
        while all(pr.poll() is None for pr in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for pr in reversed(procs):
            if pr.poll() is None:
                pr.terminate()
        for pr in procs:
            try:
                pr.wait(5)
            except subprocess.TimeoutExpired:
                pr.kill()


if __name__ == '__main__':
    main()
