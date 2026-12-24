"""E5.6 release verification tests (ADR-0007 required tests). L1: the vetted ``minisign`` binary does every signature check; this file
signs with throwaway keys generated in temporary directories and also verifies externally generated known-answer fixtures."""
import base64
import hashlib
import json
import os
import shutil
import subprocess

import pytest

from security import release_verify as rv
from security.release_verify import VerifyError

FIX = os.path.join(os.path.dirname(__file__), 'testdata', 'minisign')
pytestmark = pytest.mark.skipif(False, reason='')                       # minisign is a required dependency of the test image: no silent skips


def fx(name):
    return open(os.path.join(FIX, name)).read()


def fxb(name):
    return open(os.path.join(FIX, name), 'rb').read()


def test_the_verifier_binary_is_present():
    assert shutil.which('minisign'), 'minisign is required (installed in tools/test-env; brew install minisign on a dev Mac)'


def _supports_ed():
    return '-E' in subprocess.run(['minisign', '-h'], capture_output=True, text=True).stdout + subprocess.run(['minisign', '-h'], capture_output=True, text=True).stderr


class Key:
    """A throwaway key made and used by the real minisign tool (tests only)."""
    def __init__(self, tmp, name):
        self.sec, self.pubf = str(tmp / (name + '.sec')), str(tmp / (name + '.pub'))
        subprocess.run(['minisign', '-G'] + (['-E'] if _supports_ed() else []) + ['-W', '-p', self.pubf, '-s', self.sec], check=True, capture_output=True)
        self.pub_text = open(self.pubf).read()
        self.kid, self.pub = rv.parse_public_key(self.pub_text)
        self.tmp = tmp

    def sign(self, msg, trusted='timestamp:1 file:release', legacy=False):
        m = self.tmp / ('m-' + hashlib.sha256(msg).hexdigest()[:12])
        m.write_bytes(msg)
        sig = str(m) + '.minisig'
        cmd = ['minisign', '-S'] + (['-l'] if legacy else []) + ['-s', self.sec, '-x', sig, '-c', 'signature', '-t', trusted, '-m', str(m)]
        subprocess.run(cmd, check=True, capture_output=True)
        return open(sig).read()


@pytest.fixture(scope='module')
def keys(tmp_path_factory):
    t = tmp_path_factory.mktemp('keys')
    return Key(t, 'k1'), Key(t, 'k2'), Key(t, 'k3')


@pytest.fixture
def K1(keys): return keys[0]


@pytest.fixture
def K2(keys): return keys[1]


@pytest.fixture
def K3(keys): return keys[2]


@pytest.fixture
def PIN(K1): return {K1.kid: K1.pub}


def doc(**kw):
    d = {'type': 'jarvis-release', 'version': '1.2.0', 'epoch': 5, 'min_epoch': 5, 'min_os_version': '12.0.0', 'min_provisioning_version': '1.0.0',
         'artifacts': [{'name': 'jarvis.tar.gz', 'sha256': 'a' * 64, 'size': 3}], 'failsafe_evidence': []}
    d.update(kw)
    return {k: v for k, v in d.items() if v is not None}


def raw(**kw):
    return json.dumps(doc(**kw)).encode()


def vm(K1, PIN, **kw):
    m = raw(**kw)
    return rv.verify_manifest(m, K1.sign(m), PIN)


# ------------------------------------------------------------------ externally generated known-answer fixtures
def test_known_answer_fixture_signed_by_the_real_tool_verifies_and_every_negative_fails():
    kidA, pubA = rv.parse_public_key(fx('keyA.pub')); kidB, pubB = rv.parse_public_key(fx('keyB.pub'))
    msg, sig = fxb('known.msg'), fx('known.msg.minisig')
    assert rv.verify_minisign(msg, sig, {kidA: pubA}) == 'timestamp:1 file:known.msg'
    with pytest.raises(VerifyError, match='bad signature'):
        rv.verify_minisign(msg + b'x', sig, {kidA: pubA})                               # tampered message
    with pytest.raises(VerifyError, match='not pinned'):
        rv.verify_minisign(msg, sig, {kidB: pubB})                                      # wrong key pinned
    with pytest.raises(VerifyError, match='bad signature'):
        rv.verify_minisign(msg, sig, {kidA: pubB})                                      # the right id bound to the wrong public key
    with pytest.raises(VerifyError, match='bad signature'):
        rv.verify_minisign(msg, sig.replace('trusted comment: timestamp:1', 'trusted comment: timestamp:2'), {kidA: pubA})
    with pytest.raises(VerifyError, match='unsupported signature algorithm'):
        rv.verify_minisign(msg, fx('legacy.minisig'), {kidA: pubA})                     # legacy Ed format: refused by policy
    with pytest.raises(VerifyError, match='revoked'):
        rv.verify_minisign(msg, sig, {kidA: pubA}, revoked=[kidA])


