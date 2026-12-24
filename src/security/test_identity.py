"""E5.1 device identity tests (L1): real openssl in the test image, temporary directories only, nothing leaves the machine."""
import json
import os
import shutil
import stat
import subprocess
import threading
import time

import pytest

from security import identity as idn, tls
from security.identity import IdentityError

pytestmark = pytest.mark.skipif(shutil.which('openssl') is None, reason='openssl not installed')
NAMES = ['jarvis.local', 'robot-1', '192.0.2.10']


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


@pytest.fixture
def sd(tmp_path):
    d = tmp_path / 'state'; d.mkdir(); d.chmod(0o700)
    return str(d)


@pytest.fixture(autouse=True)
def no_hook():
    idn._HOOK = None
    yield
    idn._HOOK = None


def gens(sd):
    return sorted(p for p in os.listdir(os.path.join(sd, 'identity')) if p.startswith('gen-'))


def cur_dir(sd):
    st = json.load(open(os.path.join(sd, 'identity', 'state.json')))
    return os.path.join(sd, 'identity', st['current'])


def prev_dir(sd):
    st = json.load(open(os.path.join(sd, 'identity', 'state.json')))
    return os.path.join(sd, 'identity', st['previous'])


def sh(*args):
    subprocess.run(list(args), check=True, capture_output=True)


def restamp(gdir):
    """Rewrite metadata so only the profile under test can fail (fingerprints/expiry follow the replaced files)."""
    meta = json.load(open(os.path.join(gdir, 'meta.json')))
    der = subprocess.run(['openssl', 'x509', '-in', os.path.join(gdir, 'tls.crt'), '-outform', 'DER'], capture_output=True, check=True).stdout
    end = subprocess.run(['openssl', 'x509', '-in', os.path.join(gdir, 'tls.crt'), '-noout', '-enddate'], capture_output=True, check=True).stdout.decode().split('=')[1]
    import ssl
    meta.update(cert_sha256=idn._fp(der), expires=int(ssl.cert_time_to_seconds(end.strip())))
    json.dump(meta, open(os.path.join(gdir, 'meta.json'), 'w'))


def reissue(gdir, key_args=('EC', '-pkeyopt', 'ec_paramgen_curve:P-256'), san='DNS:jarvis.local,DNS:robot-1,IP:192.0.2.10', ext=None, days=30):
    ext = ext or ['basicConstraints=critical,CA:FALSE', 'keyUsage=critical,digitalSignature', 'extendedKeyUsage=serverAuth']
    k, c = os.path.join(gdir, 'tls.key'), os.path.join(gdir, 'tls.crt')
    sh('openssl', 'genpkey', '-algorithm', key_args[0], *key_args[1:], '-out', k)
    args = ['openssl', 'req', '-new', '-x509', '-key', k, '-days', str(days), '-subj', '/CN=x', '-out', c]
    if san:
        args += ['-addext', 'subjectAltName=' + san]
    for e in ext:
        args += ['-addext', e]
    sh(*args)
    os.chmod(k, 0o600); os.chmod(c, 0o644)
    restamp(gdir)


# ------------------------------------------------------------------ healthy generation
def test_provision_creates_a_healthy_owner_only_identity_usable_by_the_tls_layer(sd):
    meta = idn.provision(sd, NAMES, days=90)
    root = os.path.join(sd, 'identity')
    assert mode(root) == 0o700 and mode(cur_dir(sd)) == 0o700 and mode(os.path.join(root, 'state.json')) == 0o600
    for f, m in (('identity_ed25519.key', 0o600), ('tls.key', 0o600), ('meta.json', 0o600), ('tls.crt', 0o644)):
        assert mode(os.path.join(cur_dir(sd), f)) == m, f
    assert len(meta['cert_sha256']) == 64
    p = idn.tls_paths(sd)
    assert tls.require_transport('0.0.0.0', p['cert'], p['key']) is not None
    st = idn.status(sd)
    assert st['state'] == 'OK' and 'PRIVATE' not in repr(st) and sd not in repr(st)


