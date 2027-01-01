"""Physical L2 telemetry-only startup: owner authorization, attestation and device claim (P32, E4.4, E4.6, ADR-0012).

THIS MODULE AUTHORIZES NOTHING BY ITSELF. A session exists only if the owner signed a document for this boot of this machine,
this adapter (by SHA-256) and this device node, with the key pinned in a root-owned file that no repository step installs. The
signature says the owner recorded each ADR-0012 L2 entry condition; software cannot check that those records are true.

* Signatures: the vetted minisign verifier already used for releases (ADR-0007). No cryptography here.
* Binding to the kernel boot id needs no wall clock and makes the document useless on another machine or after a reboot.
* Single use: it is consumed on disk after the device is claimed and before the adapter runs. Every restart needs a new one.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from board.backend import BackendError, check_private_ancestors, open_regular, read_private_plugin
from board.contract import L2_ATTEST, ProtocolError, decode_frame
from board.exclusivity import acquire_device
from board.l2_startup import require_private_dir
from board.process_backend import ProcessBackend
from security.release_verify import VerifyError, parse_public_key, verify_minisign

OWNER_KEY_PATH = '/etc/jarvis/l2-owner.pub'
#: Single use and safety latches live here. Pinned, so choosing another directory can neither reuse a document nor drop a latch.
STATE_DIR = '/var/lib/jarvis-board-l2'
#: The Debian package's path. Never looked up through PATH: whoever starts the daemon could put an always-succeeding one first.
MINISIGN = '/usr/bin/minisign'
#: Present from just before the adapter runs until its final zero and close are confirmed. If it survives, nothing proved zero.
OPEN_MARKER = 'l2-open'
#: ``BoardCore._persist`` writes here first. A leftover means a latch may have been lost on its way to disk.
UNSAVED_LATCH = 'latched.tmp'
#: Present from before a recovery retires anything until all of it is confirmed on disk.
RECOVERY_PENDING = 'l2-recovery-pending'
#: Any of these refuses a session before the device is opened. The preflight reports the same list.
STARTUP_BLOCKERS = ((OPEN_MARKER, 'the previous session did not end with a confirmed zero'),
                    (UNSAVED_LATCH, 'an earlier latch was not completely saved'),
                    (RECOVERY_PENDING, 'a recovery was not confirmed complete'))
KERNEL_BOOT_ID = '/proc/sys/kernel/random/boot_id'
DOC_TYPE = 'jarvis-l2-session'
#: The owner names a private record for each of these. ADR-0012 L2 entry conditions plus the packet's A5 entry row.
ENTRY_CONDITIONS = ('battery_triage_go', 'battery_protection_plan', 'vendor_containment', 'security_or_isolation',
                    'device_exclusivity', 'estop_key_plan', 'session_protocol', 'owner_session_approval')
_FIELDS = {'type', 'level', 'mode', 'telemetry_only', 'session_id', 'kernel_boot_id', 'expires_boottime_ms', 'device_path',
           'adapter_sha256', 'io_deadline_ms', 'init_deadline_ms', 'entry_conditions'}
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
_UUID = re.compile(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
_SHA256 = re.compile(r'[0-9a-f]{64}')
#: Software sanity ceilings: how long the daemon may ever wait. They are not reviewed hardware deadlines; the signed values are.
MAX_IO_DEADLINE_MS = 1000
MAX_INIT_DEADLINE_MS = 10000
_VERIFIED = object()


def boottime_ms() -> int:
    return int(time.clock_gettime(time.CLOCK_BOOTTIME) * 1000)          # counts suspend, unlike CLOCK_MONOTONIC


def boottime_s() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def kernel_boot_id() -> str:
    with open(KERNEL_BOOT_ID, encoding='ascii') as fh:
        return fh.read().strip()


def _bad(what: str) -> BackendError:
    return BackendError('E_AUTH: L2 authorization refused: ' + what)


def _read_owner_key(path: str, owner_uid: int) -> str:
    """The pinned key must be out of the daemon user's reach, or the daemon user could authorize itself."""
    if os.path.realpath(path) != path:
        raise _bad('owner key path must not traverse symlinks')
    check_private_ancestors(path, owners=(0, owner_uid))
    fd = open_regular(path)
    with os.fdopen(fd, 'rb') as fh:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != owner_uid or st.st_mode & 0o022 or st.st_nlink != 1:
            raise _bad('owner key file is not trusted')
        return fh.read(4096).decode('ascii')


def _trusted_verifier() -> str:
    try:
        st = os.lstat(MINISIGN)
        check_private_ancestors(MINISIGN, owners=(0,))
    except (OSError, BackendError):
        raise _bad('the signature verifier is missing or not in a trusted location') from None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        raise _bad('the signature verifier is not trusted')
    if not os.access(MINISIGN, os.X_OK):
        raise _bad('the signature verifier is not executable')
    return MINISIGN


