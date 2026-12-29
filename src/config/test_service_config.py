"""#101: services load configuration through the validated parser (L1, SIM only).

All values are synthetic. These tests verify loading and unit wiring only; they are
not evidence about any physical limit or deployment (ADR-0005).
"""

import os
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import ConfigError, runtime, setting  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
UNITS = os.path.join(ROOT, 'system', 'systemd')
SERVICE_UNITS = ('api', 'ui', 'updater', 'wake-word')
EXAMPLE = os.path.join(ROOT, 'system', 'config.env.example')


def _fresh():
    return {"fingerprint": None, "config": None, "error": None, "startup": None, "restart": ()}


class TestSetting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.dict(runtime._active, _fresh(), clear=True)
        p.start()
        self.addCleanup(p.stop)

    def _file(self, text):
        path = os.path.join(self.tmp.name, 'jarvis.env')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text)
        return path

    def test_legacy_mode_reads_process_environment(self):
        with patch.dict(os.environ, {'ROBOT_NAME': 'Legacy'}, clear=True):
            self.assertEqual(setting('ROBOT_NAME'), 'Legacy')
            self.assertEqual(setting('LOG_LEVEL', 'INFO'), 'INFO')

    def test_file_mode_reads_validated_values_as_text(self):
        path = self._file('ROBOT_NAME=Filebot\nAUTO_UPDATE=true\nWAKE_WORD_TIMEOUT=7\n')
        with patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path}, clear=True):
            self.assertEqual(setting('ROBOT_NAME'), 'Filebot')
            self.assertEqual(setting('AUTO_UPDATE'), 'true')
            self.assertEqual(setting('WAKE_WORD_TIMEOUT'), '7')
            self.assertEqual(setting('UPDATER_POLL_INTERVAL'), '60')  # schema default
            self.assertIsNone(setting('GITHUB_RELEASES_URL'))  # unset, no default
            self.assertEqual(setting('GITHUB_RELEASES_URL', 'fallback'), 'fallback')

    def test_file_mode_ignores_process_environment(self):
        path = self._file('ROBOT_NAME=Filebot\n')
        env = {'JARVIS_CONFIG_FILE': path, 'ROBOT_NAME': 'Injected', 'AUTO_UPDATE': 'true'}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(setting('ROBOT_NAME'), 'Filebot')
            self.assertEqual(setting('AUTO_UPDATE'), 'false')

    def test_file_mode_fails_closed_on_invalid_file_at_startup(self):
        for text in ('ROBOT_NAME=a\nROBOT_NAME=b\n', 'NOT_A_KEY=1\n', 'AUTO_UPDATE=maybe\n'):
            with self.subTest(text=text), patch.dict(runtime._active, _fresh(), clear=True):
                path = self._file(text)
                with patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path}, clear=True):
                    with self.assertRaises(ConfigError):
                        setting('ROBOT_NAME')

    def test_missing_file_fails_closed(self):
        with patch.dict(os.environ, {'JARVIS_CONFIG_FILE': os.path.join(self.tmp.name, 'absent')}, clear=True):
            with self.assertRaises(OSError):
                setting('ROBOT_NAME')

    def test_non_schema_key_is_rejected(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(KeyError):
                setting('NOT_A_KEY')

    def test_service_modules_use_no_raw_environment_reads(self):
        for rel in ('updater/main.py', 'ui/main.py', 'voice/main.py', 'voice/wake_word.py'):
            with self.subTest(module=rel):
                with open(os.path.join(ROOT, 'src', rel), encoding='utf-8') as fh:
                    self.assertNotRegex(fh.read(), r'os\.environ\b')


class TestUnitFiles(unittest.TestCase):
    def _unit(self, name):
        with open(os.path.join(UNITS, f'turbopi-{name}.service'), encoding='utf-8') as fh:
            return fh.read()

    def test_service_units_use_validated_config_file(self):
        for name in SERVICE_UNITS:
            with self.subTest(unit=name):
                text = self._unit(name)
                self.assertNotRegex(text, r'(?m)^EnvironmentFile=')
                self.assertRegex(text, r'(?m)^Environment=JARVIS_CONFIG_FILE=/etc/jarvis/jarvis\.env$')

    def test_service_units_check_config_before_start_and_fail_closed(self):
        for name in SERVICE_UNITS:
            with self.subTest(unit=name):
                text = self._unit(name)
                pre = re.findall(r'(?m)^(ExecStartPre=.*config\.check.*)$', text)
                self.assertEqual(len(pre), 1)
                self.assertNotIn('ExecStartPre=-', pre[0])  # a leading "-" would ignore failure
                self.assertIn('${JARVIS_CONFIG_FILE}', pre[0])
                # The check must run before the service binary.
                self.assertLess(text.index('config.check'), text.index('\nExecStart='))

    def test_example_config_passes_the_checker(self):
        from config import load_file
        cfg = load_file(EXAMPLE)
        self.assertEqual(cfg.mode, 'SIM')


class TestInstallScript(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, 'system', 'install-services.sh'), encoding='utf-8') as fh:
            self.text = fh.read()

    def test_installs_the_validated_config_and_its_modules(self):
        self.assertIn('/etc/jarvis/jarvis.env', self.text)
        self.assertRegex(self.text, r'for module in config security camera board')
        # The service reads, never writes, its configuration.
        self.assertRegex(self.text, r'chmod 0640 /etc/jarvis/jarvis\.env')
        self.assertNotIn('cp "$REPO_ROOT/system/config.env.example" /etc/turbopi/config.env', self.text)


if __name__ == '__main__':
    unittest.main()
