"""E5.3/E5.4 unit tests: client store, sessions, tickets, confirmations, pairing, limiter, message guard.

L1 simulation; no hardware, no network beyond the loopback used by test_auth_api.py."""
import os
import stat
import tempfile
import time

import pytest

from security import pairing, policy
from security.auth import AuthLimiter, ClientStore
from security.sessions import ConfirmStore, IdempotencyCache, SessionManager, TicketStore
from security.service import AuthService
from security.wsguard import MessageGuard


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    d = tempfile.mkdtemp(prefix='jsec')
    clock = Clock()
    store = ClientStore(os.path.join(d, 'clients.json'), clock=clock)
    return d, clock, store


class TestStore:
    def test_token_verify_roles_and_secret_not_stored(self, env):
        d, clock, store = env
        cid, token = store.issue('phone', 'operator', 3600)
        p = store.verify(token)
        assert p and p.client_id == cid and p.role == 'operator' and p.allows('viewer') and not p.allows('admin')
        assert token.split('.')[2] not in open(os.path.join(d, 'clients.json')).read()
        assert stat.S_IMODE(os.stat(os.path.join(d, 'clients.json')).st_mode) == 0o600

    @pytest.mark.parametrize('bad', ['', 'x', 'jt1.a.b', 'jt1..', 'jt2.a.b', None, 5])
    def test_malformed_tokens_rejected(self, env, bad):
        assert env[2].verify(bad) is None

    def test_wrong_secret_expired_and_revoked(self, env):
        _, clock, store = env
        cid, token = store.issue('c', 'viewer', 60)
        assert store.verify(token.rsplit('.', 1)[0] + '.' + 'A' * 43) is None
        assert store.verify(token)
        clock.t += 61
        assert store.verify(token) is None                       # expired
        cid2, token2 = store.issue('c2', 'viewer', 3600)
        assert store.revoke(cid2) and store.verify(token2) is None

    def test_core_audience_never_accepted_as_operator_and_vice_versa(self, env):
        _, _, store = env
        _, core = store.issue('core', 'operator', 3600, audience='core')
        _, op = store.issue('op', 'operator', 3600)
        assert store.verify(core) is None
        assert store.verify(core, audience='core') is not None
        assert store.verify(op, audience='core') is None

    def test_revocation_by_another_process_is_seen(self, env):
        d, _, store = env
        cid, token = store.issue('c', 'operator', 3600)
        ClientStore(os.path.join(d, 'clients.json')).revoke(cid)   # the CLI, a different instance
        os.utime(os.path.join(d, 'clients.json'), ns=(time.time_ns(), time.time_ns() + 7))
        assert store.verify(token) is None


class TestSessions:
    def test_session_revalidated_on_use(self, env):
        _, clock, store = env
        cid, token = store.issue('c', 'operator', 3600)
        mgr = SessionManager(store, clock)
        sid, csrf = mgr.create(store.verify(token))
        assert mgr.get(sid)[0].client_id == cid
        store.revoke(cid)
        assert mgr.get(sid) is None

    def test_session_expires(self, env):
        _, clock, store = env
        _, token = store.issue('c', 'operator', 999999)
        mgr = SessionManager(store, clock, ttl_s=100)
        sid, _ = mgr.create(store.verify(token))
        clock.t += 101
        assert mgr.get(sid) is None


