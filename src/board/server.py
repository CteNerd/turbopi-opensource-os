"""Unix-socket daemon for the simulated ``jarvis-board`` (S1-6). L1 simulation only.

One control queue is processed in arrival order by a single worker. ``estop`` bypasses the queue on a
priority path: it is handled on the reader thread as soon as it is decoded, so output is zero before any
queued command is examined, even when the queue is full (interface 3.2). Leaving ARMED flushes queued
motion commands, and an E-stop also voids queued ``arm``/``clear_estop``/``clear_fault`` requests, so
recovery needs fresh operator actions after the stop. Both are answered ``E_SESSION``.

Safety processing never waits on a client: every connection has a bounded output queue drained by its own
writer thread, and a consumer that cannot keep up is disconnected. Shutdown zeroes output first.

The socket lives in a caller-supplied directory (tests use a temp dir). No device node is opened and no
network socket is created.
"""
import collections
import json
import os
import queue
import socket
import stat
import threading
from typing import Any, Dict, List, Optional, Tuple

from board.contract import MAX_FRAME_BYTES, ProtocolError, check_request, decode_frame
from board.core import BoardCore
from board.l2_startup import require_private_dir
from board import exclusivity

MOTION_OPS = ('drive', 'hold', 'head', 'stop')
ESTOP_VOIDED_OPS = MOTION_OPS + ('arm', 'clear_estop', 'clear_fault')
RESULT_OPS = ('hello', 'get_state', 'arm')
OUTBOX_LIMIT = 64
SEND_TIMEOUT_S = 1.0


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


class ControlQueue:
    """Bounded FIFO whose flush is atomic with admission (no drain-and-reinsert window)."""

    def __init__(self, maxsize: int, gate: Optional[threading.Event] = None):
        self.maxsize = maxsize
        self.gate = gate                     # when set, nothing is handed out (test hook)
        self._items: 'collections.deque' = collections.deque()
        self._cv = threading.Condition()

    def put_nowait(self, item) -> None:
        with self._cv:
            if len(self._items) >= self.maxsize:
                raise queue.Full
            self._items.append(item)
            self._cv.notify()

    def get(self, timeout: float):
        with self._cv:
            if not self._items or (self.gate is not None and self.gate.is_set()):
                self._cv.wait(timeout)
            if not self._items or (self.gate is not None and self.gate.is_set()):
                raise queue.Empty
            return self._items.popleft()

    def remove_if(self, pred) -> List[Any]:
        with self._cv:
            removed = [i for i in self._items if pred(i)]
            if removed:
                self._items = collections.deque(i for i in self._items if not pred(i))
            return removed

    def qsize(self) -> int:
        with self._cv:
            return len(self._items)


class _Conn:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.sid: Optional[str] = None
        self.dlock = threading.RLock()       # session binding is atomic with disconnect cleanup
        self.alive = True
        self.last_telemetry_ms = 0
        self.outbox: 'queue.Queue' = queue.Queue(maxsize=OUTBOX_LIMIT)
        self.writer: Optional[threading.Thread] = None

    def send(self, obj: Dict[str, Any]) -> None:
        """Never blocks: a consumer that fills its outbox is disconnected."""
        if not self.alive:
            return
        try:
            self.outbox.put_nowait((json.dumps(obj, separators=(',', ':')) + '\n').encode())
        except queue.Full:
            self.kill()

    def kill(self) -> None:
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)   # unblocks the reader and the writer
        except OSError:
            pass

    def write_loop(self) -> None:
        while True:
            try:
                data = self.outbox.get(timeout=0.1)
            except queue.Empty:
                if not self.alive:
                    return
                continue
            try:
                self.sock.settimeout(SEND_TIMEOUT_S)
                self.sock.sendall(data)
            except OSError:
                self.kill()
                return


