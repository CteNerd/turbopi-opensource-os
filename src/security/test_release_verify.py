"""E5.6 release verification tests (ADR-0007 required tests). L1 simulation: the signing helper below exists only in tests."""
import base64
import hashlib
import json

import pytest

from security import release_verify as rv
from security.release_verify import VerifyError


# ------------------------------------------------------------------ test-only signer (the module itself cannot sign)
def _clamp(h):
    a = bytearray(h[:32]); a[0] &= 248; a[31] &= 127; a[31] |= 64
    return int.from_bytes(a, 'little')


def ed_public(secret):
    return rv._compress(rv._mul(_clamp(hashlib.sha512(secret).digest()), rv._G))


def ed_sign(secret, msg):
    h = hashlib.sha512(secret).digest()
    a, prefix, A = _clamp(h), h[32:], ed_public(secret)
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), 'little') % rv._Q
    R = rv._compress(rv._mul(r, rv._G))
    k = int.from_bytes(hashlib.sha512(R + A + msg).digest(), 'little') % rv._Q
    return R + int.to_bytes((r + k * a) % rv._Q, 32, 'little')


class Key:
    def __init__(self, seed):
        self.secret = hashlib.sha256(b'test-key-' + seed).digest()
        self.pub = ed_public(self.secret)
        self.kid = hashlib.sha256(self.pub).digest()[:8]

    def pub_file(self):
        return 'untrusted comment: test key\n' + base64.b64encode(b'Ed' + self.kid + self.pub).decode()

    def sign(self, msg, trusted='timestamp:1 file:release'):
        sig = ed_sign(self.secret, hashlib.blake2b(msg, digest_size=64).digest())
        glob = ed_sign(self.secret, sig + trusted.encode())
        return ('untrusted comment: signature\n' + base64.b64encode(b'ED' + self.kid + sig).decode() + '\ntrusted comment: ' + trusted + '\n'
                + base64.b64encode(glob).decode())


K1, K2, K3 = Key(b'1'), Key(b'2'), Key(b'3')
PIN = {K1.kid: K1.pub}


def manifest(version='1.2.0', epoch=5, min_epoch=5, sha='a' * 64, size=3):
    return json.dumps({'type': 'jarvis-release', 'version': version, 'epoch': epoch, 'min_epoch': min_epoch,
                       'artifacts': [{'name': 'jarvis.tar.gz', 'sha256': sha, 'size': size}], 'failsafe_evidence': []}).encode()


# ------------------------------------------------------------------ Ed25519 itself
def test_rfc8032_vectors_verify_and_tampering_fails():
    v = [('9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60', 'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a', '',
          'e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b'),
         ('4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb', '3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c', '72',
          '92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00')]
    for sec, pub, msg, sig in v:
        assert ed_public(bytes.fromhex(sec)).hex() == pub
        assert rv.ed25519_verify(bytes.fromhex(pub), bytes.fromhex(msg), bytes.fromhex(sig))
        assert ed_sign(bytes.fromhex(sec), bytes.fromhex(msg)).hex() == sig
        assert not rv.ed25519_verify(bytes.fromhex(pub), bytes.fromhex(msg) + b'x', bytes.fromhex(sig))
        bad = bytearray(bytes.fromhex(sig)); bad[0] ^= 1
        assert not rv.ed25519_verify(bytes.fromhex(pub), bytes.fromhex(msg), bytes(bad))


def test_malleable_and_malformed_inputs_are_rejected_without_raising():
    sig = ed_sign(K1.secret, b'm')
    s = int.from_bytes(sig[32:], 'little') + rv._Q                    # S + L: same point, non-canonical scalar
    assert not rv.ed25519_verify(K1.pub, b'm', sig[:32] + int.to_bytes(s, 32, 'little'))
    assert not rv.ed25519_verify(b'\x01' + b'\x00' * 31, b'm', sig)       # small-order public key (the identity)
    assert not rv.ed25519_verify(b'\xff' * 32, b'm', sig)                 # not a curve point
    assert not rv.ed25519_verify(K1.pub, b'm', sig[:63]) and not rv.ed25519_verify(K1.pub[:31], b'm', sig)


