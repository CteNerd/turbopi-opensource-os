"""S1-4 (#93): concurrent HTTP and WebSocket control stress test, plus regressions.

Parallel HTTP clients (arm, E-stop, E-stop reset, state reads) and WebSocket
clients (drive, stop, heartbeat, session takeover) run against the real API
handler and the real WebSocket handler for at least 10 s, with a scheduled
battery CRITICAL injected near the end. Invariants are checked on the ordered
HAL effect log and on every state snapshot:
- E-stop always wins; no drive is applied after E-stop or disarm;
- no arm while a battery fault is latched; no torn state reads.

Logic verification only (ADR-0005): simulated HAL, synthetic battery values.
"""

import asyncio
import json
import os
import random
import signal
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import main as api_main  # noqa: E402
from main import APIHandler, build_ws_handler, install_stop_on_exit, stop_on_exit  # noqa: E402
from config import startup_config, validate  # noqa: E402
from control.battery import BatteryMonitor, BatteryThresholds  # noqa: E402
from control.test_support_concurrency import (  # noqa: E402
    MarkedArbiter,
    RecordingMotorHAL,
    check_log,
    check_snapshot,
)
from control.websocket_control import ControlWebSocketBridge  # noqa: E402

STRESS_SECONDS = 10.0
INJECT_CRITICAL_AT = 7.5


class TimedSource:
    """Synthetic telemetry on the real monotonic clock; CRITICAL from ``inject_at``."""

    def __init__(self, inject_at_s, period_ms=100):
        self.t0 = time.monotonic()
        self.inject_ms = int((self.t0 + inject_at_s) * 1000)
        self.period = period_ms
        self._next = int(self.t0 * 1000) - 400
        self._k = 0
        self._lock = threading.Lock()

    def poll(self, now_ms):
        out = []
        with self._lock:
            while self._next <= now_ms:
                self._k += 1
                mv = 900 if self._next >= self.inject_ms else 3600
                out.append((self._next, mv + (self._k % 3) - 1))
                self._next += self.period
        return out


