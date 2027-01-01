"""Offline, owner-signed recovery of a latched L2 state (#165 option B). L1 only: using it on the robot needs its own approval.

An E-stop, a fault, or a session that did not end with a confirmed zero refuses every later L2 session. The owner investigates,
then signs a document naming exactly what was found. This retires that state and nothing else: it opens no device, runs no
adapter, starts no session and has no socket operation (P32 is unchanged). It is not evidence that the robot is safe.

Order: take the daemon's state lock, compare, record the use, archive the latch, archive the open-session marker. Each step is
durable before the next, so an interruption leaves a state that still refuses a session and needs a new document.
"""
import argparse
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from board import l2_session
from board.backend import BackendError
from board.exclusivity import ExclusivityError, InstanceLock
from board.l2_startup import require_private_dir

DOC_TYPE = 'jarvis-l2-recovery'
LATCH = 'latched'
STATE_LOCK = '.jarvis-board.lock'                                # the lock BoardServer holds for its whole life
_FIELDS = {'type', 'recovery_id', 'kernel_boot_id', 'expires_boottime_ms', 'latch_sha256', 'estop', 'faults', 'open_marker',
           'physical_check', 'reason'}
_CODE = re.compile(r'[A-Z0-9_]{1,32}')
MAX_LATCH = 4096


def _bad(what: str) -> BackendError:
    return BackendError('E_AUTH: L2 recovery refused: ' + what)


def _latch_bytes(estop: bool, faults: List[str]) -> bytes:
    """Exactly what ``BoardCore._persist`` writes. Any other content is malformed and is never recovered here."""
    return json.dumps({'estop': estop, 'faults': faults}).encode()


@dataclass(frozen=True)
class Latched:
    """What is on disk now."""
    latch: Optional[bytes]
    estop: bool
    faults: List[str]
    open_marker: bool

    @property
    def sha256(self) -> Optional[str]:
        return None if self.latch is None else hashlib.sha256(self.latch).hexdigest()


def _read_private(path: str) -> Optional[bytes]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise _bad('a state file is unreadable') from None
    with os.fdopen(fd, 'rb') as fh:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077 or st.st_nlink != 1:
            raise _bad('a state file is not a private regular file')
        return fh.read(MAX_LATCH + 1)


def read_state(state_dir: str) -> Latched:
    raw = _read_private(os.path.join(state_dir, LATCH))
    marker = _read_private(os.path.join(state_dir, l2_session.OPEN_MARKER)) is not None
    estop, faults = False, []
    if raw is not None:
        try:
            data = json.loads(raw)
            estop, faults = data['estop'], data['faults']
            ok = (type(estop) is bool and isinstance(faults, list) and _codes_ok(faults) and raw == _latch_bytes(estop, faults))
        except (ValueError, KeyError, TypeError, RecursionError):
            ok = False
        if not ok:
            raise _bad('the latch file is malformed; that needs its own owner decision')
    if not (estop or faults or marker):
        raise _bad('nothing is latched')
    return Latched(raw, estop, faults, marker)


def _codes_ok(faults: List[Any]) -> bool:
    return all(isinstance(c, str) and _CODE.fullmatch(c) for c in faults) and faults == sorted(set(faults))


def _check_document(doc: Dict[str, Any]) -> None:
    if doc.get('type') != DOC_TYPE or set(doc) != _FIELDS:
        raise _bad('not a recovery document, or unknown or missing fields')
    for key, pattern in (('recovery_id', l2_session._ID), ('kernel_boot_id', l2_session._UUID),
                         ('physical_check', l2_session._ID)):
        if not isinstance(doc[key], str) or not pattern.fullmatch(doc[key]):
            raise _bad('malformed ' + key)
    if doc['physical_check'].lower().startswith(('synthetic', 'null', 'none', 'todo')):
        raise _bad('the physical check has no record')
    if type(doc['expires_boottime_ms']) is not int or not 0 < doc['expires_boottime_ms'] < 1 << 53:
        raise _bad('malformed expires_boottime_ms')
    if not isinstance(doc['reason'], str) or not 1 <= len(doc['reason'].strip()) <= len(doc['reason']) <= 200 \
            or not doc['reason'].isprintable():
        raise _bad('malformed reason')
    if type(doc['estop']) is not bool or type(doc['open_marker']) is not bool or not isinstance(doc['faults'], list) \
            or not _codes_ok(doc['faults']):
        raise _bad('malformed latched state')
    if doc['latch_sha256'] is not None and (not isinstance(doc['latch_sha256'], str)
                                            or not l2_session._SHA256.fullmatch(doc['latch_sha256'])):
        raise _bad('malformed latch_sha256')


