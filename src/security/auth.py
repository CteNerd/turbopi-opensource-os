"""Per-client tokens with roles, revocation and expiry (E5.3), plus failed-auth back-off (E5.4).

Tokens are ``jt1.<client_id>.<secret>``. Only a SHA-256 of the secret is stored (the secret is 256-bit
random). The store file is owner-only and re-read when it changes, so a CLI revocation reaches a running
service. A token has one *audience*: an operator token is never accepted where a Core token is expected and
vice versa (ADR-0006 section 9).
"""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

ROLE_RANK = {'viewer': 1, 'operator': 2, 'admin': 3}
AUDIENCES = ('operator', 'core')
MAX_TTL_S = 90 * 24 * 3600


@dataclass(frozen=True)
class Principal:
    client_id: str
    name: str
    role: str
    audience: str

    def allows(self, role: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[role]


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class ClientStore:
    def __init__(self, path: str, clock=time.time):
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._sig = None
        self._clients: Dict[str, dict] = {}
        os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
        self._reload()

    def _reload(self) -> None:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            self._sig, self._clients = None, {}
            return
        sig = (st.st_mtime_ns, st.st_size)
        if sig == self._sig:
            return
        with open(self.path, 'r', encoding='utf-8') as fh:
            self._clients = json.load(fh).get('clients', {})
        self._sig = sig

    def _save(self) -> None:
        d = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(dir=d, prefix='.clients')
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump({'clients': self._clients}, fh, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        st = os.stat(self.path)
        self._sig = (st.st_mtime_ns, st.st_size)

    def issue(self, name: str, role: str, ttl_s: int, audience: str = 'operator') -> Tuple[str, str]:
        if role not in ROLE_RANK or audience not in AUDIENCES or not 0 < ttl_s <= MAX_TTL_S:
            raise ValueError('invalid role, audience or ttl')
        client_id, secret = secrets.token_hex(8), secrets.token_urlsafe(32)
        with self._lock:
            self._reload()
            self._clients[client_id] = {'name': str(name)[:64], 'role': role, 'audience': audience,
                                        'hash': _digest(secret), 'created': self._clock(),
                                        'expires': self._clock() + ttl_s, 'revoked': False}
            self._save()
        return client_id, f'jt1.{client_id}.{secret}'

    def _active(self, client_id: str) -> Optional[Principal]:
        rec = self._clients.get(client_id)
        if rec is None or rec['revoked'] or rec['expires'] <= self._clock():
            return None
        return Principal(client_id, rec['name'], rec['role'], rec['audience'])

    def verify(self, token: str, audience: str = 'operator') -> Optional[Principal]:
        """None for any problem: malformed, unknown, wrong secret, expired, revoked or wrong audience."""
        parts = token.split('.') if isinstance(token, str) else []
        if len(parts) != 3 or parts[0] != 'jt1':
            return None
        with self._lock:
            self._reload()
            rec = self._clients.get(parts[1])
            ok = hmac.compare_digest(_digest(parts[2]), rec['hash'] if rec else '0' * 64)
            principal = self._active(parts[1]) if rec and ok else None
        return principal if principal is not None and principal.audience == audience else None

    def principal(self, client_id: str) -> Optional[Principal]:
        """Ongoing validation: the *current* record (role changes and revocation apply immediately)."""
        with self._lock:
            self._reload()
            return self._active(client_id)

    def revoke(self, client_id: str) -> bool:
        with self._lock:
            self._reload()
            if client_id not in self._clients:
                return False
            self._clients[client_id]['revoked'] = True
            self._save()
            return True

    def revoke_all(self) -> int:
        with self._lock:
            self._reload()
            for rec in self._clients.values():
                rec['revoked'] = True
            self._save()
            return len(self._clients)

    MAX_GRACE_S = 86400

    def rotate(self, client_id: str, ttl_s: int, grace_s: int = 0) -> Tuple[str, str]:
        """Replace an active credential with a new one for the same name, role and audience, in one atomic save.

        The old token is revoked immediately (``grace_s == 0``) or keeps working for at most ``grace_s`` seconds
        (never past its own expiry, at most MAX_GRACE_S) so a client can switch over. Refuses a revoked, expired
        or unknown credential: rotation can never revive one. Returns the new ``(client_id, token)``.
        """
        if type(grace_s) is not int or not 0 <= grace_s <= self.MAX_GRACE_S:
            raise ValueError('invalid grace period')
        with self._lock:
            self._reload()
            old = self._clients.get(client_id)
            if old is None or self._active(client_id) is None:
                raise ValueError('credential is not active')
            if type(ttl_s) is not int or not 0 < ttl_s <= MAX_TTL_S:
                raise ValueError('invalid role, audience or ttl')
            new_id, secret = secrets.token_hex(8), secrets.token_urlsafe(32)
            now = self._clock()
            self._clients[new_id] = {'name': old['name'], 'role': old['role'], 'audience': old['audience'],
                                     'hash': _digest(secret), 'created': now, 'expires': now + ttl_s, 'revoked': False}
            if grace_s == 0:
                old['revoked'] = True
            else:
                old['expires'] = min(old['expires'], now + grace_s)
            self._save()
        return new_id, f'jt1.{new_id}.{secret}'

    def expiring(self, within_s: int) -> List[dict]:
        """Active credentials that expire within ``within_s`` seconds (no secrets; for an operator reminder)."""
        with self._lock:
            self._reload()
            now = self._clock()
            return [{'client_id': k, 'name': v['name'], 'role': v['role'], 'audience': v['audience'],
                     'expires_in_s': int(v['expires'] - now)}
                    for k, v in sorted(self._clients.items())
                    if self._active(k) is not None and v['expires'] - now <= within_s]

    def purge(self, retain_s: int = 7 * 86400) -> int:
        """Delete records that expired more than ``retain_s`` ago (revoked or not). Active and recently ended ones stay."""
        if type(retain_s) is not int or retain_s < 0:
            raise ValueError('invalid retention')
        with self._lock:
            self._reload()
            cutoff = self._clock() - retain_s
            gone = [k for k, v in self._clients.items() if v['expires'] <= cutoff]
            for k in gone:
                del self._clients[k]
            if gone:
                self._save()
            return len(gone)

    def list(self) -> List[dict]:
        with self._lock:
            self._reload()
            return [{'client_id': k, 'name': v['name'], 'role': v['role'], 'audience': v['audience'],
                     'expires': v['expires'], 'revoked': v['revoked']} for k, v in sorted(self._clients.items())]


class AuthLimiter:
    """Exponential back-off per source after repeated failures (E5.4). Success clears the record."""

    def __init__(self, free: int = 5, max_lock_s: int = 300, forget_s: int = 600, clock=time.monotonic):
        self.free, self.max_lock_s, self.forget_s, self._clock = free, max_lock_s, forget_s, clock
        self._fails: Dict[str, Tuple[int, float, float]] = {}   # key -> (count, last, locked_until)
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> float:
        with self._lock:
            rec = self._fails.get(key)
            return max(0.0, rec[2] - self._clock()) if rec else 0.0

    def failure(self, key: str) -> None:
        now = self._clock()
        with self._lock:
            if len(self._fails) > 4096:
                self._fails = {k: v for k, v in self._fails.items() if now - v[1] < self.forget_s}
            count, last, _ = self._fails.get(key, (0, now, 0.0))
            count = 1 if now - last > self.forget_s else count + 1
            lock = min(self.max_lock_s, 2 ** (count - self.free)) if count >= self.free else 0
            self._fails[key] = (count, now, now + lock)

    def success(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)
