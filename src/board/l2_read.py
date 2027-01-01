"""Read-only telemetry recorder for an attested L2 session: ``python -m board.l2_read --socket S --authorization-sha256 H``.

Prints one JSON line per observation and stops with exit code 2 at the first thing that is not exactly an attested, disarmed,
zero-output, fault-free session with fresh samples. It can send only ``hello`` and ``get_state``. Values are raw and
uncalibrated: comparing them with the meter is the owner's step. Stopping the reader does not stop the daemon or cut power.
"""
import argparse
import json
import math
import socket
import time
from typing import Any, Dict, Iterator

from board.contract import L2_ATTEST, MAX_FRAME_BYTES


def boottime_s() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)              # counts suspend


class Abort(Exception):
    """The session is not what was authorized, or can no longer be trusted."""


class _Link:
    def __init__(self, path: str, timeout_s: float):
        self._timeout_s = timeout_s
        self._buf, self._seq = b'', 0
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout_s)
        try:
            self.sock.connect(path)
        except OSError:
            self.sock.close()
            raise Abort('cannot connect to the board daemon') from None

    def request(self, op: str, **fields) -> Dict[str, Any]:
        self._seq += 1
        deadline = time.monotonic() + self._timeout_s
        try:
            self.sock.sendall(json.dumps({'v': 1, 'seq': self._seq, 'op': op, **fields}).encode() + b'\n')
            while b'\n' not in self._buf:
                left = deadline - time.monotonic()
                if left <= 0 or len(self._buf) > MAX_FRAME_BYTES:
                    raise Abort('no valid reply in time')
                self.sock.settimeout(left)
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise Abort('the board daemon closed the session')
                self._buf += chunk
            line, self._buf = self._buf.split(b'\n', 1)
            reply = json.loads(line)
        except (OSError, ValueError):
            raise Abort('link failed') from None
        if not isinstance(reply, dict) or reply.get('seq') != self._seq:
            raise Abort('unexpected reply')
        if reply.get('ok') is not True:
            raise Abort('refused: %s' % (reply.get('error') or {}).get('code'))
        return reply['result']


def check_attestation(hello: Dict[str, Any], authorization_sha256: str) -> None:
    att = hello.get('attestation')
    if (not isinstance(att, dict) or att.get('kind') != L2_ATTEST or att.get('authorization_sha256') != authorization_sha256
            or type(att.get('expires_in_ms')) is not int
            or hello.get('mode') != 'BENCH' or hello.get('backend') != 'vendor-private' or hello.get('role') != 'telemetry'):
        raise Abort('the daemon does not attest the authorized telemetry-only session')


def check_snapshot(snap: Dict[str, Any], boot_id: str, max_age_ms: int) -> None:
    battery = snap['battery']
    if snap['boot_id'] != boot_id or snap['mode'] != 'BENCH' or snap['backend'] != 'vendor-private':
        raise Abort('the session changed identity')
    if snap['estop'] or snap['faults'] or snap['state'] != 'DISARMED':
        raise Abort('board state %s faults %s' % (snap['state'], ','.join(snap['faults']) or 'none'))
    if any(d != 0 for d in snap['duty']):
        raise Abort('NON-ZERO COMMANDED OUTPUT: use the physical cutoff')
    if battery['thresholds_provenance'] != 'null' or battery['state'] != 'UNKNOWN':
        raise Abort('battery values are classified; expected raw observations only')
    if type(battery['mv']) is not int or type(battery['age_ms']) is not int or battery['age_ms'] > max_age_ms:
        raise Abort('battery observation is missing or stale')


def observe(path: str, authorization_sha256: str, *, count: int, period_s: float, max_age_ms: int,
            timeout_s: float = 3.0) -> Iterator[Dict[str, Any]]:
    link = _Link(path, timeout_s)
    try:
        started = boottime_s()
        hello = link.request('hello', client='l2-reader', proto=[1], role='telemetry', attest=L2_ATTEST)
        check_attestation(hello, authorization_sha256)
        # Counted from before the request, less the millisecond lost to rounding, so it is never after the signed expiry.
        ends = started + (hello['attestation']['expires_in_ms'] - 1) / 1000.0
        boot_id = None
        for n in range(count):
            if n:
                time.sleep(period_s)
            asked = boottime_s()
            snap = link.request('get_state', sid=hello['sid'])['snapshot']
            if type(snap['battery']['age_ms']) is int:         # the reply may have been delayed: count the whole round trip
                snap['battery']['age_ms'] += math.ceil((boottime_s() - asked) * 1000)
            boot_id = boot_id or snap['boot_id']
            check_snapshot(snap, boot_id, max_age_ms)
            if boottime_s() >= ends:                            # last, so nothing but handing over the row comes after it
                raise Abort('the authorized session has ended')
            yield {'n': n, 'session_id': hello['attestation']['session_id'], 'mv_raw': snap['battery']['mv'],
                   'age_ms': snap['battery']['age_ms'], 'state': snap['state'], 'duty': snap['duty']}
    except (KeyError, TypeError):
        raise Abort('malformed reply') from None
    finally:
        link.sock.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--socket', required=True)
    p.add_argument('--authorization-sha256', required=True, help='sha256sum of the document the owner signed')
    p.add_argument('--count', type=int, required=True)
    p.add_argument('--period-s', type=float, required=True)
    p.add_argument('--max-age-ms', type=int, required=True, help='from the approved protocol')
    a = p.parse_args()
    try:
        for row in observe(a.socket, a.authorization_sha256, count=a.count, period_s=a.period_s, max_age_ms=a.max_age_ms):
            print(json.dumps(row), flush=True)
    except Abort as exc:
        print(json.dumps({'abort': str(exc)}), flush=True)
        raise SystemExit(2)


if __name__ == '__main__':
    main()