def test_provision_never_overwrites_and_rejects_bad_input_before_writing(sd):
    first = idn.provision(sd, NAMES)
    with pytest.raises(IdentityError, match='already exists'):
        idn.provision(sd, NAMES)
    assert idn.status(sd)['cert_sha256'] == first['cert_sha256']
    for names in ([], ['a b'], ['x;rm'], ['bad_name'], ['-lead.com'], ['300.1.1.1'], ['a'] * 9, [5], 'jarvis.local'):
        d = os.path.join(os.path.dirname(sd), 'other'); shutil.rmtree(d, ignore_errors=True); os.mkdir(d); os.chmod(d, 0o700)
        with pytest.raises(IdentityError):
            idn.provision(d, names)
        assert not os.path.exists(os.path.join(d, 'identity'))
    for days in (0, -1, 10000, True, '30'):
        d = os.path.join(os.path.dirname(sd), 'other2'); shutil.rmtree(d, ignore_errors=True); os.mkdir(d); os.chmod(d, 0o700)
        with pytest.raises(IdentityError):
            idn.provision(d, NAMES, days=days)


# ------------------------------------------------------------------ storage trust
def test_unsafe_existing_directories_are_refused_and_never_changed(tmp_path):
    d = tmp_path / 's'; d.mkdir(); d.chmod(0o777)
    with pytest.raises(IdentityError, match='unsafe permissions'):
        idn.provision(str(d), NAMES)
    assert mode(d) == 0o777 and not (d / 'identity').exists()
    d.chmod(0o700); (d / 'identity').mkdir(); (d / 'identity').chmod(0o755)
    with pytest.raises(IdentityError, match='unsafe permissions'):
        idn.provision(str(d), NAMES)
    assert mode(d / 'identity') == 0o755                                    # refused, not repaired
    assert idn.status(str(d))['state'] == 'INVALID'
    shutil.rmtree(d / 'identity'); real = tmp_path / 'real'; real.mkdir(); real.chmod(0o700)
    os.symlink(real, d / 'identity')
    with pytest.raises(IdentityError, match='not a real directory'):
        idn.provision(str(d), NAMES)
    link = tmp_path / 'linkstate'; os.symlink(d, link)
    with pytest.raises(IdentityError, match='not a real directory'):
        idn.provision(str(link), NAMES)


def test_wrong_owner_is_refused_everywhere(sd, monkeypatch):
    idn.provision(sd, NAMES)
    monkeypatch.setattr(idn.os, 'geteuid', lambda: 424242)
    st = idn.status(sd)
    assert st['state'] == 'INVALID' and 'not owned' in st['reason']
    for fn in (lambda: idn.rotate(sd), lambda: idn.rollback(sd), lambda: idn.tls_paths(sd), lambda: idn.provision(sd, NAMES)):
        with pytest.raises(IdentityError, match='not owned'):
            fn()


@pytest.mark.parametrize('victim,change,needle', [
    ('tls.key', lambda p: os.chmod(p, 0o640), 'unsafe permissions'),
    ('identity_ed25519.key', lambda p: os.chmod(p, 0o644), 'unsafe permissions'),
    ('meta.json', lambda p: os.chmod(p, 0o666), 'unsafe permissions'),
    ('tls.crt', lambda p: os.chmod(p, 0o664), 'unsafe permissions'),
    ('tls.key', lambda p: (os.unlink(p), os.symlink('/dev/null', p)), 'not a regular file'),
    ('meta.json', lambda p: (os.unlink(p), os.mkdir(p)), 'not a regular file'),
    ('tls.crt', lambda p: os.unlink(p), 'missing'),
])
def test_unsafe_generation_files_make_status_invalid_and_stop_every_operation(sd, victim, change, needle):
    idn.provision(sd, NAMES)
    change(os.path.join(cur_dir(sd), victim))
    st = idn.status(sd)
    assert st['state'] == 'INVALID' and needle in st['reason'] and sd not in st['reason']
    with pytest.raises(IdentityError):
        idn.tls_paths(sd)


