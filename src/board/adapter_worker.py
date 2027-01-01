"""Child process that runs ONE private adapter for a telemetry-only session (E4.6, P32). Started only by ``ProcessBackend``.

The request vocabulary is ``zero``, ``read`` and ``close``. There is deliberately no way to express a non-zero duty, a head
angle or an indicator, so a defect in the daemon cannot turn into motion through this process.

The adapter source arrives on stdin (the exact bytes the parent validated and hashed) and the already claimed device arrives
as an inherited descriptor. Adapter exceptions are reported by type name only: their text may hold private details.
"""
import json
import os
import queue
import signal
import socket
import sys
import threading
import time
import types

if __name__ == '__main__':                                      # started by path with -P: nothing is importable by accident
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from board.backend import PLUGIN_ENTRY, ZERO, BoardBackend  # noqa: E402

MAX_MESSAGE = 512


def _reply(sock, ident, **fields) -> None:
    try:
        sock.send(json.dumps({'id': ident, **fields}).encode())
    except OSError:
        pass                                                    # daemon gone: the reader queues that, and _serve then zeroes and closes


def _load(source: bytes, device_fd: int) -> BoardBackend:
    module = types.ModuleType('jarvis_private_backend')
    exec(compile(source, '<private adapter>', 'exec'), module.__dict__)
    backend = getattr(module, PLUGIN_ENTRY)(device_fd)
    if not isinstance(backend, BoardBackend):
        raise TypeError('adapter entry did not return a BoardBackend')
    return backend


def _serve(sock, backend, requests) -> None:
    while True:
        data = requests.get()
        if not data:                                            # the daemon is gone: zero and release, then exit
            try:
                backend.write_duty(ZERO)
            finally:
                backend.close()
            return
        msg = json.loads(data)
        ident, op = msg['id'], msg['op']
        try:
            if op == 'zero':
                backend.write_duty(ZERO)
                _reply(sock, ident, ok=True)
            elif op == 'read':
                mv = backend.read_battery_mv()
                if mv is not None and type(mv) is not int:
                    raise TypeError('battery sample must be an int or None')
                _reply(sock, ident, ok=True, mv=mv)
            elif op == 'close':
                backend.close()
                _reply(sock, ident, ok=True)
                return
            else:
                raise ValueError('unknown op')
        except Exception as exc:
            _reply(sock, ident, ok=False, err=type(exc).__name__)


def main() -> None:
    sock = socket.socket(fileno=int(sys.argv[1]))
    device_fd, expires_s = int(sys.argv[2]), float(sys.argv[4])
    grace_s = 3 * int(sys.argv[3]) / 1000.0                     # one full deadline each: the pending operation, zero, close
    # The daemon owns shutdown order (zero, then close). A group-wide signal must not kill the adapter first.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    requests: 'queue.Queue' = queue.Queue()

    def reader() -> None:
        while True:
            try:
                data = sock.recv(MAX_MESSAGE)
            except OSError:
                data = b''
            requests.put(data)
            if not data:
                time.sleep(grace_s)                             # orphaned and still stuck in the adapter: release the device
                os._exit(4)

    threading.Thread(target=reader, daemon=True).start()
    if time.clock_gettime(time.CLOCK_BOOTTIME) >= expires_s:    # scheduled too late: no adapter code after the authorization
        _reply(sock, 0, ok=False, err='Expired')
        os._exit(3)
    try:
        backend = _load(sys.stdin.buffer.read(), device_fd)
    except BaseException as exc:
        _reply(sock, 0, ok=False, err=type(exc).__name__)
        os._exit(3)
    _reply(sock, 0, ok=True)
    _serve(sock, backend, requests)
    os._exit(0)                                                 # never wait for threads the adapter left behind


if __name__ == '__main__':
    main()
