#!/usr/bin/env python3
"""Camera head pan/tilt HAL primitives with safe range clamping."""

import importlib
import logging
import re
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


from config import ConfigError, get_config

logger = logging.getLogger(__name__)


class HeadSafetyError(Exception):
    """Raised when a camera head operation violates safety constraints."""

def _require_vendor_hardware_config(cfg) -> None:
    """A real vendor board is only built from a validated hardware-mode config
    that selects the vendor backend (PR #98 review). SIM configs, synthetic
    calibration and caller-supplied calibration objects never reach hardware."""
    from config.schema import HARDWARE_MODES

    if cfg is None or cfg['HAL_HEAD_BACKEND'] != 'vendor' or cfg.mode not in HARDWARE_MODES:
        raise HeadSafetyError(
            'E_CONFIG: a real vendor board requires a validated hardware-mode configuration '
            'with HAL_HEAD_BACKEND=vendor; use the simulated backend or inject a test board'
        )



def _clamp(value: float, minimum: float, maximum: float) -> float:
    """Clamp a numeric value to an inclusive range."""
    return max(minimum, min(value, maximum))


@dataclass(frozen=True)
class HeadPosition:
    """Requested camera head pan/tilt position in degrees."""

    pan_deg: float = 0.0
    tilt_deg: float = 0.0


@dataclass(frozen=True)
class HeadCalibration:
    """Safe pan/tilt bounds and center position loaded from environment."""

    pan_min_deg: float = -70.0
    pan_max_deg: float = 70.0
    tilt_min_deg: float = -35.0
    tilt_max_deg: float = 35.0
    pan_center_deg: float = 0.0
    tilt_center_deg: float = 0.0

    @classmethod
    def from_config(cls, cfg=None) -> 'HeadCalibration':
        """Load head calibration from the validated runtime config (S1-2).

        Ordering and centre bounds are enforced by config validation, so there is
        no silent fallback here.
        """
        cfg = cfg or get_config()
        return cls(
            pan_min_deg=cfg['HAL_HEAD_PAN_MIN_DEG'],
            pan_max_deg=cfg['HAL_HEAD_PAN_MAX_DEG'],
            tilt_min_deg=cfg['HAL_HEAD_TILT_MIN_DEG'],
            tilt_max_deg=cfg['HAL_HEAD_TILT_MAX_DEG'],
            pan_center_deg=cfg['HAL_HEAD_PAN_CENTER_DEG'],
            tilt_center_deg=cfg['HAL_HEAD_TILT_CENTER_DEG'],
        )

    from_env = from_config  # backward-compatible name; reads validated config


@dataclass(frozen=True)
class HeadState:
    """Current camera head position state."""

    position: HeadPosition = field(default_factory=HeadPosition)


class BaseHeadHAL(ABC):
    """Abstract base class for camera head hardware implementations."""

    def __init__(self, calibration: Optional[HeadCalibration] = None):
        self.calibration = calibration or HeadCalibration.from_env()
        self._state = HeadState(
            position=HeadPosition(
                pan_deg=self.calibration.pan_center_deg,
                tilt_deg=self.calibration.tilt_center_deg,
            )
        )

    def backend_name(self) -> str:
        """Return backend identifier for diagnostics."""
        return 'sim'

    def get_state(self) -> HeadState:
        """Return current head state."""
        return self._state

    def center(self) -> HeadPosition:
        """Move the head to configured center."""
        return self.set_position(
            HeadPosition(
                pan_deg=self.calibration.pan_center_deg,
                tilt_deg=self.calibration.tilt_center_deg,
            )
        )

    def set_position(self, position: HeadPosition) -> HeadPosition:
        """Apply a safe clamped pan/tilt position command."""
        pan = _clamp(position.pan_deg, self.calibration.pan_min_deg, self.calibration.pan_max_deg)
        tilt = _clamp(position.tilt_deg, self.calibration.tilt_min_deg, self.calibration.tilt_max_deg)
        clamped = HeadPosition(pan_deg=pan, tilt_deg=tilt)
        self._apply_position(clamped)
        self._state = HeadState(position=clamped)
        return clamped

    @abstractmethod
    def _apply_position(self, position: HeadPosition) -> None:
        """Apply pan/tilt position to hardware or simulation backend."""