def test_unexpected_files_and_a_malformed_selector_are_refused(sd):
    idn.provision(sd, NAMES)
    open(os.path.join(cur_dir(sd), 'extra'), 'w').close()
    assert idn.status(sd)['state'] == 'INVALID'
    os.unlink(os.path.join(cur_dir(sd), 'extra'))
    sel = os.path.join(sd, 'identity', 'state.json')
    for bad in ('not json', '{}', json.dumps({'v': 1, 'current': '../x', 'previous': None, 'retired': [], 'next': 2}),
                json.dumps({'v': 1, 'current': 'gen-0001', 'previous': 'gen-0001', 'retired': [], 'next': 2})):
        open(sel, 'w').write(bad); os.chmod(sel, 0o600)
        assert idn.status(sd)['state'] == 'INVALID'
        with pytest.raises(IdentityError):
            idn.rotate(sd)
    open(os.path.join(sd, 'identity', 'stranger'), 'w').close()
    open(sel, 'w').write(json.dumps({'v': 1, 'current': 'gen-0001', 'previous': None, 'retired': [], 'next': 2})); os.chmod(sel, 0o600)
    with pytest.raises(IdentityError, match='unexpected entry'):
        idn.rotate(sd)                                                      # refuse rather than delete unknown content


# ------------------------------------------------------------------ complete profile
@pytest.mark.parametrize('label,kw,needle', [
    ('wrong names', dict(san='DNS:other.example'), None),
    ('missing names', dict(san=None), None),
    ('extra name', dict(san='DNS:jarvis.local,DNS:robot-1,IP:192.0.2.10,DNS:extra.example'), 'names do not match'),
    ('CA certificate', dict(ext=['basicConstraints=critical,CA:TRUE', 'keyUsage=critical,digitalSignature', 'extendedKeyUsage=serverAuth']), None),
    ('no EKU', dict(ext=['basicConstraints=critical,CA:FALSE', 'keyUsage=critical,digitalSignature']), None),
    ('client EKU too', dict(ext=['basicConstraints=critical,CA:FALSE', 'keyUsage=critical,digitalSignature', 'extendedKeyUsage=serverAuth,clientAuth']), 'serverAuth only'),
    ('extra key usage', dict(ext=['basicConstraints=critical,CA:FALSE', 'keyUsage=critical,digitalSignature,keyEncipherment', 'extendedKeyUsage=serverAuth']), 'digitalSignature only'),
    ('RSA TLS key', dict(key_args=('RSA', '-pkeyopt', 'rsa_keygen_bits:2048')), 'not ECDSA P-256'),
    ('P-384 TLS key', dict(key_args=('EC', '-pkeyopt', 'ec_paramgen_curve:P-384')), 'not ECDSA P-256'),
    ('Ed25519 TLS key', dict(key_args=('ed25519',)), 'not ECDSA P-256'),
])
def test_certificate_and_key_profile_is_enforced(sd, label, kw, needle):
    idn.provision(sd, NAMES)
    reissue(cur_dir(sd), **kw)
    st = idn.status(sd)
    assert st['state'] == 'INVALID', label
    if needle:
        assert needle in st['reason'], st
    with pytest.raises(IdentityError):
        idn.tls_paths(sd)


def test_identity_key_type_and_metadata_consistency_are_enforced(sd):
    idn.provision(sd, NAMES)
    g = cur_dir(sd)
    sh('openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', os.path.join(g, 'identity_ed25519.key'))
    os.chmod(os.path.join(g, 'identity_ed25519.key'), 0o600)
    assert 'not Ed25519' in idn.status(sd)['reason']
    for field, val in (('cert_sha256', 'f' * 64), ('identity_pub_sha256', 'e' * 64), ('expires', 1), ('names', ['other.example'])):
        d2 = sd + '_m' + field; os.mkdir(d2); os.chmod(d2, 0o700)
        idn.provision(d2, NAMES)
        mp = os.path.join(cur_dir(d2), 'meta.json'); meta = json.load(open(mp)); meta[field] = val; json.dump(meta, open(mp, 'w'))
        assert idn.status(d2)['state'] == 'INVALID', field
    d3 = sd + '_junk'; os.mkdir(d3); os.chmod(d3, 0o700); idn.provision(d3, NAMES)
    open(os.path.join(cur_dir(d3), 'meta.json'), 'w').write('{broken')
    assert 'unreadable' in idn.status(d3)['reason']
    d4 = sd + '_types'; os.mkdir(d4); os.chmod(d4, 0o700); idn.provision(d4, NAMES)
    mp = os.path.join(cur_dir(d4), 'meta.json'); meta = json.load(open(mp)); meta['created'] = 'yesterday'; json.dump(meta, open(mp, 'w'))
    assert 'malformed' in idn.status(d4)['reason']