def _check_live(doc: Dict[str, Any]) -> None:
    if doc['kernel_boot_id'] != l2_session.kernel_boot_id():
        raise _bad('signed for another machine or another boot')
    if l2_session.boottime_ms() >= doc['expires_boottime_ms']:
        raise _bad('expired')


def _sync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _record_use(path: str, raw: bytes) -> None:
    """Durable before anything is retired. It holds the signed document itself, as the audit record."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        raise _bad('already used') from None
    with os.fdopen(fd, 'wb') as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fd)
    _sync_dir(os.path.dirname(path))


def _archive(state_dir: str, name: str, digest: str) -> None:
    target = os.path.join(state_dir, 'l2-recovered-%s-%s' % (digest, name))
    if os.path.lexists(target):
        raise _bad('an archive of this recovery already exists')
    os.rename(os.path.join(state_dir, name), target)
    _sync_dir(state_dir)


def recover(doc_path: str, state_dir: str = l2_session.STATE_DIR, *, owner_key_path: str = l2_session.OWNER_KEY_PATH,
            _key_owner_uid: int = 0, _pinned_state_dir: str = l2_session.STATE_DIR) -> str:
    """Retire exactly the state the owner signed for. Returns the document digest, which names the archived evidence."""
    if state_dir != _pinned_state_dir:
        raise _bad('the state directory must be ' + _pinned_state_dir)
    require_private_dir(state_dir)
    raw, doc = l2_session.read_signed_document(doc_path, doc_path + '.minisig', owner_key_path, _key_owner_uid)
    _check_document(doc)
    digest = hashlib.sha256(raw).hexdigest()
    lock = InstanceLock(os.path.join(state_dir, STATE_LOCK))
    lock.acquire()                                               # refuses while a daemon runs, and keeps one from starting
    try:
        _check_live(doc)
        used = os.path.join(state_dir, 'l2-recovery-used-' + digest)
        if os.path.lexists(used):
            raise _bad('already used')
        now = read_state(state_dir)
        if (now.sha256, now.estop, now.faults, now.open_marker) != (
                doc['latch_sha256'], doc['estop'], doc['faults'], doc['open_marker']):
            raise _bad('the latched state is not the one the owner signed for')
        _record_use(used, raw)
        if now.latch is not None:
            _archive(state_dir, LATCH, digest)
        if now.open_marker:
            _archive(state_dir, l2_session.OPEN_MARKER, digest)  # last: until here the next session is refused
    finally:
        lock.release()
    return digest


def draft(state_dir: str, recovery_id: str, minutes: int, physical_check: str, reason: str) -> Dict[str, Any]:
    now = read_state(state_dir)
    doc = {'type': DOC_TYPE, 'recovery_id': recovery_id, 'kernel_boot_id': l2_session.kernel_boot_id(),
           'expires_boottime_ms': l2_session.boottime_ms() + minutes * 60000, 'latch_sha256': now.sha256, 'estop': now.estop,
           'faults': now.faults, 'open_marker': now.open_marker, 'physical_check': physical_check, 'reason': reason}
    _check_document(doc)
    return doc


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    d = sub.add_parser('draft', help='print an UNSIGNED document for the current state, for the owner to review and sign elsewhere')
    d.add_argument('--recovery-id', required=True)
    d.add_argument('--minutes', type=int, required=True)
    d.add_argument('--physical-check', required=True, help='private record ID of the investigation')
    d.add_argument('--reason', required=True)
    sub.add_parser('apply', help='retire the state named in a signed document').add_argument('document')
    a = p.parse_args()
    try:
        if a.command == 'draft':
            print(json.dumps(draft(l2_session.STATE_DIR, a.recovery_id, a.minutes, a.physical_check, a.reason),
                             sort_keys=True, separators=(',', ':')))
        else:
            print('recovered; evidence archived under ' + recover(a.document))
            print('This starts nothing. The next session needs its own authorization.')
    except (BackendError, ExclusivityError, ValueError) as exc:
        raise SystemExit(str(exc))
    except OSError as exc:
        raise SystemExit('L2 recovery failed (%s). Assume the state is still latched.' % type(exc).__name__)


if __name__ == '__main__':
    main()