class BoardServer:
    def __init__(self, core: BoardCore, socket_path: str, queue_size: int = 64, loop_period_ms: int = 20,
                 run_loop: bool = True, allowed_uids: Optional[set] = None, socket_mode: int = 0o600):
        self.core = core
        self.path = socket_path
        self.allowed_uids = {os.geteuid()} if allowed_uids is None else set(allowed_uids)   # E4.4: who may connect
        self.socket_mode = socket_mode
        self.rejected_peers = 0
        self._instance = exclusivity.InstanceLock(socket_path + '.lock')
        # ADR-0004: ownership is bound to the STATE as well as the endpoint, so a second daemon on a different socket
        # path but the same state directory is refused before it reads or writes that state.
        self._state_lock = exclusivity.InstanceLock(os.path.join(core.state_dir, '.jarvis-board.lock')) if core.state_dir else None
        self._device_lock = None
        if core.fake_l2_startup is not None:
            if self.allowed_uids != {os.geteuid()} or self.socket_mode != 0o600:
                raise ValueError('E_CONFIG: synthetic L2 socket must be owner-only')
            require_private_dir(core.state_dir)
            require_private_dir(os.path.dirname(socket_path))
            self._device_lock = core.fake_l2_startup.device_claim()
        self.paused = threading.Event()          # test hook: hold the worker so the queue can fill
        self.queue = ControlQueue(queue_size, gate=self.paused)
        self.loop_period_s = loop_period_ms / 1000.0
        self.run_loop = run_loop
        self._stop = threading.Event()
        self._conns: Dict[int, _Conn] = {}
        self._threads: List[threading.Thread] = []
        self._listener: Optional[socket.socket] = None
        self._lifecycle_lock = threading.RLock()
        self._backend_owned = False
        self._callbacks_attached = False
        self._socket_identity = None

    # ------------------------------------------------------------------ lifecycle
    def _attach_callbacks(self) -> None:
        if not self._callbacks_attached:
            self.core.on_flush = self._flush_motion
            self.core.on_void = self._void_queued
            self.core.listeners.append(self._on_event)
            self._callbacks_attached = True

    def _detach_callbacks(self) -> None:
        if self._callbacks_attached:
            if self.core.on_flush == self._flush_motion:
                self.core.on_flush = None
            if self.core.on_void == self._void_queued:
                self.core.on_void = None
            self.core.listeners.remove(self._on_event)
            self._callbacks_attached = False

    def boot(self) -> None:
        """Claim socket, state and applicable fixture-device locks before initialization."""
        with self._lifecycle_lock:
            if self._listener is not None or (self.core.has_backend and self.core.started):
                raise RuntimeError('E_STATE: board already initialized')
            self.claim()                     # failed claim must not enter cleanup
            self._backend_owned = self.core.has_backend and self.core.fake_l2_startup is None
            try:
                if self._device_lock is not None:
                    self.core._initialize_fake_l2_backend()
                    self._backend_owned = True
                self._attach_callbacks()
                self.core.start()
                self._start_owned()
            except BaseException as original:
                self._cleanup_after_failure(original)
                raise

    def start(self) -> None:
        """Expose an already initialized SIM core. A backend requires boot()."""
        with self._lifecycle_lock:
            if self.core.has_backend or not self.core.started or self._listener is not None:
                raise RuntimeError('E_STATE: backend requires exclusive boot; SIM must be initialized')
            self.claim()
            try:
                self._attach_callbacks()
                self._start_owned()
            except BaseException as original:
                self._cleanup_after_failure(original)
                raise

    def _remember_bound_socket(self) -> None:
        st = os.lstat(self.path)
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.geteuid():
            raise exclusivity.ExclusivityError('bound endpoint identity unavailable')
        self._socket_identity = (st.st_dev, st.st_ino)

    def _remove_owned_socket(self) -> None:
        if self._socket_identity is None:
            return
        try:
            st = os.lstat(self.path)
            if (st.st_dev, st.st_ino) == self._socket_identity and stat.S_ISSOCK(st.st_mode):
                os.unlink(self.path)
        except FileNotFoundError:
            pass
        finally:
            self._socket_identity = None

    def _start_owned(self) -> None:
        if (self._instance._fd is None or not self.core.started
                or (self.core.has_backend and not self._backend_owned)):
            raise RuntimeError('E_STATE: exclusive initialized owner required')
        exclusivity.remove_stale_socket(self.path)
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        exclusivity.bind_unix_socket(self._listener, self.path, self.socket_mode,
                                     on_bound=self._remember_bound_socket)
        self._listener.listen(8)
        self._listener.settimeout(0.1)
        targets = [self._accept_loop, self._worker]
        if self.run_loop:
            targets.append(self._control_loop)
        for target in targets:
            self._spawn(target)

    def claim(self) -> None:
        """Directory check and instance lock; idempotent before teardown."""
        with self._lifecycle_lock:
            if self._stop.is_set():
                raise RuntimeError('E_STATE: server has been stopped')
            if self._instance._fd is None:
                exclusivity.check_socket_dir(self.path)
                if self._device_lock is not None:
                    require_private_dir(self.core.state_dir)
                    require_private_dir(os.path.dirname(self.path))
                    require_private_dir(self.core.fake_l2_startup.device_lock_dir)
                self._instance.acquire()
                if self._state_lock is not None:
                    try:
                        self._state_lock.acquire()
                    except BaseException:
                        self._instance.release()
                        raise
                if self._device_lock is not None:
                    try:
                        self._device_lock.acquire()
                    except BaseException:
                        self._release_locks()
                        raise

    def _release_locks(self) -> None:
        try:
            if self._device_lock is not None:
                self._device_lock.release()
        finally:
            try:
                self._instance.release()
            finally:
                if self._state_lock is not None:
                    self._state_lock.release()

    def _spawn(self, target, *args) -> threading.Thread:
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.start()
        self._threads.append(thread)
        return thread

    def shutdown(self) -> None:
        """Zero first if initialized and owned; no effect on a refused claimant."""
        with self._lifecycle_lock:
            if self._instance._fd is None:
                return
            if not self.core.started or (self.core.has_backend and not self._backend_owned):
                self._teardown()
                return
            try:
                result = self.core.shutdown()
                if not result['ok']:
                    raise RuntimeError('E_FAULT: shutdown safety confirmation failed')
            except BaseException as original:
                self._cleanup_after_failure(original)
                raise
            if self.core.has_backend:
                self._teardown()
            else:
                self.stop()  # Preserve existing SIM teardown call contract.

    def stop(self) -> None:
        with self._lifecycle_lock:
            if self._instance._fd is None:
                return
            if self._backend_owned:
                self.shutdown()
            else:
                self._teardown()

    def _cleanup_after_failure(self, original: BaseException) -> None:
        try:
            self._teardown()
        except BaseException as cleanup:
            original.add_note(f'additional board cleanup failure: {type(cleanup).__name__}')

    def _teardown(self) -> None:
        """Attempt every cleanup, including lock release, even if unlink/close fails."""
        if self._instance._fd is None:
            return
        failures = []
        def attempt(action):
            try:
                action()
            except BaseException as exc:
                failures.append(exc)
        self._stop.set()
        self.paused.clear()
        for conn in list(self._conns.values()):
            attempt(conn.kill)
        if self._listener is not None:
            attempt(self._listener.close)
        for thread in self._threads:
            attempt(lambda thread=thread: thread.join(timeout=2))
        self._listener = None
        attempt(self._remove_owned_socket)
        if self._backend_owned:
            self._backend_owned = False      # close exactly once, including if close raises
            attempt(self.core.close_backend)
        attempt(self._detach_callbacks)
        attempt(self._release_locks)
        if failures:
            for extra in failures[1:]:
                failures[0].add_note(f'additional board cleanup failure: {type(extra).__name__}')
            raise failures[0]

    # ------------------------------------------------------------------ loops
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                sock, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            if not exclusivity.peer_allowed(sock, self.allowed_uids):
                self.rejected_peers += 1          # not an allow-listed user, or credentials unavailable: fail closed
                try:
                    sock.close()
                except OSError:
                    pass
                continue
            conn = _Conn(sock)
            self._conns[id(conn)] = conn
            conn.writer = self._spawn(conn.write_loop)
            self._spawn(self._reader, conn)

    def _reader(self, conn: _Conn) -> None:
        buf = b''
        try:
            while not self._stop.is_set() and conn.alive:
                try:
                    chunk = conn.sock.recv(4096)
                except socket.timeout:
                    continue                      # the writer's send timeout shares this socket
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
        with conn.dlock:                          # atomic with session binding in _process
            conn.alive = False
            sid, conn.sid = conn.sid, None
        self._conns.pop(id(conn), None)
        if sid:
            self.core.session_closed(sid)         # a dead client ends its session: zero output, DISARMED
        # let the writer flush a final error response, then close
        if conn.writer is not None:
            conn.writer.join(timeout=0.3)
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
            self._process(conn, obj, self.core.estop_epoch, self.core.now_ms(), before_ack=self._void_queued)
            return True
        try:
            self.queue.put_nowait((conn, obj, self.core.estop_epoch, self.core.now_ms()))
        except queue.Full:
            conn.send(error_response(_seq_of(obj), 'E_LIMIT', 'control queue full'))
        return True

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                conn, obj, epoch, received = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            self._process(conn, obj, epoch, received)

    def _process(self, conn: _Conn, obj: Dict[str, Any], admitted_epoch: int, received_ms: Optional[int] = None,
                 before_ack=None) -> None:
        with conn.dlock:
            if not conn.alive:
                return                              # a dropped connection never creates or keeps a session
            if obj['op'] == 'hello' and conn.sid:   # a new handshake ends the connection's previous session
                self.core.session_closed(conn.sid)
                conn.sid = None
            seq = _seq_of(obj)
            if obj['op'] != 'hello' and obj.get('sid') != conn.sid:   # a SID is usable only on its own connection
                conn.send(error_response(seq, 'E_SESSION', 'sid is not bound to this connection'))
                return
            out = self.core.handle(obj, admitted_epoch=admitted_epoch, received_ms=received_ms)
            if out.get('ok') and before_ack:
                before_ack()                        # accepted E-stop voids the queue before its ACK is visible
            if out.get('ok'):
                if obj['op'] == 'hello':
                    conn.sid = out['sid']
                resp: Dict[str, Any] = {'v': 1, 'seq': seq, 'ok': True}
                if obj['op'] in RESULT_OPS:
                    resp['result'] = out['result']
            else:
                resp = error_response(seq, out['error'], out.get('message', ''))
        conn.send(resp)

    def _answer_removed(self, removed, message: str) -> None:
        for conn, obj, *_rest in removed:
            conn.send(error_response(_seq_of(obj), 'E_SESSION', message))

    def _flush_motion(self) -> None:
        """Called by the core when ARMED is left: queued motion commands can never resume motion."""
        self._answer_removed(self.queue.remove_if(lambda i: i[1]['op'] in MOTION_OPS), 'flushed: arm epoch ended')

    def _void_queued(self) -> None:
        """An accepted E-stop or a lease loss voids queued arm, clear and motion requests: recovery needs fresh actions."""
        self._answer_removed(self.queue.remove_if(lambda i: i[1]['op'] in ESTOP_VOIDED_OPS), 'voided by E-stop or lease loss')

    def _on_event(self, event: Dict[str, Any]) -> None:
        for conn in list(self._conns.values()):
            session = self.core.sessions.get(conn.sid or '')
            subs = session.get('subs') if session else None
            if not subs:
                continue
            topics = subs[0]
            if 'events' in topics or ('state' in topics and event['event'] == 'state_changed'):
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
                    conn.send(self.core.telemetry_event(now))
