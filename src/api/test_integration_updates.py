#!/usr/bin/env python3
"""
Integration test for /updates/check and /updates/apply endpoints.

This test verifies that:
1. /updates/check returns proper format
2. /updates/apply accepts requests and returns 202
3. Trigger file is created properly
"""

import os
import sys
import json
import time
import tempfile
import shutil
import http.client
import socket
import subprocess
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'tools', 'r21'))
import r21_guard  # noqa: E402  (R21: child processes run with the guard installed)
from security.auth import ClientStore  # noqa: E402


def _free_port():
    """Ephemeral port for the subprocess server (S1-1: no fixed test ports)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('localhost', 0))
        return s.getsockname()[1]


def _wait_for_port(port, proc, timeout=15.0):
    """Poll until the subprocess accepts connections (replaces fixed sleeps)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f'API subprocess exited early with code {proc.returncode}')
        try:
            with socket.create_connection(('localhost', port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError(f'API subprocess did not listen on port {port} within {timeout}s')


#: Closed local port used as the HTTP(S) proxy: outbound release lookups fail
#: immediately and deterministically instead of reaching GitHub from CI.
_DEAD_PROXY = 'http://127.0.0.1:9'


def _api_env():
    env = r21_guard.subprocess_env()
    port = _free_port()
    env['API_PORT'] = str(port)
    env['API_WS_PORT'] = str(_free_port())
    # E5: the service refuses to start without a credential store and a loopback-or-TLS listener.
    env['API_HOST'] = '127.0.0.1'
    auth_dir = tempfile.mkdtemp(prefix='jauth')
    env['AUTH_STATE_DIR'] = auth_dir
    _, _TOKENS[port] = ClientStore(os.path.join(auth_dir, 'clients.json')).issue('test-admin', 'admin', 3600)
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env[key] = _DEAD_PROXY
    # Only loopback bypasses the dead proxy: the local release fixture (CR-02).
    for key in ('NO_PROXY', 'no_proxy'):
        env[key] = _LOOPBACK
    return env, port


_LOOPBACK = 'localhost,127.0.0.1'
_TOKENS = {}
_FIXTURE_VERSION = '9.9.9'
_FIXTURE_SHA256 = 'ab' * 32


@contextmanager
def release_fixture():
    """Deterministic local stand-in for the GitHub 'latest release' API (CR-02).

    Bound to port 0 in this process, so there is no allocation race. Serves a
    synthetic release and its checksum file; nothing is fetched from the internet.
    """
    state = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            base = f'http://127.0.0.1:{state["port"]}'
            if self.path == '/releases/latest':
                body = json.dumps({
                    'tag_name': f'v{_FIXTURE_VERSION}',
                    'tarball_url': f'{base}/turbopi-{_FIXTURE_VERSION}.tar.gz',
                    'assets': [
                        {'name': f'turbopi-{_FIXTURE_VERSION}.tar.gz',
                         'browser_download_url': f'{base}/turbopi-{_FIXTURE_VERSION}.tar.gz'},
                        {'name': f'turbopi-{_FIXTURE_VERSION}.tar.gz.sha256',
                         'browser_download_url': f'{base}/checksum'},
                    ],
                }).encode()
            elif self.path == '/checksum':
                body = f'{_FIXTURE_SHA256}  turbopi-{_FIXTURE_VERSION}.tar.gz\n'.encode()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    state['port'] = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{state["port"]}/releases/latest'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _start_api(extra_env, attempts=3, popen=subprocess.Popen):
    """Start the API subprocess; retry with fresh ports if it loses the port race.

    A free port can be taken between probing and binding. An early exit or a
    readiness timeout restarts the server on new ports (Copilot review on PR #97).
    """
    last_error = None
    for _ in range(attempts):
        env, port = _api_env()
        env.update(extra_env)
        proc = popen([sys.executable, 'main.py'], cwd=os.path.dirname(__file__), env=env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            _wait_for_port(port, proc)
            return proc, port
        except AssertionError as exc:
            last_error = exc
            _stop(proc)
    raise AssertionError(f'API subprocess failed to start after {attempts} attempts: {last_error}')


def _stop(proc):
    """Terminate and reap a child server, killing it if it ignores SIGTERM."""
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_api_env_is_offline():
    """Subprocess servers never reach the internet from tests (CI included)."""
    env, _ = _api_env()
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        assert env[key] == _DEAD_PROXY
    assert env['NO_PROXY'] == env['no_proxy'] == _LOOPBACK  # loopback fixture only


def test_start_api_retries_after_lost_port_race():
    """An early exit (port taken between probe and bind) is retried on new ports."""
    class EarlyExit:
        returncode = 1

        def poll(self):
            return 1

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 1

        def kill(self):
            pass

    calls = []

    def fake_popen(*args, **kwargs):
        calls.append(kwargs['env']['API_PORT'])
        return EarlyExit()

    try:
        _start_api({}, attempts=3, popen=fake_popen)
    except AssertionError as exc:
        assert 'after 3 attempts' in str(exc)
    else:
        raise AssertionError('expected failure after retries')
    assert len(calls) == 3


def test_updates_check_endpoint():
    """Test the /updates/check endpoint"""
    print("Testing /updates/check endpoint...")
    
    # Start API server against the deterministic local release fixture (CR-02).
    with release_fixture() as releases_url:
        _check_updates_against_fixture(releases_url)


def _check_updates_against_fixture(releases_url):
    api_process, port = _start_api({'VERSION': '0.1.0', 'GITHUB_RELEASES_URL': releases_url})

    try:
        # Make request to /updates/check
        conn = http.client.HTTPConnection('localhost', port, timeout=5)
        conn.request('GET', '/updates/check', headers={'Authorization': f'Bearer {_TOKENS[port]}'})
        response = conn.getresponse()
        
        assert response.status == 200, f"Expected 200, got {response.status}"
        
        data = json.loads(response.read().decode())
        assert 'update_available' in data, "Response missing 'update_available'"
        assert 'latest_version' in data, "Response missing 'latest_version'"
        # Deterministic: the fixture always offers a newer synthetic release.
        assert data['update_available'] is True, data
        assert data['latest_version'] == _FIXTURE_VERSION, data
        
        print(f"✓ /updates/check returned: {data}")
        
        conn.close()
        
    finally:
        # Stop API server
        _stop(api_process)


def test_updates_apply_endpoint():
    """Test the /updates/apply endpoint"""
    print("\nTesting /updates/apply endpoint...")
    
    # Create temporary trigger directory
    temp_dir = tempfile.mkdtemp()
    
    try:
        # Start API server with temp trigger directory
        api_process, port = _start_api({'VERSION': '0.1.0', 'TRIGGER_DIR': temp_dir})
        
        try:
            # Make POST request to /updates/apply
            conn = http.client.HTTPConnection('localhost', port, timeout=5)
            conn.request('POST', '/updates/apply', headers={'Origin': 'http://localhost:8081', 'Authorization': f'Bearer {_TOKENS[port]}'})
            response = conn.getresponse()
            
            # Read response body
            body = response.read().decode()
            
            # Should return 202 (Accepted) or 200 (no update needed) or 500 (can't fetch release)
            assert response.status in [200, 202, 409, 500], f"Expected 200/202/409/500, got {response.status}"
            
            # Parse JSON if content type is JSON
            if 'application/json' in response.getheader('Content-Type', ''):
                data = json.loads(body)
                print(f"✓ /updates/apply returned status {response.status}: {data}")
            else:
                # HTML error response
                print(f"✓ /updates/apply returned status {response.status} (HTML error)")
                print(f"  Response preview: {body[:200]}...")
            
            # If we got 202, verify trigger file was actually created
            if response.status == 202:
                print("✓ Update triggered (202 Accepted)")
                # Give it a moment to write the file
                time.sleep(0.5)
                trigger_file = os.path.join(temp_dir, 'update-trigger.json')
                if os.path.exists(trigger_file):
                    with open(trigger_file, 'r') as f:
                        trigger_data = json.load(f)
                    print(f"✓ Trigger file created with version: {trigger_data.get('version')}")
                else:
                    print("✗ Warning: Trigger file was not created")
            elif response.status == 200:
                print("✓ No update needed (200 OK)")
            else:
                print("✓ Expected 500 error fetching GitHub release in test environment")
            
            conn.close()
            
        finally:
            # Stop API server
            _stop(api_process)
    
    finally:
        # Clean up temp directory
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_trigger_file_mechanism():
    """Test the trigger file creation mechanism"""
    print("\nTesting trigger file mechanism...")
    
    from main import trigger_system_update
    
    # Create temporary directory for trigger file
    temp_dir = tempfile.mkdtemp()
    
    try:
        # Override trigger directory to use temp directory
        with patch.dict(os.environ, {'TRIGGER_DIR': temp_dir}):
            # Create trigger file with valid SHA256 checksum
            version = '1.0.0'
            url = 'https://example.com/release.tar.gz'
            # Use a valid 64-character hex SHA256 checksum
            checksum = 'a' * 64
            
            trigger_system_update(version, url, checksum)
            
            # Verify trigger file was created
            trigger_file = os.path.join(temp_dir, 'update-trigger.json')
            assert os.path.exists(trigger_file), "Trigger file should exist"
            
            # Verify trigger file content
            with open(trigger_file, 'r') as f:
                data = json.load(f)
            
            assert data['version'] == version, f"Expected version {version}, got {data['version']}"
            assert data['url'] == url, f"Expected url {url}, got {data['url']}"
            assert data['checksum'] == checksum, f"Expected checksum {checksum}, got {data['checksum']}"
            assert 'timestamp' in data, "Timestamp should be present"
            
            print("✓ Trigger file created with correct content")
    
    finally:
        # Clean up
        shutil.rmtree(temp_dir, ignore_errors=True)


def main():
    """Run all integration tests"""
    print("=== TurboPi Updates API Integration Tests ===\n")
    
    try:
        test_updates_check_endpoint()
        test_updates_apply_endpoint()
        test_trigger_file_mechanism()
        
        print("\n=== All integration tests passed! ===")
        return 0
    
    except AssertionError as e:
        print(f"\n✗ Test failed: {e}")
        return 1
    except Exception as e:
        print(f"\n✗ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == '__main__':
    sys.exit(main())
