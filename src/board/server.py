"""Unix-socket daemon for the simulated ``jarvis-board`` (S1-6). L1 simulation only.

One control queue is processed in arrival order by a single worker. ``estop`` bypasses the queue on a
priority path: it is handled on the reader thread as soon as it is decoded, so output is zero before any
queued command is examined, even when the queue is full (interface 3.2). Leaving ARMED flushes queued
motion commands, which are answered ``E_SESSION`` (epoch fencing, 4.1).

The socket lives in a caller-supplied directory (tests use a temp dir). No device node is opened and no
network socket is created.
"""
import json
import os
import queue
import socket
import threading
from typing import Any, Dict, Optional

from board.contract import MAX_FRAME_BYTES, ProtocolError, check_request, decode_frame
from board.core import BoardCore

MOTION_OPS = ('drive', 'hold', 'head', 'stop')
RESULT_OPS = ('hello', 'get_state', 'arm')


def _seq_of(obj: Any) -> int:
    try:
        seq = obj['seq']
        if isinstance(seq, (int, float)) and not isinstance(seq, bool) and float(seq).is_integer() and seq >= 1:
            return int(seq)
    except (TypeError, KeyError):
        pass
    return 1


def error_response(seq: int, code: str, message: str) -> Dict[str, Any]:
    return {'v': 1, 'seq': seq, 'ok': False, 'error': {'code': code, 'message': message[:200]}}


class _Conn:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.sid: Optional[str] = None
        self.wlock = threading.Lock()
        self.last_telemetry_ms = 0
        self.alive = True

    def send(self, obj: Dict[str, Any]) -> None:
        data = (json.dumps(obj, separators=(',', ':')) + '\n').encode()
        with self.wlock:
            try:
                self.sock.sendall(data)
            except OSError:
                self.alive = False


class BoardServer:
    def __init__(self, core: BoardCore, socket_path: str, queue_size: int = 64, loop_period_ms: int = 20,
                 run_loop: bool = True):
        self.core = core
        self.path = socket_path
        self.queue: 'queue.Queue' = queue.Queue(maxsize=queue_size)
        self.loop_period_s = loop_period_ms / 1000.0
        self.run_loop = run_loop
        self.paused = threading.Event()          # test hook: hold the worker so the queue can fill
        self._stop = threading.Event()
        self._conns: Dict[int, _Conn] = {}
        self._threads = []
        self._listener: Optional[socket.socket] = None
        core.on_flush = self._flush_motion
        core.listeners.append(self._on_event)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if os.path.exists(self.path):
            os.unlink(self.path)
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(self.path)
        os.chmod(self.path, 0o600)
        self._listener.listen(8)
        self._listener.settimeout(0.1)
        targets = [self._accept_loop, self._worker]
        if self.run_loop:
            targets.append(self._control_loop)
        for target in targets:
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        self.paused.clear()
        for conn in list(self._conns.values()):
            try:
                conn.sock.close()
            except OSError:
                pass
        if self._listener:
            self._listener.close()
        for thread in self._threads:
            thread.join(timeout=2)
        if os.path.exists(self.path):
            os.unlink(self.path)

    # ------------------------------------------------------------------ loops
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            conn = _Conn(sock)
            self._conns[id(conn)] = conn
            thread = threading.Thread(target=self._reader, args=(conn,), daemon=True)
            thread.start()
            self._threads.append(thread)

    def _reader(self, conn: _Conn) -> None:
        buf = b''
        try:
            while not self._stop.is_set():
                try:
                    chunk = conn.sock.recv(4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while True:
                    nl = buf.find(b'\n')
                    if nl < 0:
                        if len(buf) > MAX_FRAME_BYTES:
                            conn.send(error_response(1, 'E_PROTO', 'frame exceeds 4 KiB'))
                            return
                        break
                    line, buf = buf[:nl + 1], buf[nl + 1:]
                    if not self._on_frame(conn, line):
                        return
        finally:
            self._drop(conn)

    def _drop(self, conn: _Conn) -> None:
        conn.alive = False
        self._conns.pop(id(conn), None)
        if conn.sid:
            self.core.session_closed(conn.sid)    # a dead client ends its session: zero output, DISARMED
        try:
            conn.sock.close()
        except OSError:
            pass

    def _on_frame(self, conn: _Conn, line: bytes) -> bool:
        """Returns False when the connection must close (framing violation)."""
        try:
            obj = decode_frame(line)
        except ProtocolError as exc:
            conn.send(error_response(1, exc.code, exc.message))
            return False
        try:
            check_request(obj)
        except ProtocolError as exc:
            conn.send(error_response(_seq_of(obj), exc.code, exc.message))
            return True
        if obj['op'] == 'estop':                  # priority path: ahead of the control queue
            self._process(conn, obj)
            return True
        try:
            self.queue.put_nowait((conn, obj))
        except queue.Full:
            conn.send(error_response(_seq_of(obj), 'E_LIMIT', 'control queue full'))
        return True

    def _worker(self) -> None:
        while not self._stop.is_set():
            if self.paused.is_set():
                self._stop.wait(0.01)
                continue
            try:
                conn, obj = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            self._process(conn, obj)

    def _process(self, conn: _Conn, obj: Dict[str, Any]) -> None:
        out = self.core.handle(obj)
        seq = _seq_of(obj)
        if out.get('ok'):
            if obj['op'] == 'hello':
                conn.sid = out['sid']
            resp: Dict[str, Any] = {'v': 1, 'seq': seq, 'ok': True}
            if obj['op'] in RESULT_OPS:
                resp['result'] = out['result']
        else:
            resp = error_response(seq, out['error'], out.get('message', ''))
        conn.send(resp)

    def _flush_motion(self) -> None:
        """Called by the core when ARMED is left: queued motion commands can never resume motion."""
        keep = []
        while True:
            try:
                conn, obj = self.queue.get_nowait()
            except queue.Empty:
                break
            if obj['op'] in MOTION_OPS:
                conn.send(error_response(_seq_of(obj), 'E_SESSION', 'flushed: arm epoch ended'))
            else:
                keep.append((conn, obj))
        for item in keep:
            self.queue.put_nowait(item)

    def _on_event(self, event: Dict[str, Any]) -> None:
        for conn in list(self._conns.values()):
            session = self.core.sessions.get(conn.sid or '')
            subs = session.get('subs') if session else None
            if subs and 'events' in subs[0]:
                conn.send(event)

    def _control_loop(self) -> None:
        while not self._stop.wait(self.loop_period_s):
            self.core.tick()
            now = self.core.now_ms()
            for conn in list(self._conns.values()):
                session = self.core.sessions.get(conn.sid or '')
                subs = session.get('subs') if session else None
                if subs and 'telemetry' in subs[0] and now - conn.last_telemetry_ms >= 1000 // subs[1]:
                    conn.last_telemetry_ms = now
                    with self.core.lock:
                        self.core._eseq += 1
                        eseq = self.core._eseq
                        snap = self.core.snapshot(now)
                    conn.send({'v': 1, 'event': 'telemetry', 'eseq': eseq, 'snapshot': snap})
