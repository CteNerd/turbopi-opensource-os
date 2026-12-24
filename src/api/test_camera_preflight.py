"""Live-camera preflight (L0 tooling, tested in L1 with synthetic fixtures and stubbed docker/port/id commands).

Nothing here touches a real Docker endpoint, the robot, a real credential or the network."""
import os
import shutil
import stat
import subprocess

import pytest

SCRIPT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'tools', 'demo', 'camera_preflight.sh'))
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
TOKEN = 'SENTINEL-TOKEN-VALUE-123'
HOST = 'sentinel-robot.example'
pytestmark = pytest.mark.skipif(shutil.which('openssl') is None, reason='openssl not installed')

DOCKER_STUB = '''#!/bin/sh
mode="${STUB_DOCKER:-good}"
case "$1" in
  context)
    case "$2" in
      show) [ "$mode" = noctx ] && exit 1; echo default ;;
      inspect) case "$mode" in remote) echo tcp://203.0.113.9:2376 ;; ssh) echo ssh://x ;; noctx) exit 1 ;; *) echo unix:///var/run/docker.sock ;; esac ;;
    esac ;;
  image) [ "$mode" = noimage ] && exit 1; echo sha256:abc ;;
  ps) case "$mode" in psfail) exit 1 ;; running) echo jarvis-teleop-demo ;; *) echo other-container ;; esac ;;
  *) exit 99 ;;
esac
'''
PY_STUB = '''#!/bin/sh
exit "${STUB_PORT_RC:-0}"
'''
ID_STUB = '''#!/bin/sh
[ "$1" = "-u" ] && echo "${STUB_UID:-}" && exit 0
exit 1
'''


def stub(path, text):
    path.write_text(text); path.chmod(0o755)


def make_cert(path):
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes', '-keyout', os.devnull,
                    '-out', str(path), '-subj', '/CN=synthetic-test-ca', '-days', '2'], check=True, capture_output=True)