# ------------------------------------------------------------------ minisign + manifest
def test_valid_signature_and_public_key_file_round_trip():
    kid, pub = rv.parse_public_key(K1.pub_file())
    assert (kid, pub) == (K1.kid, K1.pub)
    m = manifest()
    assert rv.verify_manifest(m, K1.sign(m), PIN)['version'] == '1.2.0'
    assert rv.verify_minisign(m, K1.sign(m, 'hello'), PIN) == 'hello'


def test_tampered_manifest_wrong_key_missing_and_malformed_signature_are_refused():
    m = manifest(); sig = K1.sign(m)
    with pytest.raises(VerifyError, match='bad signature'):
        rv.verify_manifest(m.replace(b'1.2.0', b'1.2.1'), sig, PIN)
    with pytest.raises(VerifyError, match='not pinned'):
        rv.verify_manifest(m, K2.sign(m), PIN)                                 # wrong key
    for bad in ('', 'garbage', sig.rsplit('\n', 1)[0]):                        # missing / malformed / no global signature
        with pytest.raises(VerifyError):
            rv.verify_manifest(m, bad, PIN)
    forged = K2.sign(m).replace(base64.b64encode(K2.kid).decode()[:8], '')     # nothing here may verify
    with pytest.raises(VerifyError):
        rv.verify_manifest(m, forged, PIN)


def test_trusted_comment_is_covered_by_the_signature():
    m = manifest(); sig = K1.sign(m, 'file:release')
    with pytest.raises(VerifyError, match='trusted-comment'):
        rv.verify_minisign(m, sig.replace('trusted comment: file:release', 'trusted comment: file:other'), PIN)


def test_signature_made_with_the_legacy_unhashed_algorithm_is_refused():
    m = manifest(); lines = K1.sign(m).splitlines()
    raw = bytearray(base64.b64decode(lines[1])); raw[0:2] = b'Ed'
    lines[1] = base64.b64encode(bytes(raw)).decode()
    with pytest.raises(VerifyError, match='unsupported'):
        rv.verify_minisign(m, '\n'.join(lines), PIN)


@pytest.mark.parametrize('mutate', [
    lambda d: d.update(version='1.2'), lambda d: d.update(epoch=-1), lambda d: d.update(epoch=True), lambda d: d.update(min_epoch=9),
    lambda d: d.update(artifacts=[]), lambda d: d.update(type='other'),
    lambda d: d['artifacts'][0].update(sha256='XYZ'), lambda d: d['artifacts'][0].update(name='../x'), lambda d: d['artifacts'].append(dict(d['artifacts'][0]))])
def test_a_correctly_signed_but_invalid_manifest_is_refused(mutate):
    d = json.loads(manifest()); mutate(d); raw = json.dumps(d).encode()
    with pytest.raises(VerifyError):
        rv.verify_manifest(raw, K1.sign(raw), PIN)


def test_duplicate_keys_in_a_signed_document_are_refused():
    raw = b'{"type":"jarvis-release","type":"jarvis-release","version":"1.0.0"}'
    with pytest.raises(VerifyError, match='duplicate'):
        rv.verify_manifest(raw, K1.sign(raw), PIN)


def test_artifact_must_match_size_and_hash(tmp_path):
    f = tmp_path / 'a'; f.write_bytes(b'abc')
    entry = {'sha256': hashlib.sha256(b'abc').hexdigest(), 'size': 3}
    rv.verify_artifact_file(str(f), entry)
    f.write_bytes(b'abd')
    with pytest.raises(VerifyError):
        rv.verify_artifact_file(str(f), entry)
    f.write_bytes(b'abcd')
    with pytest.raises(VerifyError, match='larger'):
        rv.verify_artifact_file(str(f), entry)
    with pytest.raises(VerifyError, match='unreadable'):
        rv.verify_artifact_file(str(tmp_path / 'missing'), entry)


