# ADR-0004: `jarvis-board` as the exclusive software owner of motion hardware

- Status: Accepted (direction). Interface details are Proposed.
- Date: 2026-12-21

## Context
Today the vendor application and our API both open the expansion-board serial link. The vendor process actuates servos and the buzzer at boot, and it exposes control paths that bypass the arbiter. Multiple SDK instances also split received telemetry frames between them.

## Decision
1. `jarvis-board` is the **only** software permitted to communicate with motion-control hardware: the expansion-board serial link (motors, PWM and bus servos, buzzer) and any future motor-power interlock GPIO.
2. Exclusivity is enforced by the OS, not by convention:
   - A dedicated system user, `jarvis-board`.
   - The udev rule makes the serial device node `jarvis-board:jarvis-board 0600`.
   - No other service user belongs to `dialout`.
   - `jarvis-board` takes an exclusive lock on the device (`TIOCEXCL` + `flock`) and refuses to start if the lock is held.
   - The vendor application and its helpers are not installed on the JARVIS image, and are disabled on the reference environment after imaging (E1).
3. The arbiter in `jarvis-api` reaches hardware only through `jarvis-board`'s local Unix-socket API ([interface](../JARVIS_BOARD_INTERFACE.md)). The socket permissions admit only the `jarvis-api` user.
4. `jarvis-board` enforces, independently of its client:
   - Motion leases (expiry means zero duty).
   - Duty and slew limits.
   - Servo pulse bounds from calibration.
   - Arming that requires a fresh client arm plus non-fault telemetry.
   - Refusal to arm below the battery threshold.
   - No auto-resume after fault, reset, or reconnect.
5. **A watchdog inside `jarvis-board` is not a safety guarantee against `jarvis-board`'s own failure.** That guarantee is ADR-0005.

## Consequences
- One serial reader means coherent telemetry: battery, IMU, keys.
- A board-protocol implementation is needed, gated by ADR-0008. Until then, an interim backend may load the vendor SDK from private on-device storage. It runs only inside `jarvis-board`, and only in BENCH mode.
- Non-motion I2C sensors may be owned by `jarvis-board` or by a separate sensor service. The default is `jarvis-board`, to keep one hardware owner.

## Verification
- With `jarvis-board` running, opening the device as any other user fails.
- A second `jarvis-board` instance refuses to start.
- An audit (`fuser`/`lsof`) shows a single owner.
- The lease-expiry test shows zero duty within the bound after the client stops renewing.
