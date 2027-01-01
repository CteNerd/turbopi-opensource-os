"""Offline, owner-signed recovery of a latched L2 state (#165 option B). L1 only: using it on the robot needs its own approval.

An E-stop, a fault, or a session that did not end with a confirmed zero refuses every later L2 session. The owner investigates,
then signs a document naming exactly what was found. This retires that state and nothing else: it opens no device, runs no
adapter, starts no session and has no socket operation (P32 is unchanged). It is not evidence that the robot is safe.

The document also names the session history, so a signature for one incident can never clear a later one that looks the same.

Order: take the daemon's state lock, compare, recheck expiry, record the use, mark the recovery as pending, archive the latch,
then any incompletely saved latch, then the open-session marker, and only then drop the pending mark. Each step is
durable before the next, so an interruption leaves a state that still refuses a session and needs a new document.
"""
import argparse
import hashlib
import json
import os
import re
import stat
from typing import Any, Dict, List, Optional

from board import l2_session
from board.backend import BackendError, open_regular
from board.exclusivity import ExclusivityError, InstanceLock
from board.l2_startup import require_private_dir

DOC_TYPE = 'jarvis-l2-recovery'
LATCH = 'latched'
STATE_LOCK = '.jarvis-board.lock'                                # the lock BoardServer holds for its whole life
_FIELDS = {'type', 'recovery_id', 'kernel_boot_id', 'expires_boottime_ms', 'history_sha256', 'latch_sha256', 'estop', 'faults',
           'unsaved_latch', 'open_marker', 'recovery_pending', 'physical_check', 'reason'}
_STATE_FIELDS = ('history_sha256', 'latch_sha256', 'estop', 'faults', 'unsaved_latch', 'open_marker', 'recovery_pending')
#: One record per session start and per recovery, never removed: together they identify the incident.
_HISTORY = ('l2-used-', 'l2-recovery-used-')
_CODE = re.compile(r'[A-Z0-9_]{1,32}')
MAX_LATCH = 4096


def _bad(what: str) -> BackendError:
    return BackendError('E_AUTH: L2 recovery refused: ' + what)


def _latch_bytes(estop: bool, faults: List[str]) -> bytes:
    """Exactly what ``BoardCore._persist`` writes. Any other content is malformed and is never recovered here."""
    return json.dumps({'estop': estop, 'faults': faults}).encode()


def _open_private(path: str) -> int:
    """Pinned and type-checked before its content is opened, then checked to be ours alone."""
    try:
        fd = open_regular(path)
    except FileNotFoundError:
        raise
    except OSError:
        raise _bad('a state file is unreadable') from None
    st = os.fstat(fd)
    if st.st_uid != os.geteuid() or st.st_mode & 0o077 or st.st_nlink != 1:
        os.close(fd)
        raise _bad('a state file is not a private regular file')
    return fd


def _read_private(path: str) -> Optional[bytes]:
    try:
        fd = _open_private(path)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as fh:
        raw = fh.read(MAX_LATCH + 1)
    if len(raw) > MAX_LATCH:                                     # far beyond anything the daemon writes; never sign for a prefix
        raise _bad('a state file is too large')
    return raw


def _flag(state_dir: str, name: str) -> bool:
    """A record that means something only by existing. Anything but the empty file the software creates is refused."""
    raw = _read_private(os.path.join(state_dir, name))
    if raw:
        raise _bad(name + ' has unexpected content; that needs its own owner decision')
    return raw is not None


def _decode(raw: bytes) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(raw)
        if type(data['estop']) is bool and isinstance(data['faults'], list) and _codes_ok(data['faults']) \
                and raw == _latch_bytes(data['estop'], data['faults']):
            return data
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    return None


def read_state(state_dir: str) -> Dict[str, Any]:
    """Everything that refuses the next session, in the form the owner signs. Call it with the state lock held."""
    raw = _read_private(os.path.join(state_dir, LATCH))
    unsaved = _read_private(os.path.join(state_dir, l2_session.UNSAVED_LATCH))
    marker, pending = _flag(state_dir, l2_session.OPEN_MARKER), _flag(state_dir, l2_session.RECOVERY_PENDING)
    latch = {'estop': False, 'faults': []} if raw is None else _decode(raw)
    if latch is None:
        raise _bad('the latch file is malformed; that needs its own owner decision')
    if not (latch['estop'] or latch['faults'] or marker or pending or unsaved is not None):
        raise _bad('nothing is latched')
    history = sorted(n for n in os.listdir(state_dir) if n.startswith(_HISTORY))
    return {'history_sha256': hashlib.sha256('\n'.join(history).encode()).hexdigest(),
            'latch_sha256': None if raw is None else hashlib.sha256(raw).hexdigest(), **latch,
            # A cut-off save is normal after a crash, so it is recoverable, but the owner sees and signs for what it held.
            'unsaved_latch': None if unsaved is None else {'sha256': hashlib.sha256(unsaved).hexdigest(), 'content': _decode(unsaved)},
            'open_marker': marker, 'recovery_pending': pending}


