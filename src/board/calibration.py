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
_PROVENANCE = re.compile(r'^(synthetic|bench-evidence:[A-Za-z0-9_.-]{1,64})$')


def _keys(node: Any, allowed: set, path: str, errors: List[str]) -> bool:
    if not isinstance(node, dict):
        errors.append(f'{path}: must be a mapping')
        return False
    for key in node:
        if key not in allowed:
            errors.append(f'{path}.{key}: unknown key')
    return True


def validate_calibration(cal: Any) -> List[str]:
    """Return violations; empty means structurally valid."""
    errors: List[str] = []
    if not _keys(cal, _TOP, 'calibration', errors):
        return errors
    if cal.get('schema') != 1 or isinstance(cal.get('schema'), bool):
        errors.append('calibration.schema: must be 1')
    if not isinstance(cal.get('provenance'), str) or not _PROVENANCE.match(cal['provenance']):
        errors.append('calibration.provenance: must be synthetic or bench-evidence:<id>')
    wheels = cal.get('wheels')
    if _keys(wheels, {'order', 'sign', 'scale', 'faults'}, 'calibration.wheels', errors):
        if wheels.get('order') != WHEELS:
            errors.append('calibration.wheels.order: must be [FL, FR, RL, RR]')
        for key, ok in (('sign', lambda v: v in (1, -1) and not isinstance(v, bool)),
                        ('scale', lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 1)):
            vals = wheels.get(key)
            if not isinstance(vals, list) or len(vals) != 4 or not all(ok(v) for v in vals):
                errors.append(f'calibration.wheels.{key}: must be 4 valid values')
        faults = wheels.get('faults')
        if not isinstance(faults, list):
            errors.append('calibration.wheels.faults: must be a list')
        else:
            for i, fault in enumerate(faults):
                if _keys(fault, {'channel', 'status', 'ref'}, f'calibration.wheels.faults[{i}]', errors):
                    if fault.get('channel') not in (1, 2, 3, 4) or fault.get('status') not in ('open', 'closed'):
                        errors.append(f'calibration.wheels.faults[{i}]: channel 1..4 and status open|closed required')
    for section, allowed in (('limits', {'duty_cap', 'slew_per_s'}), ('servos', {'pan', 'tilt'}),
                             ('battery', {'thresholds_mv', 'stale_ms'})):
        _keys(cal.get(section), allowed, f'calibration.{section}', errors)
    return errors


def calibration_hash(cal: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(cal, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def open_fault_channels(cal: Dict[str, Any]) -> List[int]:
    return sorted(f['channel'] for f in cal['wheels']['faults'] if f['status'] == 'open')
