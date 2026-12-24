"""Device identity (E5.1, ADR-0006): on-device key and TLS certificate generation, status and rotation. L1 library.

Private keys are generated on the device, by the local ``openssl`` binary (argument lists, no shell), inside an owner-only
staging directory, and never leave it: nothing here prints, logs or returns key material, only fingerprints. Rotation builds
and validates a complete new identity in staging and swaps it in with renames, so a failure leaves the current identity
untouched; the previous identity is kept for one rollback. Nothing in this module talks to a network or a device.

Layout under ``<state_dir>/identity``: ``current/``, ``previous/`` (each: identity_ed25519.key, tls.key, tls.crt, meta.json).
The TLS leaf uses ECDSA P-256 (broad browser support); the Ed25519 key is the device signing identity. Both are new per device.
"""
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional

DEFAULT_DAYS = 365
EXPIRING_DAYS = 30
MAX_DAYS = 825                       # the longest lifetime mainstream clients accept for a private certificate
FILES = ('identity_ed25519.key', 'tls.key', 'tls.crt', 'meta.json')
_NAME = re.compile(r'^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$')
_IPV4 = re.compile(r'^\d{1,3}(\.\d{1,3}){3}$')


class IdentityError(Exception):
    """Generation, validation or state problem. The current identity is never left half-replaced."""


def _san(names: List[str]) -> str:
    if not names or len(names) > 8:
        raise IdentityError('1 to 8 names are required')
    out = []
    for n in names:
        if not isinstance(n, str):
            raise IdentityError('invalid name')
        if _IPV4.match(n):
            if any(int(o) > 255 for o in n.split('.')):
                raise IdentityError('invalid address')
            out.append('IP:' + n)
        elif _NAME.match(n):
            out.append('DNS:' + n)
        else:
            raise IdentityError('invalid name')
    return ','.join(out)


