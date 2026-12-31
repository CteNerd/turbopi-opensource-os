"""Board-backed motor and head HALs (E4.3, ADR-0004).

These adapters are the arbiter's only route to motion hardware. They speak the jarvis-board wire contract
through ``board.client.BoardClient``; they contain no vendor SDK, device path or calibration of their own
beyond the arbiter's unit normalisation. Limits, leases, battery policy and wheel mapping are enforced by the
board, not here.

SIM convention (unverified, P34): arbiter ``angular_rps`` > 0 turns right, the board's ``wz`` > 0 turns left,
so ``wz = -angular``. Polarity for hardware is characterised under #105, never assumed.
"""
import logging
import threading
import time
from typing import Dict, Optional, Tuple

from board.client import BoardClient, BoardLinkError, BoardRejected, load_grant_key
from config.schema import LEASE_MAX_MS
from config import get_config
from hal.head import BaseHeadHAL, HeadCalibration, HeadSafetyError
from hal.motor import BaseMotorHAL, MotorCalibration, MotorSafetyError, MotorState, VelocityCommand

logger = logging.getLogger(__name__)
HEAD_MOVE_MS = 150

_links: Dict[str, BoardClient] = {}
_links_lock = threading.Lock()


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def board_link(cfg, error_cls=MotorSafetyError) -> BoardClient:
    """One shared control session per socket path (motor and head share the arm epoch)."""
    path, key_file = cfg['BOARD_SOCKET'], cfg['BOARD_GRANT_KEY_FILE']
    if not path or not key_file:
        raise error_cls('E_CONFIG: BOARD_SOCKET and BOARD_GRANT_KEY_FILE are required for the board backend')
    with _links_lock:
        link = _links.get(path)
        if link is None:
            try:
                expected = {'mode': cfg.mode, 'lease_ceiling_ms': LEASE_MAX_MS,
                            'evidence_ids': [x.strip() for x in str(cfg.get('JARVIS_EVIDENCE_IDS', '')).split(',') if x.strip()]}
                link = BoardClient(path, load_grant_key(key_file), expected=expected)
            except (OSError, ValueError) as exc:
                raise error_cls(f'E_CONFIG: grant key unusable: {exc}') from exc
            _links[path] = link
    try:
        link.connect()
    except (BoardLinkError, BoardRejected) as exc:
        raise error_cls(str(exc)) from exc
    return link


def reset_board_links() -> None:
    with _links_lock:
        for link in _links.values():
            link.close()
        _links.clear()


