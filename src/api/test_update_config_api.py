#!/usr/bin/env python3
"""Integration tests for /updates/config endpoint."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from unittest.mock import patch

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(__file__))

from main import APIHandler


class TestUpdateConfigAPI(unittest.TestCase):
    """Tests for update configuration API."""

    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls._config_path = os.path.join(cls._tmp_dir.name, 'config.env')
        with open(cls._config_path, 'w', encoding='utf-8') as handle:
            handle.write('ROBOT_NAME=TestBot\n')

        os.environ['API_HOST'] = 'localhost'
        os.environ['CONFIG_ENV_PATH'] = cls._config_path
        os.environ['AUTO_UPDATE'] = 'false'
        os.environ['AUTO_UPDATE_CHANNEL'] = 'stable'
        os.environ['AUTO_UPDATE_SCHEDULE_UTC'] = '03:00'

        cls.server = HTTPServer(('localhost', 0), APIHandler)
        assigned_port = cls.server.server_address[1]
        os.environ['API_PORT'] = str(assigned_port)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        time.sleep(0.5)
        cls.base_url = f'http://localhost:{assigned_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=5)
        cls._tmp_dir.cleanup()

    def _make_request(self, path, method='GET', data=None, origin=None):
        url = f"{self.base_url}{path}"
        body = None
        if data is not None:
            body = json.dumps(data).encode('utf-8')

        request = urllib.request.Request(url, data=body, method=method)
        if body is not None:
            request.add_header('Content-Type', 'application/json')
        if origin:
            request.add_header('Origin', origin)

        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = response.read().decode('utf-8')
                return response.status, json.loads(payload) if payload else {}
        except urllib.error.HTTPError as exc:
            payload = exc.read().decode('utf-8')
            try:
                return exc.code, json.loads(payload) if payload else {}
            except json.JSONDecodeError:
                return exc.code, {}

    def setUp(self):
        # Each test starts from a fresh config snapshot, as a new process would: the
        # class changes restart-required keys (API_PORT) in os.environ (CR-03).
        import config.runtime as runtime
        p = patch.dict(runtime._active, {"fingerprint": None, "config": None, "error": None,
                                         "startup": None, "restart": ()}, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def _file_mode(self, text):
        """Run the in-process server against a JARVIS_CONFIG_FILE source (S1-2)."""
        path = os.path.join(self._tmp_dir.name, 'jarvis.env')
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(text)
        patcher = patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path})
        patcher.start()
        self.addCleanup(patcher.stop)
        return path

    def test_update_config_refused_in_config_file_mode(self):
        """POST /updates/config must not write env values that the file source ignores."""
        self._file_mode('UI_PORT=8081\n')
        os.environ['AUTO_UPDATE'] = 'false'
        status, data = self._make_request(
            '/updates/config', method='POST', data={'auto_update': True}, origin='http://localhost:8081')
        self.assertEqual(status, 409)
        self.assertEqual(data['error'], 'config_file_managed')
        self.assertEqual(os.environ.get('AUTO_UPDATE'), 'false')

    def test_wake_word_update_refused_in_config_file_mode(self):
        """PR #110 review: no runtime change and no write to an unrelated file."""
        self._file_mode('UI_PORT=8081\n')
        before = open(os.environ['CONFIG_ENV_PATH'], encoding='utf-8').read()
        engine_patch = patch.object(APIHandler, '_wake_word_engine', None)  # keep the singleton isolated
        engine_patch.start()
        self.addCleanup(engine_patch.stop)
        status, data = self._make_request(
            '/voice/wake-word/config', method='POST', data={'wake_word': 'Zed'}, origin='http://localhost:8081')
        self.assertEqual(status, 409)
        self.assertEqual(data['error'], 'config_file_managed')
        self.assertEqual(open(os.environ['CONFIG_ENV_PATH'], encoding='utf-8').read(), before)

    def test_wake_word_engine_built_from_validated_file_snapshot(self):
        self._file_mode('UI_PORT=8081\nWAKE_WORD=Zed\nWAKE_WORD_ENABLED=false\nWAKE_WORD_TIMEOUT=9\n')
        with patch.object(APIHandler, '_wake_word_engine', None):
            engine = APIHandler.get_wake_word_engine()
            cfg = engine.get_config()
        self.assertEqual((cfg.wake_word, cfg.enabled, cfg.timeout_seconds), ('Zed', False, 9))

    def test_estop_and_disarm_still_work_after_config_becomes_invalid(self):
        """A bad edit to the config source must never block STOP/E-STOP (PR #98 review)."""
        path = self._file_mode('UI_PORT=8081\n')
        # No arbiter yet: it is created lazily by the first control request below.
        arbiter_patch = patch.object(APIHandler, '_control_arbiter', None)
        arbiter_patch.start()
        self.addCleanup(arbiter_patch.stop)
        status, _ = self._make_request('/updates/config')
        self.assertEqual(status, 200)  # seeds the last-known-good snapshot
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('UI_PORT=8081\nUI_PORT=8081\nNOT_A_KEY=1\n')  # duplicate + unknown
        for endpoint in ('/control/estop', '/control/disarm'):
            status, data = self._make_request(endpoint, method='POST', data={}, origin='http://localhost:8081')
            self.assertNotEqual(status, 500, (endpoint, data))
            self.assertNotEqual(status, 403, (endpoint, data))
        status, health = self._make_request('/health')
        self.assertEqual(status, 200)
        self.assertIn('E_DUPLICATE', health['config_reload_error'])

    def test_ui_origin_on_other_host_is_rejected(self):
        """Same-host UI policy: another host on the UI port must not cause side effects (PR #99 review)."""
        os.environ['AUTO_UPDATE'] = 'false'
        for path, body in (('/updates/config', {'auto_update': True}), ('/control/battery/clear', {})):
            status, data = self._make_request(path, method='POST', data=body, origin='http://evil.example:8081')
            self.assertEqual(status, 403, (path, data))
        self.assertEqual(os.environ.get('AUTO_UPDATE'), 'false')

    def test_safety_edit_refuses_arm_keeps_estop_and_reports_restart(self):
        """CR-03: a valid safety edit is not hot-applied; arm is refused; E-STOP works."""
        import config.runtime as runtime
        path = self._file_mode('UI_PORT=8081\nMAX_LINEAR_SPEED=0.4\n')
        for p in (patch.dict(runtime._active, {"fingerprint": None, "config": None, "error": None,
                                               "startup": None, "restart": ()}, clear=True),
                  patch.object(APIHandler, '_control_arbiter', None)):
            p.start()
            self.addCleanup(p.stop)
        origin = 'http://localhost:8081'
        status, _ = self._make_request('/control/arm', method='POST', data={}, origin=origin)
        self.assertEqual(status, 200)
        self._make_request('/control/disarm', method='POST', data={}, origin=origin)
        before = os.stat(path).st_mtime_ns
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('UI_PORT=8081\nMAX_LINEAR_SPEED=0.3\n')
        os.utime(path, ns=(before + 10_000_000, before + 10_000_000))
        status, data = self._make_request('/control/arm', method='POST', data={}, origin=origin)
        self.assertEqual(status, 409, data)
        self.assertIn('restart required', data.get('message', ''))
        status, data = self._make_request('/control/estop', method='POST', data={}, origin=origin)
        self.assertEqual(status, 200, data)
        status, health = self._make_request('/health')
        self.assertEqual(health['config_restart_required'], ['MAX_LINEAR_SPEED'])
        self.assertEqual(APIHandler.get_control_arbiter().max_linear_speed, 0.4)

    def test_camera_built_from_active_snapshot_not_edited_file(self):
        """CR-03 (PR #98 review): lazy camera construction uses the active snapshot."""
        path = self._file_mode('UI_PORT=8081\nHAL_CAMERA_WIDTH=320\n')
        cam_patch = patch.object(APIHandler, '_camera_hal', None)
        cam_patch.start()
        self.addCleanup(cam_patch.stop)
        from config import active_config
        self.assertEqual(active_config()['HAL_CAMERA_WIDTH'], 320)  # seed the snapshot
        before = os.stat(path).st_mtime_ns
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('UI_PORT=8081\nHAL_CAMERA_WIDTH=800\n')  # restart-required edit
        os.utime(path, ns=(before + 10_000_000, before + 10_000_000))
        cam = APIHandler.get_camera_hal()
        self.addCleanup(cam.close)
        self.assertEqual(cam.calibration.width, 320)
        # An invalid edit cannot block initialization either.
        APIHandler._camera_hal = None
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('UI_PORT=8081\nHAL_CAMERA_WIDTH=320\nHAL_CAMERA_WIDTH=320\n')
        os.utime(path, ns=(before + 20_000_000, before + 20_000_000))
        cam2 = APIHandler.get_camera_hal()
        self.addCleanup(cam2.close)
        self.assertEqual(cam2.calibration.width, 320)

    def test_origin_port_fixed_at_startup_after_valid_edit(self):
        """A valid UI_PORT edit must not split the HTTP and WS origin guards (PR #98 review)."""
        import config.runtime as runtime
        from config import validate
        path = self._file_mode('UI_PORT=8081\n')
        snapshot_patch = patch.dict(runtime._active, {'startup': validate({'UI_PORT': '8081'})})
        snapshot_patch.start()
        self.addCleanup(snapshot_patch.stop)
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write('UI_PORT=9999\n')
        status, data = self._make_request('/control/estop', method='POST', data={}, origin='http://localhost:8081')
        self.assertNotEqual(status, 403, data)
        status, _ = self._make_request('/control/estop', method='POST', data={}, origin='http://localhost:9999')
        self.assertEqual(status, 403)

    def test_get_update_config_defaults(self):
        status, data = self._make_request('/updates/config')
        self.assertEqual(status, 200)
        self.assertFalse(data['auto_update'])
        self.assertEqual(data['channel'], 'stable')
        self.assertEqual(data['schedule_utc'], '03:00')

    def test_post_update_config_requires_origin(self):
        status, data = self._make_request(
            '/updates/config',
            method='POST',
            data={'auto_update': True},
        )
        self.assertEqual(status, 403)
        self.assertEqual(data.get('error'), 'forbidden')

    def test_post_update_config_success_and_persistence(self):
        status, data = self._make_request(
            '/updates/config',
            method='POST',
            data={
                'auto_update': True,
                'channel': 'stable',
                'schedule_utc': '02:15',
            },
            origin='http://localhost:8081',
        )
        self.assertEqual(status, 200)
        self.assertTrue(data['auto_update'])
        self.assertEqual(data['channel'], 'stable')
        self.assertEqual(data['schedule_utc'], '02:15')
        self.assertTrue(data['persisted'])

        with open(self.__class__._config_path, 'r', encoding='utf-8') as handle:
            content = handle.read()

        self.assertIn('AUTO_UPDATE=true', content)
        self.assertIn('AUTO_UPDATE_CHANNEL=stable', content)
        self.assertIn('AUTO_UPDATE_SCHEDULE_UTC=02:15', content)

    def test_post_update_config_rejects_non_stable_channel(self):
        status, data = self._make_request(
            '/updates/config',
            method='POST',
            data={'channel': 'beta'},
            origin='http://localhost:8081',
        )
        self.assertEqual(status, 400)
        self.assertEqual(data.get('error'), 'bad_request')

    def test_post_update_config_rejects_invalid_schedule(self):
        status, data = self._make_request(
            '/updates/config',
            method='POST',
            data={'schedule_utc': '24:00'},
            origin='http://localhost:8081',
        )
        self.assertEqual(status, 400)
        self.assertEqual(data.get('error'), 'bad_request')

    def test_post_update_config_rejects_non_object_json(self):
        status, data = self._make_request(
            '/updates/config',
            method='POST',
            data=['not-an-object'],
            origin='http://localhost:8081',
        )
        self.assertEqual(status, 400)
        self.assertEqual(data.get('error'), 'bad_request')

    def test_post_update_config_rejects_payload_too_large(self):
        status, data = self._make_request(
            '/updates/config',
            method='POST',
            data={'schedule_utc': '03:00', 'padding': 'x' * 6000},
            origin='http://localhost:8081',
        )
        self.assertEqual(status, 413)
        self.assertEqual(data.get('error'), 'payload_too_large')

    def test_post_update_config_returns_500_when_persistence_fails(self):
        with patch('main.persist_update_config', return_value=False):
            status, data = self._make_request(
                '/updates/config',
                method='POST',
                data={'auto_update': True},
                origin='http://localhost:8081',
            )

        self.assertEqual(status, 500)
        self.assertEqual(data.get('error'), 'persistence_failed')
        self.assertFalse(data.get('persisted'))

    def test_post_update_config_persists_when_directory_is_not_writable(self):
        restricted_dir = tempfile.mkdtemp(dir=self.__class__._tmp_dir.name)
        restricted_config = os.path.join(restricted_dir, 'config.env')
        with open(restricted_config, 'w', encoding='utf-8') as handle:
            handle.write('AUTO_UPDATE=false\nAUTO_UPDATE_CHANNEL=stable\nAUTO_UPDATE_SCHEDULE_UTC=03:00\n')

        # Simulate hardened /etc directory: file is writable, directory is not.
        os.chmod(restricted_config, 0o660)
        os.chmod(restricted_dir, 0o550)

        previous_path = os.environ.get('CONFIG_ENV_PATH')
        os.environ['CONFIG_ENV_PATH'] = restricted_config
        try:
            status, data = self._make_request(
                '/updates/config',
                method='POST',
                data={'schedule_utc': '04:45'},
                origin='http://localhost:8081',
            )
            self.assertEqual(status, 200)
            self.assertTrue(data.get('persisted'))

            with open(restricted_config, 'r', encoding='utf-8') as handle:
                content = handle.read()
            self.assertIn('AUTO_UPDATE_SCHEDULE_UTC=04:45', content)
        finally:
            if previous_path is None:
                os.environ.pop('CONFIG_ENV_PATH', None)
            else:
                os.environ['CONFIG_ENV_PATH'] = previous_path
            os.chmod(restricted_dir, 0o750)


if __name__ == '__main__':
    unittest.main()
