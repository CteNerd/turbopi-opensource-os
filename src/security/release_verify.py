"""Release verification (E5.6, ADR-0007): minisign/ed25519 signatures, pinned keys, anti-downgrade, rotation.

L1 SIMULATION / LIBRARY ONLY. This module *verifies*. It has no signing code, never touches the network and is not yet wired
into the updater (a separate, reviewed change). A passing test here is not evidence that a real release or device is safe.

Design (ADR-0007):
- Signatures are minisign ``ED`` (Ed25519 over the BLAKE2b-512 prehash) with a signed trusted comment. Ed25519 is implemented
  here in pure Python (RFC 8032) because the Python standard library has none; it is verify-only and slow by design, which is
  fine for a small manifest. A signature by a key that is not pinned, or is revoked, is refused.
- A manifest is signed JSON. Artifact hashes are checked separately and streamed.
- The device keeps a monotonic ``min_epoch`` (stored root-only by the caller; this module never writes it). It is raised only
  by a signed manifest ``min_epoch`` and never lowered. Downgrade is refused except (a) health-check rollback to the
  previously installed and verified release, or (b) a signed, unexpired, device-scoped rollback authorization (an incident).
- Key rotation: a key announcement signed by a currently pinned key adds a new pinned key and may retire others.
"""
import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, Optional, Tuple


class VerifyError(Exception):
    """Any reason a release, authorization or announcement must not be trusted. Always fail closed."""


# ---------------------------------------------------------------------------------------------- Ed25519 (RFC 8032, verify)
_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_G = (_recover_x(_GY, 0), _GY, 1, _recover_x(_GY, 0) * _GY % _P)
_IDENT = (0, 1, 1, 0)


def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s: int, pt):
    q = _IDENT
    while s > 0:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _eq(a, b) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _compress(pt) -> bytes:
    zinv = pow(pt[2], _P - 2, _P)
    x, y = pt[0] * zinv % _P, pt[1] * zinv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, 'little')


def _decompress(b: bytes):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, 'little')
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


def ed25519_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    """Strict verification: canonical encodings, S < L, small-order public keys rejected. Never raises."""
    try:
        if len(public) != 32 or len(signature) != 64:
            return False
        A = _decompress(public)
        R = _decompress(signature[:32])
        if A is None or R is None or _eq(_mul(8, A), _IDENT):
            return False
        s = int.from_bytes(signature[32:], 'little')
        if s >= _Q:
            return False
        h = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), 'little') % _Q
        return _eq(_mul(s, _G), _add(R, _mul(h, A)))
    except Exception:
        return False


# ---------------------------------------------------------------------------------------------- minisign formats
KeyId = bytes
Pinned = Dict[KeyId, bytes]          # key id (8 bytes) -> public key (32 bytes)


def _b64(text: str, expect: int, what: str) -> bytes:
    try:
        raw = base64.b64decode(text.strip(), validate=True)
    except Exception:
        raise VerifyError('malformed %s' % what)
    if len(raw) != expect:
        raise VerifyError('malformed %s' % what)
    return raw


def parse_public_key(text: str) -> Tuple[KeyId, bytes]:
    """minisign public key file: an untrusted comment line, then base64('Ed' + keyid[8] + key[32])."""
    lines = [l for l in text.strip().splitlines() if l.strip()]
    if len(lines) != 2 or not lines[0].startswith('untrusted comment:'):
        raise VerifyError('malformed public key')
    raw = _b64(lines[1], 42, 'public key')
    if raw[:2] != b'Ed':
        raise VerifyError('unsupported public key algorithm')
    return raw[2:10], raw[10:42]


