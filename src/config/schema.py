"""Typed schema for every runtime configuration key (S1-2, E2.8; review R10/R13).

Each key declares its type, range, whether it is safety-critical, and whether it
is secret. Safety-critical keys have **no operational default** (R10): when they
are missing or ``null``, hardware backends are refused (``E_CONFIG``). In the
``SIM`` mode only, a labelled *synthetic* default is used instead.

Compiled ceilings (P25, approved as an architectural requirement) bound what
configuration may request, per mode. They are **not approved operating values**.
The ceilings for every hardware mode stay ``None`` until the E6.1 protocol review,
which makes every hardware-mode configuration invalid, so motion on hardware is
impossible at authorization level L1.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Optional, Tuple

MODES: Tuple[str, ...] = ("SIM", "BENCH", "NORMAL", "AUTONOMY")
HARDWARE_MODES: FrozenSet[str] = frozenset({"BENCH", "NORMAL", "AUTONOMY"})
EVIDENCE_REQUIRED_MODES: FrozenSet[str] = frozenset({"NORMAL", "AUTONOMY"})

#: Maximum motion lease (interface rev 3; gateway contract leases <= 500 ms).
LEASE_MAX_MS = 500
#: Maximum deadman timeout. The deadman is the current runtime's lease
#: equivalent, so it shares the lease bound. Structural bound, not a tuned value.
DEADMAN_TIMEOUT_MAX_MS = LEASE_MAX_MS
#: Maximum battery staleness window (interface 8, R17). Structural bound.
BATTERY_STALE_MAX_MS = 5000

#: Per-mode compiled ceilings (P25). ``None`` = no ceiling approved yet: any
#: configuration of that mode is rejected. SIM ceilings bound simulated values
#: only and carry no physical meaning.
COMPILED_CEILINGS: Dict[str, Dict[str, Optional[float]]] = {
    "SIM": {"HAL_MOTOR_MAX_DUTY": 100, "MAX_LINEAR_SPEED": 2.0, "MAX_ANGULAR_SPEED": 6.0},
    "BENCH": {"HAL_MOTOR_MAX_DUTY": None, "MAX_LINEAR_SPEED": None, "MAX_ANGULAR_SPEED": None},
    "NORMAL": {"HAL_MOTOR_MAX_DUTY": None, "MAX_LINEAR_SPEED": None, "MAX_ANGULAR_SPEED": None},
    "AUTONOMY": {"HAL_MOTOR_MAX_DUTY": None, "MAX_LINEAR_SPEED": None, "MAX_ANGULAR_SPEED": None},
}

#: Keys that no longer exist. Setting them is rejected with the given reason.
REMOVED_KEYS: Dict[str, str] = {
    "HAL_MOTOR_BLOCK_ON_DISABLED_CHANNELS": (
        "removed: wheel faults cannot be bypassed; a disabled channel always blocks "
        "non-zero output on that channel (interface 7.2)"
    ),
}

#: Prefixes owned by this schema. In process-environment mode, an unknown key
#: with one of these prefixes is rejected (catches typos such as HAL_MOTOR_MAX_DUTTY).
MANAGED_PREFIXES: Tuple[str, ...] = ("HAL_", "JARVIS_", "CONTROL_", "BATTERY_")
#: Harness-only variables that may appear in the process environment.
ENV_ONLY_IGNORED: FrozenSet[str] = frozenset({"JARVIS_R21_GUARD", "JARVIS_R21_LEDGER", "JARVIS_R21_PARENT_PID"})


@dataclass(frozen=True)
class KeySpec:
    name: str
    kind: str  # str | int | float | bool | enum | port | hhmm | intset | provenance
    default: object = None
    min: Optional[float] = None
    max: Optional[float] = None
    min_exclusive: bool = False
    choices: Tuple[str, ...] = ()
    safety: bool = False
    sim_default: object = None  # synthetic, SIM only (safety keys)
    secret: bool = False
    intset_range: Tuple[int, int] = (1, 4)


#: Non-safety keys whose change also needs a process restart (CR-03): mode,
#: listening sockets and origin policy. Every safety key and every HAL_* key is
#: restart-required as well; see ``restart_required()``.
_RESTART_KEYS = frozenset({
    "JARVIS_MODE", "JARVIS_EVIDENCE_IDS", "JARVIS_SIM_TELEMETRY_ONLY",
    "API_HOST", "API_PORT", "API_WS_PORT", "UI_HOST", "UI_PORT",
    "API_TLS_CERT", "API_TLS_KEY", "AUTH_STATE_DIR", "CAMERA_SERVICE_URL", "CAMERA_SERVICE_TOKEN_FILE", "CAMERA_SERVICE_CA_FILE",
    "MANUAL_OVERRIDE_TIMEOUT_MS",
    # Read once at construction/startup (logging setup, battery telemetry source).
    "LOG_LEVEL", "BATTERY_SIM_PROFILE",
})


def restart_required(name: str) -> bool:
    """True if a change to ``name`` is applied only by a restart (CR-03).

    The arbiter and the HALs read their configuration once, when they are built,
    so these keys are never hot-reloaded: the running values and the reported
    active configuration cannot diverge.
    """
    spec = SCHEMA[name]
    return spec.safety or name in _RESTART_KEYS or name.startswith("HAL_")


def _k(name, kind, **kw) -> Tuple[str, KeySpec]:
    return name, KeySpec(name=name, kind=kind, **kw)


def _safety_float(name, sim, lo=None, hi=None, lo_excl=False):
    return _k(name, "float", safety=True, sim_default=sim, min=lo, max=hi, min_exclusive=lo_excl)


def _safety_int(name, sim, lo=None, hi=None, lo_excl=False):
    return _k(name, "int", safety=True, sim_default=sim, min=lo, max=hi, min_exclusive=lo_excl)


SCHEMA: Dict[str, KeySpec] = dict(
    [
        # --- Mode, provenance and evidence (ADR-0012, ADR-0005) ---
        _k("JARVIS_MODE", "enum", default="SIM", choices=MODES),
        _k("JARVIS_SIM_TELEMETRY_ONLY", "bool", default=False),
        _k("JARVIS_EVIDENCE_IDS", "str", default=""),
        _k("JARVIS_CALIBRATION_PROVENANCE", "provenance", safety=True, sim_default="synthetic"),
        # --- Identity and services ---
        _k("ROBOT_NAME", "str", default="TurboPi"),
        _k("VERSION", "str", default=None),
        _k("WAKE_WORD", "str", default="Jarvis"),
        _k("WAKE_WORD_ENABLED", "bool", default=True),
        _k("WAKE_WORD_TIMEOUT", "int", default=5, min=1, max=60),
        _k("API_HOST", "str", default="0.0.0.0"),
        _k("API_PORT", "port", default=8080),
        _k("API_WS_PORT", "port", default=8765),
        _k("API_TLS_CERT", "str", default=""),
        _k("API_TLS_KEY", "str", default=""),
        _k("AUTH_STATE_DIR", "str", default=""),
        # MVP 1 camera service relayed through the API (read-only video; never a motion path).
        _k("CAMERA_SERVICE_URL", "str", default=""),
        _k("CAMERA_SERVICE_TOKEN_FILE", "str", default=""),
        _k("CAMERA_SERVICE_CA_FILE", "str", default=""),
        _k("UI_HOST", "str", default="0.0.0.0"),
        _k("UI_PORT", "port", default=8081),
        _k("UI_DRIVE_INVERT_STEERING", "bool", default=False),
        _k("OPENAI_API_KEY", "str", default="", secret=True),
        _k("TTS_PROVIDER", "enum", default="openai", choices=("openai",)),
        _k("STT_PROVIDER", "enum", default="openai", choices=("openai",)),
        _k("CONVERSATION_MODEL", "str", default="gpt-4o-mini"),
        _k("CONFIG_ENV_PATH", "str", default="/etc/turbopi/config.env"),
        _k("DIAGNOSTICS_CONFIG_PATH", "str", default="/etc/turbopi/config.env"),
        _k("TRIGGER_DIR", "str", default="/var/lib/turbopi"),
        _k("DOWNLOAD_DIR", "str", default="/opt/turbopi/downloads"),
        _k("GITHUB_RELEASES_URL", "str", default=None),
        _k("UPDATER_POLL_INTERVAL", "int", default=60, min=1, max=86400),
        # Signed releases (E5.6, ADR-0007): the updater refuses unsigned releases unless this is explicitly false.
        _k("UPDATER_REQUIRE_SIGNED", "bool", default=True),
        _k("UPDATER_TRUST_DIR", "str", default="/etc/jarvis/trust"),
        _k("UPDATER_STATE_FILE", "str", default="/var/lib/turbopi/update-state.json"),
        _k("UPDATER_OS_VERSION", "str", default="0.0.0"),
        _k("UPDATER_PROVISIONING_VERSION", "str", default="0.0.0"),
        _k("JARVIS_DEVICE_ID", "str", default=""),
        _k("AUTO_UPDATE", "bool", default=False),
        _k("AUTO_UPDATE_CHANNEL", "enum", default="stable", choices=("stable",)),
        _k("AUTO_UPDATE_SCHEDULE_UTC", "hhmm", default="03:00"),
        _k("LOG_LEVEL", "enum", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")),
        # --- Control limits (safety) ---
        _safety_float("MAX_LINEAR_SPEED", 0.5, lo=0, lo_excl=True),
        _safety_float("MAX_ANGULAR_SPEED", 1.2, lo=0, lo_excl=True),
        _safety_int("DEADMAN_TIMEOUT_MS", 500),  # bounds enforced as a contradiction rule
        _safety_int("CONTROL_LEASE_MS", 500),  # bounds enforced as a contradiction rule
        _k("MANUAL_OVERRIDE_TIMEOUT_MS", "int", default=500, min=1, max=5000),
        # --- Motor HAL ---
        _k("HAL_MOTOR_BACKEND", "enum", default="sim", choices=("sim", "vendor", "board")),
        _k("BOARD_SOCKET", "str", default=""),
        _k("BOARD_GRANT_KEY_FILE", "str", default=""),
        _k("HAL_MOTOR_VENDOR_REQUIRED", "bool", default=False),
        _safety_int("HAL_MOTOR_MAX_DUTY", 35, lo=0, lo_excl=True, hi=100),
        _k("HAL_MOTOR_DISABLED_CHANNELS", "intset", default=frozenset()),
        _safety_float("HAL_MOTOR_LEFT_TRIM", 0.0, lo=-1.0, hi=1.0),
        _safety_float("HAL_MOTOR_RIGHT_TRIM", 0.0, lo=-1.0, hi=1.0),
        _safety_float("HAL_MOTOR_LEFT_SCALE", 1.0, lo=0.0, hi=2.0),
        _safety_float("HAL_MOTOR_RIGHT_SCALE", 1.0, lo=0.0, hi=2.0),
        _safety_float("HAL_MOTOR_CHANNEL_SCALE_1", 1.0, lo=0.0, hi=2.0),
        _safety_float("HAL_MOTOR_CHANNEL_SCALE_2", 1.0, lo=0.0, hi=2.0),
        _safety_float("HAL_MOTOR_CHANNEL_SCALE_3", 1.0, lo=0.0, hi=2.0),
        _safety_float("HAL_MOTOR_CHANNEL_SCALE_4", 1.0, lo=0.0, hi=2.0),
        # --- Head HAL (servo bounds are safety-critical calibration) ---
        _k("HAL_HEAD_BACKEND", "enum", default="sim", choices=("sim", "vendor", "board")),
        _k("HAL_HEAD_VENDOR_REQUIRED", "bool", default=False),
        _safety_float("HAL_HEAD_PAN_MIN_DEG", -70.0, lo=-180, hi=180),
        _safety_float("HAL_HEAD_PAN_MAX_DEG", 70.0, lo=-180, hi=180),
        _safety_float("HAL_HEAD_TILT_MIN_DEG", -35.0, lo=-180, hi=180),
        _safety_float("HAL_HEAD_TILT_MAX_DEG", 35.0, lo=-180, hi=180),
        _safety_float("HAL_HEAD_PAN_CENTER_DEG", 0.0, lo=-180, hi=180),
        _safety_float("HAL_HEAD_TILT_CENTER_DEG", 0.0, lo=-180, hi=180),
        _safety_int("HAL_HEAD_PAN_SERVO_ID", 2, lo=1, hi=6),
        _safety_int("HAL_HEAD_TILT_SERVO_ID", 1, lo=1, hi=6),
        _safety_int("HAL_HEAD_PAN_PULSE_MIN", 1000, lo=500, hi=2500),
        _safety_int("HAL_HEAD_PAN_PULSE_MAX", 2000, lo=500, hi=2500),
        _safety_int("HAL_HEAD_TILT_PULSE_MIN", 1000, lo=500, hi=2500),
        _safety_int("HAL_HEAD_TILT_PULSE_MAX", 2000, lo=500, hi=2500),
        _safety_int("HAL_HEAD_PAN_PULSE_CENTER", 1500, lo=500, hi=2500),
        _safety_int("HAL_HEAD_TILT_PULSE_CENTER", 1500, lo=500, hi=2500),
        _safety_float("HAL_HEAD_MOVE_TIME_S", 0.05, lo=0.01, hi=2.0),
        # --- Battery monitor (S1-3, interface 8; R14, R17) ---
        # Thresholds are NOT validated for any pack (E1.1 battery triage pending).
        # The SIM defaults below are deliberately non-physical, labelled synthetic,
        # and exist only to exercise the state machine.
        _safety_int("BATTERY_WARN_MV", 3000, lo=1),
        _safety_int("BATTERY_LOW_MV", 2000, lo=1),
        _safety_int("BATTERY_CRITICAL_MV", 1000, lo=1),
        _safety_int("BATTERY_HYSTERESIS_MV", 100, lo=1),
        _safety_int("BATTERY_STALE_MS", 1000, lo=1),
        _safety_int("BATTERY_TELEMETRY_PERIOD_MS", 100, lo=1, hi=10000),
        _safety_int("BATTERY_CONFIRM_SAMPLES", 3, lo=1, hi=100),
        _safety_int("BATTERY_DWELL_MS", 500, lo=1, hi=600000),
        _safety_int("BATTERY_PLAUSIBLE_MIN_MV", 500, lo=0),
        _safety_int("BATTERY_PLAUSIBLE_MAX_MV", 5000, lo=1),
        _safety_int("BATTERY_MAX_SLEW_MV_PER_S", 50000, lo=1),
        _safety_int("BATTERY_STUCK_SAMPLES", 50, lo=2, hi=100000),
        _safety_int("BATTERY_ERROR_STREAK", 5, lo=1, hi=1000),
        _k("BATTERY_SIM_PROFILE", "enum", default="nominal",
           choices=("nominal", "slow_decay", "step_drop", "noisy_threshold", "dropout", "stuck")),
        # --- Sensors (non-actuating) ---
        _k("HAL_CAMERA_BACKEND", "enum", default="sim", choices=("auto", "opencv", "sim", "fake")),
        _k("HAL_CAMERA_DEVICE", "int", default=-1, min=-1, max=63),
        _k("HAL_CAMERA_WIDTH", "int", default=640, min=16, max=4096),
        _k("HAL_CAMERA_HEIGHT", "int", default=480, min=16, max=4096),
        _k("HAL_CAMERA_FPS", "int", default=30, min=1, max=120),
        _k("HAL_CAMERA_PIXEL_FORMAT", "enum", default="rgb24", choices=("rgb24",)),  # hal.camera.SUPPORTED_PIXEL_FORMATS
        _k("HAL_SENSOR_BACKEND", "enum", default="sim", choices=("sim", "vendor")),
        _k("HAL_SENSOR_DISTANCE_OFFSET_CM", "float", default=0.0, min=-100, max=100),
    ]
)

SECRET_KEYS: FrozenSet[str] = frozenset(k for k, s in SCHEMA.items() if s.secret)
SAFETY_KEYS: FrozenSet[str] = frozenset(k for k, s in SCHEMA.items() if s.safety)