class TestTicketsConfirmIdempotency:
    def test_ticket_single_use_short_lived_origin_bound(self, env):
        _, clock, store = env
        _, token = store.issue('c', 'operator', 3600)
        p = store.verify(token)
        t = TicketStore(clock)
        a = t.issue(p, None, 'https://x.local')
        assert t.redeem(a, 'https://evil.local') is None            # wrong origin burns it
        assert t.redeem(a, 'https://x.local') is None               # and it was single use
        b = t.issue(p, None, 'https://x.local')
        assert t.redeem(b, 'https://x.local')[0] == p.client_id
        assert t.redeem(b, 'https://x.local') is None               # replay
        c = t.issue(p, None, 'https://x.local')
        clock.t += 31
        assert t.redeem(c, 'https://x.local') is None               # expired (<= 30 s)

    def test_confirmation_is_fresh_single_use_and_action_bound(self, env):
        _, clock, store = env
        _, token = store.issue('c', 'operator', 3600)
        p = store.verify(token)
        c = ConfirmStore(clock)
        tok = c.issue(p, '/control/arm')
        assert not c.redeem(p, '/control/estop/reset', tok)
        tok = c.issue(p, '/control/arm')
        assert c.redeem(p, '/control/arm', tok) and not c.redeem(p, '/control/arm', tok)
        tok = c.issue(p, '/control/arm')
        clock.t += 6
        assert not c.redeem(p, '/control/arm', tok)

    def test_idempotency_key_replay_window(self):
        clock = Clock()
        cache = IdempotencyCache(clock)
        assert cache.first_use('c', 'key-12345678') and not cache.first_use('c', 'key-12345678')
        assert cache.first_use('other', 'key-12345678')
        clock.t += 61
        assert cache.first_use('c', 'key-12345678')
        assert not IdempotencyCache.valid('short') and not IdempotencyCache.valid('bad key with spaces!')


class TestPairingAndLimiter:
    def test_pairing_window_single_use_expiry_and_wrong_code(self):
        d = tempfile.mkdtemp(prefix='jpair')
        clock = Clock()
        assert not pairing.redeem(d, 'ANYTHING', clock)                # no window open
        code = pairing.open_window(d, clock)
        assert not pairing.redeem(d, 'WRONGCODE', clock)
        assert pairing.redeem(d, code.lower(), clock)
        assert not pairing.redeem(d, code, clock)                      # consumed
        code = pairing.open_window(d, clock)
        clock.t += pairing.WINDOW_S + 1
        assert not pairing.redeem(d, code, clock)

    def test_pairing_issues_operator_never_admin(self, env):
        d, _, store = env
        svc = AuthService(store, d)
        code = pairing.open_window(d)
        decision, cid, token = svc.pair(code, 'tablet', '1.2.3.4')
        assert decision.allowed and store.verify(token).role == 'operator'
        assert not svc.pair(code, 'again', '1.2.3.4')[0].allowed

    def test_limiter_exponential_backoff_and_reset(self):
        clock = Clock()
        lim = AuthLimiter(clock=clock)
        for _ in range(4):
            lim.failure('ip')
        assert lim.retry_after('ip') == 0
        lim.failure('ip')
        first = lim.retry_after('ip')
        assert first > 0
        clock.t += first + 0.01
        lim.failure('ip')
        assert lim.retry_after('ip') > first
        lim.success('ip')
        assert lim.retry_after('ip') == 0


class TestPolicy:
    def test_unknown_mutating_route_defaults_to_admin_and_reads_to_viewer(self):
        assert policy.required_role('POST', '/anything/new') == 'admin'
        assert policy.required_role('DELETE', '/control/arm') == 'admin'
        assert policy.required_role('GET', '/anything/new') == 'viewer'

    def test_estop_needs_only_authentication_and_arm_needs_confirmation(self):
        assert policy.required_role('POST', '/control/estop') == 'viewer'
        assert policy.needs_confirm('POST', '/control/arm') and policy.needs_confirm('POST', '/control/estop/reset')
        assert not policy.needs_confirm('POST', '/control/estop')


