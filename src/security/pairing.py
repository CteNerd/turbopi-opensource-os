"""Physical-presence pairing (E5.3, ADR-0006 section 6).

A person at the device opens a 120 s window (``python -m security pair-open``: a console on the robot, or
the board key later). The one-time code is shown only there. Redeeming it over the network issues an
``operator`` token at most; ``admin`` is never issued by pairing. A window is single use.

Attempt limit (P14, approved 2026-12-24): ``MAX_ATTEMPTS`` wrong codes close the window; a new window needs a person at the device
again. The check-and-count runs under an exclusive file lock so concurrent guesses cannot exceed the limit. Where the window is
opened is a separate matter: the production target is the designated board key plus a code on the OLED or console; the console
command is an interim development and supervised-testing fallback (P14).
"""
import hashlib
import contextlib
import fcntl
import hmac
import json
import os
import secrets
import time

WINDOW_S = 120
MAX_ATTEMPTS = 3
_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
_FILE = 'pairing.json'


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


@contextlib.contextmanager
def _locked(state_dir: str):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(state_dir, 'pairing.lock'), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                                                  # closing releases the lock


def open_window(state_dir: str, clock=time.time, seconds: int = WINDOW_S) -> str:
    code = ''.join(secrets.choice(_ALPHABET) for _ in range(8))
    with _locked(state_dir):
        path = os.path.join(state_dir, _FILE)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as fh:
            json.dump({'code_hash': _hash(code), 'expires': clock() + seconds, 'attempts': 0}, fh)
    return code


def redeem(state_dir: str, code: str, clock=time.time) -> bool:
    """True once for the right code inside the window. Expiry, success, or MAX_ATTEMPTS wrong codes consume the window."""
    path = os.path.join(state_dir, _FILE)
    if not os.path.isdir(state_dir):
        return False
    with _locked(state_dir):
        try:
            with open(path, 'r') as fh:
                rec = json.load(fh)
        except (FileNotFoundError, ValueError):
            return False
        if rec.get('expires', 0) <= clock():
            _remove(path)
            return False
        if isinstance(code, str) and hmac.compare_digest(_hash(code), rec.get('code_hash', '')):
            _remove(path)
            return True
        rec['attempts'] = int(rec.get('attempts', 0)) + 1
        if rec['attempts'] >= MAX_ATTEMPTS:
            _remove(path)                                             # window closed: a person must open a new one
        else:
            tmp = path + '.tmp'
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as fh:
                json.dump(rec, fh)
            os.replace(tmp, path)
        return False


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
