"""Validation of raw key/value pairs into a typed, immutable RuntimeConfig (S1-2).

Fail-closed rules (interface 7.1):
- unknown, removed, mistyped and out-of-range keys are rejected;
- contradictions are rejected (see ``_contradictions``);
- a missing or ``null`` safety-critical key refuses every hardware backend and
  hardware mode; only ``SIM`` substitutes a labelled synthetic default.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Dict, Iterable, List, Mapping, Optional

from config.envfile import Violation
from config.evidence import parse_evidence_ids
from config.schema import (
    BATTERY_STALE_MAX_MS,
    COMPILED_CEILINGS,
    DEADMAN_TIMEOUT_MAX_MS,
    ENV_ONLY_IGNORED,
    EVIDENCE_REQUIRED_MODES,
    HARDWARE_MODES,
    LEASE_MAX_MS,
    MANAGED_PREFIXES,
    REMOVED_KEYS,
    SAFETY_KEYS,
    SCHEMA,
    SECRET_KEYS,
    KeySpec,
)

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_PROVENANCE_RE = re.compile(r"^(synthetic|bench-evidence:[A-Za-z0-9._-]+)$")
_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}
_MISSING = object()


class ConfigError(Exception):
    """Configuration rejected (``E_CONFIG``). Carries every violation found."""

    code = "E_CONFIG"

    def __init__(self, violations: Iterable[Violation], source: str = ""):
        self.violations: List[Violation] = list(violations)
        self.source = source
        lines = "\n  ".join(str(v) for v in self.violations)
        super().__init__(f"E_CONFIG: configuration rejected ({source or 'unknown source'}):\n  {lines}")


@dataclass(frozen=True)
class RuntimeConfig:
    """Validated configuration. Read keys with ``cfg[key]`` or ``cfg.get(key)``."""

    values: Mapping[str, object]
    provenance: Mapping[str, str]
    source: str
    config_hash: str
    synthetic_keys: frozenset = field(default_factory=frozenset)

    def __getitem__(self, key: str):
        if key not in SCHEMA:
            raise KeyError(f"{key} is not a schema key")
        return self.values[key]

    def get(self, key: str, default=None):
        value = self[key]
        return default if value is None else value

    @property
    def mode(self) -> str:
        return self.values["JARVIS_MODE"]

    @property
    def uses_synthetic_values(self) -> bool:
        return bool(self.synthetic_keys)


def _is_null(raw) -> bool:
    return raw is None or (isinstance(raw, str) and raw.strip().lower() == "null")


def _shown(spec: KeySpec, raw: str) -> str:
    return "<secret>" if spec.secret else repr(raw)


def _coerce(spec: KeySpec, raw: str, out: List[Violation]):
    """Convert ``raw`` to the spec type; append violations and return _MISSING on error."""
    text = raw.strip()
    kind = spec.kind
    try:
        if kind == "str":
            return raw
        if kind == "bool":
            low = text.lower()
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
            raise ValueError("expected true or false")
        if kind == "enum":
            canon = {c.lower(): c for c in spec.choices}
            if text.lower() not in canon:
                raise ValueError(f"expected one of {list(spec.choices)}")
            return canon[text.lower()]
        if kind == "hhmm":
            if not _HHMM_RE.match(text):
                raise ValueError("expected HH:MM (24h, UTC)")
            return text
        if kind == "provenance":
            if not _PROVENANCE_RE.match(text):
                raise ValueError("expected 'synthetic' or 'bench-evidence:<id>'")
            return text
        if kind == "intset":
            if text == "":
                return frozenset()
            items = frozenset(int(p.strip()) for p in text.split(","))
            lo, hi = spec.intset_range
            bad = sorted(i for i in items if not lo <= i <= hi)
            if bad:
                out.append(Violation("E_RANGE", spec.name, f"channels {bad} outside {lo}..{hi}"))
                return _MISSING
            return items
        if kind in ("int", "port"):
            value = int(text)
            lo, hi = (0, 65535) if kind == "port" else (spec.min, spec.max)
        elif kind == "float":
            value = float(text)
            if value != value or value in (float("inf"), float("-inf")):
                raise ValueError("not a finite number")
            lo, hi = spec.min, spec.max
        else:  # pragma: no cover - schema programming error
            raise ValueError(f"unsupported kind {kind}")
    except ValueError as exc:
        out.append(Violation("E_TYPE", spec.name, f"invalid {kind} {_shown(spec, raw)}: {exc}"))
        return _MISSING
    if lo is not None and (value <= lo if spec.min_exclusive else value < lo):
        out.append(Violation("E_RANGE", spec.name, f"{value} below {'or equal to ' if spec.min_exclusive else ''}minimum {lo}"))
        return _MISSING
    if hi is not None and value > hi:
        out.append(Violation("E_RANGE", spec.name, f"{value} above maximum {hi}"))
        return _MISSING
    return value


def validate(raw: Mapping[str, str], source: str = "", *, environ_mode: bool = False) -> RuntimeConfig:
    """Validate raw values. Raises ConfigError listing every violation found.

    ``environ_mode``: ``raw`` is a whole process environment. Keys outside the
    schema are ignored unless they use a managed prefix (typo detection).
    Duplicate detection is impossible in this mode; use an env file for that.
    """
    violations: List[Violation] = []
    present: Dict[str, str] = {}
    for key, value in raw.items():
        if key in REMOVED_KEYS:
            violations.append(Violation("E_REMOVED_KEY", key, REMOVED_KEYS[key]))
        elif key in SCHEMA:
            present[key] = value
        elif environ_mode:
            if key.startswith(MANAGED_PREFIXES) and key not in ENV_ONLY_IGNORED:
                violations.append(Violation("E_UNKNOWN_KEY", key, "unknown key with a managed prefix (typo?)"))
        else:
            violations.append(Violation("E_UNKNOWN_KEY", key, "unknown key"))

    values: Dict[str, object] = {}
    provenance: Dict[str, str] = {}
    nulls: List[str] = []
    origin = "env" if environ_mode else "file"
    for key, spec in SCHEMA.items():
        rawv = present.get(key)
        if key in present and not _is_null(rawv):
            coerced = _coerce(spec, rawv, violations)
            values[key] = None if coerced is _MISSING else coerced
            provenance[key] = origin if coerced is not _MISSING else "invalid"
            continue
        if spec.safety:
            values[key] = None  # filled with a synthetic value below, in SIM only
            nulls.append(key)
            provenance[key] = "null" if key in present else "missing"
        else:
            values[key] = spec.default
            provenance[key] = "default"

    mode = values.get("JARVIS_MODE") or "SIM"
    hardware_backends = [k for k in ("HAL_MOTOR_BACKEND", "HAL_HEAD_BACKEND", "HAL_SENSOR_BACKEND") if values.get(k) == "vendor"]
    hardware = mode in HARDWARE_MODES or bool(hardware_backends)

    synthetic = set()
    if hardware:
        for key in nulls:
            violations.append(
                Violation("E_CONFIG", key, f"safety-critical key is {provenance[key]}; hardware backends and modes are refused (no operational default)")
            )
    else:
        for key in nulls:
            values[key] = SCHEMA[key].sim_default
            provenance[key] = "synthetic-sim-default"
            synthetic.add(key)

    violations.extend(_contradictions(values, raw, mode, hardware_backends))

    if violations:
        raise ConfigError(violations, source)

    return RuntimeConfig(
        values=MappingProxyType(dict(values)),
        provenance=MappingProxyType(provenance),
        source=source,
        config_hash=_hash(values),
        synthetic_keys=frozenset(synthetic),
    )


def _contradictions(values: Dict[str, object], raw: Mapping[str, str], mode: str, hardware_backends: List[str]) -> List[Violation]:
    out: List[Violation] = []

    # A disabled channel while blocking is off (the deployed wheel-fault bypass).
    block = str(raw.get("HAL_MOTOR_BLOCK_ON_DISABLED_CHANNELS", "")).strip().lower()
    if block in _FALSE and values.get("HAL_MOTOR_DISABLED_CHANNELS"):
        out.append(Violation("E_CONTRADICTION", "HAL_MOTOR_DISABLED_CHANNELS", "channel(s) disabled while blocking is off: motion on a faulted wheel would be permitted"))

    # P32: simulation restriction only; never a hardware calibration exception.
    if values.get("JARVIS_SIM_TELEMETRY_ONLY") and (mode != "SIM" or hardware_backends):
        out.append(Violation("E_MODE", "JARVIS_SIM_TELEMETRY_ONLY", "telemetry-only policy is SIM-only"))

    # Mode and backend must agree (ADR-0012).
    if mode == "SIM" and hardware_backends:
        out.append(Violation("E_CONTRADICTION", "JARVIS_MODE", f"SIM mode with hardware backend(s) {hardware_backends}"))
    if mode == "SIM" and values.get("HAL_CAMERA_BACKEND") in ("auto", "opencv"):
        # L1 has no hardware path: 'auto' would open a physical camera (PR #98 review).
        out.append(Violation("E_CONTRADICTION", "HAL_CAMERA_BACKEND", "SIM mode with a physical camera backend; use sim or fake"))
    if mode in HARDWARE_MODES and values.get("HAL_MOTOR_BACKEND") == "sim":
        out.append(Violation("E_CONTRADICTION", "JARVIS_MODE", f"{mode} mode with the simulated motor backend"))

    # Caps above the compiled ceiling for the mode (P25).
    for key, ceiling in COMPILED_CEILINGS.get(mode, {}).items():
        value = values.get(key)
        if value is None:
            continue
        if ceiling is None:
            out.append(Violation("E_CEILING", key, f"no compiled ceiling is approved for {mode} (E6.1 protocol review pending); motion configuration refused"))
        elif value > ceiling:
            out.append(Violation("E_CEILING", key, f"{value} exceeds the compiled {mode} ceiling {ceiling}"))

    # Hardware with synthetic or missing calibration.
    prov = values.get("JARVIS_CALIBRATION_PROVENANCE")
    if (hardware_backends or mode in HARDWARE_MODES) and (prov is None or prov == "synthetic"):
        out.append(Violation("E_CALIB", "JARVIS_CALIBRATION_PROVENANCE", "hardware requires bench-evidence calibration; synthetic or missing calibration is SIM-only"))

    # Evidence ids use one shared format (#146).
    try:
        parse_evidence_ids(values.get("JARVIS_EVIDENCE_IDS"))
    except ValueError as exc:
        out.append(Violation("E_CONTRADICTION", "JARVIS_EVIDENCE_IDS", str(exc)))

    # NORMAL/AUTONOMY need evidence IDs (ADR-0005).
    if mode in EVIDENCE_REQUIRED_MODES and not str(values.get("JARVIS_EVIDENCE_IDS") or "").strip():
        out.append(Violation("E_CONTRADICTION", "JARVIS_EVIDENCE_IDS", f"{mode} requires covering evidence IDs"))

    # Lease and deadman bounds.
    lease = values.get("CONTROL_LEASE_MS")
    if lease is not None and not 0 < lease <= LEASE_MAX_MS:
        out.append(Violation("E_CONTRADICTION", "CONTROL_LEASE_MS", f"{lease} outside 1..{LEASE_MAX_MS} (lease maximum)"))
    deadman = values.get("DEADMAN_TIMEOUT_MS")
    if deadman is not None and not 0 < deadman <= DEADMAN_TIMEOUT_MAX_MS:
        out.append(Violation("E_CONTRADICTION", "DEADMAN_TIMEOUT_MS", f"{deadman} outside 1..{DEADMAN_TIMEOUT_MAX_MS}; 0 would disable the deadman"))

    out.extend(battery_threshold_violations(values))

    # Servo bound ordering.
    for axis in ("PAN", "TILT"):
        lo, hi = values.get(f"HAL_HEAD_{axis}_MIN_DEG"), values.get(f"HAL_HEAD_{axis}_MAX_DEG")
        centre = values.get(f"HAL_HEAD_{axis}_CENTER_DEG")
        if None not in (lo, hi) and lo >= hi:
            out.append(Violation("E_CONTRADICTION", f"HAL_HEAD_{axis}_MIN_DEG", "minimum must be below maximum"))
        elif None not in (lo, hi, centre) and not lo <= centre <= hi:
            out.append(Violation("E_CONTRADICTION", f"HAL_HEAD_{axis}_CENTER_DEG", "centre outside min..max"))
        plo, phi = values.get(f"HAL_HEAD_{axis}_PULSE_MIN"), values.get(f"HAL_HEAD_{axis}_PULSE_MAX")
        pc = values.get(f"HAL_HEAD_{axis}_PULSE_CENTER")
        if None not in (plo, phi) and plo >= phi:
            out.append(Violation("E_CONTRADICTION", f"HAL_HEAD_{axis}_PULSE_MIN", "pulse minimum must be below pulse maximum"))
        elif None not in (plo, phi, pc) and not plo <= pc <= phi:
            out.append(Violation("E_CONTRADICTION", f"HAL_HEAD_{axis}_PULSE_CENTER", "pulse centre outside pulse min..max"))
    return out


def _hash(values: Mapping[str, object]) -> str:
    """Stable hash of the effective config. Secret values contribute presence only."""
    h = hashlib.sha256()
    for key in sorted(values):
        value = values[key]
        if key in SECRET_KEYS:
            value = "<set>" if value else "<unset>"
        elif isinstance(value, frozenset):
            value = ",".join(str(v) for v in sorted(value))
        h.update(f"{key}={value}\n".encode())
    return "sha256:" + h.hexdigest()


BATTERY_KEYS = (
    "BATTERY_WARN_MV", "BATTERY_LOW_MV", "BATTERY_CRITICAL_MV", "BATTERY_HYSTERESIS_MV",
    "BATTERY_STALE_MS", "BATTERY_TELEMETRY_PERIOD_MS", "BATTERY_CONFIRM_SAMPLES", "BATTERY_DWELL_MS",
    "BATTERY_PLAUSIBLE_MIN_MV", "BATTERY_PLAUSIBLE_MAX_MV", "BATTERY_MAX_SLEW_MV_PER_S",
    "BATTERY_STUCK_SAMPLES", "BATTERY_ERROR_STREAK",
)


def battery_threshold_violations(values: Mapping[str, object]) -> List[Violation]:
    """Threshold-set rules (interface 8, R17). Shared by config load and BatteryThresholds.

    Skipped while any value is None: missing thresholds are handled by the
    fail-closed rule (hardware refused) instead.
    """
    v = {k: values.get(k) for k in BATTERY_KEYS}
    if any(x is None for x in v.values()):
        return []
    out: List[Violation] = []
    crit, low, warn = v["BATTERY_CRITICAL_MV"], v["BATTERY_LOW_MV"], v["BATTERY_WARN_MV"]
    pmin, pmax = v["BATTERY_PLAUSIBLE_MIN_MV"], v["BATTERY_PLAUSIBLE_MAX_MV"]
    hyst = v["BATTERY_HYSTERESIS_MV"]
    if pmin >= pmax:
        out.append(Violation("E_BATTERY_THRESHOLDS", "BATTERY_PLAUSIBLE_MIN_MV", "plausible minimum must be below plausible maximum"))
    if not 0 < crit < low < warn:
        out.append(Violation("E_BATTERY_THRESHOLDS", "BATTERY_WARN_MV", "ordering must be 0 < critical < low < warn"))
    elif not (pmin <= crit and warn + hyst <= pmax):
        out.append(Violation("E_BATTERY_THRESHOLDS", "BATTERY_WARN_MV", "thresholds (and warn + hysteresis) must lie within the plausible sensor range"))
    if crit < low < warn and not 0 < hyst < min(low - crit, warn - low):
        out.append(Violation("E_BATTERY_THRESHOLDS", "BATTERY_HYSTERESIS_MV", "hysteresis must satisfy 0 < h < min(low - critical, warn - low)"))
    stale, period = v["BATTERY_STALE_MS"], v["BATTERY_TELEMETRY_PERIOD_MS"]
    if not 2 * period < stale <= BATTERY_STALE_MAX_MS:
        out.append(Violation("E_BATTERY_THRESHOLDS", "BATTERY_STALE_MS", f"stale_ms must exceed 2 x telemetry period and be at most {BATTERY_STALE_MAX_MS}"))
    return out
