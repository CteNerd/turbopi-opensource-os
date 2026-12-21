# E1.5: Vendor-service containment (public summary)

- Status: **HOLD** (P21, P30; re-review 2026-12-22). Not executed. Per R18, containment is **not** justified by simulated battery monitoring, and stays on hold with all powered testing. It may be reconsidered only together with an approved physical battery-protection plan (ADR-0012 R18).
- Level: L0, non-actuating ([ADR-0012](./adr/0012-hardware-authorization-levels.md)). The actuator battery switch stays OFF throughout.
- The detailed procedure is kept in the owner's private storage, per review remediation R05: exact units, vendor behaviour, commands, captured states and rollback. This summary stays at the architecture and remediation level.

## Purpose
The vendor image starts vendor software alongside our runtime. Containment on the **recovery card only** removes:
- a second, uncoordinated writer to the motor controller (contrary to ADR-0004);
- vendor network services that are outside our security model (ADR-0006);
- vendor code paths that can actuate outside our safety arbiter, at start-up and on a physical key press.

## Method (how the v2 procedure addresses review R04)

| R04 requirement | How it is met |
|---|---|
| Inventory exact states, activation mechanisms, dependencies | Captured per unit: load, enablement and preset state, run state, restart policy, user, activation path. Sockets, timers, paths, user units, autostart, cron and rc.local were checked. One root-only check remains as a pre-step. |
| Verified local console recovery | A precondition: a local display, keyboard and working privileged shell are confirmed by the owner before the first step |
| Individual execution with checkpoints | One unit per step. Each step has a checkpoint (unit state, processes, device ownership, listeners, health, SSH and Wi-Fi). Stop on any deviation. |
| No unverified guarantees | Wi-Fi and SSH continuity are *verified at each checkpoint*, not assumed. Actuator power-off is established only by the owner's physical check, because telemetry cannot confirm it. |
| Record loss of vendor battery monitoring | Recorded explicitly. Per R18, the loss **cannot** be offset by simulation. Containment stays on hold until a physical battery-protection plan is approved (P24, P30). |
| Rollback restores captured state, needs owner approval, keeps physical isolation | The rollback is generated from the before-capture and runs per step in reverse. Previously disabled units are left untouched, and "preset" commands are never used, because the vendor presets would enable extra units. The battery must be OFF during rollback, because vendor start-up code actuates. |
| Rollback execution versus acceptance | Reconciled: acceptance requires a reviewed, capture-derived rollback. Executing it is optional and separately approved. |
| Reboot is a separate approval | Yes. Boot-time actuation cannot be observed at L0 and is re-checked at L2. |

## Prerequisites before approval
1. Independent review of the private v2 procedure.
2. A physical battery-protection plan (ADR-0012 R18). The simulated monitor (S1-3) does **not** satisfy this prerequisite.
3. Local console verified on the day.