class SimulatedHeadHAL(BaseHeadHAL):
    """Deterministic camera head HAL for tests and simulation."""

    def __init__(self, calibration: Optional[HeadCalibration] = None):
        super().__init__(calibration=calibration)
        self.applied_positions = []

    def _apply_position(self, position: HeadPosition) -> None:
        """Record requested head positions for deterministic testing."""
        self.applied_positions.append((position.pan_deg, position.tilt_deg))


@dataclass(frozen=True)
class HeadPulseCalibration:
    """Pulse-domain calibration for vendor PWM servo head control."""

    pan_servo_id: int = 2
    tilt_servo_id: int = 1
    pan_pulse_min: int = 1000
    pan_pulse_max: int = 2000
    tilt_pulse_min: int = 1000
    tilt_pulse_max: int = 2000
    pan_pulse_center: int = 1500
    tilt_pulse_center: int = 1500
    move_time_s: float = 0.05

    @classmethod
    def from_config(cls, cfg=None) -> 'HeadPulseCalibration':
        """Load pulse-domain servo calibration from the validated runtime config (S1-2).

        The vendor servo_config.yaml fallback for centre pulses is removed: it was
        a silent, vendor-derived calibration default (R10). Hardware now needs
        explicit, bench-evidence centre values.
        """
        cfg = cfg or get_config()
        return cls(
            pan_servo_id=cfg['HAL_HEAD_PAN_SERVO_ID'],
            tilt_servo_id=cfg['HAL_HEAD_TILT_SERVO_ID'],
            pan_pulse_min=cfg['HAL_HEAD_PAN_PULSE_MIN'],
            pan_pulse_max=cfg['HAL_HEAD_PAN_PULSE_MAX'],
            tilt_pulse_min=cfg['HAL_HEAD_TILT_PULSE_MIN'],
            tilt_pulse_max=cfg['HAL_HEAD_TILT_PULSE_MAX'],
            pan_pulse_center=cfg['HAL_HEAD_PAN_PULSE_CENTER'],
            tilt_pulse_center=cfg['HAL_HEAD_TILT_PULSE_CENTER'],
            move_time_s=cfg['HAL_HEAD_MOVE_TIME_S'],
        )

    from_env = from_config  # backward-compatible name; reads validated config


class HiwonderTurboPiHeadHAL(BaseHeadHAL):
    """Vendor-backed camera head HAL using Hiwonder PWM servo controls."""

    def __init__(self, calibration: Optional[HeadCalibration] = None, board=None, pulse: Optional[HeadPulseCalibration] = None, config=None):
        cfg = config
        if cfg is None and (not board or calibration is None or pulse is None):
            cfg = get_config()
        if not board:  # same predicate as `board or self._build_vendor_board()`
            _require_vendor_hardware_config(cfg)
        super().__init__(calibration=calibration or HeadCalibration.from_config(cfg))
        self.pulse = pulse or HeadPulseCalibration.from_config(cfg)
        self.board = board or self._build_vendor_board()
        self.applied_positions = []

    def backend_name(self) -> str:
        """Return backend identifier for diagnostics."""
        return 'vendor'

    def _build_vendor_board(self):
        """Create a vendor board SDK instance with clear error logging."""
        try:
            sdk_search_paths = [
                '/opt/turbopi/current',
                '/home/pi/TurboPi',
            ]
            for path in sdk_search_paths:
                if path not in sys.path:
                    sys.path.insert(0, path)

            sdk = importlib.import_module('HiwonderSDK.ros_robot_controller_sdk')
            board = sdk.Board()
            if not hasattr(board, 'pwm_servo_set_position'):
                raise HeadSafetyError('Vendor board SDK missing pwm_servo_set_position()')
            return board
        except ModuleNotFoundError as exc:
            raise HeadSafetyError('Vendor head SDK module not found') from exc
        except Exception as exc:
            if isinstance(exc, HeadSafetyError):
                raise
            raise HeadSafetyError('Vendor head SDK unavailable') from exc

    def _to_pulse(self, *, value_deg: float, deg_min: float, deg_max: float, pulse_min: int, pulse_max: int) -> int:
        """Map a clamped degree value into a servo pulse width."""
        if deg_max <= deg_min:
            raise HeadSafetyError('Invalid degree range for head mapping')
        fraction = (value_deg - deg_min) / (deg_max - deg_min)
        mapped = pulse_min + (fraction * (pulse_max - pulse_min))
        return int(round(max(pulse_min, min(mapped, pulse_max))))

    def _apply_position(self, position: HeadPosition) -> None:
        """Apply pan/tilt position through vendor PWM servo channel API."""
        tilt_pulse = self._to_pulse(
            value_deg=position.tilt_deg,
            deg_min=self.calibration.tilt_min_deg,
            deg_max=self.calibration.tilt_max_deg,
            pulse_min=self.pulse.tilt_pulse_min,
            pulse_max=self.pulse.tilt_pulse_max,
        )
        pan_pulse = self._to_pulse(
            value_deg=position.pan_deg,
            deg_min=self.calibration.pan_min_deg,
            deg_max=self.calibration.pan_max_deg,
            pulse_min=self.pulse.pan_pulse_min,
            pulse_max=self.pulse.pan_pulse_max,
        )

        data = [
            [self.pulse.tilt_servo_id, tilt_pulse],
            [self.pulse.pan_servo_id, pan_pulse],
        ]
        try:
            self.board.pwm_servo_set_position(self.pulse.move_time_s, data)
        except Exception as exc:
            raise HeadSafetyError('Head PWM servo write failed') from exc

        self.applied_positions.append((position.pan_deg, position.tilt_deg, pan_pulse, tilt_pulse))


