#!/usr/bin/env python3
"""Safety-aware control arbiter for manual teleoperation.

Concurrency model (S1-4, ADR-0003 amendment; see CONCURRENCY.md):
- One re-entrant lock guards all arbiter state. Every public entry point runs as
  a single critical section, including its battery poll and every HAL output, so
  HTTP request threads, the WebSocket loop and the safety timer are serialized.
- Precedence: ESTOP > FAULT (latched battery fault) > DISARMED > ARMED.
- ``arm_epoch`` advances on every arm and on every transition out of ARMED.
  Commands tagged with an older epoch are rejected (E_SESSION), so queued or
  delayed commands can never resume motion after a disarm, E-stop or re-arm.
"""

import functools
import logging
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

from config import get_config
from control.board_battery import BoardBatteryMirror
from control.battery import BatteryAction, BatteryMonitor, BatteryThresholds, SimulatedBatterySource
from control.behavior import BehaviorCommand
from control.telemetry_only import UncalibratedTelemetryMonitor
from hal.head import HeadPosition, HeadSafetyError, create_head_hal_from_env
from hal.motor import MotorSafetyError, VelocityCommand, create_motor_hal_from_env


logger = logging.getLogger(__name__)


def _locked(method=None, *, prefetch=True):
    """Run an arbiter method as one critical section under the arbiter lock.

    #155: the board battery report is fetched BEFORE the lock is taken (network I/O never runs inside the critical
    section), and the mirror only reads the cached copy. Safety-stop paths (``prefetch=False``) never touch the
    network here, so E-stop cannot queue behind a slow telemetry read on this lock."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            # Only the OUTERMOST call on this thread may fetch, and only before the lock is taken: a nested decorated
            # call already holds the lock, so it must read the cache only.
            depth = getattr(self._tl, 'depth', 0)
            if prefetch and depth == 0:
                self._prefetch_board_report()
            self._tl.depth = depth + 1
            try:
                with self._lock:
                    return fn(self, *args, **kwargs)
            finally:
                self._tl.depth = depth
        return wrapper

    return deco(method) if method is not None else deco


def _clamp(value: float, minimum: float, maximum: float) -> float:
    """Clamp values to an inclusive range."""
    return max(minimum, min(value, maximum))


@dataclass(frozen=True)
class ControlState:
    """Immutable control state snapshot exposed via API and websocket status."""

    armed: bool
    estop_latched: bool
    mode: str
    deadman_triggered: bool
    linear_mps: float
    angular_rps: float
    max_linear_speed: float
    max_angular_speed: float
    active_behavior: Optional[str]
    motor_backend: str
    motor_disabled_channels: List[int]
    motor_degraded: bool
    motor_degraded_reason: Optional[str]
    head_pan_deg: float
    head_tilt_deg: float
    head_pan_min_deg: float
    head_pan_max_deg: float
    head_tilt_min_deg: float
    head_tilt_max_deg: float
    head_backend: str
    battery: Optional[Dict[str, object]] = None
    battery_alarm: bool = False
    control_state: str = 'DISARMED'
    arm_epoch: int = 0
    lateral_mps: float = 0.0
    arbiter_telemetry_only: bool = False

    def to_dict(self) -> Dict[str, object]:
        """Serialize to JSON-friendly dictionary."""
        return {
            'armed': self.armed,
            'estop_latched': self.estop_latched,
            'mode': self.mode,
            'deadman_triggered': self.deadman_triggered,
            'linear_mps': self.linear_mps,
            'angular_rps': self.angular_rps,
            'lateral_mps': self.lateral_mps,
            'max_linear_speed': self.max_linear_speed,
            'max_angular_speed': self.max_angular_speed,
            'active_behavior': self.active_behavior,
            'motor_backend': self.motor_backend,
            'motor_disabled_channels': self.motor_disabled_channels,
            'motor_degraded': self.motor_degraded,
            'motor_degraded_reason': self.motor_degraded_reason,
            'head_pan_deg': self.head_pan_deg,
            'head_tilt_deg': self.head_tilt_deg,
            'head_pan_min_deg': self.head_pan_min_deg,
            'head_pan_max_deg': self.head_pan_max_deg,
            'head_tilt_min_deg': self.head_tilt_min_deg,
            'head_tilt_max_deg': self.head_tilt_max_deg,
            'head_backend': self.head_backend,
            'battery': self.battery,
            'battery_alarm': self.battery_alarm,
            'control_state': self.control_state,
            'arm_epoch': self.arm_epoch,
            'arbiter_telemetry_only': self.arbiter_telemetry_only,
        }


class ControlArbiter:
    """Arbiter that enforces safety before forwarding commands to motor HAL."""

    def __init__(self, motor_hal=None, head_hal=None, config=None, battery_monitor=None, battery_source=None,
                 on_event=None, config_guard=None):
        self._lock = threading.RLock()
        self.arm_epoch = 0
        # Terminal latch set by shutdown(): rejects every arm and motion command afterwards.
        self._shutdown = False
        # Optional observer, called *inside* the critical section at safety transitions
        # (estop, estop_clear, battery_latched, battery_clear, shutdown). It adds no
        # synchronization of its own, so tests observe the production locking only.
        self._on_event = on_event
        self._battery_latch_seen = False
        self._tl = threading.local()
        self._mirror_active = False
        self._prefetch = None
        # Optional callable returning a reason to refuse arming for configuration
        # reasons (CR-03: reload failed, or a restart-required change is pending).
        # Only arm consults it; STOP, E-STOP and disarm never depend on configuration.
        self._config_guard = config_guard
        # All limits come from the validated runtime config (S1-2); no literals.
        # An invalid configuration raises ConfigError (E_CONFIG) before any HAL exists.
        self.config = config or get_config()
        self._telemetry_only = bool(self.config.get('JARVIS_SIM_TELEMETRY_ONLY'))
        # P34 (#105): the owner of an active simulated characterization session, if any.
        self._characterization = None
        self.motor_hal = motor_hal or create_motor_hal_from_env(self.config)
        self.head_hal = head_hal or create_head_hal_from_env(self.config)
        self.max_linear_speed = self.config['MAX_LINEAR_SPEED']
        self.max_angular_speed = self.config['MAX_ANGULAR_SPEED']
        self.deadman_timeout_s = self.config['DEADMAN_TIMEOUT_MS'] / 1000.0
        self.manual_override_timeout_s = self.config['MANUAL_OVERRIDE_TIMEOUT_MS'] / 1000.0
        self.estop_latched = False
        self.deadman_triggered = False
        self.last_heartbeat = time.monotonic()
        self.last_manual_input = 0.0
        self.last_linear = 0.0
        self.last_angular = 0.0
        self.last_lateral = 0.0
        self.autonomy_command: Optional[BehaviorCommand] = None
        # Battery monitor (S1-3). SIM backends get simulated telemetry; any other
        # backend has no telemetry source yet (E4), so the monitor stays UNKNOWN
        # and arming is refused. NOT verified physical protection (R18).
        thresholds = BatteryThresholds.from_config(self.config)
        self.battery = battery_monitor or (UncalibratedTelemetryMonitor() if self._telemetry_only
                                          else BatteryMonitor(thresholds))
        # E4.8: with a non-simulated board the board's own report is the only battery truth.
        # #155: selected by HAL type, never by the board-reported backend_name() string. Reads the cache only.
        _cached = getattr(self.motor_hal, 'board_snapshot_cached', None)
        self._prefetch = getattr(self.motor_hal, 'refresh_board_state', None)   # the ONLY telemetry I/O; outside the lock
        if (battery_monitor is None and not self._telemetry_only and callable(_cached) and callable(self._prefetch)
                and self.config['HAL_MOTOR_BACKEND'] != 'sim'):
            self.battery = BoardBatteryMirror(_cached, stale_ms=int(self.config['BATTERY_STALE_MS']))
            self._mirror_active = True
        # A board-backed P32 API must not fabricate a second battery source.
        # Its actual board samples will be forwarded by the E4.8 telemetry integration.
        local_sim_source = not self._telemetry_only or self.config['HAL_MOTOR_BACKEND'] == 'sim'
        if battery_source is None and thresholds is not None and self.motor_hal.backend_name() == 'sim' and local_sim_source:
            try:
                battery_source = SimulatedBatterySource(thresholds, profile=self.config['BATTERY_SIM_PROFILE'])
            except ValueError as exc:
                # Fail closed: no telemetry source, so the monitor stays UNKNOWN and arming is refused.
                logger.error('Battery simulation unavailable: %s', exc)
                battery_source = None
        self.battery_source = battery_source
        self.battery_alarm = False
        self.battery_events = []

    def _prefetch_board_report(self) -> None:
        """Refresh the board's battery report outside the arbiter lock (rate-limited by the HAL; failures age out)."""
        if callable(self._prefetch):
            try:
                self._prefetch()
            except Exception:
                logger.warning('board report prefetch failed', exc_info=True)

    def _poll_battery(self) -> None:
        """Feed due telemetry, detect staleness and apply the battery policy.

        The policy is applied after *every* buffered sample, with the armed state
        refreshed each time, so a LOW or latched condition confirmed inside a
        drained buffer zeroes and disarms even if later samples recover (PR #99 review).
        """
        now = self.battery.now_ms()
        if self.battery_source is not None:
            for t_ms, mv in self.battery_source.poll(now):
                armed = self.motor_hal.get_state().armed
                # Staleness is checked at each sample's timestamp before it is used.
                self.battery.on_sample(mv, t_ms, armed=armed)
                self._apply_battery_policy()
        self.battery.tick(self.motor_hal.get_state().armed, now)
        self._apply_battery_policy()

    def _apply_battery_policy(self) -> None:
        latched = self.battery.latched is not None
        if latched and not self._battery_latch_seen:
            self._emit('battery_latched')
        self._battery_latch_seen = latched
        armed = self.motor_hal.get_state().armed
        action = self.battery.required_action(armed)
        self.battery_alarm = action == BatteryAction.ALARM
        if action == BatteryAction.FAULT and armed:
            self._zero_and_disarm()
            self.battery_events.append(('battery_fault', self.battery.state.value))
            logger.error('Battery %s: zero output, latched FAULT', self.battery.state.value)
        elif action == BatteryAction.DISARM:
            self._zero_and_disarm()
            self.battery_events.append(('battery_low_disarm', self.battery.state.value))
            logger.warning('Battery LOW while armed: zero output, DISARMED')

    def _emit(self, *event) -> None:
        if self._on_event is not None:
            self._on_event(*event)

    def _shutdown_blocked(self) -> Dict[str, object]:
        return {'status': 'blocked', 'code': 'E_SHUTDOWN', 'message': 'control is shut down'}

    def _control_state(self) -> str:
        """SHUTDOWN (terminal) > ESTOP > FAULT > DISARMED > ARMED (interface 3.2a)."""
        if self._shutdown:
            return 'SHUTDOWN'
        if self.estop_latched:
            return 'ESTOP'
        if self.battery.latched is not None:
            return 'FAULT'
        return 'ARMED' if self.motor_hal.get_state().armed else 'DISARMED'

    def current_epoch(self) -> int:
        """The epoch a command must carry to be applied (read without the lock)."""
        return self.arm_epoch

    def _leave_armed(self) -> None:
        """Every transition out of ARMED advances the epoch, fencing older commands."""
        self.arm_epoch += 1

    def _stale(self, epoch: Optional[int]) -> Optional[Dict[str, object]]:
        if epoch is not None and epoch != self.arm_epoch:
            return {'status': 'blocked', 'code': 'E_SESSION',
                    'message': f'stale command (epoch {epoch}, current {self.arm_epoch})'}
        return None

    def _hal_failure(self, exc: Exception) -> Dict[str, object]:
        """A HAL error mid-command leaves no previous output running: zero and disarm."""
        logger.error('Motor HAL error, zeroing and disarming: %s', exc)
        self._zero_and_disarm()
        return {'status': 'error', 'message': str(exc), 'action': 'zeroed_and_disarmed'}

    def _zero_and_disarm(self) -> None:
        try:
            self.motor_hal.stop()
        except MotorSafetyError as exc:
            logger.error('Motor stop failed: %s', exc)
        self.disarm()

    @_locked
    def clear_battery_fault(self) -> Dict[str, object]:
        """Operator clear of a latched battery fault (needs the dwell to have elapsed).

        Rejected while E-stop is latched: ESTOP outranks FAULT (interface 3.2a)."""
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        if self.estop_latched:
            return {'status': 'blocked', 'code': 'E_ESTOP', 'message': 'clear E-Stop first'}
        self._poll_battery()
        was_latched = self.battery.latched is not None
        ok, reason = self.battery.clear_fault()
        if ok:
            self._battery_latch_seen = self.battery.latched is not None
            if was_latched and not self._battery_latch_seen:  # a no-op clear is not a recovery
                self._emit('battery_clear')
        return {'status': 'cleared' if ok else 'blocked', 'message': reason}

    @_locked(prefetch=False)
    def shutdown(self) -> Dict[str, object]:
        """Terminal stop for process exit: latch SHUTDOWN, then zero output and disarm.

        The latch is set first, inside the same critical section, so no arm or motion
        command from another thread can restore output afterwards (PR #103 review)."""
        self._shutdown = True
        self._emit('shutdown')
        self._abort_characterization('shutdown')
        self.autonomy_command = None
        self._zero_and_disarm()
        return {'status': 'shutdown'}

    def _characterization_blocked(self) -> Dict[str, object]:
        return {'status': 'blocked', 'code': 'E_MODE', 'message': 'characterization session active'}

    @_locked
    def begin_characterization(self, owner) -> Dict[str, object]:
        """Reserve the arbiter for one simulated BENCH characterization session (P34, L1 SIM only).

        Refused unless the arbiter is disarmed, E-stop is clear, the process is a SIM-mode
        configuration, not in the P32 telemetry-only policy, and no session is already
        active. While reserved, ordinary arm/drive/head/autonomy requests are blocked; STOP,
        disarm and E-stop stay available. ``owner.abort(reason)`` is called on E-stop and shutdown.
        """
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        if self._shutdown:
            return self._shutdown_blocked()
        if self.config.mode != 'SIM':
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'characterization is SIM-only at L1'}
        if self.estop_latched:
            return {'status': 'blocked', 'message': 'E-Stop is latched'}
        if self.motor_hal.get_state().armed:
            return {'status': 'blocked', 'message': 'disarm before characterization'}
        if self._characterization is not None:
            return self._characterization_blocked()
        self._characterization = owner
        return {'status': 'ok'}

    @_locked(prefetch=False)
    def end_characterization(self, owner) -> None:
        if self._characterization is owner:
            self._characterization = None

    def _abort_characterization(self, reason: str) -> None:
        owner = self._characterization
        if owner is not None:
            try:
                owner.abort(reason)
            except Exception:          # an owner failure must never block a safety transition
                logger.exception('characterization abort failed')
            self._characterization = None     # an aborted session never keeps the reservation (no leak if end() is forgotten)

    @_locked
    def get_state(self) -> ControlState:
        """Return current control state for API/UI status updates."""
        self._poll_battery()
        current_mode = 'disabled'
        active_behavior = None
        if self.motor_hal.get_state().armed:
            if self._manual_has_priority() or self.autonomy_command is None:
                current_mode = 'manual'
            else:
                current_mode = 'autonomous'
                active_behavior = self.autonomy_command.behavior

        return ControlState(
            armed=self.motor_hal.get_state().armed,
            estop_latched=self.estop_latched,
            mode=current_mode,
            deadman_triggered=self.deadman_triggered,
            linear_mps=self.last_linear,
            angular_rps=self.last_angular,
            lateral_mps=self.last_lateral,
            max_linear_speed=self.max_linear_speed,
            max_angular_speed=self.max_angular_speed,
            active_behavior=active_behavior,
            motor_backend=self.motor_hal.backend_name(),
            motor_disabled_channels=self.motor_hal.disabled_channels(),
            motor_degraded=bool(self.motor_hal.disabled_channels()),
            motor_degraded_reason=self.motor_hal.degraded_reason(),
            head_pan_deg=self.head_hal.get_state().position.pan_deg,
            head_tilt_deg=self.head_hal.get_state().position.tilt_deg,
            head_pan_min_deg=self.head_hal.calibration.pan_min_deg,
            head_pan_max_deg=self.head_hal.calibration.pan_max_deg,
            head_tilt_min_deg=self.head_hal.calibration.tilt_min_deg,
            head_tilt_max_deg=self.head_hal.calibration.tilt_max_deg,
            head_backend=self.head_hal.backend_name(),
            battery=self.battery.snapshot(),
            battery_alarm=self.battery_alarm,
            control_state=self._control_state(),
            arm_epoch=self.arm_epoch,
            arbiter_telemetry_only=self._telemetry_only,
        )

    @_locked
    def arm(self) -> Dict[str, object]:
        """Arm control path unless E-Stop is latched."""
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        if self._characterization is not None:
            return self._characterization_blocked()
        if self._shutdown:
            return self._shutdown_blocked()
        if self.estop_latched:
            return {'status': 'blocked', 'message': 'Cannot arm while E-Stop is latched'}
        reason = self._config_guard() if self._config_guard is not None else None
        if reason:
            return {'status': 'blocked', 'code': 'E_CONFIG', 'message': f'Cannot arm: {reason}'}
        self._poll_battery()
        permitted, reason = self.battery.arm_permitted()
        if not permitted:
            return {'status': 'blocked', 'message': f'Cannot arm: {reason}'}

        # Every epoch starts from zero output: a repeated arm while moving must not
        # leave the previous epoch's output running (its commands are now stale).
        # The HAL logs and swallows a failed zero write, so check its flag too: never
        # start an epoch while the previous output may still be applied (PR #103 review).
        try:
            self.motor_hal.stop()
            stop_failed = getattr(self.motor_hal, 'last_stop_failed', False)
        except MotorSafetyError as exc:
            logger.error('Motor stop before arm failed: %s', exc)
            stop_failed = True
        if stop_failed:
            self._zero_and_disarm()
            return {'status': 'error', 'code': 'E_HAL',
                    'message': 'Cannot arm: zero output could not be confirmed; disarmed'}
        self.last_linear = 0.0
        self.last_angular = 0.0
        self.last_lateral = 0.0
        self.autonomy_command = None
        try:
            self.motor_hal.arm()
        except MotorSafetyError as exc:
            # The board refused (battery, link, fault, lease...) or is unreachable: stay disarmed.
            logger.error('Motor arm refused: %s', exc)
            self.last_linear = 0.0
            self.last_angular = 0.0
            self.last_lateral = 0.0
            return {'status': 'blocked', 'message': f'Cannot arm: {exc}'}
        self.arm_epoch += 1
        self.deadman_triggered = False
        self.last_heartbeat = time.monotonic()
        self.last_manual_input = 0.0
        return {'status': 'armed', 'arm_epoch': self.arm_epoch}

    @_locked(prefetch=False)
    def disarm(self) -> Dict[str, object]:
        """Disarm control path and stop all motion."""
        self._abort_characterization('disarm')
        was_armed = self.motor_hal.get_state().armed
        try:
            self.motor_hal.disarm()
        except MotorSafetyError as exc:
            logger.error('Motor disarm failed: %s', exc)
        self.last_linear = 0.0
        self.last_angular = 0.0
        self.last_lateral = 0.0
        self.autonomy_command = None
        if was_armed:
            self._leave_armed()
        return {'status': 'disarmed'}

    @_locked(prefetch=False)
    def engage_estop(self) -> Dict[str, object]:
        """Latch E-Stop and force immediate stop/disarm."""
        self.estop_latched = True
        self._emit('estop')
        self._abort_characterization('estop')
        self._leave_armed()
        try:
            # A board-backed HAL latches the board's own E-stop (survives sessions, E4.11).
            getattr(self.motor_hal, 'estop', self.motor_hal.disarm)()
        except MotorSafetyError as exc:
            logger.error('Motor E-Stop/disarm failed: %s', exc)
        self.last_linear = 0.0
        self.last_angular = 0.0
        self.last_lateral = 0.0
        self.autonomy_command = None
        return {'status': 'estop_engaged'}

    @_locked
    def clear_estop(self) -> Dict[str, object]:
        """Clear E-Stop latch, keeping motors disarmed until explicit arm.

        If a battery fault is still latched the state becomes FAULT, not DISARMED."""
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        clear = getattr(self.motor_hal, 'clear_estop', None)
        if clear is not None:
            try:
                clear()
            except MotorSafetyError as exc:
                # The board keeps the latch (and so do we): clearing needs a valid board-side grant.
                logger.error('Board E-Stop clear refused: %s', exc)
                return {'status': 'blocked', 'message': f'Cannot clear E-Stop: {exc}'}
        self.estop_latched = False
        self.deadman_triggered = False
        self._emit('estop_clear')
        return {'status': 'estop_cleared', 'control_state': self._control_state()}

    @_locked
    def heartbeat(self) -> None:
        """Record liveness signal from active control client."""
        self.last_heartbeat = time.monotonic()
        if self._telemetry_only:
            return  # no lease renewal, even with a stale local HAL epoch
        renew = getattr(self.motor_hal, 'renew_lease', None)
        if renew is not None:
            renew()
        # Clear deadman trigger when heartbeat is received (safety re-enabled)
        if self.deadman_triggered:
            self.deadman_triggered = False

    @_locked
    def apply_drive(self, linear_mps: float, angular_rps: float, epoch: Optional[int] = None,
                    lateral_mps: float = 0.0) -> Dict[str, object]:
        """Validate and route manual drive command through motor HAL.

        ``epoch`` is the arm epoch the command was issued under (tagged on receipt);
        a command from an earlier epoch is rejected with E_SESSION."""
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        if self._characterization is not None:
            return self._characterization_blocked()
        if self._shutdown:
            return self._shutdown_blocked()
        self._poll_battery()
        self._enforce_deadman()
        if self.estop_latched:
            return {'status': 'blocked', 'message': 'E-Stop is latched'}
        if not self.motor_hal.get_state().armed:
            return {'status': 'ignored', 'message': 'Robot is disarmed'}
        stale = self._stale(epoch)
        if stale is not None:
            return stale

        linear = _clamp(linear_mps, -self.max_linear_speed, self.max_linear_speed)
        angular = _clamp(angular_rps, -self.max_angular_speed, self.max_angular_speed)
        lateral = _clamp(lateral_mps, -self.max_linear_speed, self.max_linear_speed)

        try:
            self.motor_hal.set_velocity(VelocityCommand(linear_mps=linear, angular_rps=angular, lateral_mps=lateral))
        except MotorSafetyError as exc:
            return self._hal_failure(exc)

        self.last_linear = linear
        self.last_angular = angular
        self.last_lateral = lateral
        self.last_manual_input = time.monotonic()
        return {
            'status': 'ok',
            'linear_mps': linear,
            'lateral_mps': lateral,
            'angular_rps': angular,
            'mode': 'manual',
        }

    @_locked
    def apply_autonomy(self, command: BehaviorCommand) -> Dict[str, object]:
        """Apply autonomous behavior command unless manual control has priority."""
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        if self._characterization is not None:
            return self._characterization_blocked()
        if self._shutdown:
            return self._shutdown_blocked()
        self._poll_battery()
        self._enforce_deadman()
        self.heartbeat()
        if self.estop_latched:
            return {'status': 'blocked', 'message': 'E-Stop is latched'}
        if not self.motor_hal.get_state().armed:
            return {'status': 'ignored', 'message': 'Robot is disarmed'}
        if self._manual_has_priority():
            return {'status': 'overridden', 'message': 'manual_control_active'}

        linear = _clamp(command.linear_mps, -self.max_linear_speed, self.max_linear_speed)
        angular = _clamp(command.angular_rps, -self.max_angular_speed, self.max_angular_speed)
        try:
            self.motor_hal.set_velocity(VelocityCommand(linear_mps=linear, angular_rps=angular))
        except MotorSafetyError as exc:
            return self._hal_failure(exc)

        self.autonomy_command = BehaviorCommand(
            behavior=command.behavior,
            linear_mps=linear,
            angular_rps=angular,
        )
        self.last_linear = linear
        self.last_angular = angular
        self.last_lateral = 0.0
        return {
            'status': 'ok',
            'mode': 'autonomous',
            'behavior': command.behavior,
            'linear_mps': linear,
            'angular_rps': angular,
        }

    @_locked
    def apply_head(self, pan_deg: float, tilt_deg: float) -> Dict[str, object]:
        """Apply safe camera head pan/tilt command."""
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        if self._characterization is not None:
            return self._characterization_blocked()
        if self._shutdown:
            return self._shutdown_blocked()
        if self.estop_latched:
            return {'status': 'blocked', 'message': 'E-Stop is latched'}

        try:
            position = self.head_hal.set_position(HeadPosition(pan_deg=pan_deg, tilt_deg=tilt_deg))
        except HeadSafetyError as exc:
            return {'status': 'error', 'message': str(exc)}

        return {
            'status': 'ok',
            'pan_deg': position.pan_deg,
            'tilt_deg': position.tilt_deg,
        }

    @_locked
    def center_head(self) -> Dict[str, object]:
        """Center camera head to configured neutral position."""
        if self._telemetry_only:
            return {'status': 'blocked', 'code': 'E_MODE', 'message': 'SIM telemetry-only policy'}
        if self._characterization is not None:
            return self._characterization_blocked()
        if self._shutdown:
            return self._shutdown_blocked()
        if self.estop_latched:
            return {'status': 'blocked', 'message': 'E-Stop is latched'}

        try:
            position = self.head_hal.center()
        except HeadSafetyError as exc:
            return {'status': 'error', 'message': str(exc)}

        return {
            'status': 'ok',
            'pan_deg': position.pan_deg,
            'tilt_deg': position.tilt_deg,
        }

    @_locked(prefetch=False)
    def stop(self) -> Dict[str, object]:
        """Stop motion while preserving arm state."""
        self._abort_characterization('stop')
        try:
            self.motor_hal.stop()
        except MotorSafetyError as exc:
            logger.error('Motor stop failed: %s', exc)
        self.last_linear = 0.0
        self.last_angular = 0.0
        self.last_lateral = 0.0
        self.autonomy_command = None
        return {'status': 'stopped'}

    @_locked(prefetch=False)
    def on_disconnect(self) -> Dict[str, object]:
        """Safety behavior when the control channel disconnects or is taken over.

        Zero output and DISARM (interface 4.1): the old session's commands are
        fenced by the epoch change and a new session must arm explicitly."""
        self._abort_characterization('on_disconnect')
        self.deadman_triggered = True
        result = self.stop()
        self.disarm()
        result['disarmed'] = True
        return result

    def _mirror_board_estop(self) -> None:
        """An E-stop the board latched on its own (physical key, E4.9) becomes the API's E-stop too, so the UI says
        E-STOP instead of a confusing refusal. Clearing still needs the board's grant and the key released."""
        poll = getattr(self.motor_hal, 'board_estop_cached', None) or getattr(self.motor_hal, 'board_estop_latched', None)
        if poll is None or self.estop_latched or self._shutdown:
            return
        if poll():
            logger.warning('Board reports an E-stop (physical key or board source): mirroring it')
            self.engage_estop()

    @_locked
    def check_safety(self) -> None:
        """Public hook for timers/loops: board E-stop (physical key), battery policy, then deadman timeout."""
        self._mirror_board_estop()
        self._poll_battery()
        self._enforce_deadman()

    def _enforce_deadman(self) -> None:
        """Stop motion if heartbeat timeout is exceeded while armed."""
        if not self.motor_hal.get_state().armed:
            return
        if (time.monotonic() - self.last_heartbeat) > self.deadman_timeout_s:
            self.deadman_triggered = True
            self.stop()

    def _manual_has_priority(self) -> bool:
        """Manual commands always outrank autonomy for a short override window."""
        if self.last_manual_input <= 0:
            return False
        return (time.monotonic() - self.last_manual_input) <= self.manual_override_timeout_s
