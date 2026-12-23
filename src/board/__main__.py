"""Run the SIMULATED jarvis-board daemon: ``python -m board --socket DIR/control.sock --state-dir DIR``.

L1 simulation only: synthetic configuration, synthetic calibration, no hardware backend exists.
"""
import argparse
import signal
import threading
import time

from board.client import load_grant_key
from board.core import BoardCore
from board.server import BoardServer
from config import validate


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket', required=True)
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--grant-key-file', help='shared HMAC key (hex, owner-only file); random per run if omitted')
    args = parser.parse_args()
    key = load_grant_key(args.grant_key_file) if args.grant_key_file else None
    core = BoardCore(clock=time.monotonic, config=validate({}), state_dir=args.state_dir, grant_key=key)
    core.start()
    server = BoardServer(core, args.socket)
    server.start()
    done = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: done.set())
    done.wait()
    server.shutdown()   # zero output first, then close sockets and join threads


if __name__ == '__main__':
    main()
