"""Physical-presence pairing (E5.3, ADR-0006 section 6).

A person at the device opens a 120 s window (``python -m security pair-open``: a console on the robot, or
the board key later). The one-time code is shown only there. Redeeming it over the network issues an
``operator`` token at most; ``admin`` is never issued by pairing. A window is single use.
"""
import hashlib
import hmac
import json
import os
import secrets
import time

WINDOW_S = 120
_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
_FILE = 'pairing.json'


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def open_window(state_dir: str, clock=time.time, seconds: int = WINDOW_S) -> str:
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    code = ''.join(secrets.choice(_ALPHABET) for _ in range(8))
    path = os.path.join(state_dir, _FILE)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as fh:
        json.dump({'code_hash': _hash(code), 'expires': clock() + seconds}, fh)
    return code


def redeem(state_dir: str, code: str, clock=time.time) -> bool:
    """True once for the right code inside the window; the window is consumed either way on success or expiry."""
    path = os.path.join(state_dir, _FILE)
    try:
        with open(path, 'r') as fh:
            rec = json.load(fh)
    except (FileNotFoundError, ValueError):
        return False
    if rec.get('expires', 0) <= clock():
        _remove(path)
        return False
    if not isinstance(code, str) or not hmac.compare_digest(_hash(code), rec.get('code_hash', '')):
        return False
    _remove(path)
    return True


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
