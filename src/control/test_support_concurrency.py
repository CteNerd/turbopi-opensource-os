"""Shared helpers for the S1-4 concurrency and fault-injection tests.

Named ``test_*`` so the release tarball excludes it; it defines no tests itself.
Logic verification only (ADR-0005): passing these tests is not evidence of
physical safety.
"""

import threading

from control.arbiter import ControlArbiter
from hal.motor import MotorSafetyError, SimulatedMotorHAL


class RecordingMotorHAL(SimulatedMotorHAL):
    """Simulated HAL that logs arm, disarm and every output, in order.

    The arbiter only calls the HAL under its lock, so the log order is the real
    order of effects. ``fail_next`` makes the next non-zero output raise
    (deterministic HAL fault injection). ``block_nonzero`` pauses inside a
    non-zero output until released (deterministic interleaving).
    """

    def __init__(self, calibration=None):
        super().__init__(calibration=calibration)
        self.log = []
        self._log_lock = threading.Lock()
        self.fail_next = False
        self.fail_zero_next = False  # one-shot failure of a zero write
        self.block_nonzero = None   # threading.Event to wait on, or None
        self.entered_nonzero = threading.Event()
        self.block_disarm = None
        self.entered_disarm = threading.Event()

    def mark(self, *event):
        with self._log_lock:
            self.log.append(event)

    def arm(self):
        super().arm()
        self.mark('arm')

    def disarm(self):
        if self.block_disarm is not None:
            self.entered_disarm.set()
            self.block_disarm.wait(5)
        super().disarm()
        self.mark('disarm')

    def _apply_outputs(self, left_output, right_output):
        nonzero = abs(left_output) > 1e-12 or abs(right_output) > 1e-12
        if not nonzero and self.fail_zero_next:
            self.fail_zero_next = False
            self.mark('zero_fault')
            raise MotorSafetyError('injected zero-write fault (synthetic)')
        if nonzero and self.fail_next:
            self.fail_next = False
            self.mark('hal_fault')
            raise MotorSafetyError('injected HAL fault (synthetic)')
        if nonzero and self.block_nonzero is not None:
            self.entered_nonzero.set()
            self.block_nonzero.wait(5)
        super()._apply_outputs(left_output, right_output)
        self.mark('out', left_output, right_output)

    def nonzero_outputs(self):
        return [e for e in self.log if e[0] == 'out' and (abs(e[1]) > 1e-12 or abs(e[2]) > 1e-12)]


def MarkedArbiter(motor_hal, **kwargs):
    """Production ControlArbiter with its event hook writing into the HAL log.

    No subclass and no extra locking: the hook is called from inside the arbiter's
    own critical sections, so the tests verify the production synchronization
    (PR #103 review).
    """
    return ControlArbiter(motor_hal=motor_hal, on_event=motor_hal.mark, **kwargs)


class InvariantViolation(AssertionError):
    pass


def check_log(log):
    """Walk the effect log and enforce the S1-4 invariants.

    - E-stop always wins: no arm and no non-zero output while E-stop is latched.
    - No drive after disarm: non-zero output only while armed.
    - No arm while a battery fault is latched; no arm and no output after shutdown.
    """
    estopped = armed = battery_latched = shut = False
    for i, event in enumerate(log):
        kind = event[0]
        if kind == 'shutdown':
            shut = True
        elif kind == 'estop':
            estopped = True
        elif kind == 'estop_clear':
            estopped = False
        elif kind == 'battery_latched':
            battery_latched = True
        elif kind == 'battery_clear':
            battery_latched = False
        elif kind == 'arm':
            if shut:
                raise InvariantViolation(f'arm after shutdown at log[{i}]')
            if estopped:
                raise InvariantViolation(f'arm while E-stop latched at log[{i}]')
            if battery_latched:
                raise InvariantViolation(f'arm while battery fault latched at log[{i}]')
            armed = True
        elif kind == 'disarm':
            armed = False
        elif kind == 'out' and (abs(event[1]) > 1e-12 or abs(event[2]) > 1e-12):
            if shut:
                raise InvariantViolation(f'non-zero output after shutdown at log[{i}]: {event}')
            if estopped:
                raise InvariantViolation(f'non-zero output after E-stop at log[{i}]: {event}')
            if not armed:
                raise InvariantViolation(f'non-zero output while disarmed at log[{i}]: {event}')
    return True


def check_snapshot(state):
    """A state snapshot must be internally consistent (no torn reads)."""
    d = state if isinstance(state, dict) else state.to_dict()
    moving = abs(d['linear_mps']) > 1e-12 or abs(d['angular_rps']) > 1e-12
    if d['estop_latched'] and (d['armed'] or moving):
        raise InvariantViolation(f'torn snapshot: E-stop latched but armed/moving: {d}')
    if not d['armed'] and moving:
        raise InvariantViolation(f'torn snapshot: disarmed but moving: {d}')
    if d['control_state'] == 'SHUTDOWN':
        return True
    expected = ('ESTOP' if d['estop_latched'] else
                'FAULT' if (d.get('battery') or {}).get('latched') else
                'ARMED' if d['armed'] else 'DISARMED')
    if d['control_state'] != expected:
        raise InvariantViolation(f'torn snapshot: control_state {d["control_state"]} != {expected}: {d}')
    return True
