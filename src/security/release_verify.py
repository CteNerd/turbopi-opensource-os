"""Release verification (E5.6, ADR-0007): minisign signatures, pinned keys, anti-downgrade policy, key rotation. L1 library.

This module VERIFIES. It contains no signing code and no cryptographic primitives of its own: every signature check is done by the
vetted ``minisign`` verifier (owner-approved dependency; a Debian package on the device, to be provisioned by Ansible, not yet
provisioned anywhere). If the binary is missing or fails in any way, verification FAILS (closed). It never touches the network and
is not wired into the updater (a separate, reviewed change). A passing test here is not evidence that a real release is safe.

What is enforced here (ADR-0007, R06):
- only prehashed ``ED`` signatures (legacy ``Ed`` is refused) by a pinned, unrevoked key; the trusted comment is covered;
- a manifest schema with the ADR fields (version, epoch, min_epoch, minimum OS and provisioning versions, artifacts with strict names
  and hashes, failsafe_evidence). Actual OS compatibility and failsafe-evidence binding are NOT enforced here: they belong to the
  updater integration, which has not started;
- release identity is the SHA-256 of the VERIFIED manifest bytes. ``verify_manifest`` returns a ``VerifiedManifest`` carrying that
  digest; install decisions take that object, never a caller-supplied identity;
- ``min_epoch`` only rises; downgrade or an epoch below ``min_epoch`` is refused unless (a) an automatic health-check rollback goes to
  EXACTLY the previously installed and verified release (version, epoch and manifest digest) or (b) a signed, device-scoped,
  unexpired authorization names the exact target manifest digest and a valid clock is supplied (an incident);
- key rotation keeps an unambiguous trust set: unique key-id/public-key bindings, a possession proof by the new key checked by minisign,
  strict retirement, and at least one usable unrevoked key afterwards.
"""
import base64
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, Optional, Tuple


class VerifyError(Exception):
    """Any reason a release, authorization or announcement must not be trusted. Always fail closed. Messages carry no paths."""


KeyId = bytes
Pinned = Dict[KeyId, bytes]                  # key id (8 bytes) -> Ed25519 public key (32 bytes)
MAX_DOC_BYTES = 1 << 20
_VERIFIED = object()                         # capability: only this module's verify_* functions can mint verified objects
PROOF_PREFIX = b'jarvis-key-announcement-proof:'


# ---------------------------------------------------------------------------------------------- minisign
def _b64(text: str, expect: int, what: str) -> bytes:
    try:
        raw = base64.b64decode(text, validate=True)
    except Exception:
        raise VerifyError('malformed %s' % what)
    if len(raw) != expect:
        raise VerifyError('malformed %s' % what)
    return raw


def parse_public_key(text: str) -> Tuple[KeyId, bytes]:
    """minisign public key file: an untrusted comment line, then base64('Ed' + keyid[8] + key[32]). Format parsing only."""
    if not isinstance(text, str):
        raise VerifyError('malformed public key')
    lines = text.splitlines()
    if len(lines) != 2 or not lines[0].startswith('untrusted comment:'):
        raise VerifyError('malformed public key')
    raw = _b64(lines[1], 42, 'public key')
    if raw[:2] != b'Ed':
        raise VerifyError('unsupported public key algorithm')
    return raw[2:10], raw[10:42]


def _pub_text(key_id: KeyId, pub: bytes) -> str:
    return 'untrusted comment: pinned key\n' + base64.b64encode(b'Ed' + key_id + pub).decode() + '\n'


def _check_pinned(pinned: Pinned) -> None:
    if not isinstance(pinned, dict) or not pinned:
        raise VerifyError('no pinned keys')
    seen = set()
    for kid, pub in pinned.items():
        if not (isinstance(kid, bytes) and len(kid) == 8 and isinstance(pub, bytes) and len(pub) == 32):
            raise VerifyError('invalid pinned key')
        if pub in seen:
            raise VerifyError('one public key is pinned under two identities')
        seen.add(pub)


def _parse_sig(sig_text: str) -> Tuple[KeyId, str]:
    if not isinstance(sig_text, str):
        raise VerifyError('malformed signature file')
    lines = sig_text.splitlines()
    if len(lines) != 4 or not lines[0].startswith('untrusted comment:') or not lines[2].startswith('trusted comment: '):
        raise VerifyError('malformed signature file')
    raw = _b64(lines[1], 74, 'signature')
    if raw[:2] != b'ED':
        raise VerifyError('unsupported signature algorithm (prehashed ED required)')
    _b64(lines[3], 64, 'global signature')
    return raw[2:10], lines[2][len('trusted comment: '):]


