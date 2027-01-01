# jarvis-board OS exclusivity templates (E4.4, ADR-0004)

**Templates only. Not installed, not shipped in release tarballs, and nothing here touches the robot.** They define the OS-level enforcement that makes `jarvis-board` the only process able to talk to the motion hardware. Installing them is a provisioning step (E2/E4.6) that needs the owner's approval and a hardware ADR-0012 level; the values that identify the real device (`@BOARD_UDEV_MATCH@`, `@BOARD_DEVICE_NODE@`) come from private hardware evidence and must never be committed.

| File | Enforces |
|---|---|
| `jarvis-board.sysusers` | Dedicated `jarvis-board` user; separate `jarvis-api` user; an IPC group for the socket. `dialout`/`gpio`/`i2c`/`spi` are not granted to anyone but the board. |
| `99-jarvis-board.rules.in` | The board's device node is `jarvis-board:jarvis-board 0600` (renders after the owner fills in the match). |
| `jarvis-board.service.in` | Runs as `jarvis-board`; `DevicePolicy=closed` with the single board node allowed; no network; read-only system; socket directory `0750` (group = IPC group). |
| `jarvis-board-l2.service.in` | Attended L2 telemetry-only session: same confinement, no `[Install]`, `Restart=no`, conflicts with the normal unit. Refuses to start without an owner-signed session document. |
| `jarvis-api.service.d-board.conf` | The API unit: `DevicePolicy=closed`, no device allowed (so it cannot open the board even as a member of a device group), only the socket group, the same socket path and its own grant-key copy. |

**IPC contract.** The board service's primary group is `jarvis-board-ipc`, so `/run/jarvis-board` (0750) and the socket (0660) are group-owned by the group whose only other member is `jarvis-api`; the daemon additionally checks the peer uid (kernel credentials). The device node remains `jarvis-board:jarvis-board 0600`. **Grant key:** one shared HMAC secret, provisioned once by an owner-run step as two owner-only (0600) files, `/var/lib/jarvis-board/grant.key` and `/var/lib/jarvis-api/board-grant.key` (the loaders refuse group/world-readable files); it is never logged or committed. Real OS verification is gated (see below).

In-daemon enforcement (tested, `src/board/test_exclusivity.py`): instance lock (a second `jarvis-board` refuses and never unlinks a live socket), socket directory closed to "other" and socket created 0600/0660, peer-uid allow-list from kernel credentials (fail closed), and `acquire_device` (`TIOCEXCL` + `flock`, refuses a world-accessible node) which the future hardware backend must use.

**Recovering a latched L2 state (#165 option B, L1 only).** `python -m board.l2_recovery` is offline and separate from any session. It opens no device, runs no adapter and has no socket operation. `draft` prints an unsigned document that names the exact latch file, any incompletely saved latch, the `l2-open` marker and the session history, so it fits one incident only; the owner investigates, reviews and signs it; `apply` retires exactly that state, once, on that boot, and only while no daemon runs. The evidence is archived in the state directory, never deleted. The marker goes last, so an interrupted recovery still refuses the next session. A malformed latch file is always refused and the L2 daemon never overwrites it; **no procedure exists for that case yet**, it needs its own owner decision. **Using it on the robot needs separate owner approval each time**, and the next session still needs its own authorization. Never edit the state directory by hand.

Verification once installed on a robot (owner-run, L2+ only): opening the device as any other user fails; a second `jarvis-board` refuses to start; `fuser`/`lsof` shows a single owner. Until then E4.4 is verified in simulation only.