def test_malformed_and_noncanonical_signature_files_are_refused():
    kidA, pubA = rv.parse_public_key(fx('keyA.pub')); pin = {kidA: pubA}
    msg, sig = fxb('known.msg'), fx('known.msg.minisig')
    lines = sig.splitlines()
    sig_raw = bytearray(base64.b64decode(lines[1]))
    cases = {
        'empty': '', 'garbage': 'garbage', 'three lines': '\n'.join(lines[:3]), 'extra line': sig + '\nextra',
        'bad base64': '\n'.join([lines[0], '!!!notbase64!!!', lines[2], lines[3]]),
        'short signature': '\n'.join([lines[0], base64.b64encode(bytes(sig_raw[:-1])).decode(), lines[2], lines[3]]),
        'short global signature': '\n'.join([lines[0], lines[1], lines[2], base64.b64encode(b'x' * 63).decode()]),
        'no trusted label': '\n'.join([lines[0], lines[1], 'comment: x', lines[3]]),
    }
    for label, text in cases.items():
        with pytest.raises(VerifyError):
            rv.verify_minisign(msg, text, pin)
    flip = bytearray(sig_raw); flip[-1] ^= 0x80                                          # noncanonical / corrupted S scalar
    with pytest.raises(VerifyError, match='bad signature'):
        rv.verify_minisign(msg, '\n'.join([lines[0], base64.b64encode(bytes(flip)).decode(), lines[2], lines[3]]), pin)
    gflip = bytearray(base64.b64decode(lines[3])); gflip[0] ^= 1
    with pytest.raises(VerifyError, match='bad signature'):
        rv.verify_minisign(msg, '\n'.join([lines[0], lines[1], lines[2], base64.b64encode(bytes(gflip)).decode()]), pin)


def test_pinned_key_sets_must_be_unambiguous(K1, K2):
    for bad in ({}, {b'short': K1.pub}, {K1.kid: b'short'}, {K1.kid: K1.pub, K2.kid: K1.pub}, None):
        with pytest.raises(VerifyError):
            rv.verify_minisign(b'x', K1.sign(b'x'), bad)


def test_missing_or_failing_verifier_fails_closed(K1, PIN, monkeypatch):
    m = raw(); sig = K1.sign(m)
    monkeypatch.setattr(rv.shutil, 'which', lambda n: None)
    with pytest.raises(VerifyError, match='not installed'):
        rv.verify_manifest(m, sig, PIN)
    monkeypatch.undo()
    real = subprocess.run

    def boom(*a, **k):
        raise OSError('x')
    monkeypatch.setattr(rv.subprocess, 'run', boom)
    with pytest.raises(VerifyError, match='failed to run'):
        rv.verify_manifest(m, sig, PIN)
    monkeypatch.setattr(rv.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess(a, 0 if False else 1, b'', b'secret path detail'))
    with pytest.raises(VerifyError) as e:
        rv.verify_manifest(m, sig, PIN)
    assert 'secret path' not in str(e.value)
    monkeypatch.setattr(rv.subprocess, 'run', real)


def test_verifier_is_called_with_an_argument_list_no_shell_and_cleans_up(K1, PIN, monkeypatch):
    seen = {}
    real = subprocess.run

    def spy(args, **kw):
        seen['args'], seen['kw'] = args, kw
        return real(args, **kw)
    monkeypatch.setattr(rv.subprocess, 'run', spy)
    m = raw(); rv.verify_manifest(m, K1.sign(m), PIN)
    assert isinstance(seen['args'], list) and seen['kw'].get('shell') is not True and seen['args'][1] == '-V'
    assert not os.path.exists(os.path.dirname(seen['args'][seen['args'].index('-m') + 1]))


