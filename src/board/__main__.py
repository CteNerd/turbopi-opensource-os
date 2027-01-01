"""Run jarvis-board: ``python -m board --socket DIR/control.sock --state-dir DIR``. SIMULATED by default.

The only non-simulated start is an L2 telemetry-only session (``--l2-*``), which is refused without an authorization the owner
signed for this boot, device and adapter. Having this option is not permission to use it (ADR-0012).
"""
import argparse
import os
import pwd
import signal
import threading
import time

from board import exclusivity
from board.backend import BackendError
from board.client import load_grant_key
from board.core import BoardCore
from board.l2_session import STATE_DIR, L2Session
from board.server import BoardServer
from config import validate


def run_l2(args) -> None:
    try:
        session = L2Session.load(args.l2_authorization, args.l2_authorization + '.minisig', args.l2_adapter, args.state_dir)
        server = BoardServer(BoardCore(clock=time.monotonic, l2_session=session, state_dir=args.state_dir), args.socket)
        done = stop_event()                 # before boot: a signal during boot must still zero and close
        server.boot()
    except (BackendError, exclusivity.ExclusivityError, OSError, ValueError) as exc:
        raise SystemExit(f'jarvis-board refuses to start: {exc}')
    try:
        while not done.wait(min(1000, session.remaining_ms()) / 1000.0) and session.remaining_ms() > 0:
            pass                            # the authorized time limit ends the session, attended or not
    finally:
        server.shutdown()                   # zero and close whatever ended the wait


def stop_event() -> threading.Event:
    done = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: done.set())
    return done


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket', required=True)
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--grant-key-file', help='shared HMAC key (hex, owner-only file); random per run if omitted')
    parser.add_argument('--allow-user', action='append', default=[],
                        help='additional OS user allowed to connect (E4.4); the daemon user is always allowed')
    parser.add_argument('--socket-mode', default='0600', choices=['0600', '0660'])
    parser.add_argument('--telemetry-only', action='store_true', help='P32 SIM-only zero-output policy; restart to exit')
    parser.add_argument('--l2-authorization', help='owner-signed session document; the signature is FILE.minisig')
    parser.add_argument('--l2-adapter', help='absolute path of the reviewed private adapter')
    args = parser.parse_args()
    if args.l2_authorization or args.l2_adapter:
        if (not args.l2_authorization or not args.l2_adapter or args.grant_key_file or args.allow_user
                or args.telemetry_only or args.socket_mode != '0600'):
            parser.error('an L2 session needs both --l2 options and excludes every other policy option')
        run_l2(args)
        return
    if os.path.realpath(args.state_dir) == os.path.realpath(STATE_DIR):
        parser.error('a simulated daemon must not touch the L2 state directory')   # it would rewrite latch evidence
    key = load_grant_key(args.grant_key_file) if args.grant_key_file else None
    core = BoardCore(clock=time.monotonic, config=validate({"JARVIS_SIM_TELEMETRY_ONLY": "true"} if args.telemetry_only else {}), state_dir=args.state_dir, grant_key=key)
    allowed = {os.geteuid()}
    for name in args.allow_user:
        try:
            allowed.add(pwd.getpwnam(name).pw_uid)
        except KeyError:
            raise SystemExit(f'unknown user {name!r}')
    server = BoardServer(core, args.socket, allowed_uids=allowed, socket_mode=int(args.socket_mode, 8))
    try:
        server.boot()                   # claim before boot; no socket on failed initialization
    except exclusivity.ExclusivityError as exc:
        raise SystemExit(f'jarvis-board refuses to start: {exc}')   # EX: a second instance or an unsafe directory
    stop_event().wait()
    server.shutdown()   # zero output first, then close sockets and join threads


if __name__ == '__main__':
    main()