class BoardMotorHAL(BaseMotorHAL):
    def __init__(self, client: BoardClient, calibration: Optional[MotorCalibration] = None, config=None):
        cfg = config or get_config()
        super().__init__(calibration=calibration or MotorCalibration.from_config(cfg))
        self.client = client
        lease_cfg = int(cfg['CONTROL_LEASE_MS'])
        lease_max = int(client.limits.get('lease_max_ms', lease_cfg) or lease_cfg)
        self.lease_ms = max(1, min(lease_cfg, lease_max))
        self.last_stop_failed = False
        self._last_vec = (0.0, 0.0, 0.0)
        self._last_sent = 0.0
        self._snapshot_at = -1e9
        self._snapshot = None
        self._board_estop = False
        self._clock = time.monotonic             # injectable for deterministic tests

    def backend_name(self) -> str:
        return self.client.backend or 'board'

    def _lost(self) -> None:
        self._state = MotorState(armed=False)
        self._last_vec = (0.0, 0.0, 0.0)

    def arm(self) -> None:
        try:
            self.client.arm(self.lease_ms)
        except (BoardLinkError, BoardRejected) as exc:
            self._lost()
            raise MotorSafetyError(str(exc)) from exc
        self._state = MotorState(armed=True)
        self._last_vec = (0.0, 0.0, 0.0)
        self._last_sent = time.monotonic()

    def disarm(self) -> None:
        self._lost()
        try:
            with self.client.priority():
                self.client.disarm()
        except (BoardLinkError, BoardRejected) as exc:
            raise MotorSafetyError(str(exc)) from exc

    def stop(self) -> None:
        self.last_stop_failed = False
        self._last_vec = (0.0, 0.0, 0.0)
        if self._state.armed:
            try:
                with self.client.priority():
                    self.client.stop()
            except BoardRejected as exc:
                if exc.code in ('E_STATE', 'E_ESTOP', 'E_FAULT', 'E_SESSION'):
                    self._lost()               # the board already left ARMED: output is zero
                else:
                    self.last_stop_failed = True
                    logger.error('Board stop refused: %s', exc)
            except BoardLinkError as exc:
                self.last_stop_failed = True   # the lease expiry zeroes output; the arbiter will not re-arm on it
                self._lost()
                logger.error('Board stop failed: %s', exc)
        self._state = MotorState(armed=self._state.armed)

    def set_velocity(self, command: VelocityCommand) -> Tuple[float, float]:
        if not self._state.armed:
            raise MotorSafetyError('Motors are disarmed')
        vx = _clamp(command.linear_mps / self.calibration.max_linear_speed, -1.0, 1.0)
        vy = _clamp(command.lateral_mps / self.calibration.max_linear_speed, -1.0, 1.0)
        wz = -_clamp(command.angular_rps / self.calibration.max_angular_speed, -1.0, 1.0)
        try:
            self.client.drive(vx, vy, wz, self.lease_ms)
        except (BoardLinkError, BoardRejected) as exc:
            self._lost()
            raise MotorSafetyError(str(exc)) from exc
        self._last_vec = (vx, vy, wz)
        self._last_sent = time.monotonic()
        self._state = MotorState(armed=True, last_command=command)
        return (vx, vx)

    def renew_lease(self) -> None:
        """Called on operator heartbeat: re-send the last command so an idle but live operator keeps the lease."""
        if not self._state.armed or (time.monotonic() - self._last_sent) * 1000 < self.lease_ms / 4:
            return
        try:
            self.client.drive(*self._last_vec, self.lease_ms)
            self._last_sent = time.monotonic()
        except (BoardLinkError, BoardRejected) as exc:
            self._lost()
            logger.error('Lease renewal failed: %s', exc)

    def refresh_board_state(self, max_age_s: float = 0.25) -> None:
        """ONE rate-limited, interruptible state read feeding both the battery report and the board E-stop flag. This is
        the only telemetry I/O; the arbiter calls it OUTSIDE its lock (#155). A safety command abandons it at once."""
        now = self._clock()
        if now - getattr(self, '_snapshot_at', -1e9) < max_age_s:
            return
        self._snapshot_at = now
        try:
            snap = self.client.get_state(interruptible=True)
        except (BoardLinkError, BoardRejected):
            self._snapshot = None                  # a dead link ages out to STALE; lease expiry covers the board side
            return
        self._snapshot = snap
        self._board_estop = bool(snap.get('estop')) if isinstance(snap, dict) else self._board_estop

    def board_estop_cached(self) -> bool:
        """The last read board E-stop flag; never performs I/O."""
        return self._board_estop

    def board_estop_latched(self, max_age_s: float = 0.25) -> bool:
        """True when the BOARD holds an E-stop (e.g. the physical key), whatever the API believes. Rate-limited."""
        self.refresh_board_state(max_age_s)
        return self._board_estop

    def board_snapshot(self, max_age_s: float = 0.25):
        """The board's own state snapshot (battery, faults), rate-limited. None when the link fails (E4.8 forwarding).

        The API never classifies board data itself: the board owns battery policy; this only carries its report."""
        self.refresh_board_state(max_age_s)
        return getattr(self, '_snapshot', None)

    def board_snapshot_cached(self):
        """The last fetched report; never performs I/O (#155). Callers refresh via ``board_snapshot`` outside locks."""
        return getattr(self, '_snapshot', None)

    def estop(self) -> None:
        self._lost()
        try:
            with self.client.priority():
                self.client.estop('api')
        except (BoardLinkError, BoardRejected) as exc:
            raise MotorSafetyError(str(exc)) from exc

    def clear_estop(self) -> None:
        try:
            self.client.clear_estop()
            self._board_estop, self._snapshot_at = False, -1e9   # a cleared latch must never be re-read from a stale cache
        except BoardRejected as exc:
            if exc.code != 'E_STATE':          # the board holds no E-stop latch: nothing to clear there
                raise MotorSafetyError(str(exc)) from exc
            self._board_estop, self._snapshot_at = False, -1e9
        except BoardLinkError as exc:
            raise MotorSafetyError(str(exc)) from exc

    def _apply_outputs(self, left_output: float, right_output: float) -> None:  # pragma: no cover
        raise MotorSafetyError('board backend commands the board, not wheels')


class BoardHeadHAL(BaseHeadHAL):
    def __init__(self, client: BoardClient, calibration: Optional[HeadCalibration] = None, config=None):
        cfg = config or get_config()
        super().__init__(calibration=calibration or HeadCalibration.from_config(cfg))
        self.client = client

    def backend_name(self) -> str:
        return self.client.backend or 'board'

    def _apply_position(self, position) -> None:
        try:
            self.client.head(position.pan_deg, position.tilt_deg, HEAD_MOVE_MS)
        except (BoardLinkError, BoardRejected) as exc:
            raise HeadSafetyError(str(exc)) from exc
