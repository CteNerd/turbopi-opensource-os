"""CR-01 / CR-08: CI runs in the restricted container; releases are stage-gated."""

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
WORKFLOW = os.path.join(ROOT, '.github', 'workflows', 'release.yml')
GATE = os.path.join(ROOT, 'tools', 'release', 'check_release_gate.py')
RUNNER = os.path.join(ROOT, 'tools', 'test-env', 'run.sh')


def _gate(text):
    with tempfile.NamedTemporaryFile('w', suffix='.stage', delete=False) as fh:
        fh.write(text)
    try:
        return subprocess.run([sys.executable, GATE, fh.name], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(fh.name)


class TestReleaseGate(unittest.TestCase):
    def test_committed_stage_refuses_release(self):
        result = subprocess.run([sys.executable, GATE, os.path.join(ROOT, 'RELEASE_STAGE')],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('development-simulation', result.stderr)

    def test_only_deployable_passes(self):
        self.assertEqual(_gate('stage = deployable\n').returncode, 0)
        for text in ('stage = development-simulation\n', '', '# nothing\n', 'stage = release\n',
                     'stage=deployable\nstage=deployable\n', 'deployable\n', 'other = deployable\n'):
            with self.subTest(text=text):
                self.assertEqual(_gate(text).returncode, 1)

    def test_missing_file_refuses(self):
        result = subprocess.run([sys.executable, GATE, os.path.join(ROOT, 'no-such-stage-file')],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)

    def test_release_job_depends_on_the_gate(self):
        with open(WORKFLOW, encoding='utf-8') as fh:
            wf = fh.read()
        self.assertIn('python3 tools/release/check_release_gate.py RELEASE_STAGE', wf)
        release = wf[wf.index('\n  release:'):]
        self.assertRegex(release.split('steps:')[0], r'needs:\s*\[test,\s*release-gate\]')


class TestCIRunsInRestrictedContainer(unittest.TestCase):
    def test_ci_uses_the_restricted_runner(self):
        with open(WORKFLOW, encoding='utf-8') as fh:
            wf = fh.read()
        test_job = wf[wf.index('\n  test:'):wf.index('\n  release-gate:')]
        self.assertIn('docker build -t jarvis-test-py311 tools/test-env', test_job)
        self.assertIn('tools/test-env/run.sh src', test_job)
        self.assertNotIn('setup-python', test_job)
        self.assertIsNone(re.search(r'^\s*(run:\s*)?python3? -m pytest', test_job, re.M),
                          'tests must not run directly on the host runner')

    def test_runner_flags(self):
        with open(RUNNER, encoding='utf-8') as fh:
            script = '\n'.join(l for l in fh.read().splitlines() if not l.lstrip().startswith('#'))
        for flag in ('--network none', '--cap-drop ALL', '--security-opt no-new-privileges', '--user'):
            self.assertIn(flag, script)
        for forbidden in ('--privileged', '--device', '--cap-add', '--network host', '-v /dev'):
            self.assertNotIn(forbidden, script)


if __name__ == '__main__':
    unittest.main()
