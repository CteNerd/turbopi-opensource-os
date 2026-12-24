"""P14 (approved): one-time code, 120 s expiry, three wrong codes close the window, operator at most. L1; no hardware."""
import os
import stat
import tempfile
import threading

from security import pairing
from security.auth import ClientStore
from security.service import AuthService


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def test_three_wrong_codes_close_the_window_even_for_the_right_code():
    d, c = tempfile.mkdtemp(prefix='jpl'), Clock()
    code = pairing.open_window(d, c)
    assert not pairing.redeem(d, 'AAAAAAAA', c) and not pairing.redeem(d, 'BBBBBBBB', c)
    assert not pairing.redeem(d, 'CCCCCCCC', c)                       # third wrong: closed
    assert not os.path.exists(os.path.join(d, 'pairing.json'))
    assert not pairing.redeem(d, code, c)                             # the right code no longer works
    code2 = pairing.open_window(d, c)                                 # a person opens a new window: counter starts again
    assert pairing.redeem(d, code2, c)


def test_two_wrong_codes_then_the_right_one_still_pairs_once():
    d, c = tempfile.mkdtemp(prefix='jpl'), Clock()
    code = pairing.open_window(d, c)
    assert not pairing.redeem(d, 'AAAAAAAA', c) and not pairing.redeem(d, '', c)
    assert pairing.redeem(d, code, c) and not pairing.redeem(d, code, c)


def test_non_string_codes_count_as_wrong_attempts_and_never_raise():
    d, c = tempfile.mkdtemp(prefix='jpl'), Clock()
    code = pairing.open_window(d, c)
    for bad in (None, 12345678, b'AAAAAAAA'):
        assert not pairing.redeem(d, bad, c)
    assert not pairing.redeem(d, code, c)


