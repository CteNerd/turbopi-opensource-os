"""Device identity (E5.1, ADR-0006): on-device key and TLS certificate generation, status, rotation, rollback. L1 library.

Private keys are generated on the device by the local ``openssl`` binary (argument lists, no shell) inside an owner-only staging
directory and never leave it: nothing here prints, logs or returns key material, only fingerprints. Diagnostics never carry paths
or openssl's stderr. Nothing in this module talks to a network or a device.

Storage (``<state_dir>/identity``): immutable generation directories ``gen-NNNN`` and one selector file ``state.json`` naming the
``current`` and ``previous`` generation and the certificates retired by rollback. A commit is: build and fully validate a new
generation in staging, rename it to its final ``gen-`` name, then replace ``state.json`` atomically (write temp, fsync, rename,
fsync the directory). The selector is the single point of truth, so an interruption at any step leaves the old selection intact;
unreferenced leftovers are removed by the next locked operation. All operations run under a cross-process ``flock``.

Trust of the storage: every directory (state, identity root, generations) must be a real directory owned by the current user with
mode exactly 0700 (the state directory: not group/other writable); every file a regular, unlinked file owned by the current user with
mode exactly 0600 (the public certificate 0644). Unsafe or linked paths are refused, never repaired.

Health of a generation = the whole generated profile: Ed25519 identity key, ECDSA P-256 TLS key, a self-signed leaf certificate that
OpenSSL verifies for the TLS-server purpose, matches the key, is non-CA with digitalSignature and serverAuth only, carries exactly
the recorded DNS/IP names, is inside its validity interval, and agrees with the recorded metadata.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional

DEFAULT_DAYS = 365
EXPIRING_DAYS = 30
MAX_DAYS = 825                       # the longest lifetime mainstream clients accept for a server certificate
KEY_FILES = ('identity_ed25519.key', 'tls.key', 'meta.json')
ALL_FILES = ('identity_ed25519.key', 'tls.key', 'tls.crt', 'meta.json')
_NAME = re.compile(r'^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$')
_IPV4 = re.compile(r'^\d{1,3}(\.\d{1,3}){3}$')
_GEN = re.compile(r'^gen-\d{4,}$')
_HEX64 = re.compile(r'^[0-9a-f]{64}$')

_HOOK: Optional[Callable[[str], None]] = None      # tests only: called at each commit step to inject a failure or interruption


class IdentityError(Exception):
    """Generation, validation or state problem. The current identity is never left half-replaced. Messages carry no paths."""


class IdentityExpired(IdentityError):
    pass


def _step(name: str) -> None:
    if _HOOK is not None:
        _HOOK(name)


# ---------------------------------------------------------------------------------------------- storage safety
def _dir_ok(path: str, exact: int = 0o700, parent: bool = False) -> None:
    try:
        st = os.lstat(path)
    except OSError:
        raise IdentityError('storage path is missing or unreadable')
    if not stat.S_ISDIR(st.st_mode):
        raise IdentityError('storage path is not a real directory')
    if st.st_uid != os.geteuid():
        raise IdentityError('storage directory is not owned by the service user')
    mode = stat.S_IMODE(st.st_mode)
    if (parent and (mode & 0o022)) or (not parent and mode != exact):
        raise IdentityError('storage directory has unsafe permissions')


def _file_ok(path: str, exact: int) -> None:
    try:
        st = os.lstat(path)
    except OSError:
        raise IdentityError('identity file is missing or unreadable')
    if not stat.S_ISREG(st.st_mode):
        raise IdentityError('identity file is not a regular file')
    if st.st_uid != os.geteuid():
        raise IdentityError('identity file is not owned by the service user')
    if stat.S_IMODE(st.st_mode) != exact:
        raise IdentityError('identity file has unsafe permissions')


def _root(state_dir: str) -> str:
    return os.path.join(state_dir, 'identity')


def _ensure_root(state_dir: str) -> str:
    """Validate the state directory and the identity root; create the root (0700) only if it does not exist. Never chmod anything."""
    _dir_ok(state_dir, parent=True)
    root = _root(state_dir)
    if not os.path.lexists(root):
        try:
            os.mkdir(root, 0o700)
        except OSError:
            raise IdentityError('cannot create the identity directory')
    _dir_ok(root)
    return root


def _fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _lock(root: str, exclusive: bool):
    path = os.path.join(root, '.lock')
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise IdentityError('cannot take the identity lock')
    try:
        _file_ok(path, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------------------------- selector
def _read_state(root: str) -> Optional[Dict[str, Any]]:
    path = os.path.join(root, 'state.json')
    if not os.path.lexists(path):
        return None
    _file_ok(path, 0o600)
    try:
        with open(path, 'r') as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        raise IdentityError('identity selector is unreadable')
    if (not isinstance(st, dict) or st.get('v') != 1 or not isinstance(st.get('current'), str) or not _GEN.match(st['current'])
            or not (st.get('previous') is None or (isinstance(st['previous'], str) and _GEN.match(st['previous'])))
            or not isinstance(st.get('retired'), list) or not all(isinstance(x, str) and _HEX64.match(x) for x in st['retired'])
            or not isinstance(st.get('next'), int) or isinstance(st['next'], bool) or st['next'] < 1 or st['previous'] == st['current']):
        raise IdentityError('identity selector is malformed')
    return st


def _write_state(root: str, state: Dict[str, Any]) -> None:
    tmp, final = os.path.join(root, 'state.json.tmp'), os.path.join(root, 'state.json')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as fh:
        json.dump(state, fh)
        fh.flush()
        os.fsync(fh.fileno())
    _step('selector_tmp_written')
    os.replace(tmp, final)
    _step('selector_replaced')
    _fsync_dir(root)


def _recover(root: str, state: Optional[Dict[str, Any]]) -> None:
    """Under the exclusive lock: remove anything the selector does not reference (interrupted commits, retired generations)."""
    keep = {'.lock', 'state.json'}
    if state:
        keep |= {state['current']}
        if state['previous']:
            keep.add(state['previous'])
    for name in os.listdir(root):
        if name in keep:
            continue
        p = os.path.join(root, name)
        if not (name.startswith('staging-') or name.startswith('gen-') or name == 'state.json.tmp'):
            raise IdentityError('unexpected entry in the identity directory')       # refuse rather than guess
        st = os.lstat(p)
        if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
            shutil.rmtree(p, ignore_errors=True)
        else:
            os.unlink(p)


# ---------------------------------------------------------------------------------------------- openssl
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


def _san(names: List[str]) -> str:
    if not isinstance(names, list) or not names or len(names) > 8:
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


def _parse_time(text: str) -> int:
    try:
        return int(ssl.cert_time_to_seconds(text.strip()))
    except (ValueError, OverflowError):
        raise IdentityError('unreadable certificate time')


def _validate(d: str, now: float, runner: Optional[Callable] = None, check_time: bool = True) -> Dict[str, Any]:
    """The complete health check of one generation directory (storage, key types, certificate profile, names, interval, metadata).
    Raises IdentityExpired / IdentityError. Returns the freshly computed facts, never key material."""
    _dir_ok(d)
    for f in ALL_FILES:
        _file_ok(os.path.join(d, f), 0o644 if f == 'tls.crt' else 0o600)
    if sorted(os.listdir(d)) != sorted(ALL_FILES):
        raise IdentityError('unexpected files in the generation')
    idk, tk, crt = (os.path.join(d, f) for f in ('identity_ed25519.key', 'tls.key', 'tls.crt'))
    if not _openssl(['pkey', '-in', idk, '-noout', '-text'], runner).lstrip().startswith(b'ED25519 Private-Key'):
        raise IdentityError('identity key is not Ed25519')
    ktext = _openssl(['pkey', '-in', tk, '-noout', '-text'], runner)
    if b'prime256v1' not in ktext or b'Private-Key' not in ktext:
        raise IdentityError('TLS key is not ECDSA P-256')
    try:
        with open(os.path.join(d, 'meta.json'), 'r') as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        raise IdentityError('metadata is unreadable')
    names = meta.get('names') if isinstance(meta, dict) else None
    if (not isinstance(meta, dict) or meta.get('v') != 1 or not isinstance(names, list) or not isinstance(meta.get('created'), int)
            or not isinstance(meta.get('generation'), int)):
        raise IdentityError('metadata is malformed')
    _san(names)                                                          # names must satisfy the same rules as at generation
    der = _openssl(['x509', '-in', crt, '-outform', 'DER'], runner)
    if _openssl(['x509', '-in', crt, '-pubkey', '-noout'], runner).strip() != _openssl(['pkey', '-in', tk, '-pubout'], runner).strip():
        raise IdentityError('certificate does not match its key')
    # self-signed integrity, TLS-server purpose and every expected name, by OpenSSL's own verifier (time is checked separately below)
    for n in names:
        _openssl(['verify', '-CAfile', crt, '-no-CApath', '-purpose', 'sslserver', '-x509_strict', '-no_check_time',
                  '-verify_ip' if _IPV4.match(n) else '-verify_hostname', n, crt], runner)
    ext = _openssl(['x509', '-in', crt, '-noout', '-ext', 'subjectAltName,keyUsage,extendedKeyUsage,basicConstraints'], runner).decode('utf-8', 'replace')
    sans = sorted(re.findall(r'(?:DNS:|IP Address:)([^,\s]+)', ext))
    if sans != sorted(names):
        raise IdentityError('certificate names do not match the metadata')
    if 'CA:FALSE' not in ext or 'CA:TRUE' in ext:
        raise IdentityError('certificate must not be a CA')
    ku = re.search(r'Key Usage:[^\n]*\n\s+([^\n]+)', ext)
    eku = re.search(r'Extended Key Usage:[^\n]*\n\s+([^\n]+)', ext)
    if not ku or ku.group(1).strip() != 'Digital Signature':
        raise IdentityError('certificate key usage must be digitalSignature only')
    if not eku or eku.group(1).strip() != 'TLS Web Server Authentication':
        raise IdentityError('certificate extended key usage must be serverAuth only')
    nb = _parse_time(_openssl(['x509', '-in', crt, '-noout', '-startdate'], runner).decode().split('=', 1)[-1])
    na = _parse_time(_openssl(['x509', '-in', crt, '-noout', '-enddate'], runner).decode().split('=', 1)[-1])
    if na <= nb:
        raise IdentityError('certificate validity interval is empty')
    id_pub = _fp(_openssl(['pkey', '-in', idk, '-pubout', '-outform', 'DER'], runner))
    facts = {'cert_sha256': _fp(der), 'identity_pub_sha256': id_pub, 'expires': na, 'not_before': nb, 'names': list(names), 'generation': meta['generation']}
    if meta.get('cert_sha256') != facts['cert_sha256'] or meta.get('identity_pub_sha256') != id_pub or meta.get('expires') != na:
        raise IdentityError('metadata does not match the certificate and keys')
    if check_time:
        if now < nb - 300:                                               # 5 minutes of clock skew tolerated
            raise IdentityError('certificate is not yet valid')
        if now >= na:
            raise IdentityExpired('certificate has expired')
    return facts


# ---------------------------------------------------------------------------------------------- generation and commit
def _generate(dest: str, names: List[str], days: int, now: float, gen_no: int, runner: Optional[Callable]) -> None:
    san = _san(names)
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= MAX_DAYS:
        raise IdentityError('days must be 1..%d' % MAX_DAYS)
    idk, tk, crt = (os.path.join(dest, f) for f in ('identity_ed25519.key', 'tls.key', 'tls.crt'))
    _openssl(['genpkey', '-algorithm', 'ed25519', '-out', idk], runner)
    _openssl(['genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', tk], runner)
    cn = '/CN=jarvis' if _IPV4.match(names[0]) else '/CN=' + names[0][:60]
    _openssl(['req', '-new', '-x509', '-key', tk, '-sha256', '-days', str(days), '-subj', cn, '-addext', 'subjectAltName=' + san,
              '-addext', 'basicConstraints=critical,CA:FALSE', '-addext', 'keyUsage=critical,digitalSignature',
              '-addext', 'extendedKeyUsage=serverAuth', '-out', crt], runner)
    os.chmod(idk, 0o600); os.chmod(tk, 0o600); os.chmod(crt, 0o644)
    der = _openssl(['x509', '-in', crt, '-outform', 'DER'], runner)
    id_pub = _fp(_openssl(['pkey', '-in', idk, '-pubout', '-outform', 'DER'], runner))
    end = _parse_time(_openssl(['x509', '-in', crt, '-noout', '-enddate'], runner).decode().split('=', 1)[-1])
    fd = os.open(os.path.join(dest, 'meta.json'), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as fh:
        json.dump({'v': 1, 'names': list(names), 'created': int(now), 'generation': gen_no, 'cert_sha256': _fp(der),
                   'identity_pub_sha256': id_pub, 'expires': end}, fh)
    for f in ALL_FILES:
        fh_fd = os.open(os.path.join(dest, f), os.O_RDONLY)
        try:
            os.fsync(fh_fd)
        finally:
            os.close(fh_fd)
    _fsync_dir(dest)


def _commit(root: str, state: Optional[Dict[str, Any]], names: List[str], days: int, now: float, runner: Optional[Callable], keep_previous: bool) -> Dict[str, Any]:
    gen_no = state['next'] if state else 1
    gen_name = 'gen-%04d' % gen_no
    staging = tempfile.mkdtemp(prefix='staging-', dir=root)             # created 0700, owned by us
    try:
        os.chmod(staging, 0o700)
        _generate(staging, names, days, now, gen_no, runner)
        facts = _validate(staging, now, runner)                         # the staged generation must be fully healthy before it is published
        final = os.path.join(root, gen_name)
        os.rename(staging, final)
        _step('gen_dir_renamed')
        _fsync_dir(root)
        new_state = {'v': 1, 'current': gen_name, 'previous': (state['current'] if (state and keep_previous) else None),
                     'retired': list(state['retired']) if state else [], 'next': gen_no + 1}
        _write_state(root, new_state)
    except IdentityError:
        raise
    except OSError:
        raise IdentityError('filesystem error while installing the identity')
    finally:
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)
    _step('before_cleanup')
    try:
        _recover(root, new_state)                                        # drops the generation that fell out of the selector
    except (OSError, IdentityError):
        pass                                                             # leftovers are removed by the next locked operation
    return facts


def provision(state_dir: str, names: List[str], days: int = DEFAULT_DAYS, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """First-time generation. Refuses to replace an existing identity (use rotate)."""
    now = time.time() if now is None else now
    _san(names)
    root = _ensure_root(state_dir)
    with _lock(root, True):
        state = _read_state(root)
        if state is not None:
            raise IdentityError('an identity already exists; use rotate')
        _recover(root, None)
        return _commit(root, None, names, days, now, runner, keep_previous=False)


def rotate(state_dir: str, names: Optional[List[str]] = None, days: int = DEFAULT_DAYS, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """New keys and certificate. The old current becomes ``previous`` (one generation kept) only after the new one validated."""
    now = time.time() if now is None else now
    root = _ensure_root(state_dir)
    with _lock(root, True):
        state = _read_state(root)
        if state is None:
            raise IdentityError('no identity to rotate; provision first')
        _recover(root, state)
        cur = os.path.join(root, state['current'])
        if names is None:
            try:
                with open(os.path.join(cur, 'meta.json')) as fh:
                    names = json.load(fh)['names']
            except (OSError, ValueError, KeyError, TypeError):
                raise IdentityError('current identity metadata unreadable; pass names explicitly')
        return _commit(root, state, names, days, now, runner, keep_previous=True)


def rollback(state_dir: str, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """Make ``previous`` current again. The candidate must pass the same complete health check as a current identity (including its
    validity interval) and must not have been retired. The generation rolled away from is retired: it can never be rolled back to,
    and its certificate fingerprint is remembered. The swap is one atomic selector replacement."""
    now = time.time() if now is None else now
    root = _ensure_root(state_dir)
    with _lock(root, True):
        state = _read_state(root)
        if state is None or not state['previous']:
            raise IdentityError('no previous identity')
        _recover(root, state)
        facts = _validate(os.path.join(root, state['previous']), now, runner)
        if facts['cert_sha256'] in state['retired']:
            raise IdentityError('the previous identity was retired and cannot be restored')
        try:
            bad = _validate(os.path.join(root, state['current']), now, runner, check_time=False)['cert_sha256']
        except IdentityError:
            bad = None                                                   # a broken current is exactly why one rolls back
        retired = list(state['retired']) + ([bad] if bad and bad not in state['retired'] else [])
        try:
            _write_state(root, {'v': 1, 'current': state['previous'], 'previous': None, 'retired': retired, 'next': state['next']})
        except OSError:
            raise IdentityError('filesystem error while restoring the identity')
        try:
            _recover(root, _read_state(root))
        except (OSError, IdentityError):
            pass
        return facts


# ---------------------------------------------------------------------------------------------- reads
def status(state_dir: str, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, Any]:
    """MISSING, INVALID, EXPIRED, EXPIRING (< 30 days) or OK. Fingerprints and counts only; reasons never carry paths."""
    now = time.time() if now is None else now
    try:
        _dir_ok(state_dir, parent=True)
        root = _root(state_dir)
        if not os.path.lexists(root):
            return {'state': 'MISSING'}
        _dir_ok(root)
        with _lock(root, False):
            state = _read_state(root)
            if state is None:
                return {'state': 'MISSING'}
            try:
                facts = _validate(os.path.join(root, state['current']), now, runner)
                expired = False
            except IdentityExpired:
                facts = _validate(os.path.join(root, state['current']), now, runner, check_time=False)
                expired = True
            left = (facts['expires'] - now) / 86400.0
            st = 'EXPIRED' if expired else ('EXPIRING' if left < EXPIRING_DAYS else 'OK')
            return {'state': st, 'days_left': int(left), 'cert_sha256': facts['cert_sha256'], 'identity_pub_sha256': facts['identity_pub_sha256'],
                    'expires': facts['expires'], 'has_previous': bool(state['previous'])}
    except IdentityError as e:
        return {'state': 'INVALID', 'reason': str(e)}
    except OSError:
        return {'state': 'INVALID', 'reason': 'filesystem error'}


def tls_paths(state_dir: str, now: Optional[float] = None, runner: Optional[Callable] = None) -> Dict[str, str]:
    """Certificate and key paths of ONE validated generation (generations are immutable), for security.tls.require_transport.
    Refuses anything but a healthy identity (fail closed)."""
    now = time.time() if now is None else now
    try:
        _dir_ok(state_dir, parent=True)
        root = _root(state_dir)
        _dir_ok(root)
        with _lock(root, False):
            state = _read_state(root)
            if state is None:
                raise IdentityError('identity is MISSING')
            d = os.path.join(root, state['current'])
            _validate(d, now, runner)
            return {'cert': os.path.join(d, 'tls.crt'), 'key': os.path.join(d, 'tls.key')}
    except IdentityExpired:
        raise IdentityError('identity is EXPIRED')
    except OSError:
        raise IdentityError('filesystem error while reading the identity')