def _openssl(args: List[str], runner: Optional[Callable] = None) -> bytes:
    run = runner or subprocess.run
    try:
        p = run(['openssl'] + args, capture_output=True, timeout=30, env={'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'OPENSSL_CONF': '/dev/null'})
    except (OSError, subprocess.SubprocessError):
        raise IdentityError('openssl is unavailable or timed out')
    if p.returncode != 0:
        raise IdentityError('openssl failed (%s)' % (args[0],))         # stderr is not echoed: it can carry paths
    return p.stdout


def _fp(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def _mode_ok(path: str, private: bool) -> bool:
    try:
        m = os.stat(path).st_mode & 0o777
    except OSError:
        return False
    return (m & 0o077) == 0 if private else (m & 0o022) == 0


def _generate(dest: str, names: List[str], days: int, now: float, runner: Optional[Callable]) -> Dict[str, Any]:
    san = _san(names)
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
        raise IdentityError('days must be 1..%d' % MAX_DAYS)
    idk, tk, crt = (os.path.join(dest, f) for f in FILES[:3])
    _openssl(['genpkey', '-algorithm', 'ed25519', '-out', idk], runner)
    _openssl(['genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', tk], runner)
    _openssl(['req', '-new', '-x509', '-key', tk, '-sha256', '-days', str(days), '-subj', '/CN=' + names[0][:60] if not _IPV4.match(names[0]) else '/CN=jarvis',
              '-addext', 'subjectAltName=' + san, '-addext', 'basicConstraints=critical,CA:FALSE',
              '-addext', 'keyUsage=critical,digitalSignature', '-addext', 'extendedKeyUsage=serverAuth', '-out', crt], runner)
    for f in (idk, tk):
        os.chmod(f, 0o600)
    os.chmod(crt, 0o644)
    meta = _inspect(dest, runner)
    meta.update({'names': list(names), 'created': int(now)})
    with os.fdopen(os.open(os.path.join(dest, 'meta.json'), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644), 'w') as fh:
        json.dump(meta, fh)
    return meta


def _inspect(d: str, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """Fingerprints and expiry from the files themselves. Raises IdentityError if the certificate does not belong to the key."""
    crt, tk, idk = (os.path.join(d, f) for f in ('tls.crt', 'tls.key', 'identity_ed25519.key'))
    der = _openssl(['x509', '-in', crt, '-outform', 'DER'], runner)
    cert_pub = _openssl(['x509', '-in', crt, '-pubkey', '-noout'], runner)
    key_pub = _openssl(['pkey', '-in', tk, '-pubout'], runner)
    if cert_pub.strip() != key_pub.strip():
        raise IdentityError('certificate does not match its key')
    end = _openssl(['x509', '-in', crt, '-noout', '-enddate'], runner).decode().strip()
    if not end.startswith('notAfter='):
        raise IdentityError('unreadable certificate expiry')
    expires = int(ssl.cert_time_to_seconds(end[len('notAfter='):]))
    id_pub = _openssl(['pkey', '-in', idk, '-pubout', '-outform', 'DER'], runner)
    return {'cert_sha256': _fp(der), 'identity_pub_sha256': _fp(id_pub), 'expires': expires}


def _root(state_dir: str) -> str:
    return os.path.join(state_dir, 'identity')


def _new_staging(root: str) -> str:
    os.makedirs(root, mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    return tempfile.mkdtemp(prefix='staging-', dir=root)            # mkdtemp creates 0700


def provision(state_dir: str, names: List[str], days: int = DEFAULT_DAYS, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """First-time generation. Refuses to replace an existing identity (use rotate)."""
    root = _root(state_dir)
    if os.path.exists(os.path.join(root, 'current')):
        raise IdentityError('an identity already exists; use rotate')
    return _install(root, names, days, now, runner, keep_previous=False)


def rotate(state_dir: str, names: Optional[List[str]] = None, days: int = DEFAULT_DAYS, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """New keys and certificate. The old identity becomes ``previous`` (one generation kept) only after the new one validated."""
    root = _root(state_dir)
    cur = os.path.join(root, 'current')
    if not os.path.isdir(cur):
        raise IdentityError('no identity to rotate; provision first')
    if names is None:
        try:
            names = json.load(open(os.path.join(cur, 'meta.json')))['names']
        except (OSError, ValueError, KeyError):
            raise IdentityError('current identity metadata unreadable; pass names explicitly')
    return _install(root, names, days, now, runner, keep_previous=True)


def _install(root, names, days, now, runner, keep_previous) -> Dict[str, Any]:
    now = time.time() if now is None else now
    staging = _new_staging(root)
    try:
        meta = _generate(staging, names, days, now, runner)
        cur, prev = os.path.join(root, 'current'), os.path.join(root, 'previous')
        if keep_previous:
            shutil.rmtree(prev, ignore_errors=True)
            os.rename(cur, prev)
            try:
                os.rename(staging, cur)
            except OSError:
                os.rename(prev, cur)                                  # put the old identity back
                raise IdentityError('could not install the new identity')
        else:
            os.rename(staging, cur)
        return meta
    except IdentityError:
        raise
    except OSError:
        raise IdentityError('filesystem error while installing the identity')
    finally:
        shutil.rmtree(staging, ignore_errors=True)                    # no-op after a successful rename


def rollback(state_dir: str) -> Dict[str, Any]:
    """Swap ``previous`` back in (the failed identity is discarded, not kept). Used when a rotation proves bad."""
    root = _root(state_dir)
    cur, prev = os.path.join(root, 'current'), os.path.join(root, 'previous')
    if not os.path.isdir(prev):
        raise IdentityError('no previous identity')
    meta = _inspect(prev)                                              # refuse to roll back to something broken
    trash = cur + '.discarded'
    shutil.rmtree(trash, ignore_errors=True)
    if os.path.isdir(cur):
        os.rename(cur, trash)
    os.rename(prev, cur)
    shutil.rmtree(trash, ignore_errors=True)
    return meta


def status(state_dir: str, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """MISSING, INVALID (bad permissions, mismatch, unreadable), EXPIRED, EXPIRING (< 30 days) or OK. Fingerprints only."""
    now = time.time() if now is None else now
    cur = os.path.join(_root(state_dir), 'current')
    if not os.path.isdir(cur):
        return {'state': 'MISSING'}
    for f, private in (('identity_ed25519.key', True), ('tls.key', True), ('tls.crt', False)):
        p = os.path.join(cur, f)
        if not os.path.isfile(p):
            return {'state': 'INVALID', 'reason': 'missing ' + f}
        if not _mode_ok(p, private):
            return {'state': 'INVALID', 'reason': 'unsafe permissions on ' + f}
    if (os.stat(_root(state_dir)).st_mode & 0o077) or (os.stat(cur).st_mode & 0o077):
        return {'state': 'INVALID', 'reason': 'unsafe directory permissions'}
    try:
        meta = _inspect(cur, runner)
    except IdentityError as e:
        return {'state': 'INVALID', 'reason': str(e)}
    left = (meta['expires'] - now) / 86400.0
    state = 'EXPIRED' if left <= 0 else ('EXPIRING' if left < EXPIRING_DAYS else 'OK')
    return {'state': state, 'days_left': int(left), 'cert_sha256': meta['cert_sha256'], 'identity_pub_sha256': meta['identity_pub_sha256'],
            'has_previous': os.path.isdir(os.path.join(_root(state_dir), 'previous'))}


def tls_paths(state_dir: str) -> Dict[str, str]:
    """Paths for security.tls.require_transport. Refuses anything but a healthy identity (fail closed)."""
    st = status(state_dir)
    if st['state'] not in ('OK', 'EXPIRING'):
        raise IdentityError('identity is %s' % st['state'])
    cur = os.path.join(_root(state_dir), 'current')
    return {'cert': os.path.join(cur, 'tls.crt'), 'key': os.path.join(cur, 'tls.key')}
