# Quarantined legacy actuation scripts (issue #100)

`motor_channel_probe.py` and `motor_channel_tune.py` drive motors through the vendor SDK directly. They **bypass the safety arbiter**, the compiled ceilings (#91), the battery gate (#92) and board grants (ADR-0004/0005); `--write-config` also edits `/etc/turbopi/config.env` with its own regex instead of the strict parser.

- **Status:** reference only. They **always refuse** (exit 77) before importing the vendor SDK, opening a device or writing config. No environment variable, file or acknowledgement enables them; authorization is the owner's decision and cannot be granted by a local artifact. They will be deleted when the arbiter-mediated replacement exists.
- **Not shipped:** not in release tarballs, provisioning, services or tests (`src/hal/test_legacy_quarantine.py` enforces this, and that no new file imports the vendor SDK).
- **Replacement (before any L3 bench calibration, E6):** a calibration flow through the arbiter in BENCH mode with grants, compiled ceilings and the battery gate, writing a *candidate* calibration file that `python -m config.check` validates, never the live config. Tracked in #100 (remaining boxes) and #86.
- Do not run these on the robot. They were never run in this program.
