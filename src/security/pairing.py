"""Physical-presence pairing (E5.3, ADR-0006 section 6; P14 approved 2026-12-24).

A person at the device opens a 120 s window (production target: the designated board key plus a code on the OLED or console;
interim development and supervised-testing fallback: ``python -m security --dir <state> pair-open`` on a console). The one-time
code is shown only there. Redeeming it over the network issues an ``operator`` token at most; ``admin`` is never issued by pairing.
A window is single use.

Attempt limit: ``MAX_ATTEMPTS`` denied attempts close the window; a new window needs a person at the device again. EVERY denied
submission counts: wrong codes, malformed or non-ASCII strings, non-strings. The shape of a code is validated before it is hashed,
the stored window is schema-validated before it is compared (malformed or tampered state closes the window), and an exhausted window
is refused before any comparison. Check, count and consumption happen under one exclusive file lock held across the whole
transition, so concurrent or cross-process guesses cannot exceed the limit and a correct code redeems exactly once.

Storage is private and fail-closed: the state directory must be a real directory owned by the service user with no group/other
access; the lock and window files must be regular, unlinked, owned, mode 0600 (created with O_NOFOLLOW; existing unsafe files are
refused, never repaired); the window is written through a unique temporary file and an atomic rename. If an attempt cannot be
persisted the window is invalidated, never left live with an older count. Redeeming never creates a missing state directory.
Errors are sanitized: no paths or exception text leave this module.
"""
import contextlib
import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import tempfile
import time

WINDOW_S = 120
MAX_ATTEMPTS = 3
_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
_CODE = re.compile('[' + _ALPHABET + ']{8}')
_HEX64 = re.compile('[0-9a-f]{64}')
_FILE = 'pairing.json'
_LOCK = 'pairing.lock'


class PairingStorageError(PermissionError):
    """The pairing store is unsafe or unusable. The message never carries a path."""


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode('ascii')).hexdigest()


def _normalize(code):
    """Canonical code or None. Only an 8-character ASCII string over the alphabet is hashable; everything else is a denied attempt."""
    if not isinstance(code, str) or len(code) > 64 or not code.isascii():
        return None
    c = code.strip().upper()
    return c if _CODE.fullmatch(c) else None


def _check_dir(state_dir: str) -> None:
    try:
        st = os.lstat(state_dir)
    except OSError:
        raise PairingStorageError('E_STATE: pairing storage is unavailable')
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or (stat.S_IMODE(st.st_mode) & 0o077):
        raise PairingStorageError('E_STATE: pairing storage is unsafe')


def _check_file(path: str) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError:
        raise PairingStorageError('E_STATE: pairing storage is unavailable')
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise PairingStorageError('E_STATE: pairing storage is unsafe')


@contextlib.contextmanager
def _locked(state_dir: str):
    """Exclusive lock for the whole transition. Never creates the state directory."""
    _check_dir(state_dir)
    lock = os.path.join(state_dir, _LOCK)
    _check_file(lock)
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise PairingStorageError('E_STATE: pairing storage is unavailable')
    try:
        _check_file(lock)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                                                  # closing releases the lock


def _write_window(state_dir: str, rec: dict) -> None:
    """Unique temporary file (0600) then atomic rename; raises on any failure."""
    fd, tmp = tempfile.mkstemp(prefix='.pairing-', dir=state_dir)
    try:
        with os.fdopen(fd, 'w') as fh:
            json.dump(rec, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, os.path.join(state_dir, _FILE))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def open_window(state_dir: str, clock=time.time, seconds: int = WINDOW_S) -> str:
    """Open a window (a person at the device). Creates the state directory (0700) only here, then validates it like any other."""
    if not os.path.lexists(state_dir):
        os.makedirs(state_dir, mode=0o700, exist_ok=True)
    code = ''.join(secrets.choice(_ALPHABET) for _ in range(8))
    with _locked(state_dir):
        _check_file(os.path.join(state_dir, _FILE))
        try:
            _write_window(state_dir, {'code_hash': _hash(code), 'expires': clock() + seconds, 'attempts': 0})
        except OSError:
            raise PairingStorageError('E_STATE: could not open the pairing window')
    return code


def _valid_window(rec) -> bool:
    return (isinstance(rec, dict) and isinstance(rec.get('code_hash'), str) and bool(_HEX64.fullmatch(rec['code_hash']))
            and isinstance(rec.get('expires'), (int, float)) and not isinstance(rec['expires'], bool) and math.isfinite(rec['expires'])
            and isinstance(rec.get('attempts'), int) and not isinstance(rec['attempts'], bool) and 0 <= rec['attempts'] < MAX_ATTEMPTS)


def redeem(state_dir: str, code, clock=time.time) -> bool:
    """True once for the right code inside the window. Every other outcome is a sanitized False (never an exception): wrong, malformed
    or non-string code, expired, missing, exhausted or tampered window, unsafe or failing storage."""
    try:
        if not isinstance(state_dir, str) or not os.path.isdir(state_dir):
            return False
        with _locked(state_dir):
            path = os.path.join(state_dir, _FILE)
            _check_file(path)
            try:
                with open(path, 'r') as fh:
                    rec = json.load(fh)
            except FileNotFoundError:
                return False
            except (OSError, ValueError):
                _remove(path)                                         # unreadable window: close it
                return False
            if not _valid_window(rec):
                _remove(path)                                         # malformed, tampered or already exhausted: refuse before any comparison
                return False
            if rec['expires'] <= clock():
                _remove(path)
                return False
            norm = _normalize(code)
            if norm is not None and hmac.compare_digest(_hash(norm), rec['code_hash']):
                _remove(path)
                return True
            rec['attempts'] += 1                                      # every denied submission counts, whatever its shape
            if rec['attempts'] >= MAX_ATTEMPTS:
                _remove(path)
            else:
                try:
                    _write_window(state_dir, rec)
                except OSError:
                    _remove(path)                                     # could not persist the count: close the window, never leave a stale live one
            return False
    except PairingStorageError:
        return False
    except OSError:
        return False
