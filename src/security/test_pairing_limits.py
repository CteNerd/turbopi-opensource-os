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
