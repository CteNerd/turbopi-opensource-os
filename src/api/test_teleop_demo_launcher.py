"""The demo launcher builds its docker command with positional arguments: private paths with spaces survive, exactly two
read-only credential mounts are passed, and no private value is printed. A stub `docker` records its argv; nothing runs."""
import os
import stat
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, 'tools', 'demo', 'teleop_demo.sh')


def run(tmp_path, env_extra):
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    log = tmp_path / 'argv'
    stub = bindir / 'docker'
    stub.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\0" "$a"; done > "$STUB_LOG"\n')
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {k: v for k, v in os.environ.items() if not k.startswith('JARVIS_')}
    env.update(PATH=f'{bindir}:{env["PATH"]}', STUB_LOG=str(log), **env_extra)
    r = subprocess.run(['sh', SCRIPT], env=env, capture_output=True, text=True, timeout=20)
    argv = log.read_bytes().decode().split('\0')[:-1] if log.exists() else None
    return r, argv


def test_default_run_has_no_credential_mounts_or_camera_flags(tmp_path):
    r, argv = run(tmp_path, {})
    assert r.returncode == 0 and argv[0] == 'run'
    assert [a for a in argv if a.startswith('/camera') or '/camera/' in a] == []
    assert '--live-camera-url' not in argv


def test_private_directory_with_spaces_gives_exactly_two_readonly_mounts_and_exact_values(tmp_path):
    pki = tmp_path / 'my private pki dir'
    pki.mkdir()
    (pki / 'ca.pem').write_text('x')
    (pki / 'token').write_text('x')
    url = 'https://robot-name.example:8443'
    r, argv = run(tmp_path, {'JARVIS_LIVE_CAMERA_URL': url, 'JARVIS_CAMERA_PKI': str(pki), 'JARVIS_CAMERA_HOST_MAP': 'robot-name.example:192.0.2.7'})
    assert r.returncode == 0, r.stderr
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == '-v' and '/camera/' in argv[i + 1]]
    assert mounts == [f'{pki}/ca.pem:/camera/ca.pem:ro', f'{pki}/token:/camera/token:ro']
    assert all(m.endswith(':ro') for m in mounts)
    assert sum(1 for a in argv if a == '-v') == 3                                   # the repo mount plus exactly those two
    assert argv[argv.index('--add-host') + 1] == 'robot-name.example:192.0.2.7'
    assert argv[argv.index('--live-camera-url') + 1] == url
    assert argv[argv.index('--live-camera-token-file') + 1] == '/camera/token'
    assert argv[argv.index('--live-camera-ca-file') + 1] == '/camera/ca.pem'
    assert argv[argv.index('--relay') - 1] == 'tools/demo/teleop_demo.py'
    assert str(pki) not in r.stdout + r.stderr and url not in r.stdout + r.stderr   # private values are never printed


def test_missing_credentials_abort_before_docker_runs(tmp_path):
    pki = tmp_path / 'empty dir'
    pki.mkdir()
    r, argv = run(tmp_path, {'JARVIS_LIVE_CAMERA_URL': 'https://x.example:1', 'JARVIS_CAMERA_PKI': str(pki)})
    assert r.returncode == 2 and argv is None
    assert str(pki) not in r.stderr
