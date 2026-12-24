"""Issue #100: legacy vendor-SDK actuation scripts are quarantined and nothing new bypasses the arbiter. L1 only."""
import os
import re
import stat
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LEGACY = os.path.join(ROOT, 'tools', 'legacy')
SCRIPTS = ['motor_channel_probe.py', 'motor_channel_tune.py']
sys.path.insert(0, LEGACY)
import _quarantine as q  # noqa: E402


def _run(script, tmp_path, env_extra=None, args=()):
    """Run a script in a subprocess whose vendor SDK is a tripwire that records any import."""
    sdk = tmp_path / 'sdk' / 'HiwonderSDK'
    sdk.mkdir(parents=True, exist_ok=True)
    sentinel = tmp_path / 'IMPORTED'
    (sdk / '__init__.py').write_text(f"open({str(sentinel)!r}, 'w').write('x')\n")
    (sdk / 'ros_robot_controller_sdk.py').write_text(f"open({str(sentinel)!r}, 'w').write('x')\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith('JARVIS_')}
    env.update(PYTHONPATH=str(tmp_path / 'sdk'), PYTHONDONTWRITEBYTECODE='1', **(env_extra or {}))
    r = subprocess.run([sys.executable, os.path.join(LEGACY, script), '--confirm-lifted', *args], env=env,
                       capture_output=True, text=True, timeout=20)
    return r, sentinel


@pytest.mark.parametrize('script', SCRIPTS)
def test_refuses_without_authorization_and_never_touches_the_vendor_sdk(script, tmp_path):
    r, sentinel = _run(script, tmp_path)
    assert r.returncode == q.EX_NOPERM
    assert 'REFUSED' in r.stderr and 'arbiter' in r.stderr
    assert not sentinel.exists(), 'vendor SDK was imported before the gate'


@pytest.mark.parametrize('script', SCRIPTS)
def test_acknowledgement_alone_is_not_authorization(script, tmp_path):
    r, sentinel = _run(script, tmp_path, {'JARVIS_LEGACY_ACTUATION_ACK': q.ACK})
    assert r.returncode == q.EX_NOPERM and not sentinel.exists()
    assert 'authorization' in r.stderr.lower()


@pytest.mark.parametrize('script', SCRIPTS)
def test_write_config_path_is_also_gated(script, tmp_path):
    r, sentinel = _run(script, tmp_path, args=('--write-config', '--config-path', str(tmp_path / 'config.env')))
    assert r.returncode == q.EX_NOPERM and not sentinel.exists() and not (tmp_path / 'config.env').exists()


def test_authorization_requires_exact_phrase_private_owned_regular_file(tmp_path):
    f = tmp_path / 'auth'
    f.write_text(q.AUTH_LINE + '\n')
    env = {'JARVIS_LEGACY_ACTUATION_ACK': q.ACK, 'JARVIS_L3_AUTHORIZATION_FILE': str(f)}
    os.chmod(f, 0o644)
    assert 'mode 0600' in q.authorization_problem(env)                        # group/world readable: refused
    os.chmod(f, 0o600)
    assert q.authorization_problem(env) is None                                # the only passing combination
    f.write_text('approved\n')
    assert 'approval line' in q.authorization_problem(env)
    assert q.authorization_problem(dict(env, JARVIS_LEGACY_ACTUATION_ACK='yes')) is not None
    assert q.authorization_problem(dict(env, JARVIS_L3_AUTHORIZATION_FILE=str(tmp_path / 'missing'))) is not None
    assert q.authorization_problem(dict(env, JARVIS_L3_AUTHORIZATION_FILE=str(tmp_path))) is not None   # not a regular file
    assert q.authorization_problem({}) is not None


def test_legacy_scripts_are_not_in_system_and_not_shipped():
    for s in SCRIPTS:
        assert not os.path.exists(os.path.join(ROOT, 'system', s)) and os.path.exists(os.path.join(LEGACY, s))
    shipped = ['.github/workflows/release.yml', 'system/install-services.sh', 'src/updater/install.py'] + \
        [os.path.join('system', 'systemd', f) for f in os.listdir(os.path.join(ROOT, 'system', 'systemd'))]
    for rel in shipped:
        with open(os.path.join(ROOT, rel), encoding='utf-8') as fh:
            text = fh.read()
        assert 'motor_channel' not in text and 'tools/legacy' not in text, rel
    for dirpath, _, files in os.walk(os.path.join(ROOT, 'system')):
        for f in files:
            if f.endswith('.py'):
                with open(os.path.join(dirpath, f), encoding='utf-8') as fh:
                    assert 'HiwonderSDK' not in fh.read(), f'{f}: vendor actuation does not belong under system/'


ALLOWED_SDK_IMPORTERS = {
    'src/hal/motor.py', 'src/hal/head.py',                                  # vendor HALs: unreachable from factories since E4.3
    'tools/legacy/motor_channel_probe.py', 'tools/legacy/motor_channel_tune.py',
    'tools/r21/r21_guard.py',                                               # the guard that blocks the import under test
}


def test_no_new_file_imports_the_vendor_motor_sdk():
    pat = re.compile(r"import_module\(\s*['\"]HiwonderSDK|^\s*(from|import)\s+HiwonderSDK", re.M)
    found = set()
    for top in ('src', 'tools', 'system'):
        for dirpath, dirs, files in os.walk(os.path.join(ROOT, top)):
            dirs[:] = [d for d in dirs if d != '__pycache__']
            for f in files:
                if f.endswith('.py') and not f.startswith('test_'):
                    rel = os.path.relpath(os.path.join(dirpath, f), ROOT)
                    with open(os.path.join(dirpath, f), encoding='utf-8') as fh:
                        if pat.search(fh.read()):
                            found.add(rel)
    assert found <= ALLOWED_SDK_IMPORTERS, f'new vendor SDK importer(s) outside the arbiter path: {sorted(found - ALLOWED_SDK_IMPORTERS)}'


def test_legacy_directory_has_no_executable_bit_surprises():
    for s in SCRIPTS:
        assert os.access(os.path.join(LEGACY, s), os.R_OK)
        assert stat.S_IMODE(os.stat(os.path.join(LEGACY, s)).st_mode) & 0o022 == 0