def test_concurrent_guesses_cannot_exceed_the_limit():
    d, c = tempfile.mkdtemp(prefix='jpl'), Clock()
    code = pairing.open_window(d, c)
    ts = [threading.Thread(target=pairing.redeem, args=(d, 'ZZZZZZZZ', c)) for _ in range(12)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not pairing.redeem(d, code, c)


def test_redeem_never_creates_the_state_directory_and_files_are_owner_only():
    missing = os.path.join(tempfile.mkdtemp(prefix='jpl'), 'nope')
    assert not pairing.redeem(missing, 'AAAAAAAA') and not os.path.exists(missing)
    d = tempfile.mkdtemp(prefix='jpl')
    pairing.open_window(d)
    for f in ('pairing.json', 'pairing.lock'):
        assert stat.S_IMODE(os.stat(os.path.join(d, f)).st_mode) == 0o600
    pairing.redeem(d, 'AAAAAAAA')
    assert stat.S_IMODE(os.stat(os.path.join(d, 'pairing.json')).st_mode) == 0o600   # still owner-only after the attempt counter write


def test_service_pairing_denies_after_the_limit_and_issues_operator_only():
    d = tempfile.mkdtemp(prefix='jpl')
    store = ClientStore(os.path.join(d, 'clients.json'))
    svc = AuthService(store, d)
    code = pairing.open_window(d)
    for _ in range(3):
        assert not svc.pair('WRONGWRONG', 'x', '1.2.3.4')[0].allowed
    assert not svc.pair(code, 'x', '1.2.3.4')[0].allowed
    code = pairing.open_window(d)
    dec, cid, token = svc.pair(code, 'tablet', '1.2.3.4')
    assert dec.allowed and store.verify(token).role == 'operator'


# ------------------------------------------------------------------ review round: malformed input, persisted schema, contention, private store
import json
import multiprocessing
import pytest


def _fresh():
    d = tempfile.mkdtemp(prefix='jpl'); os.chmod(d, 0o700)
    return d, Clock()


def _count_and_close(d, c, code, attempts):
    for bad in attempts:
        assert pairing.redeem(d, bad, c) is False
    assert not os.path.exists(os.path.join(d, 'pairing.json'))
    assert pairing.redeem(d, code, c) is False


def test_every_malformed_string_is_a_denied_attempt_and_never_raises():
    weird = ['\ud800', '\udcff' * 8, 'ÀÉÎÕÜÀÉÎ', 'ＡＢＣＤＥＦＧＨ', 'A' * 100000, 'ABC\x00DEFG', 'ABCDEFG', 'ABCDEFGHJ', '        ', '\n' * 8, '0O1IL1O0', 'ABCDEFG\u0131']
    for w in weird:
        d, c = _fresh()
        code = pairing.open_window(d, c)
        assert pairing.redeem(d, w, c) is False
        rec = json.load(open(os.path.join(d, 'pairing.json')))
        assert rec['attempts'] == 1, repr(w)                                        # counted, not skipped
        assert pairing.redeem(d, code, c) is True                                   # the window survived and still works once
    d, c = _fresh(); code = pairing.open_window(d, c)
    _count_and_close(d, c, code, ['\ud800', 'ＡＢＣＤＥＦＧＨ', None])


def test_case_and_padding_of_the_correct_code_are_still_accepted():
    d, c = _fresh(); code = pairing.open_window(d, c)
    assert pairing.redeem(d, '  ' + code.lower() + '\n', c) is True


@pytest.mark.parametrize('rec', [
    [], 'x', 5, None, {}, {'code_hash': 'a' * 64, 'expires': 2000.0},                                   # missing attempts
    {'code_hash': 'a' * 64, 'expires': 2000.0, 'attempts': '1'}, {'code_hash': 'a' * 64, 'expires': 2000.0, 'attempts': -1},
    {'code_hash': 'a' * 64, 'expires': 2000.0, 'attempts': True}, {'code_hash': 'a' * 64, 'expires': 2000.0, 'attempts': 1.5},
    {'code_hash': 'a' * 64, 'expires': 2000.0, 'attempts': 3}, {'code_hash': 'a' * 64, 'expires': 2000.0, 'attempts': 10 ** 9},   # exhausted
    {'code_hash': 'a' * 64, 'expires': 'soon', 'attempts': 0}, {'code_hash': 'a' * 64, 'expires': True, 'attempts': 0},
    {'code_hash': 'a' * 64, 'expires': float('nan'), 'attempts': 0}, {'code_hash': 'a' * 64, 'expires': float('inf'), 'attempts': 0},
    {'code_hash': 'A' * 64, 'expires': 2000.0, 'attempts': 0}, {'code_hash': 'a' * 63, 'expires': 2000.0, 'attempts': 0}, {'code_hash': 7, 'expires': 2000.0, 'attempts': 0},
])
def test_a_malformed_or_exhausted_persisted_window_is_closed_without_comparison(rec):
    d, c = _fresh()
    code = pairing.open_window(d, c)
    p = os.path.join(d, 'pairing.json')
    open(p, 'w').write(json.dumps(rec)); os.chmod(p, 0o600)
    assert pairing.redeem(d, code, c) is False and not os.path.exists(p)
    assert pairing.redeem(d, code, c) is False


def test_unreadable_window_file_is_closed():
    d, c = _fresh(); code = pairing.open_window(d, c)
    p = os.path.join(d, 'pairing.json'); open(p, 'w').write('{not json'); os.chmod(p, 0o600)
    assert pairing.redeem(d, code, c) is False and not os.path.exists(p)


def test_service_denies_malformed_codes_sanitized_and_counts_them():
    d = tempfile.mkdtemp(prefix='jpl'); os.chmod(d, 0o700)
    svc = AuthService(ClientStore(os.path.join(d, 'clients.json')), d)
    code = pairing.open_window(d)
    for bad in ('\ud800', 'ＡＢＣＤＥＦＧＨ', {'a': 1}):
        dec = svc.pair(bad, 'x', '1.2.3.4')[0]
        assert not dec.allowed and dec.status == 403 and d not in repr(dec)
    assert not svc.pair(code, 'x', '1.2.3.4')[0].allowed                                              # three denials closed the window


def test_simultaneous_correct_redemption_issues_exactly_one_token():
    d = tempfile.mkdtemp(prefix='jpl'); os.chmod(d, 0o700)
    store = ClientStore(os.path.join(d, 'clients.json')); svc = AuthService(store, d)
    code = pairing.open_window(d)
    out = []
    ts = [threading.Thread(target=lambda: out.append(svc.pair(code, 'tablet', '1.2.3.4'))) for _ in range(12)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sum(1 for r in out if r[0].allowed) == 1 and len(store.list()) == 1
    assert all(r[0].allowed is False or store.verify(r[2]).role == 'operator' for r in out)


def _proc_redeem(args):
    d, code = args
    return pairing.redeem(d, code)


def test_cross_process_contention_correct_code_redeems_once_and_wrong_codes_stay_bounded():
    ctx = multiprocessing.get_context('fork')
    d = tempfile.mkdtemp(prefix='jpl'); os.chmod(d, 0o700)
    code = pairing.open_window(d)
    with ctx.Pool(8) as pool:
        res = pool.map(_proc_redeem, [(d, code)] * 16)
    assert res.count(True) == 1
    d2 = tempfile.mkdtemp(prefix='jpl'); os.chmod(d2, 0o700)
    code2 = pairing.open_window(d2)
    with ctx.Pool(8) as pool:
        pool.map(_proc_redeem, [(d2, 'WRONGWRG')] * 16)                                               # 16 parallel wrong guesses
    assert pairing.redeem(d2, code2) is False and not os.path.exists(os.path.join(d2, 'pairing.json'))
    d3 = tempfile.mkdtemp(prefix='jpl'); os.chmod(d3, 0o700)
    code3 = pairing.open_window(d3)
    with ctx.Pool(4) as pool:
        pool.map(_proc_redeem, [(d3, 'WRONGWRG')] * 2)                                                # only two attempts: still alive
    assert pairing.redeem(d3, code3) is True


# ---- private, fail-closed store
def test_unsafe_directory_lock_and_window_are_refused_not_repaired():
    d, c = _fresh(); os.chmod(d, 0o755)
    with pytest.raises(pairing.PairingStorageError) as e:
        pairing.open_window(d, c)
    assert d not in str(e.value) and stat.S_IMODE(os.stat(d).st_mode) == 0o755
    assert pairing.redeem(d, 'AAAAAAAA', c) is False
    d, c = _fresh(); code = pairing.open_window(d, c)
    lock = os.path.join(d, 'pairing.lock'); os.chmod(lock, 0o644)
    assert pairing.redeem(d, code, c) is False and stat.S_IMODE(os.stat(lock).st_mode) == 0o644
    with pytest.raises(pairing.PairingStorageError):
        pairing.open_window(d, c)
    os.chmod(lock, 0o600)
    win = os.path.join(d, 'pairing.json'); os.chmod(win, 0o666)
    assert pairing.redeem(d, code, c) is False and os.path.exists(win)
    with pytest.raises(pairing.PairingStorageError):
        pairing.open_window(d, c)


def test_symlinked_paths_are_refused(tmp_path):
    real = tmp_path / 'real'; real.mkdir(); real.chmod(0o700)
    link = tmp_path / 'link'; os.symlink(real, link)
    assert pairing.redeem(str(link), 'AAAAAAAA') is False
    with pytest.raises(pairing.PairingStorageError):
        pairing.open_window(str(link))
    d, c = _fresh(); code = pairing.open_window(d, c)
    victim = os.path.join(tempfile.mkdtemp(prefix='jv'), 'victim'); open(victim, 'w').write('keep'); os.chmod(victim, 0o600)
    os.unlink(os.path.join(d, 'pairing.lock')); os.symlink(victim, os.path.join(d, 'pairing.lock'))
    assert pairing.redeem(d, code, c) is False and open(victim).read() == 'keep'
    d2, c2 = _fresh(); code2 = pairing.open_window(d2, c2)
    os.unlink(os.path.join(d2, 'pairing.json')); os.symlink(victim, os.path.join(d2, 'pairing.json'))
    assert pairing.redeem(d2, code2, c2) is False and open(victim).read() == 'keep'


def test_wrong_owner_is_refused(monkeypatch):
    d, c = _fresh(); code = pairing.open_window(d, c)
    monkeypatch.setattr(pairing.os, 'geteuid', lambda: 424242)
    assert pairing.redeem(d, code, c) is False
    with pytest.raises(pairing.PairingStorageError):
        pairing.open_window(d, c)


def test_a_failed_attempt_write_closes_the_window_and_no_fixed_temp_path_is_used(monkeypatch):
    d, c = _fresh(); code = pairing.open_window(d, c)
    victim = os.path.join(tempfile.mkdtemp(prefix='jv'), 'victim'); open(victim, 'w').write('keep')
    os.symlink(victim, os.path.join(d, 'pairing.json.tmp'))                                            # a trap on the old fixed temp name
    real = pairing._write_window
    monkeypatch.setattr(pairing, '_write_window', lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))
    assert pairing.redeem(d, 'WRONGWRG', c) is False                                                  # attempt count could not be stored
    monkeypatch.setattr(pairing, '_write_window', real)
    assert not os.path.exists(os.path.join(d, 'pairing.json'))                                         # window closed, not left live at the old count
    assert pairing.redeem(d, code, c) is False and open(victim).read() == 'keep'
    assert [n for n in os.listdir(d) if n.startswith('.pairing-')] == []


def test_failed_open_is_sanitized_and_leaves_no_window(monkeypatch):
    d, c = _fresh()
    monkeypatch.setattr(pairing, '_write_window', lambda *a, **k: (_ for _ in ()).throw(OSError('boom ' + d)))
    with pytest.raises(pairing.PairingStorageError) as e:
        pairing.open_window(d, c)
    assert d not in str(e.value) and 'boom' not in str(e.value) and not os.path.exists(os.path.join(d, 'pairing.json'))


def test_redeem_never_creates_a_missing_state_directory_or_lock(tmp_path):
    missing = str(tmp_path / 'nope')
    assert pairing.redeem(missing, 'AAAAAAAA') is False and not os.path.exists(missing)
    assert pairing.redeem(None, 'AAAAAAAA') is False and pairing.redeem(5, 'AAAAAAAA') is False


def test_documented_pairing_commands_put_the_global_dir_first_and_clicking_through_is_not_recommended():
    root = os.path.join(os.path.dirname(__file__), '..', '..')
    for f in ('docs/api/AUTH.md', 'docs/revival/DECISIONS_PENDING.md'):
        for line in open(os.path.join(root, f)).read().splitlines():
            if 'security' in line and 'pair-open' in line and '--dir' in line:
                assert line.index('--dir') < line.index('pair-open'), line
    doc = open(os.path.join(root, 'docs/api/AUTH.md')).read()
    assert 'Certificate validation is mandatory for pairing' in doc and 'Acceptable only on a network the owner controls' not in doc
