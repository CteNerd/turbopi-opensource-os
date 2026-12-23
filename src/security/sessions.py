"""Browser sessions, single-use WebSocket tickets, fresh-gesture confirmations and replay windows."""
import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from security.auth import ClientStore, Principal

SESSION_TTL_S = 8 * 3600
TICKET_TTL_S = 30
CONFIRM_TTL_S = 5
IDEMPOTENCY_WINDOW_S = 60
_KEY_RE = re.compile(r'^[A-Za-z0-9_.-]{8,64}$')
_MAX_ENTRIES = 2048


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class Session:
    session_id_hash: str
    client_id: str
    csrf: str
    expires: float


class SessionManager:
    def __init__(self, store: ClientStore, clock=time.monotonic, ttl_s: int = SESSION_TTL_S):
        self.store, self._clock, self.ttl_s = store, clock, ttl_s
        self._sessions: Dict[str, Session] = {}
        self._lock = threading.Lock()

    def create(self, principal: Principal) -> Tuple[str, str]:
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        now = self._clock()
        with self._lock:
            if len(self._sessions) >= _MAX_ENTRIES:
                self._sessions = {k: v for k, v in self._sessions.items() if v.expires > now}
            self._sessions[_h(sid)] = Session(_h(sid), principal.client_id, csrf, now + self.ttl_s)
        return sid, csrf

    def get(self, sid: str) -> Optional[Tuple[Principal, Session]]:
        """Every use re-validates the client: revoked, expired or role-changed clients lose the session."""
        if not isinstance(sid, str):
            return None
        with self._lock:
            sess = self._sessions.get(_h(sid))
            if sess is None:
                return None
            if sess.expires <= self._clock():
                self._sessions.pop(sess.session_id_hash, None)
                return None
        principal = self.store.principal(sess.client_id)
        if principal is None:
            with self._lock:
                self._sessions.pop(sess.session_id_hash, None)
            return None
        return principal, sess

    def destroy(self, sid: str) -> None:
        with self._lock:
            self._sessions.pop(_h(sid), None)


class _SingleUse:
    """Random one-shot values with a TTL and a bounded table."""

    def __init__(self, ttl_s: int, clock):
        self.ttl_s, self._clock = ttl_s, clock
        self._items: Dict[str, tuple] = {}
        self._lock = threading.Lock()

    def _put(self, token: str, record: tuple) -> None:
        now = self._clock()
        with self._lock:
            if len(self._items) >= _MAX_ENTRIES:
                self._items = {k: v for k, v in self._items.items() if v[0] > now}
                if len(self._items) >= _MAX_ENTRIES:
                    raise OverflowError('too many outstanding values')
            self._items[_h(token)] = (now + self.ttl_s,) + record

    def _take(self, token: str) -> Optional[tuple]:
        if not isinstance(token, str):
            return None
        with self._lock:
            rec = self._items.pop(_h(token), None)          # popped first: a value can never be used twice
        return rec if rec is not None and rec[0] > self._clock() else None


class TicketStore(_SingleUse):
    """WS tickets: single use, <= 30 s, bound to client, session and origin (ADR-0006 section 8)."""

    def __init__(self, clock=time.monotonic):
        super().__init__(TICKET_TTL_S, clock)

    def issue(self, principal: Principal, session_hash: Optional[str], origin: str) -> str:
        ticket = 'wt1.' + secrets.token_hex(16)
        self._put(ticket, (principal.client_id, session_hash, origin))
        return ticket

    def redeem(self, ticket: str, origin: Optional[str]) -> Optional[Tuple[str, Optional[str]]]:
        rec = self._take(ticket)
        if rec is None or not origin or not hmac.compare_digest(rec[3].encode(), origin.encode()):
            return None
        return rec[1], rec[2]


class ConfirmStore(_SingleUse):
    """Fresh explicit operator gesture (ADR-0006 section 8): <= 5 s, single use, bound to client and action."""

    def __init__(self, clock=time.monotonic):
        super().__init__(CONFIRM_TTL_S, clock)

    def issue(self, principal: Principal, action: str) -> str:
        token = secrets.token_urlsafe(18)
        self._put(token, (principal.client_id, action))
        return token

    def redeem(self, principal: Principal, action: str, token: str) -> bool:
        rec = self._take(token)
        return rec is not None and rec[1] == principal.client_id and rec[2] == action


class IdempotencyCache:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._seen: Dict[Tuple[str, str], float] = {}
        self._lock = threading.Lock()

    @staticmethod
    def valid(key: Optional[str]) -> bool:
        return bool(key) and _KEY_RE.match(key) is not None

    def first_use(self, client_id: str, key: str) -> bool:
        now = self._clock()
        with self._lock:
            if len(self._seen) >= _MAX_ENTRIES:
                self._seen = {k: v for k, v in self._seen.items() if v > now}
                if len(self._seen) >= _MAX_ENTRIES:
                    return False
            if self._seen.get((client_id, key), 0) > now:
                return False
            self._seen[(client_id, key)] = now + IDEMPOTENCY_WINDOW_S
            return True