def test_validity_interval_future_dated_expiring_and_expired(sd):
    idn.provision(sd, NAMES, days=40)
    t = time.time()
    assert idn.status(sd, now=t)['state'] in ('OK', 'EXPIRING')
    assert idn.status(sd, now=t + 20 * 86400)['state'] == 'EXPIRING'
    ex = idn.status(sd, now=t + 50 * 86400)
    assert ex['state'] == 'EXPIRED' and ex['days_left'] < 0
    with pytest.raises(IdentityError, match='EXPIRED'):
        idn.tls_paths(sd, now=t + 50 * 86400)
    fut = idn.status(sd, now=t - 3600)                                       # before notBefore
    assert fut['state'] == 'INVALID' and 'not yet valid' in fut['reason']


def test_missing_and_unusable_openssl_are_clean_failures(sd):
    def none(*a, **k):
        raise FileNotFoundError('openssl')
    with pytest.raises(IdentityError, match='unavailable'):
        idn.provision(sd, NAMES, runner=none)
    assert not os.path.exists(os.path.join(sd, 'identity', 'state.json'))
    assert [p for p in os.listdir(os.path.join(sd, 'identity')) if p != '.lock'] == []


# ------------------------------------------------------------------ rotation, commit safety, concurrency
def test_rotation_keeps_exactly_one_previous_and_names(sd):
    a = idn.provision(sd, NAMES)
    b = idn.rotate(sd)
    assert b['cert_sha256'] != a['cert_sha256'] and b['names'] == NAMES
    assert idn.status(sd)['has_previous'] and len(gens(sd)) == 2
    c = idn.rotate(sd)
    assert len(gens(sd)) == 2 and idn._validate(prev_dir(sd), time.time())['cert_sha256'] == b['cert_sha256']
    assert c['cert_sha256'] not in (a['cert_sha256'], b['cert_sha256'])


def test_failed_rotation_leaves_current_untouched_without_leaking_openssl_output(sd):
    a = idn.provision(sd, NAMES)
    with pytest.raises(IdentityError):
        idn.rotate(sd, names=['bad name'])
    calls = {'n': 0}
    real = subprocess.run

    def flaky(*args, **kw):
        calls['n'] += 1
        if calls['n'] == 2:
            return subprocess.CompletedProcess(args, 1, b'', b'secret path detail')
        return real(*args, **kw)
    with pytest.raises(IdentityError) as e:
        idn.rotate(sd, runner=flaky)
    assert 'secret path' not in str(e.value) and sd not in str(e.value)
    st = idn.status(sd)
    assert st['state'] == 'OK' and st['cert_sha256'] == a['cert_sha256'] and not st['has_previous']
    assert [p for p in os.listdir(os.path.join(sd, 'identity')) if p.startswith('staging-')] == []