class Rig:
    def __init__(self, tmp):
        self.tmp = tmp
        self.pki = tmp / 'pki'; self.pki.mkdir(); self.pki.chmod(0o700)
        make_cert(self.pki / 'ca.pem'); (self.pki / 'token').write_text(TOKEN)
        for f in ('ca.pem', 'token'):
            (self.pki / f).chmod(0o600)
        self.bin = tmp / 'bin'; self.bin.mkdir()
        stub(self.bin / 'docker', DOCKER_STUB); stub(self.bin / 'python3', PY_STUB)
        self.env = {'PATH': '%s:/usr/bin:/bin' % self.bin, 'JARVIS_LIVE_CAMERA_URL': 'https://%s:8443' % HOST, 'JARVIS_CAMERA_PKI': str(self.pki),
                    'JARVIS_CAMERA_HOST_MAP': '%s:192.0.2.7' % HOST}

    def run(self, **env):
        e = dict(self.env)
        for k, v in env.items():
            if v is None:
                e.pop(k, None)
            else:
                e[k] = v
        p = subprocess.run(['/bin/sh', SCRIPT], env=e, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout + p.stderr


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def assert_fail(rig, needle, **env):
    rc, out = rig.run(**env)
    assert rc == 1 and 'FAIL' in out and needle in out, out
    for secret in (TOKEN, HOST, '192.0.2.7', str(rig.tmp), 'SENTINEL'):
        assert secret not in out, 'diagnostic echoed a user-provided value'
    return out


def test_complete_positive_run_with_stubs_prints_no_user_values(rig):
    rc, out = rig.run()
    assert rc == 0 and 'FAIL' not in out and 'Preflight passed' in out, out
    for secret in (TOKEN, HOST, '192.0.2.7', str(rig.tmp), 'SENTINEL'):
        assert secret not in out
    for needle in ('well-formed https host:port', 'host map is name:ipv4', 'mode is 700', 'owned by the current user', 'holds certificate blocks only',
                   'endpoint is local', 'approved test image is present', 'no demo container running', 'port 8088 is free', 'port 8766 is free'):
        assert needle in out, needle


@pytest.mark.parametrize('url', ['http://h:1', 'https://u:p@h:1', 'https://h:1/x', 'https://h:1?q=1', 'https://h:1#f', 'https://h:abc', 'https://h:70000', 'https://-bad', 'https://h h', 'ftp://h', ''])
def test_malformed_urls_are_refused(rig, url):
    assert_fail(rig, 'camera URL', JARVIS_LIVE_CAMERA_URL=url)
    rc, out = rig.run(JARVIS_LIVE_CAMERA_URL=url, JARVIS_CAMERA_HOST_MAP=None)
    assert rc == 1


@pytest.mark.parametrize('m', ['nocolon', 'a:b', 'sentinel-robot.example:999.1.1.1', 'sentinel-robot.example:1.2.3', 'other.example:192.0.2.7', ':1.2.3.4', 'a b:1.2.3.4'])
def test_malformed_or_mismatched_host_maps_are_refused(rig, m):
    assert_fail(rig, 'host map', JARVIS_CAMERA_HOST_MAP=m)


def test_directory_and_file_mode_must_be_exact(rig):
    rig.pki.chmod(0o755); assert_fail(rig, 'directory mode must be exactly 700')
    rig.pki.chmod(0o700); (rig.pki / 'token').chmod(0o640); assert_fail(rig, 'token mode must be exactly 600')
    (rig.pki / 'token').chmod(0o600); (rig.pki / 'ca.pem').chmod(0o400); assert_fail(rig, 'ca.pem mode must be exactly 600')


def test_owner_mismatch_is_refused(rig):
    stub(rig.bin / 'id', ID_STUB)
    assert_fail(rig, 'not owned by the current user', STUB_UID='424242')
    assert_fail(rig, 'cannot determine the current user', STUB_UID='')


def test_symlinks_and_non_regular_files_are_refused(rig, tmp_path):
    real = tmp_path / 'real_token'; real.write_text(TOKEN); real.chmod(0o600)
    (rig.pki / 'token').unlink(); os.symlink(real, rig.pki / 'token')
    assert_fail(rig, 'token is a symbolic link')
    (rig.pki / 'token').unlink(); (rig.pki / 'token').mkdir()
    assert_fail(rig, 'token is missing or not a regular file')
    link = tmp_path / 'pkilink'; os.symlink(rig.pki, link)
    assert_fail(rig, 'private directory is a symbolic link', JARVIS_CAMERA_PKI=str(link))
    assert_fail(rig, 'not a directory', JARVIS_CAMERA_PKI=str(tmp_path / 'missing'))


def test_directory_inside_the_repository_is_refused():
    inside = os.path.join(ROOT, 'zz_preflight_test_tmp')
    os.makedirs(inside, exist_ok=True); os.chmod(inside, 0o700)
    try:
        import tempfile
        tmp = __import__('pathlib').Path(tempfile.mkdtemp())
        r = Rig(tmp)
        for f in ('ca.pem', 'token'):
            shutil.copy(r.pki / f, os.path.join(inside, f)); os.chmod(os.path.join(inside, f), 0o600)
        rc, out = r.run(JARVIS_CAMERA_PKI=inside)
        assert rc == 1 and 'inside the repository' in out
    finally:
        shutil.rmtree(inside, ignore_errors=True)


def test_ca_must_be_certificates_only_and_parse(rig):
    pem = (rig.pki / 'ca.pem').read_text()
    (rig.pki / 'ca.pem').write_text(pem + '-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n')
    assert_fail(rig, 'certificate blocks only')
    (rig.pki / 'ca.pem').write_text('-----BEGIN CERTIFICATE-----\nnot a certificate\n-----END CERTIFICATE-----\n')
    assert_fail(rig, 'does not parse as a certificate')
    (rig.pki / 'ca.pem').write_text('')
    assert_fail(rig, 'certificate blocks only')


def test_empty_or_blank_token_is_refused(rig):
    (rig.pki / 'token').write_text(' \n\t\n'); assert_fail(rig, 'token is empty')


@pytest.mark.parametrize('mode,needle', [('remote', 'not a local socket'), ('ssh', 'not a local socket'), ('noctx', 'cannot determine the docker endpoint'),
                                         ('noimage', 'approved test image not found'), ('psfail', 'cannot list running containers'), ('running', 'already running')])
def test_docker_failures_are_failures_not_clean_results(rig, mode, needle):
    assert_fail(rig, needle, STUB_DOCKER=mode)


def test_remote_docker_host_variable_and_missing_docker_and_unapproved_image(rig):
    assert_fail(rig, 'DOCKER_HOST is set', DOCKER_HOST='tcp://203.0.113.9:2376')
    (rig.bin / 'docker').unlink()
    assert_fail(rig, 'docker not found')
    assert_fail(rig, 'not the approved image', JARVIS_TEST_IMAGE='some/other:latest')


def test_occupied_or_uncheckable_ports_fail(rig):
    assert_fail(rig, 'port 8088 is in use', STUB_PORT_RC='3')
    assert_fail(rig, 'cannot check loopback port', STUB_PORT_RC='4')
    (rig.bin / 'python3').unlink()                       # a PATH with the needed tools but no python3: the port check cannot run
    tools = rig.tmp / 'tools'; tools.mkdir()
    for t in ('grep', 'awk', 'tr', 'wc', 'stat', 'id', 'openssl', 'dirname', 'cat', 'printf'):
        found = shutil.which(t)
        if found:
            os.symlink(found, tools / t)
    out = assert_fail(rig, 'cannot check loopback ports', PATH='%s:%s' % (rig.bin, tools))
    assert 'is free' not in out


def test_script_only_reads_locally():
    src = open(SCRIPT).read()
    code = '\n'.join(l for l in src.splitlines() if not l.lstrip().startswith('#'))
    for forbidden in ('ssh ', 'scp ', 'curl ', 'wget ', 'docker run', 'docker pull', 'docker build', 'sudo', 'nc '):
        assert forbidden not in code, forbidden