class TestMessageGuard:
    def g(self):
        self.clock = Clock()
        return MessageGuard(self.clock)

    def test_seq_must_strictly_increase_and_bad_messages_do_not_advance_it(self):
        g = self.g()
        assert g.check('{"type":"heartbeat","seq":1}')[0]
        assert g.check('{"type":"heartbeat","seq":1}')[1]['message'] == 'replayed_seq'
        assert g.check('{"type":"heartbeat","seq":0}')[1]
        assert g.check('{"type":"drive","seq":5,"linear":1e999}')[1]['message'] == 'invalid_drive_values'
        assert g.check('{"type":"heartbeat","seq":2}')[0]

    @pytest.mark.parametrize('text,reason', [
        ('{"type":"heartbeat"}', 'seq_required'),
        ('{"type":"heartbeat","seq":true}', 'seq_required'),
        ('{"type":"nope","seq":1}', 'unknown_type'),
        ('{"type":"stop","seq":1,"extra":1}', 'unknown_field'),
        ('[1]', 'unknown_type'),
        ('not json', 'invalid_json'),
        ('{"type":"drive","seq":1,"linear":NaN}', 'invalid_json'),
        ('{"type":"head","seq":1,"pan_deg":999}', 'invalid_head_values'),
        ('{"type":"drive","seq":1,"arm_epoch":"x"}', 'invalid_arm_epoch'),
        ('x' * 5000, 'message_too_large_or_binary'),
    ])
    def test_schema_rejections(self, text, reason):
        assert self.g().check(text)[1]['message'] == reason

    def test_binary_frames_rejected(self):
        assert self.g().check(b'{"type":"stop","seq":1}')[1]

    def test_drive_rate_limited_at_50hz_but_stop_never(self):
        g = self.g()
        assert g.check('{"type":"drive","seq":1,"linear":0.1}')[0]
        out = g.check('{"type":"drive","seq":2,"linear":0.1}')[1]
        assert out['status'] == 'dropped' and g.dropped == 1
        assert g.check('{"type":"stop","seq":3}')[0]                   # stop is never rate-limited
        self.clock.t += 0.021
        assert g.check('{"type":"drive","seq":4,"linear":0.1}')[0]


# ---- credential lifecycle (E5): rotation, expiry reporting, purge ----
import pytest as _pytest  # noqa: E402


class _Clock:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@_pytest.fixture
def lifecycle(tmp_path):
    clock = _Clock()
    return ClientStore(str(tmp_path / 'clients.json'), clock=clock), clock


def test_rotate_replaces_the_token_and_keeps_name_role_and_audience(lifecycle):
    store, _ = lifecycle
    old_id, old_tok = store.issue('tablet', 'operator', 3600)
    new_id, new_tok = store.rotate(old_id, 7200)
    assert new_id != old_id and new_tok != old_tok
    assert store.verify(old_tok) is None                       # revoked at once
    p = store.verify(new_tok)
    assert (p.name, p.role, p.audience) == ('tablet', 'operator', 'operator')


def test_rotate_with_grace_keeps_the_old_token_until_the_grace_ends_and_never_extends_it(lifecycle):
    store, clock = lifecycle
    old_id, old_tok = store.issue('tablet', 'operator', 100)
    store.rotate(old_id, 7200, grace_s=3600)                   # grace longer than the old life: capped at its own expiry
    assert store.verify(old_tok) is not None
    clock.t += 101
    assert store.verify(old_tok) is None
    id2, tok2 = store.issue('b', 'viewer', 7200)
    store.rotate(id2, 7200, grace_s=60)
    clock.t += 59
    assert store.verify(tok2) is not None
    clock.t += 2
    assert store.verify(tok2) is None


def test_rotate_cannot_revive_or_use_bad_arguments(lifecycle):
    store, clock = lifecycle
    cid, _tok = store.issue('x', 'viewer', 100)
    for bad in (-1, 10 ** 12):
        with _pytest.raises(ValueError):
            store.rotate(cid, 100, grace_s=bad)
    with _pytest.raises(ValueError):
        store.rotate(cid, 0)
    with _pytest.raises(ValueError):
        store.rotate('nope', 100)
    store.revoke(cid)
    with _pytest.raises(ValueError):
        store.rotate(cid, 100)                                  # revoked: no revival
    cid2, _ = store.issue('y', 'viewer', 10)
    clock.t += 11
    with _pytest.raises(ValueError):
        store.rotate(cid2, 100)                                 # expired: no revival
    with _pytest.raises(ValueError):
        store.rotate(cid2, 100, grace_s=True)                   # bool is not an int here


