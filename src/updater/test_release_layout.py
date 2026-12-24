"""S1-4 regression: every systemd service launcher exists in the release layout."""

import ast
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


SRC = os.path.join(ROOT, 'src')
ENTRY_PACKAGES = ('api', 'ui', 'updater', 'voice')  # the four bin/ launchers


def _runtime_package_closure():
    """Top-level src packages imported (transitively) by the service entry packages (#139)."""
    packages = {d for d in os.listdir(SRC) if os.path.isdir(os.path.join(SRC, d)) and not d.startswith('__')}
    seen, todo = set(), list(ENTRY_PACKAGES)
    while todo:
        pkg = todo.pop()
        if pkg in seen:
            continue
        seen.add(pkg)
        for name in os.listdir(os.path.join(SRC, pkg)):
            if not name.endswith('.py') or name.startswith(('test_', 'manual_test_')):
                continue
            with open(os.path.join(SRC, pkg, name), encoding='utf-8') as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    todo.append(node.module.split('.')[0])
                elif isinstance(node, ast.Import):
                    todo.extend(a.name.split('.')[0] for a in node.names)
            todo[:] = [t for t in todo if t in packages]
    return seen


class TestReleaseModules(unittest.TestCase):
    def test_every_imported_runtime_package_is_shipped(self):
        with open(WORKFLOW, encoding='utf-8') as fh:
            shipped = set(re.search(r'for module in ([a-z ]+); do', fh.read()).group(1).split())
        closure = _runtime_package_closure()
        self.assertTrue({'security', 'camera', 'board', 'config'} <= closure)
        self.assertEqual(sorted(closure - shipped), [], 'imported by a service but not packaged in the release')


if __name__ == '__main__':
    unittest.main()
