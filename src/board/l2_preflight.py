"""Read-only readiness report for an L2 session: ``python -m board.l2_preflight --adapter FILE --device NODE``.

It never opens the device, never runs adapter code and changes nothing. PASS means that one software precondition holds now.
OWNER means software cannot decide. No result here authorizes a session, and running it on the robot needs its own approval.
"""
import argparse
import ast
import hashlib
import json
import os
import stat
from typing import Callable, List, Optional, Tuple

from board import l2_session
from board.backend import PLUGIN_ENTRY, BackendError, read_private_plugin
from board.core import checked_latches
from board.l2_session import L2Session
from board.l2_startup import require_private_dir
from security.release_verify import VerifyError, parse_public_key

TTY_DRIVERS = '/proc/tty/drivers'
Result = Tuple[str, str, str]                                    # name, PASS / FAIL / OWNER, detail


class _Owner(Exception):
    """Software cannot decide this one."""


def check_adapter(path: str) -> str:
    """Location, permissions and entry point, from the source text alone."""
    source = read_private_plugin(path)
    try:
        compile(source, '<private adapter>', 'exec')             # as the real start does; compiling executes nothing
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise ValueError('the adapter is not valid Python') from None
    entries = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == PLUGIN_ENTRY]
    if len(entries) != 1:
        raise ValueError('the adapter must define one top-level %s(device_fd)' % PLUGIN_ENTRY)
    if entries[0].decorator_list or any(isinstance(n, ast.Name) and n.id == PLUGIN_ENTRY and not isinstance(n.ctx, ast.Load)
                                        for n in ast.walk(tree)):
        raise _Owner('%s is decorated or reassigned, so its real signature cannot be read from the source' % PLUGIN_ENTRY)
    a = entries[0].args
    positional = len(a.posonlyargs) + len(a.args)
    if positional - len(a.defaults) > 1 or (positional < 1 and a.vararg is None) or any(d is None for d in a.kw_defaults):
        raise ValueError('%s must accept exactly the device descriptor' % PLUGIN_ENTRY)
    return 'sha256 ' + hashlib.sha256(source).hexdigest()


def check_state(state_dir: str) -> str:
    require_private_dir(state_dir)
    if os.path.lexists(os.path.join(state_dir, l2_session.OPEN_MARKER)):
        raise ValueError('an earlier session did not end with a confirmed zero (#165)')
    try:
        latched = checked_latches(json.loads(l2_session._read_small(os.path.join(state_dir, 'latched')).decode('utf-8')))
    except FileNotFoundError:
        return 'private, nothing latched'
    except (KeyError, TypeError, ValueError):
        raise ValueError('the latch file is malformed (#165)') from None
    if latched['estop'] or latched['faults']:
        raise ValueError('an E-stop or fault is latched (#165)')
    return 'private, nothing latched'


def _is_tty(rdev: int) -> bool:
    """From the kernel's driver table, because asking the node itself would mean opening it."""
    try:
        with open(TTY_DRIVERS, encoding='ascii') as fh:
            rows = [line.split() for line in fh]
    except OSError:
        raise _Owner('whether this is a serial device could not be determined') from None
    for row in rows:
        if len(row) >= 4 and row[-3] == str(os.major(rdev)):
            first, _, last = row[-2].partition('-')
            if int(first) <= os.minor(rdev) <= int(last or first):
                return True
    return False


def check_device(path: str) -> str:
    """Metadata only. Opening a serial node can itself have side effects."""
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise ValueError('an absolute, normalized device path is required')
    st = os.lstat(path)
    if not stat.S_ISCHR(st.st_mode):
        raise ValueError('not a character device (symlinks are refused)')
    if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise ValueError('must belong to the daemon user with mode 0600')
    if not _is_tty(st.st_rdev):
        raise ValueError('not a serial (tty) device')
    return 'serial device, daemon user only'


def check_holders(path: str) -> str:
    """Can only prove the bad case. Other users' processes may be unreadable, or missing from /proc altogether (hidepid, PID
    namespaces), so seeing no holder is never reported as PASS."""
    node = os.lstat(path)
    if not stat.S_ISCHR(node.st_mode):
        raise ValueError('not a character device')
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            for fd in os.listdir('/proc/%s/fd' % pid):
                try:
                    st = os.stat('/proc/%s/fd/%s' % (pid, fd))
                except FileNotFoundError:
                    continue
                if stat.S_ISCHR(st.st_mode) and st.st_rdev == node.st_rdev:
                    raise ValueError('another process holds the device')
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            continue                                             # not ours to read, or it ended
    raise _Owner('no holder is visible, but this user cannot see every process')


def check_owner_key(path: str, owner_uid: int) -> str:
    parse_public_key(l2_session._read_owner_key(path, owner_uid))
    return 'trusted and well formed'


def check_authorization(doc: str, adapter: str, device: str, state_dir: str, **kw) -> str:
    session = L2Session.load(doc, doc + '.minisig', adapter, state_dir, **kw)
    if session.device_path != device:
        raise ValueError('signed for a different device node than the one checked here')
    if os.path.lexists(session._path('l2-used-' + session.digest)):
        raise ValueError('already used')
    if session.remaining_ms() < session.doc['init_deadline_ms'] + 2 * session.doc['io_deadline_ms']:
        raise ValueError('too little time left to start: adapter start, first zero and first read must fit')
    return 'valid, %d s left, sha256 %s' % (session.remaining_ms() // 1000, session.digest)


def report(adapter: str, device: str, authorization: Optional[str] = None, *, state_dir: str = l2_session.STATE_DIR,
           owner_key_path: str = l2_session.OWNER_KEY_PATH, _key_owner_uid: int = 0) -> List[Result]:
    checks: List[Tuple[str, Callable[[], str]]] = [
        ('signature verifier', l2_session._trusted_verifier),
        ('owner key', lambda: check_owner_key(owner_key_path, _key_owner_uid)),
        ('state directory', lambda: check_state(state_dir)),
        ('adapter', lambda: check_adapter(adapter)),
        ('device node', lambda: check_device(device)),
        ('device holders', lambda: check_holders(device))]
    if authorization:
        checks.append(('authorization', lambda: check_authorization(
            authorization, adapter, device, state_dir, owner_key_path=owner_key_path, _key_owner_uid=_key_owner_uid,
            _pinned_state_dir=state_dir)))
    out: List[Result] = []
    for name, check in checks:
        try:
            out.append((name, 'PASS', check()))
        except _Owner as exc:
            out.append((name, 'OWNER', str(exc)))
        except (BackendError, VerifyError, ValueError) as exc:
            out.append((name, 'FAIL', str(exc)))
        except OSError as exc:
            out.append((name, 'FAIL', 'unavailable (%s)' % type(exc).__name__))
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--adapter', required=True)
    p.add_argument('--device', required=True)
    p.add_argument('--authorization', help='signed session document to check as well; this does not use it up')
    a = p.parse_args()
    results = report(a.adapter, a.device, a.authorization)
    for name, status, detail in results:
        print('%-5s %s: %s' % (status, name, detail))
    print('This report authorizes nothing.')
    raise SystemExit(1 if any(status == 'FAIL' for _n, status, _d in results) else 0)


if __name__ == '__main__':
    main()
