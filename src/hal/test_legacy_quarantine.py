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


def _auth_file(tmp_path, line, mode=0o600):
    f = tmp_path / 'auth'
    f.write_text(line + '\n')
    os.chmod(f, mode)
    return str(f)


# Every combination of inputs that an earlier design treated as "authorization", plus stale/forged artifacts. All must refuse.
MATRIX = {
    'nothing': {},
    'old_ack_phrase': {'JARVIS_LEGACY_ACTUATION_ACK': 'I-UNDERSTAND-THIS-BYPASSES-THE-ARBITER'},
    'ack_and_valid_looking_auth_file': 'auth_ok',
    'ack_and_auth_file_wrong_mode': 'auth_loose',
    'ack_and_auth_file_stale_content': 'auth_stale',
    'auth_file_only': 'auth_only',
    'auth_dir_instead_of_file': 'auth_dir',
    'dangerous_flags': {'JARVIS_MODE': 'BENCH', 'JARVIS_HARDWARE_LEVEL': 'L3', 'HAL_MOTOR_BACKEND': 'vendor'},
}


def _env_for(case, tmp_path):
    spec = MATRIX[case]
    ack = {'JARVIS_LEGACY_ACTUATION_ACK': 'I-UNDERSTAND-THIS-BYPASSES-THE-ARBITER'}
    if spec == 'auth_ok':
        return dict(ack, JARVIS_L3_AUTHORIZATION_FILE=_auth_file(tmp_path, 'ADR-0012 L3 APPROVED BY OWNER'))
    if spec == 'auth_loose':
        return dict(ack, JARVIS_L3_AUTHORIZATION_FILE=_auth_file(tmp_path, 'ADR-0012 L3 APPROVED BY OWNER', 0o644))
    if spec == 'auth_stale':
        return dict(ack, JARVIS_L3_AUTHORIZATION_FILE=_auth_file(tmp_path, 'approved 2026-12-01'))
    if spec == 'auth_only':
        return {'JARVIS_L3_AUTHORIZATION_FILE': _auth_file(tmp_path, 'ADR-0012 L3 APPROVED BY OWNER')}
    if spec == 'auth_dir':
        return dict(ack, JARVIS_L3_AUTHORIZATION_FILE=str(tmp_path))
    return spec


@pytest.mark.parametrize('case', sorted(MATRIX))
@pytest.mark.parametrize('script', SCRIPTS)
def test_always_refuses_before_any_vendor_import_device_or_config_write(script, case, tmp_path):
    cfg = tmp_path / 'config.env'
    r, sentinel = _run(script, tmp_path, _env_for(case, tmp_path), args=('--write-config', '--config-path', str(cfg)))
    assert r.returncode == q.EX_NOPERM, (case, r.stderr)
    assert 'REFUSED' in r.stderr and 'cannot be run' in r.stderr
    assert not sentinel.exists(), 'vendor SDK was imported'
    assert not cfg.exists(), 'config was written'


@pytest.mark.parametrize('script', SCRIPTS)
def test_refusal_happens_without_any_arguments_too(script, tmp_path):
    sdk = tmp_path / 'sdk' / 'HiwonderSDK'
    sdk.mkdir(parents=True)
    sentinel = tmp_path / 'IMPORTED'
    (sdk / '__init__.py').write_text(f"open({str(sentinel)!r}, 'w')\n")
    env = dict(os.environ, PYTHONPATH=str(tmp_path / 'sdk'), PYTHONDONTWRITEBYTECODE='1')
    r = subprocess.run([sys.executable, os.path.join(LEGACY, script)], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == q.EX_NOPERM and not sentinel.exists()


def test_no_authorization_path_exists_in_the_module():
    assert not hasattr(q, 'authorization_problem') and not hasattr(q, 'require_authorization')
    for script in SCRIPTS:
        with open(os.path.join(LEGACY, script), encoding='utf-8') as fh:
            text = fh.read()
        assert '_quarantine.refuse(' in text
        assert text.index('_quarantine.refuse(') < min(i for i in (text.find('import importlib'), text.find('import_module')) if i >= 0)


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
