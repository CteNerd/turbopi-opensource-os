"""#101: persisted configuration edits are validated before they replace the file (L1, SIM)."""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))

import main  # noqa: E402
from config import runtime  # noqa: E402


class TestPersistValidation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'config.env')
        # Isolate the process-wide last-known-good snapshot from other tests.
        fresh = {"fingerprint": None, "config": None, "error": None, "startup": None, "restart": ()}
        patcher = patch.dict(runtime._active, fresh, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, text, fn):
        with open(self.path, 'w', encoding='utf-8') as fh:
            fh.write(text)
        with patch.dict(os.environ, {'CONFIG_ENV_PATH': self.path}, clear=True):
            result = fn()
        with open(self.path, encoding='utf-8') as fh:
            return result, fh.read()

    def test_valid_edit_is_persisted(self):
        ok, after = self._run('ROBOT_NAME=Bot\n', lambda: main.persist_update_config(auto_update=True))
        self.assertTrue(ok)
        self.assertIn('AUTO_UPDATE=true', after)

    def test_invalid_candidate_is_refused_and_file_untouched(self):
        # A duplicate key already in the file makes the candidate invalid.
        before = 'ROBOT_NAME=a\nROBOT_NAME=b\n'
        ok, after = self._run(before, lambda: main.persist_update_config(auto_update=True))
        self.assertFalse(ok)
        self.assertEqual(after, before)

    def test_wake_word_candidate_is_validated_too(self):
        before = 'NOT_A_KEY=1\n'
        ok, after = self._run(before, lambda: main.persist_wake_word_config('Jarvis', True))
        self.assertFalse(ok)
        self.assertEqual(after, before)

    def test_persist_is_refused_in_file_mode(self):
        before = 'ROBOT_NAME=Bot\n'
        with open(self.path, 'w', encoding='utf-8') as fh:
            fh.write(before)
        env = {'JARVIS_CONFIG_FILE': self.path, 'CONFIG_ENV_PATH': self.path}
        with patch.dict(os.environ, env, clear=True):
            self.assertFalse(main.persist_update_config(auto_update=True))
            self.assertFalse(main.persist_wake_word_config('Jarvis', True))
        with open(self.path, encoding='utf-8') as fh:
            self.assertEqual(fh.read(), before)


if __name__ == '__main__':
    unittest.main()


class TestDiagnosticsConfigSource(unittest.TestCase):
    """Diagnostics read the authoritative config source and redact secrets (#101)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fresh = {"fingerprint": None, "config": None, "error": None, "startup": None, "restart": ()}
        patcher = patch.dict(runtime._active, fresh, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text)
        return path

    def _config_member(self):
        import io
        import tarfile
        with patch.object(main, '_safe_run', return_value=''):
            blob = main.build_diagnostics_bundle()
        with tarfile.open(fileobj=io.BytesIO(blob), mode='r:gz') as tar:
            return tar.extractfile('config.env.redacted').read().decode()

    def test_file_mode_reads_jarvis_config_file_not_the_legacy_path(self):
        live = self._write('jarvis.env', 'ROBOT_NAME=LiveBot\nOPENAI_API_KEY=sk-test-secret-value\n')
        legacy = self._write('legacy.env', 'ROBOT_NAME=StaleBot\n')
        env = {'JARVIS_CONFIG_FILE': live, 'DIAGNOSTICS_CONFIG_PATH': legacy}
        with patch.dict(os.environ, env, clear=True):
            text = self._config_member()
        self.assertIn('LiveBot', text)
        self.assertNotIn('StaleBot', text)
        self.assertNotIn('sk-test-secret-value', text)  # redaction preserved

    def test_legacy_mode_still_reads_the_diagnostics_path(self):
        legacy = self._write('legacy.env', 'ROBOT_NAME=LegacyBot\n')
        with patch.dict(os.environ, {'DIAGNOSTICS_CONFIG_PATH': legacy}, clear=True):
            self.assertIn('LegacyBot', self._config_member())
