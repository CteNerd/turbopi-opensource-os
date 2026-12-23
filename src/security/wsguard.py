"""Per-connection WebSocket message guard (ADR-0006 section 8): size, schema, ranges, replay, rate."""
import json
import math
import time
from typing import Optional, Tuple

MAX_BYTES = 4096
DRIVE_MIN_INTERVAL_S = 0.02            # 50 Hz
_FIELDS = {
    'heartbeat': {'type', 'seq'},
    'stop': {'type', 'seq'},
    'drive': {'type', 'seq', 'linear', 'lateral', 'angular', 'arm_epoch'},
    'head': {'type', 'seq', 'pan_deg', 'tilt_deg', 'center'},
}


def _num(v, limit) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) <= limit


class MessageGuard:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.last_seq = 0
        self._last_drive = -1.0
        self.dropped = 0
        self.rejected = 0

    def check(self, text) -> Tuple[Optional[dict], Optional[dict]]:
        """-> (message to forward, None) or (None, reply). ``stop`` and ``heartbeat`` are never rate-limited."""
        if isinstance(text, bytes) or not isinstance(text, str) or len(text.encode()) > MAX_BYTES:
            return None, self._reject('message_too_large_or_binary')
        try:
            msg = json.loads(text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
        except ValueError:
            return None, self._reject('invalid_json')
        if not isinstance(msg, dict) or msg.get('type') not in _FIELDS:
            return None, self._reject('unknown_type')
        kind = msg['type']
        if set(msg) - _FIELDS[kind]:
            return None, self._reject('unknown_field')
        seq = msg.get('seq')
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
            return None, self._reject('seq_required')
        if seq <= self.last_seq:
            return None, self._reject('replayed_seq')
        if kind == 'drive' and not (_num(msg.get('linear', 0.0), 10) and _num(msg.get('angular', 0.0), 10)
                                    and _num(msg.get('lateral', 0.0), 10)):
            return None, self._reject('invalid_drive_values')
        if kind == 'drive' and 'arm_epoch' in msg and (not isinstance(msg['arm_epoch'], int) or isinstance(msg['arm_epoch'], bool)):
            return None, self._reject('invalid_arm_epoch')
        if kind == 'head' and not (_num(msg.get('pan_deg', 0.0), 180) and _num(msg.get('tilt_deg', 0.0), 180)
                                   and isinstance(msg.get('center', False), bool)):
            return None, self._reject('invalid_head_values')
        self.last_seq = seq                      # only a fully valid message advances seq
        if kind == 'drive':
            now = self._clock()
            if now - self._last_drive < DRIVE_MIN_INTERVAL_S:
                self.dropped += 1
                return None, {'status': 'dropped', 'reason': 'rate_limit', 'dropped': self.dropped}
            self._last_drive = now
        return msg, None

    def _reject(self, reason: str) -> dict:
        self.rejected += 1
        return {'status': 'error', 'message': reason}