@pytest.mark.parametrize('step,new_is_live', [('gen_dir_renamed', False), ('selector_tmp_written', False), ('selector_replaced', True), ('before_cleanup', True)])
def test_interruption_at_every_commit_step_keeps_a_usable_identity_and_recovers(sd, step, new_is_live):
    a = idn.provision(sd, NAMES)
    prev_fp = a['cert_sha256']

    def crash(name):
        if name == step:
            raise RuntimeError('simulated interruption')
    idn._HOOK = crash
    with pytest.raises(RuntimeError):
        idn.rotate(sd)
    idn._HOOK = None
    st = idn.status(sd)
    assert st['state'] == 'OK'                                              # a usable identity at every interruption point
    assert (st['cert_sha256'] != prev_fp) == new_is_live
    assert idn.tls_paths(sd)
    idn.rotate(sd)                                                          # the next locked operation recovers the leftovers
    assert idn.status(sd)['state'] == 'OK' and len(gens(sd)) == 2
    assert not [p for p in os.listdir(os.path.join(sd, 'identity')) if p.startswith('staging-') or p == 'state.json.tmp']


def test_second_rotation_with_an_existing_previous_survives_an_interruption(sd):
    idn.provision(sd, NAMES); b = idn.rotate(sd)

    def crash(name):
        if name == 'selector_tmp_written':
            raise RuntimeError('x')
    idn._HOOK = crash
    with pytest.raises(RuntimeError):
        idn.rotate(sd)
    idn._HOOK = None
    st = idn.status(sd)
    assert st['state'] == 'OK' and st['cert_sha256'] == b['cert_sha256'] and st['has_previous']


def test_concurrent_writers_are_serialized_and_readers_always_see_one_valid_generation(sd):
    idn.provision(sd, NAMES)
    errors, stop = [], threading.Event()

    def writer():
        try:
            idn.rotate(sd)
        except Exception as e:          # noqa: BLE001
            errors.append(e)

    def reader():
        while not stop.is_set():
            try:
                p = idn.tls_paths(sd)
                tls.server_context(p['cert'], p['key'])
            except Exception as e:      # noqa: BLE001
                errors.append(e); return
    r = threading.Thread(target=reader); r.start()
    ws = [threading.Thread(target=writer) for _ in range(3)]
    [w.start() for w in ws]; [w.join() for w in ws]
    stop.set(); r.join()
    assert errors == []
    st = json.load(open(os.path.join(sd, 'identity', 'state.json')))
    assert st['next'] == 5 and idn.status(sd)['state'] == 'OK' and len(gens(sd)) == 2


def test_concurrent_init_creates_exactly_one_identity(sd):
    res = []

    def go():
        try:
            idn.provision(sd, NAMES); res.append('ok')
        except IdentityError:
            res.append('refused')
    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(res) == ['ok', 'refused', 'refused', 'refused'] and len(gens(sd)) == 1


# ------------------------------------------------------------------ rollback
def test_rollback_restores_the_previous_identity_retires_the_other_and_refuses_when_none(sd):
    with pytest.raises(IdentityError):
        idn.rollback(sd)
    a = idn.provision(sd, NAMES)
    with pytest.raises(IdentityError, match='no previous'):
        idn.rollback(sd)
    b = idn.rotate(sd)
    r = idn.rollback(sd)
    assert r['cert_sha256'] == a['cert_sha256'] and idn.status(sd)['cert_sha256'] == a['cert_sha256'] and not idn.status(sd)['has_previous']
    assert json.load(open(os.path.join(sd, 'identity', 'state.json')))['retired'] == [b['cert_sha256']]
    assert len(gens(sd)) == 1


def test_rollback_refuses_unhealthy_expired_not_yet_valid_or_retired_candidates_without_changing_anything(sd):
    idn.provision(sd, NAMES, days=1); idn.rotate(sd, days=30)
    before = open(os.path.join(sd, 'identity', 'state.json')).read()
    t = time.time()
    with pytest.raises(idn.IdentityExpired):
        idn.rollback(sd, now=t + 3 * 86400)                                 # previous expired
    with pytest.raises(IdentityError, match='not yet valid'):
        idn.rollback(sd, now=t - 3600)
    assert open(os.path.join(sd, 'identity', 'state.json')).read() == before and len(gens(sd)) == 2
    os.chmod(os.path.join(prev_dir(sd), 'tls.key'), 0o644)                  # unsafe candidate
    with pytest.raises(IdentityError, match='unsafe permissions'):
        idn.rollback(sd)
    os.chmod(os.path.join(prev_dir(sd), 'tls.key'), 0o600)
    st = json.load(open(os.path.join(sd, 'identity', 'state.json')))
    fp = idn._validate(prev_dir(sd), t)['cert_sha256']
    st['retired'] = [fp]; open(os.path.join(sd, 'identity', 'state.json'), 'w').write(json.dumps(st))
    with pytest.raises(IdentityError, match='retired'):
        idn.rollback(sd)
    assert len(gens(sd)) == 2


