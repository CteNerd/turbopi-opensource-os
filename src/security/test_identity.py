"""E5.1 device identity tests (L1): real openssl in the test image, temporary directories only, nothing leaves the machine."""
import os
import shutil
import stat
import subprocess

import pytest

from security import identity as idn, tls
from security.identity import IdentityError

pytestmark = pytest.mark.skipif(shutil.which('openssl') is None, reason='openssl not installed')
NAMES = ['jarvis.local', 'robot-1']


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_provision_creates_owner_only_keys_and_a_cert_usable_by_the_tls_layer(tmp_path):
    meta = idn.provision(str(tmp_path), NAMES, days=30)
    cur = tmp_path / 'identity' / 'current'
    assert mode(tmp_path / 'identity') == 0o700 and mode(cur) == 0o700
    assert mode(cur / 'identity_ed25519.key') == 0o600 and mode(cur / 'tls.key') == 0o600
    assert 'BEGIN PRIVATE KEY' in (cur / 'identity_ed25519.key').read_text()
    assert len(meta['cert_sha256']) == 64 and len(meta['identity_pub_sha256']) == 64
    p = idn.tls_paths(str(tmp_path))
    assert tls.require_transport('0.0.0.0', p['cert'], p['key']) is not None       # loads in the real TLS context
    cert = subprocess.run(['openssl', 'x509', '-in', p['cert'], '-noout', '-text'], capture_output=True, text=True).stdout
    assert 'DNS:jarvis.local' in cert and 'DNS:robot-1' in cert and 'CA:FALSE' in cert and 'TLS Web Server Authentication' in cert
    assert 'BEGIN' not in repr(meta) and 'PRIVATE' not in repr(idn.status(str(tmp_path)))


def test_provision_never_overwrites_an_existing_identity(tmp_path):
    first = idn.provision(str(tmp_path), NAMES)
    with pytest.raises(IdentityError, match='already exists'):
        idn.provision(str(tmp_path), NAMES)
    assert idn.status(str(tmp_path))['cert_sha256'] == first['cert_sha256']


@pytest.mark.parametrize('names', [[], ['a b'], ['x;rm'], ['bad_name'], ['-lead.com'], ['300.1.1.1'], ['a'] * 9, [5]])
def test_invalid_names_are_refused_before_anything_is_written(tmp_path, names):
    with pytest.raises(IdentityError):
        idn.provision(str(tmp_path), names)
    assert not (tmp_path / 'identity' / 'current').exists()
    assert [p for p in (tmp_path / 'identity').glob('staging-*')] == [] if (tmp_path / 'identity').exists() else True


@pytest.mark.parametrize('days', [0, -1, 10000, True, '30'])
def test_invalid_lifetime_is_refused(tmp_path, days):
    with pytest.raises(IdentityError):
        idn.provision(str(tmp_path), NAMES, days=days)


def test_rotation_replaces_keys_keeps_one_previous_and_names(tmp_path):
    a = idn.provision(str(tmp_path), NAMES)
    b = idn.rotate(str(tmp_path))
    assert b['cert_sha256'] != a['cert_sha256'] and b['identity_pub_sha256'] != a['identity_pub_sha256'] and b['names'] == NAMES
    st = idn.status(str(tmp_path))
    assert st['state'] == 'OK' and st['has_previous'] and st['cert_sha256'] == b['cert_sha256']
    c = idn.rotate(str(tmp_path))                                   # still exactly one previous generation
    prev = idn._inspect(str(tmp_path / 'identity' / 'previous'))
    assert prev['cert_sha256'] == b['cert_sha256'] and c['cert_sha256'] not in (a['cert_sha256'], b['cert_sha256'])


