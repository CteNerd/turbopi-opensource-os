"""Strict validation of the per-unit calibration structure (interface 7.2) for the sim board (S1-6).

Only the *structure* is validated here, with no unit values. The sim backend accepts
``provenance: synthetic``; any real calibration stays private and is never committed.
Wheel faults cannot be bypassed: an ``open`` fault makes non-zero output on that channel ``E_CALIB``.
"""
import hashlib
import json
import re
from typing import Any, Dict, List

WHEELS = ['FL', 'FR', 'RL', 'RR']

#: Synthetic SIM calibration. Every value is labelled synthetic and describes no real unit.
SYNTHETIC_CALIBRATION: Dict[str, Any] = {
    'schema': 1,
    'provenance': 'synthetic',
    'hw_rev': None,
    'wheels': {'order': list(WHEELS), 'sign': [1, 1, 1, 1], 'scale': [1.0, 1.0, 1.0, 1.0], 'faults': []},
    'limits': {'duty_cap': {'BENCH': None, 'NORMAL': None, 'AUTONOMY': None}, 'slew_per_s': None},
    'servos': {'pan': {'id': None, 'min_us': None, 'max_us': None, 'center_us': None},
               'tilt': {'id': None, 'min_us': None, 'max_us': None, 'center_us': None}},
    'battery': {'thresholds_mv': {'warn': None, 'low': None, 'critical': None}, 'stale_ms': None},
}

_TOP = {'schema', 'unit_id', 'provenance', 'hw_rev', 'wheels', 'limits', 'servos', 'battery'}
_REQUIRED_TOP = _TOP - {'unit_id'}
_PROVENANCE = re.compile(r'^(synthetic|bench-evidence:[A-Za-z0-9_.-]{1,64})$')
_MODES = ('BENCH', 'NORMAL', 'AUTONOMY')


def _is_int(v: Any) -> bool:
    return type(v) is int          # bool and float (even 3.0) are not channel numbers


def _is_num(v: Any) -> bool:
    return type(v) in (int, float)


def _shape(node: Any, required: set, optional: set, path: str, errors: List[str]) -> bool:
    """A mapping with exactly the required keys plus any optional ones."""
    if not isinstance(node, dict):
        errors.append(f'{path}: must be a mapping')
        return False
    for key in node:
        if key not in required | optional:
            errors.append(f'{path}.{key}: unknown key')
    for key in sorted(required - set(node)):
        errors.append(f'{path}.{key}: required')
    return True


def _nullable(node: Dict[str, Any], key: str, ok, path: str, errors: List[str], what: str) -> None:
    if key in node and node[key] is not None and not ok(node[key]):
        errors.append(f'{path}.{key}: must be null or {what}')


def validate_calibration(cal: Any) -> List[str]:
    """Return violations; empty means structurally valid. SIM nulls are allowed where the spec allows them."""
    errors: List[str] = []
    if not _shape(cal, _REQUIRED_TOP, {'unit_id'}, 'calibration', errors):
        return errors
    if cal.get('schema') != 1 or isinstance(cal.get('schema'), bool):
        errors.append('calibration.schema: must be 1')
    if not isinstance(cal.get('provenance'), str) or not _PROVENANCE.match(cal['provenance']):
        errors.append('calibration.provenance: must be synthetic or bench-evidence:<id>')
    _nullable(cal, 'hw_rev', lambda v: isinstance(v, str) and len(v) <= 64, 'calibration', errors, 'a short string')
    if 'unit_id' in cal and not isinstance(cal['unit_id'], str):
        errors.append('calibration.unit_id: must be a string')

    wheels = cal.get('wheels')
    if _shape(wheels, {'order', 'sign', 'scale', 'faults'}, set(), 'calibration.wheels', errors):
        if wheels.get('order') != WHEELS:
            errors.append('calibration.wheels.order: must be [FL, FR, RL, RR]')
        for key, ok in (('sign', lambda v: _is_int(v) and v in (1, -1)),
                        ('scale', lambda v: _is_num(v) and 0 < v <= 1)):
            vals = wheels.get(key)
            if not isinstance(vals, list) or len(vals) != 4 or not all(ok(v) for v in vals):
                errors.append(f'calibration.wheels.{key}: must be 4 valid values')
        faults = wheels.get('faults')
        if not isinstance(faults, list):
            errors.append('calibration.wheels.faults: must be a list')
        else:
            for i, fault in enumerate(faults):
                path = f'calibration.wheels.faults[{i}]'
                if _shape(fault, {'channel', 'status'}, {'ref'}, path, errors):
                    if not _is_int(fault.get('channel')) or fault['channel'] not in (1, 2, 3, 4):
                        errors.append(f'{path}.channel: must be the integer 1..4')
                    if fault.get('status') not in ('open', 'closed'):
                        errors.append(f'{path}.status: must be open or closed')
                    if 'ref' in fault and not isinstance(fault['ref'], str):
                        errors.append(f'{path}.ref: must be a string')

    limits = cal.get('limits')
    if _shape(limits, {'duty_cap', 'slew_per_s'}, set(), 'calibration.limits', errors):
        _nullable(limits, 'slew_per_s', lambda v: _is_num(v) and v > 0, 'calibration.limits', errors, 'a positive number')
        cap = limits.get('duty_cap')
        if _shape(cap, set(_MODES), set(), 'calibration.limits.duty_cap', errors):
            for mode in _MODES:
                _nullable(cap, mode, lambda v: _is_num(v) and 0 < v <= 1, 'calibration.limits.duty_cap', errors,
                          'a number in (0, 1]')

    servos = cal.get('servos')
    if _shape(servos, {'pan', 'tilt'}, set(), 'calibration.servos', errors):
        for axis in ('pan', 'tilt'):
            node = servos.get(axis)
            path = f'calibration.servos.{axis}'
            if _shape(node, {'id', 'min_us', 'max_us', 'center_us'}, set(), path, errors):
                for key in ('id', 'min_us', 'max_us', 'center_us'):
                    _nullable(node, key, lambda v: _is_int(v) and v >= 0, path, errors, 'a non-negative integer')
                lo, mid, hi = node.get('min_us'), node.get('center_us'), node.get('max_us')
                if all(_is_int(v) for v in (lo, mid, hi)) and not lo <= mid <= hi:
                    errors.append(f'{path}: min_us <= center_us <= max_us required')

    battery = cal.get('battery')
    if _shape(battery, {'thresholds_mv', 'stale_ms'}, set(), 'calibration.battery', errors):
        _nullable(battery, 'stale_ms', lambda v: _is_int(v) and v > 0, 'calibration.battery', errors, 'a positive integer')
        thr = battery.get('thresholds_mv')
        if _shape(thr, {'warn', 'low', 'critical'}, set(), 'calibration.battery.thresholds_mv', errors):
            for key in ('warn', 'low', 'critical'):
                _nullable(thr, key, lambda v: _is_int(v) and v > 0, 'calibration.battery.thresholds_mv', errors,
                          'a positive integer')
            vals = [thr.get(k) for k in ('critical', 'low', 'warn')]
            if all(_is_int(v) for v in vals) and not vals[0] < vals[1] < vals[2]:
                errors.append('calibration.battery.thresholds_mv: critical < low < warn required')
    return errors


def calibration_hash(cal: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(cal, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def open_fault_channels(cal: Dict[str, Any]) -> List[int]:
    return sorted(f['channel'] for f in cal['wheels']['faults'] if f['status'] == 'open')