# ------------------------------------------------------------------ manifest signatures and schema
def test_valid_manifest_gets_its_identity_from_the_verified_bytes(K1, PIN):
    m = raw(); v = rv.verify_manifest(m, K1.sign(m), PIN)
    assert v.version == '1.2.0' and v.sha256 == hashlib.sha256(m).hexdigest() and v.trusted_comment == 'timestamp:1 file:release'
    with pytest.raises(VerifyError, match='can only come from'):
        rv.VerifiedManifest(doc(), 'f' * 64, '')                                      # cannot be forged by hand


def test_tampered_wrong_key_unsigned_and_legacy_signed_manifests_are_refused(K1, K2, PIN):
    m = raw(); sig = K1.sign(m)
    with pytest.raises(VerifyError, match='bad signature'):
        rv.verify_manifest(m.replace(b'1.2.0', b'1.2.1'), sig, PIN)
    with pytest.raises(VerifyError, match='not pinned'):
        rv.verify_manifest(m, K2.sign(m), PIN)
    for bad in ('', 'x', sig.strip().rsplit('\n', 1)[0]):
        with pytest.raises(VerifyError):
            rv.verify_manifest(m, bad, PIN)
    with pytest.raises(VerifyError, match='unsupported signature algorithm'):
        rv.verify_manifest(m, K1.sign(m, legacy=True), PIN)
    with pytest.raises(VerifyError, match='revoked'):
        rv.verify_manifest(m, sig, PIN, revoked=[K1.kid])


@pytest.mark.parametrize('mutate,needle', [
    (lambda d: d.update(version='1.2'), 'version'), (lambda d: d.update(version='1.2.3\n'), 'version'), (lambda d: d.update(version=' 1.2.3'), 'version'),
    (lambda d: d.update(epoch=-1), 'epoch'), (lambda d: d.update(epoch=True), 'epoch'), (lambda d: d.update(epoch=1.5), 'epoch'),
    (lambda d: d.update(min_epoch=9), 'min_epoch'),
    (lambda d: d.pop('min_os_version'), 'min_os_version'), (lambda d: d.pop('min_provisioning_version'), 'min_provisioning_version'),
    (lambda d: d.update(min_os_version='12'), 'version'), (lambda d: d.update(min_provisioning_version='1.0.0\n'), 'version'),
    (lambda d: d.update(artifacts=[]), 'artifacts'), (lambda d: d.update(type='other'), 'type'),
    (lambda d: d.pop('failsafe_evidence'), 'failsafe'), (lambda d: d.update(failsafe_evidence='x'), 'failsafe'),
    (lambda d: d['artifacts'][0].update(sha256='A' * 64), 'hash'), (lambda d: d['artifacts'][0].update(sha256='a' * 64 + '\n'), 'hash'),
    (lambda d: d['artifacts'][0].update(sha256='a' * 63), 'hash'), (lambda d: d['artifacts'][0].update(size=-1), 'size'),
    (lambda d: d['artifacts'][0].update(extra=1), 'entry'),
    (lambda d: d['artifacts'][0].update(name='x\n'), 'name'),
    (lambda d: d['artifacts'].append(dict(d['artifacts'][0], name='JARVIS.TAR.GZ')), 'duplicate'),
] + [(lambda d, n=n: d['artifacts'][0].update(name=n), 'name') for n in ('.', '..', '.hidden', '../x', 'a/b', 'a\\b', '', ' ', 'a b', '-', 'x' * 200, 'ünï', 'a\x00b')])
def test_a_correctly_signed_but_invalid_manifest_is_refused(K1, PIN, mutate, needle):
    d = doc(); mutate(d); m = json.dumps(d).encode()
    with pytest.raises(VerifyError, match=needle):
        rv.verify_manifest(m, K1.sign(m), PIN)


def test_duplicate_keys_in_a_signed_document_are_refused(K1, PIN):
    m = b'{"type":"jarvis-release","type":"jarvis-release","version":"1.0.0"}'
    with pytest.raises(VerifyError, match='duplicate'):
        rv.verify_manifest(m, K1.sign(m), PIN)


