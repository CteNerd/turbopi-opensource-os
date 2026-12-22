"""S1-4 regression: every systemd service launcher exists in the release layout."""

import os
import re
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
WORKFLOW = os.path.join(ROOT, '.github', 'workflows', 'release.yml')
UNITS = os.path.join(ROOT, 'system', 'systemd')


def _launchers():
    """Map unit file -> bin name for units started from the release's bin/ directory."""
    out = {}
    for name in sorted(os.listdir(UNITS)):
        with open(os.path.join(UNITS, name), encoding='utf-8') as fh:
            m = re.search(r'^ExecStart=/opt/turbopi/current/bin/(\S+)', fh.read(), re.M)
        if m:
            out[name] = m.group(1)
    return out


class TestReleaseLayout(unittest.TestCase):
    def setUp(self):
        with open(WORKFLOW, encoding='utf-8') as fh:
            self.workflow = fh.read()

    def test_wake_word_unit_has_a_launcher(self):
        self.assertEqual(_launchers().get('turbopi-wake-word.service'), 'wake-word')

    def test_every_launcher_is_built_made_executable_and_verified(self):
        launchers = _launchers()
        self.assertTrue(launchers)
        chmod = re.search(r'chmod \+x ([^\n]+)', self.workflow).group(1)
        for unit, binary in launchers.items():
            with self.subTest(unit=unit):
                self.assertIn(f'> "$STAGING/bin/{binary}"', self.workflow)
                self.assertIn(f'"$STAGING/bin/{binary}"', chmod)
                self.assertIn(f'./bin/{binary}', self.workflow)  # tarball verification step
                self.assertIn(unit, self.workflow)  # unit shipped with the release


if __name__ == '__main__':
    unittest.main()