def verify_minisign(message: bytes, sig_text: str, pinned: Pinned, revoked: Iterable[KeyId] = ()) -> str:
    """Verify a minisign ``ED`` signature file over ``message`` with a pinned, unrevoked key. Returns the trusted comment."""
    if not isinstance(message, (bytes, bytearray)):
        raise VerifyError('message must be bytes')
    lines = [l for l in sig_text.strip().splitlines()]
    if len(lines) != 4 or not lines[0].startswith('untrusted comment:') or not lines[2].startswith('trusted comment: '):
        raise VerifyError('malformed signature file')
    raw = _b64(lines[1], 74, 'signature')
    if raw[:2] != b'ED':
        raise VerifyError('unsupported signature algorithm (prehashed ED required)')
    key_id, sig = raw[2:10], raw[10:74]
    if key_id in set(revoked):
        raise VerifyError('signing key is revoked')
    pub = pinned.get(key_id)
    if pub is None:
        raise VerifyError('signing key is not pinned')
    if not ed25519_verify(pub, hashlib.blake2b(bytes(message), digest_size=64).digest(), sig):
        raise VerifyError('bad signature')
    trusted = lines[2][len('trusted comment: '):]
    global_sig = _b64(lines[3], 64, 'global signature')
    if not ed25519_verify(pub, sig + trusted.encode(), global_sig):
        raise VerifyError('bad trusted-comment signature')
    return trusted


# ---------------------------------------------------------------------------------------------- manifest
_VERSION = re.compile(r'^\d{1,6}(\.\d{1,6}){2}$')
_SHA256 = re.compile(r'^[0-9a-f]{64}$')


def version_tuple(v: Any) -> Tuple[int, ...]:
    if not isinstance(v, str) or not _VERSION.match(v):
        raise VerifyError('invalid version')
    return tuple(int(x) for x in v.split('.'))