def test_artifact_must_match_the_signed_entry(tmp_path):
    f = tmp_path / 'a'; f.write_bytes(b'abc')
    entry = {'name': 'a', 'sha256': hashlib.sha256(b'abc').hexdigest(), 'size': 3}
    rv.verify_artifact_file(str(f), entry)
    f.write_bytes(b'abd')
    with pytest.raises(VerifyError):
        rv.verify_artifact_file(str(f), entry)
    f.write_bytes(b'abcd')
    with pytest.raises(VerifyError, match='larger'):
        rv.verify_artifact_file(str(f), entry)
    with pytest.raises(VerifyError, match='unreadable'):
        rv.verify_artifact_file(str(tmp_path / 'missing'), entry)
    for bad in (dict(entry, sha256='zz'), dict(entry, name='../x'), dict(entry, size=-1)):
        with pytest.raises(VerifyError):
            rv.verify_artifact_file(str(f), bad)


# ------------------------------------------------------------------ install policy bound to verified identities
def inst(v, **kw):
    kw.setdefault('device_id', 'dev-1'); kw.setdefault('device_min_epoch', 5); kw.setdefault('installed_version', '1.2.0')
    return rv.check_install(v, **kw)


def auth(K1, PIN, target, **kw):
    d = {'type': 'jarvis-rollback-authorization', 'target_version': target.version, 'target_manifest_sha256': target.sha256, 'device': 'dev-1',
         'expires': 1_800_000_000, 'reason': 'drill'}
    d.update(kw); a = json.dumps(d).encode()
    return rv.verify_rollback_authorization(a, K1.sign(a), PIN)


def test_only_verified_objects_are_accepted_by_the_policy(K1, PIN):
    v = vm(K1, PIN)
    with pytest.raises(VerifyError):
        inst(doc())                                                                   # a bare dict is never a release identity
    with pytest.raises(VerifyError):
        inst(v, authorization={'target_version': '1.2.0'})
    with pytest.raises(VerifyError):
        inst(v, device_id='')


def test_upgrade_is_allowed_and_min_epoch_only_ever_rises(K1, PIN):
    assert inst(vm(K1, PIN, version='1.3.0', epoch=6, min_epoch=6)).new_min_epoch == 6
    assert inst(vm(K1, PIN, version='1.3.1', epoch=6, min_epoch=3), installed_version='1.3.0').new_min_epoch == 5


def test_downgrade_or_epoch_below_min_epoch_is_refused_without_an_authorization(K1, PIN):
    with pytest.raises(VerifyError, match='min_epoch'):
        inst(vm(K1, PIN, version='1.0.0', epoch=2, min_epoch=2))
    with pytest.raises(VerifyError, match='min_epoch'):
        inst(vm(K1, PIN, version='1.3.0', epoch=4, min_epoch=4))                     # an upgrade below the epoch
    with pytest.raises(VerifyError, match='downgrade refused'):
        inst(vm(K1, PIN, version='1.1.0'))


def test_health_rollback_only_to_the_exact_previous_verified_release(K1, PIN):
    prev_v = vm(K1, PIN, version='1.1.0'); prev = rv.PreviousRelease.from_verified(prev_v)
    d = inst(prev_v, previous=prev, health_rollback=True)
    assert d.new_min_epoch == 5 and d.incident is None                                # never lowers (or raises) the epoch
    # same version and epoch, different content: refused
    other = vm(K1, PIN, version='1.1.0', failsafe_evidence=['x'])
    with pytest.raises(VerifyError, match='exact previous'):
        inst(other, previous=prev, health_rollback=True)
    # a HIGHER version flagged as a health rollback is refused too (rule applies to every automatic rollback)
    with pytest.raises(VerifyError, match='exact previous'):
        inst(vm(K1, PIN, version='1.9.0'), previous=prev, health_rollback=True)
    with pytest.raises(VerifyError, match='exact previous'):
        inst(prev_v, previous=None, health_rollback=True)
    with pytest.raises(VerifyError, match='exact previous'):
        inst(prev_v, previous=rv.PreviousRelease('1.1.0', 5, 'f' * 64), health_rollback=True)
    low = vm(K1, PIN, version='1.1.0', epoch=4, min_epoch=4)
    with pytest.raises(VerifyError, match='min_epoch'):
        inst(low, previous=rv.PreviousRelease.from_verified(low), health_rollback=True)
    with pytest.raises(VerifyError):
        inst(other, previous=prev, health_rollback=True, authorization=auth(K1, PIN, other), now=1_700_000_100)   # an authorization does not widen a health rollback


def test_signed_authorization_for_the_exact_digest_allows_an_older_release_as_an_incident(K1, PIN):
    target = vm(K1, PIN, version='1.0.0', epoch=2, min_epoch=2)
    d = inst(target, authorization=auth(K1, PIN, target), now=1_700_000_100)
    assert d.incident and 'drill' in d.incident and d.new_min_epoch == 5