def verify_minisign(message: bytes, sig_text: str, pinned: Pinned, revoked: Iterable[KeyId] = (), *,
                    verifier: Optional[str] = None) -> str:
    """Verify with the vetted ``minisign`` binary against the pinned, unrevoked key named in the signature. Returns the trusted
    comment (covered by the signature). Fails closed if the verifier is unavailable or errors for any reason. ``verifier`` is an
    absolute path the caller has already established as trusted; then neither lookup nor environment comes from the caller's PATH."""
    if not isinstance(message, (bytes, bytearray)) or len(message) > MAX_DOC_BYTES:
        raise VerifyError('message must be bytes within the size limit')
    _check_pinned(pinned)
    key_id, trusted = _parse_sig(sig_text)
    if key_id in set(revoked):
        raise VerifyError('signing key is revoked')
    pub = pinned.get(key_id)
    if pub is None:
        raise VerifyError('signing key is not pinned')
    exe = verifier or shutil.which('minisign')
    if exe is None:
        raise VerifyError('release verifier (minisign) is not installed')
    with tempfile.TemporaryDirectory(prefix='jv-') as d:            # created 0700
        paths = {n: os.path.join(d, n) for n in ('msg', 'sig', 'pub')}
        for n, data in (('msg', bytes(message)), ('sig', sig_text.encode()), ('pub', _pub_text(key_id, pub).encode())):
            fd = os.open(paths[n], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as fh:
                fh.write(data)
        try:
            p = subprocess.run([exe, '-V', '-p', paths['pub'], '-x', paths['sig'], '-m', paths['msg']], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=30, env={'PATH': '/usr/bin:/bin' if verifier else os.environ.get('PATH', '/usr/bin:/bin')})
        except (OSError, subprocess.SubprocessError):
            raise VerifyError('release verifier failed to run')
        if p.returncode != 0:
            raise VerifyError('bad signature')                       # stderr is not echoed
    return trusted


# ---------------------------------------------------------------------------------------------- strict syntax
_VERSION = re.compile(r'\d{1,6}(\.\d{1,6}){2}')
_SHA256 = re.compile(r'[0-9a-f]{64}')
_KEYID_HEX = re.compile(r'[0-9a-f]{16}')
_BASENAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')


def version_tuple(v: Any) -> Tuple[int, ...]:
    if not isinstance(v, str) or not _VERSION.fullmatch(v):
        raise VerifyError('invalid version')
    return tuple(int(x) for x in v.split('.'))


def _int(v: Any, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 2 ** 53:
        raise VerifyError('invalid %s' % what)
    return v


def _hash(v: Any, what: str) -> str:
    if not isinstance(v, str) or not _SHA256.fullmatch(v):
        raise VerifyError('invalid %s' % what)
    return v


def _safe_name(n: Any) -> str:
    if not isinstance(n, str) or not _BASENAME.fullmatch(n) or n in ('.', '..'):
        raise VerifyError('invalid artifact name')
    return n


def _loads(raw: bytes, kind: str) -> Dict[str, Any]:
    def no_dup(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                raise VerifyError('duplicate key in signed document')
            d[k] = v
        return d
    try:
        doc = json.loads(raw.decode('utf-8'), object_pairs_hook=no_dup)
    except VerifyError:
        raise
    except Exception:
        raise VerifyError('signed document is not valid JSON')
    if not isinstance(doc, dict) or doc.get('type') != kind:
        raise VerifyError('wrong document type (expected %s)' % kind)
    return doc


# ---------------------------------------------------------------------------------------------- verified objects
@dataclass(frozen=True)
class VerifiedManifest:
    doc: Dict[str, Any]
    sha256: str                     # release identity: SHA-256 of the verified manifest bytes
    trusted_comment: str
    _proof: object = None

    def __post_init__(self):
        if self._proof is not _VERIFIED:
            raise VerifyError('a VerifiedManifest can only come from verify_manifest')

    @property
    def version(self) -> str:
        return self.doc['version']

    @property
    def epoch(self) -> int:
        return self.doc['epoch']

    @property
    def min_epoch(self) -> int:
        return self.doc['min_epoch']


@dataclass(frozen=True)
class VerifiedAuthorization:
    doc: Dict[str, Any]
    sha256: str
    _proof: object = None

    def __post_init__(self):
        if self._proof is not _VERIFIED:
            raise VerifyError('a VerifiedAuthorization can only come from verify_rollback_authorization')


@dataclass(frozen=True)
class PreviousRelease:
    """The release installed before the current one, as recorded by the caller when it was installed and verified."""
    version: str
    epoch: int
    manifest_sha256: str

    @classmethod
    def from_verified(cls, vm: VerifiedManifest) -> 'PreviousRelease':
        if not isinstance(vm, VerifiedManifest):
            raise VerifyError('a verified manifest is required')
        return cls(vm.version, vm.epoch, vm.sha256)


def verify_manifest(manifest: bytes, sig_text: str, pinned: Pinned, revoked: Iterable[KeyId] = ()) -> VerifiedManifest:
    """Signature first, then the full schema. Returns the verified manifest and its digest only if both pass."""
    comment = verify_minisign(manifest, sig_text, pinned, revoked)
    doc = _loads(manifest, 'jarvis-release')
    version_tuple(doc.get('version'))
    _int(doc.get('epoch'), 'epoch')
    _int(doc.get('min_epoch'), 'min_epoch')
    if doc['min_epoch'] > doc['epoch']:
        raise VerifyError('min_epoch above the release epoch')
    for field in ('min_os_version', 'min_provisioning_version'):
        if field not in doc:
            raise VerifyError('manifest is missing %s' % field)
        version_tuple(doc[field])
    arts = doc.get('artifacts')
    if not isinstance(arts, list) or not arts or len(arts) > 64:
        raise VerifyError('manifest lists no artifacts or too many')
    seen = set()
    for a in arts:
        if not isinstance(a, dict) or set(a) != {'name', 'sha256', 'size'}:
            raise VerifyError('invalid artifact entry')
        name = _safe_name(a['name'])
        if name.lower() in seen:
            raise VerifyError('duplicate artifact name')
        seen.add(name.lower())
        _hash(a['sha256'], 'artifact hash')
        _int(a['size'], 'artifact size')
    fe = doc.get('failsafe_evidence')
    if not isinstance(fe, list) or not all(isinstance(x, str) and 1 <= len(x) <= 128 for x in fe):
        raise VerifyError('invalid failsafe_evidence')
    return VerifiedManifest(doc, hashlib.sha256(manifest).hexdigest(), comment, _VERIFIED)


def verify_artifact_file(path: str, entry: Dict[str, Any], chunk: int = 1 << 20) -> None:
    """The file must match the signed entry exactly (size and SHA-256). Streams; the file is never trusted before this passes."""
    _safe_name(entry.get('name')); _hash(entry.get('sha256'), 'artifact hash'); size = _int(entry.get('size'), 'artifact size')
    h = hashlib.sha256()
    n = 0
    try:
        with open(path, 'rb') as fh:
            while True:
                b = fh.read(chunk)
                if not b:
                    break
                n += len(b)
                if n > size:
                    raise VerifyError('artifact larger than the signed size')
                h.update(b)
    except OSError:
        raise VerifyError('artifact unreadable')
    if n != size or h.hexdigest() != entry['sha256']:
        raise VerifyError('artifact does not match the signed manifest')


def verify_rollback_authorization(raw: bytes, sig_text: str, pinned: Pinned, revoked: Iterable[KeyId] = ()) -> VerifiedAuthorization:
    verify_minisign(raw, sig_text, pinned, revoked)
    doc = _loads(raw, 'jarvis-rollback-authorization')
    version_tuple(doc.get('target_version'))
    _hash(doc.get('target_manifest_sha256'), 'authorization target digest')
    _int(doc.get('expires'), 'expiry')
    if (not isinstance(doc.get('device'), str) or not 1 <= len(doc['device']) <= 128 or not isinstance(doc.get('reason'), str)
            or not 1 <= len(doc['reason']) <= 200):
        raise VerifyError('authorization needs a device scope and a reason')
    return VerifiedAuthorization(doc, hashlib.sha256(raw).hexdigest(), _VERIFIED)


# ---------------------------------------------------------------------------------------------- install policy
@dataclass(frozen=True)
class Decision:
    new_min_epoch: int            # the caller persists this (root-only); never lower than the device's current value
    incident: Optional[str]       # set when a signed authorization overrode the epoch or downgrade rule: must be logged


def _valid_clock(now: Any) -> float:
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now) or not 1_700_000_000 <= now <= 4_102_444_800:
        raise VerifyError('a valid clock is required to check authorization expiry')
    return float(now)


def check_install(manifest: VerifiedManifest, *, device_id: str, device_min_epoch: int, installed_version: Optional[str],
                  previous: Optional[PreviousRelease] = None, health_rollback: bool = False,
                  authorization: Optional[VerifiedAuthorization] = None, now: Optional[float] = None) -> Decision:
    """Decide whether a verified manifest may be installed. Raises VerifyError to refuse. There is no default clock and no way to
    supply a release identity: the digest comes from the verified manifest object."""
    if not isinstance(manifest, VerifiedManifest):
        raise VerifyError('a verified manifest is required')
    if authorization is not None and not isinstance(authorization, VerifiedAuthorization):
        raise VerifyError('a verified authorization is required')
    if not isinstance(device_id, str) or not device_id:
        raise VerifyError('device identity is required')
    _int(device_min_epoch, 'device min_epoch')
    new_v = version_tuple(manifest.version)
    cur_v = version_tuple(installed_version) if installed_version is not None else None
    below_epoch = manifest.epoch < device_min_epoch
    if health_rollback:                                       # automatic rollback: ONLY the exact previous verified release, always
        if (previous is None or not isinstance(previous, PreviousRelease) or previous.version != manifest.version
                or previous.epoch != manifest.epoch or previous.manifest_sha256 != manifest.sha256):
            raise VerifyError('health rollback is allowed only to the exact previous verified release')
        if below_epoch:
            raise VerifyError('release epoch is below the device min_epoch')
        return Decision(new_min_epoch=device_min_epoch, incident=None)           # a rollback never moves the epoch
    if (cur_v is not None and new_v < cur_v) or below_epoch:
        if authorization is None:
            raise VerifyError('release epoch is below the device min_epoch' if below_epoch else 'downgrade refused without a signed authorization')
        clock = _valid_clock(now)
        a = authorization.doc
        if a['target_version'] != manifest.version or a['target_manifest_sha256'] != manifest.sha256:
            raise VerifyError('authorization names a different release')
        if a['device'] != device_id:
            raise VerifyError('authorization is for a different device')
        if a['expires'] <= clock:
            raise VerifyError('authorization expired')
        return Decision(new_min_epoch=device_min_epoch, incident='authorized rollback to %s: %s' % (manifest.version, a['reason']))
    return Decision(new_min_epoch=max(device_min_epoch, manifest.min_epoch), incident=None)


# ---------------------------------------------------------------------------------------------- key rotation
def apply_key_announcement(raw: bytes, sig_text: str, proof_sig_text: Optional[str], pinned: Pinned,
                           revoked: FrozenSet[KeyId] = frozenset()) -> Tuple[Pinned, FrozenSet[KeyId]]:
    """An announcement signed by a currently pinned, unrevoked key may add ONE public key and retire pinned keys. A new key must
    prove possession: it signs ``PROOF_PREFIX + sha256(announcement)`` and that signature is checked by minisign. Retirement moves
    ids to the revoked set for good. The result must keep at least one usable key. Inputs are never mutated."""
    revoked = frozenset(revoked)
    verify_minisign(raw, sig_text, pinned, revoked)
    doc = _loads(raw, 'jarvis-key-announcement')
    if not set(doc) <= {'type', 'add_public_key', 'retire'} or not ({'add_public_key', 'retire'} & set(doc)):
        raise VerifyError('announcement must add a key and/or retire keys, and nothing else')
    new, gone = dict(pinned), set(revoked)
    if 'add_public_key' in doc:
        kid, pub = parse_public_key(doc['add_public_key'])
        if kid in revoked:
            raise VerifyError('announced key was revoked')
        if kid in pinned and pinned[kid] != pub:
            raise VerifyError('conflicting key identity')
        if kid not in pinned and pub in pinned.values():
            raise VerifyError('conflicting key identity')
        if not isinstance(proof_sig_text, str):
            raise VerifyError('the new key must prove possession')
        verify_minisign(PROOF_PREFIX + hashlib.sha256(raw).hexdigest().encode(), proof_sig_text, {kid: pub}, ())
        new[kid] = pub
    if 'retire' in doc:
        ids = doc['retire']
        if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids) or not all(isinstance(x, str) and _KEYID_HEX.fullmatch(x) for x in ids):
            raise VerifyError('invalid retirement list')
        for hexid in ids:
            kid = bytes.fromhex(hexid)
            if kid not in new:
                raise VerifyError('retirement names a key that is not pinned')
            del new[kid]
            gone.add(kid)
    usable = {k: v for k, v in new.items() if k not in gone}
    if not usable:
        raise VerifyError('announcement would leave no usable pinned key')
    _check_pinned(usable)
    return usable, frozenset(gone)