def test_rotation_is_one_atomic_save(lifecycle, tmp_path):
    store, _ = lifecycle
    cid, _t = store.issue('x', 'operator', 3600)
    store.rotate(cid, 3600)
    again = ClientStore(str(tmp_path / 'clients.json'))
    assert len(again.list()) == 2 and sum(1 for c in again.list() if c['revoked']) == 1
    assert oct(os.stat(tmp_path / 'clients.json').st_mode & 0o777) == '0o600'


def test_expiring_lists_only_active_tokens_inside_the_window(lifecycle):
    store, clock = lifecycle
    a, _ = store.issue('soon', 'viewer', 100)
    store.issue('later', 'viewer', 10_000)
    c, _ = store.issue('revoked', 'viewer', 50)
    store.revoke(c)
    assert [e['client_id'] for e in store.expiring(1000)] == [a]
    assert 'token' not in store.expiring(1000)[0] and 'hash' not in store.expiring(1000)[0]
    clock.t += 200
    assert store.expiring(1000) == []


def test_purge_removes_only_long_expired_records(lifecycle):
    store, clock = lifecycle
    old, _ = store.issue('old', 'viewer', 10)
    live, tok = store.issue('live', 'viewer', 5_000_000)
    clock.t += 100
    assert store.purge(retain_s=1000) == 0                       # expired but recent: kept for audit
    clock.t += 2000
    assert store.purge(retain_s=1000) == 1
    assert [c['client_id'] for c in store.list()] == [live] and store.verify(tok) is not None
    with _pytest.raises(ValueError):
        store.purge(retain_s=-1)


def test_cli_rotate_expiring_and_purge(tmp_path, capsys):
    from security.__main__ import main
    d = str(tmp_path)
    assert main(['--dir', d, 'issue', '--name', 'n', '--role', 'operator', '--days', '1']) == 0
    cid = capsys.readouterr().out.split('client_id: ')[1].split()[0]
    assert main(['--dir', d, 'expiring', '--days', '2']) == 0 and cid in capsys.readouterr().out
    assert main(['--dir', d, 'rotate', cid, '--days', '2']) == 0
    assert 'token (shown once)' in capsys.readouterr().out
    assert main(['--dir', d, 'rotate', cid]) == 1                # now revoked: refused
    assert 'error' in capsys.readouterr().err
    assert main(['--dir', d, 'purge', '--days', '0']) == 0


def test_rotation_carries_admin_role_and_core_audience_and_rejects_bool_ttl(lifecycle):
    store, _ = lifecycle
    cid, _t = store.issue('svc', 'admin', 3600, audience='core')
    nid, tok = store.rotate(cid, 3600)
    p = store.verify(tok, audience='core')
    assert (p.role, p.audience) == ('admin', 'core') and store.verify(tok, audience='operator') is None
    with _pytest.raises(ValueError):
        store.rotate(nid, True)


def test_purged_and_revoked_tokens_stay_unusable(lifecycle):
    store, clock = lifecycle
    gone, gone_tok = store.issue('gone', 'viewer', 10)
    rev, rev_tok = store.issue('rev', 'viewer', 5_000_000)
    store.revoke(rev)
    clock.t += 100
    store.purge(retain_s=50)
    assert store.verify(gone_tok) is None and store.principal(gone) is None
    assert store.verify(rev_tok) is None                          # revoked but unexpired record is kept and still refused
    assert any(c['client_id'] == rev for c in store.list())


def test_cli_purge_rejects_a_negative_window_cleanly(tmp_path, capsys):
    from security.__main__ import main
    assert main(['--dir', str(tmp_path), 'purge', '--days', '-1']) == 1
    assert 'error' in capsys.readouterr().err