class TestConcurrentControlStress(unittest.TestCase):
    def test_parallel_http_and_websocket_clients(self):
        from websockets.server import serve
        from websockets.sync.client import connect

        cfg = validate({})
        hal = RecordingMotorHAL()
        thr = BatteryThresholds.from_config(cfg)
        arbiter = MarkedArbiter(motor_hal=hal, config=cfg,
                                battery_monitor=BatteryMonitor(thr), battery_source=TimedSource(INJECT_CRITICAL_AT))
        bridge = ControlWebSocketBridge(arbiter)
        ui_port = startup_config()['UI_PORT']
        origin = f'http://localhost:{ui_port}'

        patcher = patch.object(APIHandler, '_control_arbiter', arbiter)
        patcher.start()
        self.addCleanup(patcher.stop)
        http_server = ThreadingHTTPServer(('localhost', 0), APIHandler)
        http_server.daemon_threads = True
        http_thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        http_thread.start()
        base = f'http://localhost:{http_server.server_address[1]}'

        loop_ready = threading.Event()
        ws_state = {}

        def ws_main():
            async def runner():
                stop = asyncio.Event()
                ws_state['stop'] = stop
                ws_state['loop'] = asyncio.get_running_loop()
                async with serve(build_ws_handler(bridge, ui_port, allow_unauthenticated=True), 'localhost', 0) as server:
                    ws_state['port'] = server.sockets[0].getsockname()[1]
                    loop_ready.set()
                    while not stop.is_set():
                        arbiter.check_safety()  # the production safety loop cadence
                        await asyncio.sleep(0.05)
            asyncio.run(runner())

        ws_thread = threading.Thread(target=ws_main)
        ws_thread.start()
        self.assertTrue(loop_ready.wait(10))
        ws_url = f"ws://localhost:{ws_state['port']}/ws/control"

        deadline = time.monotonic() + STRESS_SECONDS
        errors, snapshots = [], []
        counts = {'estop': 0, 'arm_ok': 0, 'drive_ok': 0, 'stale': 0, 'takeover': 0,
                  'disarm': 0, 'clear_attempt': 0}
        count_lock = threading.Lock()

        def bump(key):
            with count_lock:
                counts[key] += 1

        def post(path):
            req = urllib.request.Request(base + path, data=b'{}', method='POST',
                                         headers={'Origin': origin, 'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read() or b'{}')
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read() or b'{}')

        def guard(fn):
            def run():
                try:
                    fn()
                except Exception as exc:  # surfaced after join
                    errors.append(f'{fn.__name__}: {exc!r}')
            return run

        def http_arm():
            while time.monotonic() < deadline:
                status, _ = post('/control/arm')
                if status == 200:
                    bump('arm_ok')
                time.sleep(0.02)

        def http_estop():
            rng = random.Random(1)
            while time.monotonic() < deadline:
                time.sleep(rng.uniform(0.2, 0.5))
                post('/control/estop')
                bump('estop')
                time.sleep(rng.uniform(0.02, 0.1))
                post('/control/estop/reset')

        def http_disarm_and_clear():
            # CR-04: disarm and battery-fault clear race with arm, drive, the safety
            # loop's battery polling and state reads.
            rng = random.Random(4)
            while time.monotonic() < deadline:
                time.sleep(rng.uniform(0.1, 0.4))
                post('/control/disarm')
                bump('disarm')
                post('/control/battery/clear')
                bump('clear_attempt')

        def http_state_reader():
            while time.monotonic() < deadline:
                with urllib.request.urlopen(base + '/control/state', timeout=5) as resp:
                    snap = json.loads(resp.read())
                check_snapshot(snap)
                snapshots.append(snap['control_state'])

        def ws_driver():
            rng = random.Random(2)
            while time.monotonic() < deadline:
                try:
                    with connect(ws_url, origin=origin, open_timeout=5) as ws:
                        end = time.monotonic() + rng.uniform(1.0, 3.0)
                        while time.monotonic() < min(end, deadline):
                            if rng.random() < 0.1:
                                ws.send(json.dumps({'type': 'stop'}))
                            elif rng.random() < 0.1:
                                ws.send(json.dumps({'type': 'drive', 'linear': 0.3, 'angular': 0.0,
                                                    'arm_epoch': arbiter.current_epoch() - 1}))
                                if json.loads(ws.recv(timeout=5)).get('code') == 'E_SESSION':
                                    bump('stale')
                                continue
                            else:
                                ws.send(json.dumps({'type': 'drive', 'linear': rng.uniform(-0.4, 0.4),
                                                    'angular': rng.uniform(-1.0, 1.0)}))
                            if json.loads(ws.recv(timeout=5)).get('status') == 'ok':
                                bump('drive_ok')
                            time.sleep(0.01)
                except OSError:
                    time.sleep(0.05)  # taken over or closed: reconnect

        def ws_takeover():
            rng = random.Random(3)
            while time.monotonic() < deadline:
                time.sleep(rng.uniform(0.8, 1.6))
                with connect(ws_url, origin=origin, open_timeout=5) as ws:
                    bump('takeover')
                    ws.send(json.dumps({'type': 'heartbeat'}))
                    ws.recv(timeout=5)

        workers = [threading.Thread(target=guard(f)) for f in
                   (http_arm, http_estop, http_disarm_and_clear, http_state_reader, http_state_reader,
                    ws_driver, ws_takeover)]
        try:
            for w in workers:
                w.start()
            for w in workers:
                w.join(STRESS_SECONDS + 30)
        finally:
            ws_state['loop'].call_soon_threadsafe(ws_state['stop'].set)
            ws_thread.join(10)
            http_server.shutdown()
            http_server.server_close()
            http_thread.join(5)

        self.assertEqual(errors, [])
        check_log(hal.log)
        # Every scenario was actually exercised.
        for key in ('estop', 'arm_ok', 'drive_ok', 'stale', 'takeover', 'disarm', 'clear_attempt'):
            self.assertGreater(counts[key], 0, (key, counts))
        self.assertGreater(len(hal.nonzero_outputs()), 0)
        self.assertGreater(len(snapshots), 50)
        # The injected CRITICAL latched a fault; nothing armed or moved afterwards.
        self.assertIn(('battery_latched',), hal.log)
        after = hal.log[hal.log.index(('battery_latched',)):]
        self.assertNotIn(('arm',), after)
        self.assertNotIn(('battery_clear',), after)  # CRITICAL persists: a clear never succeeds
        self.assertEqual([e for e in after if e[0] == 'out' and (e[1] or e[2])], [])
        final = arbiter.get_state()
        self.assertFalse(final.armed)
        self.assertIn(final.control_state, ('FAULT', 'ESTOP'))


class TestStopOnExit(unittest.TestCase):
    def make(self):
        cfg = validate({})
        hal = RecordingMotorHAL()
        arbiter = MarkedArbiter(motor_hal=hal, config=cfg)
        arbiter.arm()
        arbiter.apply_drive(0.2, 0.0)
        return arbiter, hal

    def test_stop_on_exit_issues_zero_and_disarms(self):
        arbiter, hal = self.make()
        stop_on_exit(arbiter)
        self.assertFalse(arbiter.get_state().armed)
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))
        # Terminal: a request still being served after the hook cannot re-arm or move.
        self.assertEqual(arbiter.arm()['code'], 'E_SHUTDOWN')
        self.assertEqual(arbiter.apply_drive(0.2, 0.0)['code'], 'E_SHUTDOWN')
        self.assertEqual(arbiter.get_state().control_state, 'SHUTDOWN')

    def test_hooks_registered_for_exit_and_signals(self):
        arbiter, hal = self.make()
        registered, handlers = [], {}
        with patch('atexit.register', side_effect=lambda fn, *a: registered.append((fn, a))), \
                patch('signal.signal', side_effect=lambda sig, h: handlers.__setitem__(sig, h)):
            install_stop_on_exit(arbiter)
        self.assertEqual(registered, [(stop_on_exit, (arbiter,))])
        self.assertIn(signal.SIGTERM, handlers)
        self.assertIn(signal.SIGINT, handlers)
        with self.assertRaises(SystemExit):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
        self.assertFalse(arbiter.get_state().armed)
        self.assertEqual(hal.applied_outputs[-1], (0.0, 0.0))

    def test_main_installs_the_hook(self):
        import inspect
        self.assertIn('install_stop_on_exit(arbiter)', inspect.getsource(api_main.main))


if __name__ == '__main__':
    unittest.main()