def create_head_hal_from_env(config=None) -> BaseHeadHAL:
    """Create camera head HAL from environment configuration.

    HAL_HEAD_BACKEND options:
    - sim: deterministic simulation backend (default)
    - vendor: Hiwonder PWM-servo backend with fallback to simulation
    """
    try:
        cfg = config or get_config()
    except ConfigError as exc:
        raise HeadSafetyError(str(exc)) from exc
    backend = cfg['HAL_HEAD_BACKEND']
    vendor_required = cfg['HAL_HEAD_VENDOR_REQUIRED']
    logger.info(f"[HAL] Requested HAL_HEAD_BACKEND={backend} (required={vendor_required})")
    if backend == 'vendor':
        try:
            logger.info("[HAL] Attempting to instantiate HiwonderTurboPiHeadHAL (vendor backend)")
            hal = HiwonderTurboPiHeadHAL(config=cfg)
            logger.info("[HAL] Successfully instantiated HiwonderTurboPiHeadHAL")
            return hal
        except HeadSafetyError as exc:
            logger.error(f"[HAL] HeadSafetyError during vendor backend instantiation: {exc}", exc_info=True)
            if vendor_required:
                logger.critical('[HAL] HAL_HEAD_BACKEND=vendor but vendor backend is unavailable and required; raising error.')
                raise HeadSafetyError(
                    'HAL_HEAD_BACKEND=vendor but vendor backend is unavailable while HAL_HEAD_VENDOR_REQUIRED=true'
                ) from exc
            logger.warning('[HAL] Falling back to SimulatedHeadHAL because vendor backend is unavailable: %s', str(exc))
            return SimulatedHeadHAL(calibration=HeadCalibration.from_config(cfg))
        except Exception as exc:
            logger.error(f"[HAL] Unexpected error during vendor backend instantiation: {exc}", exc_info=True)
            if vendor_required:
                logger.critical('[HAL] HAL_HEAD_BACKEND=vendor but vendor backend is unavailable and required; raising error.')
                raise HeadSafetyError(
                    'HAL_HEAD_BACKEND=vendor but vendor backend is unavailable while HAL_HEAD_VENDOR_REQUIRED=true'
                ) from exc
            logger.warning('[HAL] Falling back to SimulatedHeadHAL due to unexpected error: %s', str(exc))
            return SimulatedHeadHAL(calibration=HeadCalibration.from_config(cfg))

    if backend != 'sim':
        logger.warning('[HAL] Unknown HAL_HEAD_BACKEND=%s (expected "sim" or "vendor"), falling back to sim', backend)
    logger.info('[HAL] Using SimulatedHeadHAL (sim backend)')
    return SimulatedHeadHAL(calibration=HeadCalibration.from_config(cfg))