def test_authorization_is_refused_when_mismatched_expired_wrong_device_or_the_clock_is_bad(K1, K2, PIN):
    target = vm(K1, PIN, version='1.0.0', epoch=2, min_epoch=2)
    ok = auth(K1, PIN, target)
    other_content = vm(K1, PIN, version='1.0.0', epoch=2, min_epoch=2, failsafe_evidence=['x'])     # same version and epoch, other bytes
    with pytest.raises(VerifyError, match='different release'):
        inst(other_content, authorization=ok, now=1_700_000_100)
    with pytest.raises(VerifyError, match='different release'):
        inst(target, authorization=auth(K1, PIN, target, target_version='0.9.0'), now=1_700_000_100)
    with pytest.raises(VerifyError, match='different release'):
        inst(target, authorization=auth(K1, PIN, target, target_manifest_sha256='b' * 64), now=1_700_000_100)
    with pytest.raises(VerifyError, match='different device'):
        inst(target, authorization=auth(K1, PIN, target, device='dev-2'), now=1_700_000_100)
    with pytest.raises(VerifyError, match='expired'):
        inst(target, authorization=auth(K1, PIN, target, expires=1_700_000_100), now=1_700_000_100)
    for bad_clock in (None, float('nan'), float('inf'), -1, 0, 5, True, '1800000000', 1_600_000_000, 9_999_999_999):
        with pytest.raises(VerifyError, match='valid clock'):
            inst(target, authorization=ok, now=bad_clock)


def test_authorizations_must_be_signed_by_a_pinned_key_and_well_formed(K1, K2, PIN):
    target = vm(K1, PIN, version='1.0.0', epoch=2, min_epoch=2)
    base = {'type': 'jarvis-rollback-authorization', 'target_version': '1.0.0', 'target_manifest_sha256': target.sha256, 'device': 'dev-1', 'expires': 1_800_000_000, 'reason': 'r'}
    a = json.dumps(base).encode()
    with pytest.raises(VerifyError, match='not pinned'):
        rv.verify_rollback_authorization(a, K2.sign(a), PIN)
    for patch in ({'reason': ''}, {'device': ''}, {'expires': -1}, {'target_manifest_sha256': 'X'}, {'target_version': '1'}, {'type': 'jarvis-release'}):
        d = dict(base, **patch); b = json.dumps(d).encode()
        with pytest.raises(VerifyError):
            rv.verify_rollback_authorization(b, K1.sign(b), PIN)
    m = raw()
    with pytest.raises(VerifyError):
        rv.verify_rollback_authorization(m, K1.sign(m), PIN)                         # a manifest is not an authorization


# ------------------------------------------------------------------ key rotation
def announce(signer, new=None, retire=None, proof_by=None):
    d = {'type': 'jarvis-key-announcement'}
    if new is not None:
        d['add_public_key'] = new.pub_text
    if retire is not None:
        d['retire'] = [k.kid.hex() if hasattr(k, 'kid') else k for k in retire]
    r = json.dumps(d).encode()
    proof = (proof_by or new).sign(rv.PROOF_PREFIX + hashlib.sha256(r).hexdigest().encode()) if (proof_by or new) else None
    return r, signer.sign(r), proof


def test_rotation_adds_a_key_after_an_announcement_by_the_old_key_with_a_possession_proof(K1, K2, PIN):
    m = raw(); sig2 = K2.sign(m)
    with pytest.raises(VerifyError):
        rv.verify_manifest(m, sig2, PIN)
    r, s, p = announce(K1, new=K2)
    pin2, rev2 = rv.apply_key_announcement(r, s, p, PIN)
    assert set(pin2) == {K1.kid, K2.kid} and PIN == {K1.kid: K1.pub} and rev2 == frozenset()          # inputs untouched
    assert rv.verify_manifest(m, sig2, pin2, rev2).epoch == 5
    again = rv.apply_key_announcement(r, s, p, PIN)                                                   # replay/idempotence
    assert again == (pin2, rev2)
    r2, s2, p2 = announce(K2, retire=[K1])
    pin3, rev3 = rv.apply_key_announcement(r2, s2, None, pin2, rev2)
    assert set(pin3) == {K2.kid} and rev3 == frozenset({K1.kid})
    with pytest.raises(VerifyError):
        rv.verify_manifest(m, K1.sign(m), pin3, rev3)                                                 # retired key refused
    with pytest.raises(VerifyError):
        rv.apply_key_announcement(r, s, p, pin3, rev3)                                                # replaying the old add cannot revive K1's authority
    assert rv.verify_manifest(m, sig2, pin3, rev3)