def _read_small(path: str) -> bytes:
    """Regular files only: opening a device can act on it, and opening a FIFO can hang."""
    with os.fdopen(open_regular(path), 'rb') as fh:
        return fh.read(4097)


def check_unblocked(state_dir: str) -> None:
    for name, why in STARTUP_BLOCKERS:
        if os.path.lexists(os.path.join(state_dir, name)):
            raise _bad(why)


def read_signed_document(doc_path: str, sig_path: str, owner_key_path: str, key_owner_uid: int) -> Tuple[bytes, bytes, Dict[str, Any]]:
    """The exact document and signature bytes and the decoded document, only if the pinned owner key signed them. Its meaning is the caller's to check."""
    try:
        kid, pub = parse_public_key(_read_owner_key(owner_key_path, key_owner_uid))
        raw, sig = _read_small(doc_path), _read_small(sig_path)
        verify_minisign(raw, sig.decode('utf-8'), {kid: pub}, verifier=_trusted_verifier())
        return raw, sig, decode_frame(raw)
    except VerifyError as exc:
        raise _bad(str(exc)) from None
    except ProtocolError as exc:
        raise _bad('document: ' + exc.message) from None
    except (OSError, UnicodeDecodeError):
        raise _bad('owner key, document or signature is unreadable') from None


def _check_document(doc: Dict[str, Any]) -> None:
    if set(doc) != _FIELDS:
        raise _bad('unknown or missing fields')
    if doc['type'] != DOC_TYPE or doc['level'] != 'L2' or doc['mode'] != 'BENCH' or doc['telemetry_only'] is not True:
        raise _bad('only an L2, BENCH, telemetry-only session can be authorized')
    for key, pattern in (('session_id', _ID), ('kernel_boot_id', _UUID), ('adapter_sha256', _SHA256)):
        if not isinstance(doc[key], str) or not pattern.fullmatch(doc[key]):
            raise _bad('malformed ' + key)
    path = doc['device_path']
    if not isinstance(path, str) or not os.path.isabs(path) or os.path.normpath(path) != path:
        raise _bad('malformed device_path')
    for key, ceiling in (('io_deadline_ms', MAX_IO_DEADLINE_MS), ('init_deadline_ms', MAX_INIT_DEADLINE_MS)):
        if type(doc[key]) is not int or not 1 <= doc[key] <= ceiling:
            raise _bad('malformed ' + key)
    if type(doc['expires_boottime_ms']) is not int or not 0 < doc['expires_boottime_ms'] < 1 << 53:
        raise _bad('malformed expires_boottime_ms')
    records = doc['entry_conditions']
    if not isinstance(records, dict) or set(records) != set(ENTRY_CONDITIONS):
        raise _bad('every entry condition must be recorded, and nothing else')
    for name, ref in records.items():
        if not isinstance(ref, str) or not _ID.fullmatch(ref) or ref.lower().startswith(('synthetic', 'null', 'none', 'todo')):
            raise _bad('entry condition lacks a record: ' + name)


class _DeviceClaim:
    """Exclusive device open plus single-use consumption. Same ``acquire``/``release`` shape as ``InstanceLock``."""

    def __init__(self, session: 'L2Session'):
        self._session = session
        self._fd: Optional[int] = None

    def acquire(self) -> None:
        self._session.check_live()
        check_unblocked(self._session.state_dir)                  # the state lock is held: no live session owns the marker
        fd = acquire_device(self._session.device_path)
        try:
            self._session._consume()
        except BaseException:
            os.close(fd)
            raise
        self._fd = self._session._device_fd = fd

    def release(self) -> None:
        fd, self._fd, self._session._device_fd = self._fd, None, None
        if fd is not None:
            os.close(fd)