# ------------------------------------------------------------------ install policy
def mf(**kw):
    m = manifest(**kw); return rv.verify_manifest(m, K1.sign(m), PIN), hashlib.sha256(m).hexdigest()


def test_upgrade_allowed_and_min_epoch_only_ever_rises():
    m, _ = mf(version='1.3.0', epoch=6, min_epoch=6)
    d = rv.check_install(m, device_min_epoch=5, installed_version='1.2.0')
    assert d.new_min_epoch == 6 and d.incident is None
    m2, _ = mf(version='1.3.1', epoch=6, min_epoch=3)
    assert rv.check_install(m2, device_min_epoch=5, installed_version='1.3.0').new_min_epoch == 5   # never lowered


def test_downgrade_below_min_epoch_is_refused():
    m, _ = mf(version='1.0.0', epoch=2, min_epoch=2)
    with pytest.raises(VerifyError, match='min_epoch'):
        rv.check_install(m, device_min_epoch=5, installed_version='1.2.0')
    m, _ = mf(version='1.3.0', epoch=4, min_epoch=4)                           # an upgrade can still be below the epoch
    with pytest.raises(VerifyError, match='min_epoch'):
        rv.check_install(m, device_min_epoch=5, installed_version='1.2.0')


def test_downgrade_without_authorization_is_refused_even_at_a_valid_epoch():
    m, _ = mf(version='1.1.0', epoch=5, min_epoch=5)
    with pytest.raises(VerifyError, match='downgrade refused'):
        rv.check_install(m, device_min_epoch=5, installed_version='1.2.0')


def test_health_rollback_to_the_previous_verified_release_only():
    m, _ = mf(version='1.1.0', epoch=5, min_epoch=5)
    d = rv.check_install(m, device_min_epoch=5, installed_version='1.2.0', previous_verified=('1.1.0', 5), health_rollback=True)
    assert d.new_min_epoch == 5 and d.incident is None
    with pytest.raises(VerifyError):                                            # not flagged as a health rollback
        rv.check_install(m, device_min_epoch=5, installed_version='1.2.0', previous_verified=('1.1.0', 5))
    with pytest.raises(VerifyError):                                            # not the previous release
        rv.check_install(m, device_min_epoch=5, installed_version='1.2.0', previous_verified=('1.0.0', 5), health_rollback=True)
    low, _ = mf(version='1.1.0', epoch=4, min_epoch=4)                          # previous release is now below min_epoch
    with pytest.raises(VerifyError, match='min_epoch'):
        rv.check_install(low, device_min_epoch=5, installed_version='1.2.0', previous_verified=('1.1.0', 4), health_rollback=True)
    hi, _ = mf(version='1.1.0', epoch=5, min_epoch=5)
    assert rv.check_install(hi, device_min_epoch=5, installed_version='1.2.0', previous_verified=('1.1.0', 5), health_rollback=True).new_min_epoch == 5


def auth(**kw):
    d = {'type': 'jarvis-rollback-authorization', 'target_version': '1.0.0', 'target_sha256': '', 'device': 'dev-1', 'expires': 2000, 'reason': 'drill'}
    d.update(kw); raw = json.dumps(d).encode(); return raw, K1.sign(raw)


def test_signed_rollback_authorization_allows_an_older_release_as_an_incident():
    m, h = mf(version='1.0.0', epoch=2, min_epoch=2)
    raw, sig = auth(target_sha256=h)
    a = rv.verify_rollback_authorization(raw, sig, PIN)
    d = rv.check_install(m, device_min_epoch=5, installed_version='1.2.0', authorization=a, device_id='dev-1', manifest_sha256=h, now=1000)
    assert d.incident and 'drill' in d.incident and d.new_min_epoch == 5        # allowed, logged, epoch not lowered


