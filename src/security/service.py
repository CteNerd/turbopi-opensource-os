"""AuthService: one decision point for REST and the WebSocket handshake (E5.4)."""
import hmac
import logging
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Optional, Tuple

from security import pairing, policy
from security.auth import AuthLimiter, ClientStore, Principal
from security.sessions import ConfirmStore, IdempotencyCache, Session, SessionManager, TicketStore

logger = logging.getLogger(__name__)
COOKIE = 'jarvis_session'
PAIRED_TOKEN_TTL_S = 30 * 24 * 3600


@dataclass(frozen=True)
class Decision:
    status: int                      # 200 allowed, 400, 401, 403, 409, 429
    code: str = 'ok'
    message: str = ''
    principal: Optional[Principal] = None
    session: Optional[Session] = None
    retry_after: float = 0.0

    @property
    def allowed(self) -> bool:
        return self.status == 200


def _deny(status, code, message, **kw) -> Decision:
    return Decision(status, code, message, **kw)


class AuthService:
    def __init__(self, store: ClientStore, state_dir: str, *, clock=time.monotonic, secure_cookie: bool = True):
        self.store, self.state_dir, self.secure_cookie = store, state_dir, secure_cookie
        self.sessions = SessionManager(store, clock)
        self.tickets = TicketStore(clock)
        self.confirms = ConfirmStore(clock)
        self.idempotency = IdempotencyCache(clock)
        self.limiter = AuthLimiter(clock=clock)
        self.estop_attempts = 0

    # ------------------------------------------------------------------ credentials
    def _credentials(self, headers) -> Tuple[Optional[str], Optional[str]]:
        auth = headers.get('Authorization') or ''
        bearer = auth[7:].strip() if auth[:7].lower() == 'bearer ' else None
        cookie = None
        raw = headers.get('Cookie')
        if raw:
            try:
                jar = SimpleCookie()
                jar.load(raw)
                cookie = jar[COOKIE].value if COOKIE in jar else None
            except Exception:
                cookie = None
        return bearer, cookie

    def decide(self, method: str, path: str, headers, source: str) -> Decision:
        if policy.is_public(method, path) and path not in ('/auth/login', '/auth/pair'):
            return Decision(200)
        estop = path == '/control/estop'
        if path in ('/auth/login', '/auth/pair'):
            wait = self.limiter.retry_after(source)
            return _deny(429, 'rate_limited', 'too many failed attempts', retry_after=wait) if wait > 0 else Decision(200)
        wait = 0.0 if estop else self.limiter.retry_after(source)     # E-stop is never locked out
        if wait > 0:
            return _deny(429, 'rate_limited', 'too many failed attempts', retry_after=wait)

        bearer, cookie = self._credentials(headers)
        principal, session = None, None
        if bearer is not None:
            principal = self.store.verify(bearer)
        elif cookie is not None:
            found = self.sessions.get(cookie)
            if found:
                principal, session = found
        if principal is None:
            if bearer is not None or cookie is not None:
                self.limiter.failure(source)
                logger.warning('auth denied: invalid credential for %s %s', method, path)
            return _deny(401, 'unauthenticated', 'a valid credential is required')
        self.limiter.success(source)

        if session is not None and method not in policy.SAFE_METHODS:
            sent = headers.get('X-CSRF-Token') or ''
            if not hmac.compare_digest(sent.encode(), session.csrf.encode()):
                logger.warning('auth denied: CSRF for client %s on %s', principal.client_id, path)
                return _deny(403, 'csrf', 'missing or invalid CSRF token', principal=principal)
        need = policy.required_role(method, path)
        if not principal.allows(need):
            logger.warning('auth denied: client %s role %s lacks %s for %s', principal.client_id, principal.role, need, path)
            return _deny(403, 'forbidden', f'{need} role required', principal=principal)
        if policy.needs_confirm(method, path):
            if not self.confirms.redeem(principal, path, headers.get('X-Confirm-Token') or ''):
                return _deny(403, 'confirmation_required', 'fresh operator confirmation required', principal=principal)
        if policy.needs_idempotency(method, path):
            key = headers.get('Idempotency-Key')
            if not IdempotencyCache.valid(key):
                return _deny(400, 'idempotency_key_required', 'Idempotency-Key header required', principal=principal)
            if not self.idempotency.first_use(principal.client_id, key):
                return _deny(409, 'replayed', 'idempotency key already used', principal=principal)
        return Decision(200, principal=principal, session=session)

    # ------------------------------------------------------------------ flows
    def login(self, token: str, source: str):
        """-> (Decision, session_id, csrf)"""
        principal = self.store.verify(token) if isinstance(token, str) else None
        if principal is None:
            self.limiter.failure(source)
            logger.warning('login denied')
            return _deny(401, 'unauthenticated', 'invalid token'), None, None
        self.limiter.success(source)
        sid, csrf = self.sessions.create(principal)
        return Decision(200, principal=principal), sid, csrf

    def pair(self, code: str, name: str, source: str):
        """Physical-presence pairing: operator token at most. -> (Decision, client_id, token)"""
        if not pairing.redeem(self.state_dir, code if isinstance(code, str) else ''):
            self.limiter.failure(source)
            logger.warning('pairing denied')
            return _deny(403, 'pairing_denied', 'no open pairing window or wrong code'), None, None
        self.limiter.success(source)
        client_id, token = self.store.issue(name or 'paired-client', 'operator', PAIRED_TOKEN_TTL_S)
        logger.info('paired client %s as operator', client_id)
        return Decision(200), client_id, token

    def cookie_header(self, sid: Optional[str], max_age: int) -> str:
        parts = [f'{COOKIE}={sid or ""}', 'HttpOnly', 'SameSite=Strict', 'Path=/', f'Max-Age={max_age}']
        if self.secure_cookie:
            parts.append('Secure')
        return '; '.join(parts)

    def issue_ticket(self, decision: Decision, origin: str) -> str:
        return self.tickets.issue(
            decision.principal, decision.session.session_id_hash if decision.session else None, origin)

    def redeem_ticket(self, ticket: str, origin: Optional[str]) -> Optional[Principal]:
        rec = self.tickets.redeem(ticket, origin)
        return self.store.principal(rec[0]) if rec else None

    def principal_active(self, client_id: str, role: str = 'operator') -> bool:
        p = self.store.principal(client_id)
        return p is not None and p.audience == 'operator' and p.allows(role)