@pytest.mark.parametrize('step', ['selector_tmp_written', 'selector_replaced'])
def test_rollback_interruption_leaves_a_recoverable_identity(sd, step):
    a = idn.provision(sd, NAMES); b = idn.rotate(sd)

    def crash(name):
        if name == step:
            raise RuntimeError('x')
    idn._HOOK = crash
    with pytest.raises(RuntimeError):
        idn.rollback(sd)
    idn._HOOK = None
    st = idn.status(sd)
    assert st['state'] == 'OK'
    if step == 'selector_tmp_written':
        assert st['cert_sha256'] == b['cert_sha256'] and st['has_previous']      # nothing changed, both generations intact
    else:
        assert st['cert_sha256'] == a['cert_sha256']                              # the atomic switch happened
    idn.rotate(sd); assert idn.status(sd)['state'] == 'OK'


def test_rollback_works_even_when_the_current_identity_is_broken(sd):
    a = idn.provision(sd, NAMES); idn.rotate(sd)
    os.chmod(os.path.join(cur_dir(sd), 'tls.key'), 0o644)
    assert idn.status(sd)['state'] == 'INVALID'
    assert idn.rollback(sd)['cert_sha256'] == a['cert_sha256'] and idn.status(sd)['state'] == 'OK'


# ------------------------------------------------------------------ CLI
def test_cli_prints_fingerprints_only_and_signals_unhealthy_status(sd, capsys):
    from security.__main__ import main
    assert main(['--dir', sd, 'identity-status']) == 1
    assert main(['--dir', sd, 'identity-init', '--name', 'jarvis.local', '--days', '30']) == 0
    out = capsys.readouterr().out
    assert 'cert_sha256:' in out and 'PRIVATE' not in out and sd not in out
    assert main(['--dir', sd, 'identity-init', '--name', 'jarvis.local']) == 1
    assert main(['--dir', sd, 'identity-rotate']) == 0 and main(['--dir', sd, 'identity-rollback']) == 0
    assert main(['--dir', sd, 'identity-status']) == 0


def test_identity_commands_do_not_depend_on_the_client_store(sd, capsys):
    from security.__main__ import main
    clients = os.path.join(sd, 'clients.json')
    open(clients, 'wb').write(b'\x00not json at all{{{'); os.chmod(clients, 0o600)
    raw = open(clients, 'rb').read()
    assert main(['--dir', sd, 'identity-init', '--name', 'jarvis.local']) == 0
    assert main(['--dir', sd, 'identity-status']) == 0
    assert main(['--dir', sd, 'identity-rotate']) == 0 and main(['--dir', sd, 'identity-rollback']) == 0
    assert open(clients, 'rb').read() == raw                                 # tokens untouched
    os.chmod(clients, 0)
    assert main(['--dir', sd, 'identity-status']) == 0                       # unreadable client store: still fine
    capsys.readouterr()


def test_cli_errors_are_sanitized(sd, tmp_path, capsys):
    from security.__main__ import main
    assert main(['--dir', str(tmp_path / 'nope'), 'identity-status']) == 1
    assert main(['--dir', str(tmp_path / 'nope'), 'identity-init', '--name', 'x.example']) == 1
    cap = capsys.readouterr()
    assert str(tmp_path) not in cap.out and str(tmp_path) not in cap.err


def test_documented_command_order_matches_the_parser():
    doc = open(os.path.join(os.path.dirname(__file__), '..', '..', 'docs', 'api', 'AUTH.md')).read()
    for line in doc.splitlines():
        if 'python -m security' in line and 'identity-init' in line:
            assert line.index('--dir') < line.index('identity-init'), line
