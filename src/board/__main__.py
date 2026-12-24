"""Run the SIMULATED jarvis-board daemon: ``python -m board --socket DIR/control.sock --state-dir DIR``.

L1 simulation only: synthetic configuration, synthetic calibration, no hardware backend exists.
"""
import argparse
import os
import pwd
import signal
import threading
import time

from board import exclusivity
from board.client import load_grant_key
from board.core import BoardCore
from board.server import BoardServer
from config import validate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket', required=True)
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--grant-key-file', help='shared HMAC key (hex, owner-only file); random per run if omitted')
    parser.add_argument('--allow-user', action='append', default=[],
                        help='additional OS user allowed to connect (E4.4); the daemon user is always allowed')
    parser.add_argument('--socket-mode', default='0600', choices=['0600', '0660'])
    parser.add_argument('--telemetry-only', action='store_true', help='P32 SIM-only zero-output policy; restart to exit')
    args = parser.parse_args()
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
        server.claim()                  # a second instance stops here, before it reads or writes any shared state
        core.start()
        server.start()
    except exclusivity.ExclusivityError as exc:
        raise SystemExit(f'jarvis-board refuses to start: {exc}')   # EX: a second instance or an unsafe directory
    done = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: done.set())
    done.wait()
    server.shutdown()   # zero output first, then close sockets and join threads


if __name__ == '__main__':
    main()