def test_failed_rotation_leaves_the_current_identity_untouched_and_no_staging(tmp_path):
    a = idn.provision(str(tmp_path), NAMES)
    with pytest.raises(IdentityError):
        idn.rotate(str(tmp_path), names=['bad name'])
    calls = {'n': 0}
    real = subprocess.run

    def flaky(*args, **kw):
        calls['n'] += 1
        if calls['n'] == 2:                                           # fail after the first key was generated
            return subprocess.CompletedProcess(args, 1, b'', b'secret path detail')
        return real(*args, **kw)
    with pytest.raises(IdentityError) as e:
        idn.rotate(str(tmp_path), runner=flaky)
    assert 'secret path' not in str(e.value)                          # openssl stderr is not echoed
    st = idn.status(str(tmp_path))
    assert st['state'] == 'OK' and st['cert_sha256'] == a['cert_sha256'] and not st['has_previous']
    assert list((tmp_path / 'identity').glob('staging-*')) == []


def test_rollback_restores_the_previous_identity_and_refuses_when_none(tmp_path):
    with pytest.raises(IdentityError, match='no previous'):
        idn.rollback(str(tmp_path))
    a = idn.provision(str(tmp_path), NAMES)
    with pytest.raises(IdentityError, match='no previous'):
        idn.rollback(str(tmp_path))
    idn.rotate(str(tmp_path))
    r = idn.rollback(str(tmp_path))
    assert r['cert_sha256'] == a['cert_sha256'] and idn.status(str(tmp_path))['cert_sha256'] == a['cert_sha256']
    assert not (tmp_path / 'identity' / 'previous').exists()


def test_status_states_missing_expiring_expired_and_invalid(tmp_path):
    assert idn.status(str(tmp_path))['state'] == 'MISSING'
    idn.provision(str(tmp_path), NAMES, days=40, now=1_800_000_000)
    import time
    assert idn.status(str(tmp_path))['state'] in ('OK', 'EXPIRING')   # real clock: well within 40 days
    t = time.time()
    assert idn.status(str(tmp_path), now=t + 20 * 86400)['state'] == 'EXPIRING'
    assert idn.status(str(tmp_path), now=t + 50 * 86400)['state'] == 'EXPIRED'
    cur = tmp_path / 'identity' / 'current'
    os.chmod(cur / 'tls.key', 0o644)
    st = idn.status(str(tmp_path))
    assert st['state'] == 'INVALID' and 'permissions' in st['reason']
    with pytest.raises(IdentityError):
        idn.tls_paths(str(tmp_path))                                  # fail closed: no TLS paths from an unsafe identity
    os.chmod(cur / 'tls.key', 0o600)
    os.remove(cur / 'identity_ed25519.key')
    assert idn.status(str(tmp_path))['state'] == 'INVALID'


def test_a_certificate_that_does_not_belong_to_the_key_is_invalid(tmp_path):
    idn.provision(str(tmp_path / 'a'), NAMES)
    idn.provision(str(tmp_path / 'b'), NAMES)
    shutil.copy(tmp_path / 'b' / 'identity' / 'current' / 'tls.crt', tmp_path / 'a' / 'identity' / 'current' / 'tls.crt')
    st = idn.status(str(tmp_path / 'a'))
    assert st['state'] == 'INVALID' and 'does not match' in st['reason']


def test_missing_openssl_is_a_clean_failure(tmp_path):
    def none(*a, **k):
        raise FileNotFoundError('openssl')
    with pytest.raises(IdentityError, match='unavailable'):
        idn.provision(str(tmp_path), NAMES, runner=none)
    assert list((tmp_path / 'identity').glob('staging-*')) == []


def test_cli_prints_fingerprints_only_and_signals_unhealthy_status(tmp_path, capsys):
    from security.__main__ import main
    assert main(['--dir', str(tmp_path), 'identity-status']) == 1                      # MISSING
    assert main(['--dir', str(tmp_path), 'identity-init', '--name', 'jarvis.local', '--days', '30']) == 0
    out = capsys.readouterr().out
    assert 'cert_sha256:' in out and 'PRIVATE' not in out and str(tmp_path) not in out
    assert main(['--dir', str(tmp_path), 'identity-init', '--name', 'jarvis.local']) == 1  # refuses to overwrite
    assert main(['--dir', str(tmp_path), 'identity-rotate']) == 0 and main(['--dir', str(tmp_path), 'identity-rollback']) == 0
    assert main(['--dir', str(tmp_path), 'identity-status']) == 0
