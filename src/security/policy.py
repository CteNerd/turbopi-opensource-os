"""Route policy (ADR-0006 section 1): default-deny for anything not listed.

Unknown mutating routes need ``admin``; unknown reads need ``viewer``. E-stop *engage* needs only an
authenticated client. Arm and the clear operations need a fresh confirmation and an idempotency key.
"""
from typing import Optional

PUBLIC = {('GET', '/health'), ('GET', '/'), ('GET', '/teleop.js'), ('GET', '/teleop_logic.js'), ('GET', '/teleop.css'), ('POST', '/auth/login'), ('POST', '/auth/pair'), ('OPTIONS', '*')}

ROLES = {
    ('GET', '/control/state'): 'viewer', ('GET', '/control/follow/state'): 'viewer',
    ('GET', '/system/version'): 'viewer', ('GET', '/video/stream'): 'viewer', ('GET', '/video/stats'): 'viewer', ('GET', '/video/source'): 'viewer',
    ('GET', '/voice/wake-word/status'): 'viewer', ('GET', '/updates/check'): 'viewer',
    ('GET', '/auth/me'): 'viewer', ('POST', '/auth/logout'): 'viewer', ('POST', '/ws/ticket'): 'operator',
    ('GET', '/updates/config'): 'admin', ('GET', '/diagnostics/bundle'): 'admin',
    ('GET', '/voice/wake-word/config'): 'admin',
    ('POST', '/control/estop'): 'viewer',
    ('POST', '/control/confirm'): 'operator',
    ('POST', '/control/arm'): 'operator', ('POST', '/control/disarm'): 'operator',
    ('POST', '/control/estop/reset'): 'operator', ('POST', '/control/battery/clear'): 'operator',
    ('POST', '/control/head'): 'operator', ('POST', '/control/follow/start'): 'operator',
    ('POST', '/control/follow/stop'): 'operator', ('POST', '/control/follow/observation'): 'operator',
    ('POST', '/voice/stt'): 'operator', ('POST', '/voice/command'): 'operator',
    ('POST', '/voice/tts'): 'operator', ('POST', '/voice/conversation'): 'operator',
    ('POST', '/updates/apply'): 'admin', ('POST', '/updates/config'): 'admin',
    ('POST', '/system/restart'): 'admin', ('POST', '/system/reboot'): 'admin',
    ('POST', '/voice/wake-word/config'): 'admin',
}
CONFIRM = {'/control/arm', '/control/estop/reset', '/control/battery/clear'}
IDEMPOTENT = {'/control/arm', '/control/estop/reset', '/control/battery/clear'}
SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')


def is_public(method: str, path: str) -> bool:
    return (method, path) in PUBLIC or (method, '*') in PUBLIC


def required_role(method: str, path: str) -> str:
    role = ROLES.get((method, path))
    if role is not None:
        return role
    return 'viewer' if method in SAFE_METHODS else 'admin'


def needs_confirm(method: str, path: str) -> bool:
    return method == 'POST' and path in CONFIRM


def needs_idempotency(method: str, path: str) -> bool:
    return method == 'POST' and path in IDEMPOTENT
