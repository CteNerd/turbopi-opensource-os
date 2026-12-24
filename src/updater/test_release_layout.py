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
            m = re.search(r'for module in ([a-z ]+); do', fh.read())
        self.assertIsNotNone(m, 'module loop not found in the release workflow')
        shipped = set(m.group(1).split())
        closure = _runtime_package_closure()
        self.assertTrue({'security', 'camera', 'board', 'config'} <= closure)
        self.assertEqual(sorted(closure - shipped), [], 'imported by a service but not packaged in the release')


    def test_every_served_teleop_asset_is_shipped_and_verified(self):
        with open(os.path.join(SRC, 'api', 'main.py'), encoding='utf-8') as fh:
            served = set(re.findall(r"\('((?:index\.html|teleop[\w]*\.(?:js|css)))',", fh.read()))
        self.assertTrue({'index.html', 'teleop.js', 'teleop_logic.js', 'teleop.css'} <= served)
        with open(WORKFLOW, encoding='utf-8') as fh:
            wf = fh.read()
        loop = re.search(r'for asset in ([\w. ]+); do', wf)
        self.assertIsNotNone(loop)
        self.assertEqual(sorted(served - set(loop.group(1).split())), [])
        self.assertIn('src/ui/teleop', wf)

    def test_missing_listed_module_is_a_hard_error(self):
        with open(WORKFLOW, encoding='utf-8') as fh:
            wf = fh.read()
        self.assertNotIn('[ -d "src/$module" ] || continue', wf)
        self.assertIn('listed module src/$module is missing', wf)

    def test_release_is_import_verified_from_its_own_tree(self):
        with open(WORKFLOW, encoding='utf-8') as fh:
            wf = fh.read()
        self.assertIn('release imports OK', wf)
        for mod in ('security.service', 'camera.upstream', 'board.client'):
            self.assertIn(mod, wf)


if __name__ == '__main__':
    unittest.main()