def test_announcements_need_a_pinned_signer_a_valid_proof_and_a_clean_schema(K1, K2, K3, PIN):
    r, s, p = announce(K3, new=K3)
    with pytest.raises(VerifyError, match='not pinned'):
        rv.apply_key_announcement(r, s, p, PIN)                                                       # signed by an unpinned key
    r, s, p = announce(K1, new=K2)
    with pytest.raises(VerifyError, match='prove possession'):
        rv.apply_key_announcement(r, s, None, PIN)
    bad_proof = K3.sign(rv.PROOF_PREFIX + hashlib.sha256(r).hexdigest().encode())                    # proof by a different key
    with pytest.raises(VerifyError):
        rv.apply_key_announcement(r, s, bad_proof, PIN)
    wrong_msg = K2.sign(b'something else')
    with pytest.raises(VerifyError, match='bad signature'):
        rv.apply_key_announcement(r, s, wrong_msg, PIN)
    for body in ({}, {'foo': 1}, {'add_public_key': K2.pub_text, 'extra': 1}, {'add_public_key': 'untrusted comment: x\nnotbase64'}, {'add_public_key': 5},
                 {'retire': []}, {'retire': 'x'}, {'retire': ['zz']}, {'retire': [K1.kid.hex(), K1.kid.hex()]}, {'retire': [K1.kid.hex().upper()]}, {'retire': [K2.kid.hex()]}):
        raw_ = json.dumps(dict(type='jarvis-key-announcement', **body)).encode()
        with pytest.raises(VerifyError):
            rv.apply_key_announcement(raw_, K1.sign(raw_), None, PIN)


def test_conflicting_identities_and_unusable_results_are_refused(K1, K2, K3, PIN):
    kid2, pub2 = K2.kid, K2.pub
    # same key id, different public key
    fake = 'untrusted comment: x\n' + base64.b64encode(b'Ed' + K1.kid + pub2).decode() + '\n'
    d = json.dumps({'type': 'jarvis-key-announcement', 'add_public_key': fake}).encode()
    with pytest.raises(VerifyError, match='conflicting key identity'):
        rv.apply_key_announcement(d, K1.sign(d), K2.sign(rv.PROOF_PREFIX + hashlib.sha256(d).hexdigest().encode()), PIN)
    # same public key, different key id
    fake2 = 'untrusted comment: x\n' + base64.b64encode(b'Ed' + kid2 + K1.pub).decode() + '\n'
    d = json.dumps({'type': 'jarvis-key-announcement', 'add_public_key': fake2}).encode()
    with pytest.raises(VerifyError, match='conflicting key identity'):
        rv.apply_key_announcement(d, K1.sign(d), K1.sign(rv.PROOF_PREFIX + hashlib.sha256(d).hexdigest().encode()), PIN)
    # retiring the only key
    r, s, _ = announce(K1, retire=[K1])
    with pytest.raises(VerifyError, match='no usable pinned key'):
        rv.apply_key_announcement(r, s, None, PIN)
    # re-adding a revoked key
    r, s, p = announce(K1, new=K2)
    with pytest.raises(VerifyError, match='was revoked'):
        rv.apply_key_announcement(r, s, p, PIN, frozenset({K2.kid}))
    # retirement that leaves only a key that is already revoked
    pin2 = {K1.kid: K1.pub, K2.kid: K2.pub}
    r, s, _ = announce(K1, retire=[K1])
    with pytest.raises(VerifyError, match='no usable pinned key'):
        rv.apply_key_announcement(r, s, None, pin2, frozenset({K2.kid}))
    # a possession proof is bound to the exact announcement: it cannot be reused for another
    r1, s1, p1 = announce(K1, new=K2)
    r2 = json.dumps({'type': 'jarvis-key-announcement', 'add_public_key': K2.pub_text, 'retire': []}).encode()
    with pytest.raises(VerifyError):
        rv.apply_key_announcement(r2, K1.sign(r2), p1, PIN)
