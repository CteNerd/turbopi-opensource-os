"""The live-camera preflight is local and read-only: it flags bad inputs and never prints secrets or contacts anything (L0 tooling, tested in L1)."""
import os
import subprocess

SCRIPT = os.path.join(os.path.dirname(__file__), '..', '..', 'tools', 'demo', 'camera_preflight.sh')
TOKEN = 'SECRET-TOKEN-VALUE-123'


def run(tmp_path, env_extra, make_pki=True, pki_mode=0o600, ca='-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n'):
    pki = tmp_path / 'pki'; pki.mkdir()
    if make_pki:
        (pki / 'ca.pem').write_text(ca); (pki / 'token').write_text(TOKEN)
        for f in ('ca.pem', 'token'):
            os.chmod(pki / f, pki_mode)
    env = {'PATH': os.environ['PATH'], 'JARVIS_CAMERA_PKI': str(pki)}
    env.update(env_extra)
    p = subprocess.run(['sh', SCRIPT], env=env, capture_output=True, text=True, timeout=30)
    return p.returncode, p.stdout + p.stderr


def test_plaintext_or_credentialed_urls_are_refused(tmp_path):
    for i, url in enumerate(('http://robot:8443', 'https://user:pw@robot:8443', 'https://robot:8443?x=1', '')):
        d = tmp_path / str(i); d.mkdir()
        rc, out = run(d, {'JARVIS_LIVE_CAMERA_URL': url})
        assert rc == 1 and 'FAIL  JARVIS_LIVE_CAMERA_URL' in out, (url, out)


def test_loose_permissions_missing_files_and_a_key_in_the_ca_file_fail(tmp_path):
    d = tmp_path / 'a'; d.mkdir()
    rc, out = run(d, {'JARVIS_LIVE_CAMERA_URL': 'https://robot:8443'}, pki_mode=0o644)
    assert rc == 1 and 'permissions are 644' in out
    d = tmp_path / 'b'; d.mkdir()
    rc, out = run(d, {'JARVIS_LIVE_CAMERA_URL': 'https://robot:8443'}, make_pki=False)
    assert rc == 1 and 'ca.pem is missing' in out and 'token is missing' in out
    d = tmp_path / 'c'; d.mkdir()
    rc, out = run(d, {'JARVIS_LIVE_CAMERA_URL': 'https://robot:8443'}, ca='-----BEGIN PRIVATE KEY-----\nx\n')
    assert rc == 1 and 'private key' in out


def test_private_directory_inside_the_repository_is_refused(tmp_path):
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
    inside = os.path.join(root, 'zz_preflight_test_tmp'); os.makedirs(inside, exist_ok=True)
    try:
        for f in ('ca.pem', 'token'):
            with open(os.path.join(inside, f), 'w') as fh:
                fh.write('-----BEGIN CERTIFICATE-----\n' if f == 'ca.pem' else TOKEN)
            os.chmod(os.path.join(inside, f), 0o600)
        p = subprocess.run(['sh', SCRIPT], env={'PATH': os.environ['PATH'], 'JARVIS_LIVE_CAMERA_URL': 'https://robot:8443', 'JARVIS_CAMERA_PKI': inside},
                           capture_output=True, text=True, timeout=30)
        assert p.returncode == 1 and 'inside the repository' in p.stdout
    finally:
        for f in ('ca.pem', 'token'):
            try:
                os.unlink(os.path.join(inside, f))
            except OSError:
                pass
        os.rmdir(inside)


def test_output_never_contains_the_token_or_the_pki_path(tmp_path):
    rc, out = run(tmp_path, {'JARVIS_LIVE_CAMERA_URL': 'https://robot-name:8443', 'JARVIS_CAMERA_HOST_MAP': 'robot-name:10.9.8.7'})
    assert TOKEN not in out and str(tmp_path) not in out and '10.9.8.7' not in out and 'robot-name' not in out


def test_script_only_reads_locally(tmp_path):
    src = open(SCRIPT).read()
    for forbidden in ('ssh ', 'scp ', 'curl ', 'wget ', 'docker run', 'docker pull', 'docker build', 'sudo'):
        assert forbidden not in src.replace('# ', ''), forbidden