def _codes_ok(faults: List[Any]) -> bool:
    return all(isinstance(c, str) and _CODE.fullmatch(c) for c in faults) and faults == sorted(set(faults))


def _canonical(state: Dict[str, Any]) -> str:
    return json.dumps(state, sort_keys=True)                     # as text, so 1 never equals true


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


def _record_use(path: str, raw: bytes, sig: bytes) -> None:
    """Durable before anything is retired. The signed document and its signature, so the audit record can be verified later."""
    for name, content in ((path, raw), (path + '.minisig', sig)):
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except FileExistsError:
            raise _bad('already used') from None
        with os.fdopen(fd, 'wb') as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fd)
    _sync_dir(os.path.dirname(path))


def _mark_pending(state_dir: str, exists: bool) -> None:
    """Durably present before anything is retired. A mark left by an interrupted recovery is reused, never opened for writing."""
    path = os.path.join(state_dir, l2_session.RECOVERY_PENDING)
    try:
        fd = _open_private(path) if exists else os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except (FileExistsError, FileNotFoundError):
        raise _bad('the pending mark changed during recovery') from None
    try:
        if os.fstat(fd).st_size:
            raise _bad('the pending mark changed during recovery')
        os.fsync(fd)
    finally:
        os.close(fd)
    _sync_dir(state_dir)


def _finish(state_dir: str) -> None:
    """Confirm everything on disk while the mark still refuses sessions, then remove the mark as the very last act. So a reported
    failure always leaves the mark in place, and nothing ever has to be put back."""
    _sync_dir(state_dir)
    os.unlink(os.path.join(state_dir, l2_session.RECOVERY_PENDING))
    try:
        _sync_dir(state_dir)
    except OSError:
        pass                                                     # a power loss may bring the mark back: refusing again is safe


def _archive(state_dir: str, name: str, digest: str, sha256: str) -> None:
    target = os.path.join(state_dir, 'l2-recovered-%s-%s' % (digest, name))
    if os.path.lexists(target):
        raise _bad('an archive of this recovery already exists')
    source = os.path.join(state_dir, name)
    with os.fdopen(_open_private(source), 'rb') as fh:
        if hashlib.sha256(fh.read(MAX_LATCH + 1)).hexdigest() != sha256:
            raise _bad('a state file changed during recovery')
        os.fsync(fh.fileno())                                    # an interrupted save may never have reached the disk
    os.rename(source, target)
    _sync_dir(state_dir)


def recover(doc_path: str, state_dir: str = l2_session.STATE_DIR, *, owner_key_path: str = l2_session.OWNER_KEY_PATH,
            _key_owner_uid: int = 0, _pinned_state_dir: str = l2_session.STATE_DIR) -> str:
    """Retire exactly the state the owner signed for. Returns the document digest, which names the archived evidence."""
    if state_dir != _pinned_state_dir:
        raise _bad('the state directory must be ' + _pinned_state_dir)
    require_private_dir(state_dir)
    raw, sig, doc = l2_session.read_signed_document(doc_path, doc_path + '.minisig', owner_key_path, _key_owner_uid)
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
        if _canonical({k: doc[k] for k in _STATE_FIELDS}) != _canonical(now):
            raise _bad('the latched state is not the one the owner signed for')
        _check_live(doc)                                         # again: reading the state can take time, and this is the first write
        _record_use(used, raw, sig)
        _mark_pending(state_dir, now['recovery_pending'])                                 # from here to the end this alone refuses the next session
        if now['latch_sha256'] is not None:
            _archive(state_dir, LATCH, digest, now['latch_sha256'])
        if now['unsaved_latch'] is not None:
            _archive(state_dir, l2_session.UNSAVED_LATCH, digest, now['unsaved_latch']['sha256'])
        if now['open_marker']:
            _archive(state_dir, l2_session.OPEN_MARKER, digest, hashlib.sha256(b'').hexdigest())
        _finish(state_dir)
    finally:
        lock.release()
    return digest


def draft(state_dir: str, recovery_id: str, minutes: int, physical_check: str, reason: str) -> Dict[str, Any]:
    """Takes the lock too: a running session has an open marker that is not a failure."""
    require_private_dir(state_dir)
    lock = InstanceLock(os.path.join(state_dir, STATE_LOCK))
    lock.acquire()
    try:
        now = read_state(state_dir)
    finally:
        lock.release()
    doc = {'type': DOC_TYPE, 'recovery_id': recovery_id, 'kernel_boot_id': l2_session.kernel_boot_id(),
           'expires_boottime_ms': l2_session.boottime_ms() + minutes * 60000, 'physical_check': physical_check,
           'reason': reason, **now}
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