@dataclass
class L2Session:
    """One verified session. Only ``load`` can build it."""
    doc: Dict[str, Any]
    digest: str
    adapter_source: bytes
    state_dir: str
    _proof: object = None
    _device_fd: Optional[int] = None

    def __post_init__(self):
        if self._proof is not _VERIFIED:
            raise _bad('a session can only come from a verified authorization')

    @classmethod
    def load(cls, doc_path: str, sig_path: str, adapter_path: str, state_dir: str, *,
             owner_key_path: str = OWNER_KEY_PATH, _key_owner_uid: int = 0,
             _pinned_state_dir: str = STATE_DIR) -> 'L2Session':
        """Signature first, then the document, then the adapter bytes. Opens no device and runs no adapter code."""
        if state_dir != _pinned_state_dir:
            raise _bad('the state directory must be ' + _pinned_state_dir)
        raw, _sig, doc = read_signed_document(doc_path, sig_path, owner_key_path, _key_owner_uid)
        _check_document(doc)
        source = read_private_plugin(adapter_path)
        if hashlib.sha256(source).hexdigest() != doc['adapter_sha256']:
            raise _bad('adapter is not the reviewed one')
        session = cls(doc, hashlib.sha256(raw).hexdigest(), source, state_dir, _VERIFIED)
        session.check_live()
        return session

    # ------------------------------------------------------------------ validity
    @property
    def device_path(self) -> str:
        return self.doc['device_path']

    def remaining_ms(self) -> int:
        return max(0, self.doc['expires_boottime_ms'] - boottime_ms())

    def read_permitted(self) -> bool:
        """A read may start only if its whole deadline fits before expiry. Cutting one short would kill the adapter, and with
        it the confirmed zero that a normal end of session needs."""
        return self.remaining_ms() >= self.doc['io_deadline_ms']

    def check_live(self) -> None:
        if kernel_boot_id() != self.doc['kernel_boot_id']:
            raise _bad('signed for another machine or another boot')
        if self.remaining_ms() <= 0:
            raise _bad('expired')

    def clock(self) -> float:
        """The core's clock in an L2 session: counts suspend, so a sample taken before it is never reported as fresh."""
        return boottime_s()

    def _path(self, name: str) -> str:
        return os.path.join(self.state_dir, name)

    def _consume(self) -> None:
        self._record('l2-used-' + self.digest, 'already used; a restart needs a new authorization')

    def _record(self, name: str, exists: str) -> None:
        """Durably create an empty record file, or refuse."""
        try:
            fd = os.open(self._path(name),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except FileExistsError:
            raise _bad(exists) from None
        except OSError:
            raise _bad('use could not be recorded') from None
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        self._sync_dir()

    def _sync_dir(self) -> None:
        dir_fd = os.open(self.state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def mark_closed(self) -> None:
        """Only after the final zero AND close were confirmed."""
        os.unlink(self._path(OPEN_MARKER))
        self._sync_dir()

    # ------------------------------------------------------------------ startup contract used by BoardServer/BoardCore
    def check_claimable(self) -> None:
        require_private_dir(self.state_dir)
        self.check_live()

    def device_claim(self) -> _DeviceClaim:
        return _DeviceClaim(self)

    def create_backend(self) -> ProcessBackend:
        if self._device_fd is None:
            raise BackendError('E_STATE: the device must be claimed before the adapter runs')
        self._record(OPEN_MARKER, 'the previous session did not end with a confirmed zero')
        return ProcessBackend(self.adapter_source, self._device_fd, io_deadline_ms=self.doc['io_deadline_ms'],
                              init_deadline_ms=self.doc['init_deadline_ms'],
                              expires_s=self.doc['expires_boottime_ms'] / 1000.0)

    def attestation(self) -> Dict[str, Any]:
        return {'kind': L2_ATTEST, 'session_id': self.doc['session_id'], 'authorization_sha256': self.digest,
                'adapter_sha256': self.doc['adapter_sha256'], 'expires_in_ms': self.remaining_ms()}


def main() -> None:
    """``python -m board.l2_session``: print an UNSIGNED document for this boot, for the owner to review and sign elsewhere."""
    p = argparse.ArgumentParser(description=main.__doc__)
    p.add_argument('--session-id', required=True)
    p.add_argument('--adapter', required=True)
    p.add_argument('--device', required=True)
    p.add_argument('--minutes', type=int, required=True, help='session time limit from the approved protocol')
    p.add_argument('--io-deadline-ms', type=int, required=True)
    p.add_argument('--init-deadline-ms', type=int, required=True)
    p.add_argument('--record', action='append', default=[], metavar='CONDITION=RECORD_ID',
                   help='one per entry condition: ' + ', '.join(ENTRY_CONDITIONS))
    a = p.parse_args()
    try:
        doc = {'type': DOC_TYPE, 'level': 'L2', 'mode': 'BENCH', 'telemetry_only': True, 'session_id': a.session_id,
               'kernel_boot_id': kernel_boot_id(), 'expires_boottime_ms': boottime_ms() + a.minutes * 60000,
               'device_path': a.device, 'adapter_sha256': hashlib.sha256(read_private_plugin(a.adapter)).hexdigest(),
               'io_deadline_ms': a.io_deadline_ms, 'init_deadline_ms': a.init_deadline_ms,
               'entry_conditions': dict(r.partition('=')[::2] for r in a.record)}
        _check_document(doc)
    except BackendError as exc:
        raise SystemExit(str(exc))
    print(json.dumps(doc, sort_keys=True, separators=(',', ':')))


if __name__ == '__main__':
    main()