def test_authorization_expired_wrong_device_wrong_release_or_unsigned_is_refused():
    m, h = mf(version='1.0.0', epoch=2, min_epoch=2)
    def go(**kw):
        raw, sig = auth(target_sha256=h, **kw)
        return rv.check_install(m, device_min_epoch=5, installed_version='1.2.0', authorization=rv.verify_rollback_authorization(raw, sig, PIN),
                                device_id='dev-1', manifest_sha256=h, now=1000)
    assert go().incident
    with pytest.raises(VerifyError, match='expired'):
        go(expires=1000)
    with pytest.raises(VerifyError, match='different device'):
        go(device='dev-2')
    with pytest.raises(VerifyError, match='different release'):
        go(target_version='0.9.0')
    raw, _ = auth(target_sha256=h)
    with pytest.raises(VerifyError):
        rv.verify_rollback_authorization(raw, K2.sign(raw), PIN)               # signed by an unpinned key
    with pytest.raises(VerifyError):
        r2, s2 = auth(reason=''); rv.verify_rollback_authorization(r2, s2, PIN)   # a signed authorization still needs a reason
    with pytest.raises(VerifyError):                                            # a manifest is not an authorization
        m_raw = manifest(); rv.verify_rollback_authorization(m_raw, K1.sign(m_raw), PIN)


# ------------------------------------------------------------------ rotation and revocation
def announce(signer, **kw):
    d = {'type': 'jarvis-key-announcement'}; d.update(kw); raw = json.dumps(d).encode(); return raw, signer.sign(raw)


def test_key_rotation_new_key_accepted_after_an_announcement_signed_by_the_old_key():
    m = manifest(); sig2 = K2.sign(m)
    with pytest.raises(VerifyError):
        rv.verify_manifest(m, sig2, PIN)                                         # before the announcement
    raw, sig = announce(K1, add_public_key=K2.pub_file())
    pin2, rev2 = rv.apply_key_announcement(raw, sig, PIN)
    assert set(pin2) == {K1.kid, K2.kid} and PIN == {K1.kid: K1.pub}              # inputs untouched
    assert rv.verify_manifest(m, sig2, pin2, rev2)['epoch'] == 5
    raw, sig = announce(K1, retire=[K1.kid.hex()])                               # old key retired by the new set
    pin3, rev3 = rv.apply_key_announcement(raw, sig, pin2, rev2)
    assert K1.kid not in pin3 and K1.kid in rev3
    with pytest.raises(VerifyError):
        rv.verify_manifest(m, K1.sign(m), pin3, rev3)                            # release signed by a retired/revoked key is refused
    assert rv.verify_manifest(m, sig2, pin3, rev3)


def test_announcement_by_an_unpinned_key_or_that_leaves_no_key_or_readds_a_revoked_key_is_refused():
    raw, sig = announce(K3, add_public_key=K3.pub_file())
    with pytest.raises(VerifyError, match='not pinned'):
        rv.apply_key_announcement(raw, sig, PIN)
    raw, sig = announce(K1, retire=[K1.kid.hex()])
    with pytest.raises(VerifyError, match='no pinned key'):
        rv.apply_key_announcement(raw, sig, PIN)
    raw, sig = announce(K1, add_public_key=K2.pub_file())
    with pytest.raises(VerifyError, match='was revoked'):
        rv.apply_key_announcement(raw, sig, PIN, frozenset({K2.kid}))
    raw, sig = announce(K1, retire=['zz'])
    with pytest.raises(VerifyError, match='invalid retired'):
        rv.apply_key_announcement(raw, sig, PIN)


def test_a_revoked_key_is_refused_even_if_still_pinned():
    m = manifest()
    with pytest.raises(VerifyError, match='revoked'):
        rv.verify_manifest(m, K1.sign(m), PIN, revoked=[K1.kid])