def _int(v: Any, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise VerifyError('invalid %s' % what)
    return v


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


def verify_manifest(manifest: bytes, sig_text: str, pinned: Pinned, revoked: Iterable[KeyId] = ()) -> Dict[str, Any]:
    """Signature first, then schema. Returns the parsed manifest only if both pass."""
    verify_minisign(manifest, sig_text, pinned, revoked)
    doc = _loads(manifest, 'jarvis-release')
    version_tuple(doc.get('version'))
    _int(doc.get('epoch'), 'epoch')
    _int(doc.get('min_epoch'), 'min_epoch')
    if doc['min_epoch'] > doc['epoch']:
        raise VerifyError('min_epoch above the release epoch')
    arts = doc.get('artifacts')
    if not isinstance(arts, list) or not arts:
        raise VerifyError('manifest lists no artifacts')
    seen = set()
    for a in arts:
        if not isinstance(a, dict) or not isinstance(a.get('name'), str) or not re.match(r'^[A-Za-z0-9._-]{1,128}$', a['name']) or a['name'] in seen:
            raise VerifyError('invalid artifact entry')
        seen.add(a['name'])
        if not isinstance(a.get('sha256'), str) or not _SHA256.match(a['sha256']):
            raise VerifyError('invalid artifact hash')
        _int(a.get('size'), 'artifact size')
    if not isinstance(doc.get('failsafe_evidence', []), list):
        raise VerifyError('invalid failsafe_evidence')
    return doc


def verify_artifact_file(path: str, entry: Dict[str, Any], chunk: int = 1 << 20) -> None:
    """The file must match the signed entry exactly (size and SHA-256). Streams; the file is never trusted before this passes."""
    h = hashlib.sha256()
    n = 0
    try:
        with open(path, 'rb') as fh:
            while True:
                b = fh.read(chunk)
                if not b:
                    break
                n += len(b)
                if n > entry['size']:
                    raise VerifyError('artifact larger than the signed size')
                h.update(b)
    except OSError:
        raise VerifyError('artifact unreadable')
    if n != entry['size'] or not hmac.compare_digest(h.hexdigest(), entry['sha256']):
        raise VerifyError('artifact does not match the signed manifest')


# ---------------------------------------------------------------------------------------------- install policy
@dataclass(frozen=True)
class Decision:
    new_min_epoch: int            # the caller persists this (root-only); it is never lower than the device's current value
    incident: Optional[str]       # set when a signed authorization overrode the epoch or downgrade rule: must be logged


def verify_rollback_authorization(raw: bytes, sig_text: str, pinned: Pinned, revoked: Iterable[KeyId] = ()) -> Dict[str, Any]:
    verify_minisign(raw, sig_text, pinned, revoked)
    doc = _loads(raw, 'jarvis-rollback-authorization')
    version_tuple(doc.get('target_version'))
    if not isinstance(doc.get('target_sha256'), str) or not _SHA256.match(doc['target_sha256']):
        raise VerifyError('invalid authorization hash')
    _int(doc.get('expires'), 'expiry')
    if not isinstance(doc.get('device'), str) or not doc['device'] or not isinstance(doc.get('reason'), str) or not doc['reason']:
        raise VerifyError('authorization needs a device scope and a reason')
    return doc


def check_install(manifest: Dict[str, Any], *, device_min_epoch: int, installed_version: Optional[str],
                  previous_verified: Optional[Tuple[str, int]] = None, health_rollback: bool = False,
                  authorization: Optional[Dict[str, Any]] = None, device_id: str = '', manifest_sha256: str = '',
                  now: float = 0.0) -> Decision:
    """Decide whether a *verified* manifest may be installed. Raises VerifyError to refuse.

    ``previous_verified`` is (version, epoch) of the release installed before the current one and verified when installed.
    ``authorization`` must come from verify_rollback_authorization. ``manifest_sha256`` is the hash of the target manifest
    that the authorization names (the release hash it authorizes)."""
    new_v, cur_v = version_tuple(manifest['version']), (version_tuple(installed_version) if installed_version else None)
    is_downgrade = cur_v is not None and new_v < cur_v
    below_epoch = manifest['epoch'] < device_min_epoch
    incident = None
    if is_downgrade or below_epoch:
        if authorization is not None:
            if authorization['target_version'] != manifest['version'] or authorization['target_sha256'] != manifest_sha256:
                raise VerifyError('authorization names a different release')
            if authorization['device'] != device_id:
                raise VerifyError('authorization is for a different device')
            if authorization['expires'] <= now:
                raise VerifyError('authorization expired')
            incident = 'authorized rollback to %s: %s' % (manifest['version'], authorization['reason'])
        elif (health_rollback and previous_verified is not None and previous_verified[0] == manifest['version']
              and previous_verified[1] == manifest['epoch'] and not below_epoch):
            pass                                                   # health-check rollback to the previous verified release
        elif below_epoch:
            raise VerifyError('release epoch is below the device min_epoch')
        else:
            raise VerifyError('downgrade refused without a signed authorization')
    # a health rollback never lowers the epoch; only a signed manifest raises it
    new_min = max(device_min_epoch, manifest['min_epoch']) if not is_downgrade else device_min_epoch
    return Decision(new_min_epoch=new_min, incident=incident)


# ---------------------------------------------------------------------------------------------- key rotation
def apply_key_announcement(raw: bytes, sig_text: str, pinned: Pinned, revoked: FrozenSet[KeyId] = frozenset()) -> Tuple[Pinned, FrozenSet[KeyId]]:
    """An announcement signed by a currently pinned key may add one new public key and retire (revoke) listed key ids.
    The signing key itself may be retired in the same announcement. Returns the new (pinned, revoked) sets; never mutates the inputs."""
    verify_minisign(raw, sig_text, pinned, revoked)
    doc = _loads(raw, 'jarvis-key-announcement')
    new = dict(pinned)
    if 'add_public_key' in doc:
        kid, pub = parse_public_key(doc['add_public_key'])
        if kid in revoked:
            raise VerifyError('announced key was revoked')
        new[kid] = pub
    gone = set(revoked)
    for hexid in doc.get('retire', []):
        if not isinstance(hexid, str) or not re.match(r'^[0-9a-f]{16}$', hexid):
            raise VerifyError('invalid retired key id')
        gone.add(bytes.fromhex(hexid))
        new.pop(bytes.fromhex(hexid), None)
    if not new:
        raise VerifyError('announcement would leave no pinned key')
    return new, frozenset(gone)
