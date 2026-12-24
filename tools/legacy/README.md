# Quarantined legacy actuation scripts (issue #100)

`motor_channel_probe.py` and `motor_channel_tune.py` drive motors through the vendor SDK directly. They **bypass the safety arbiter**, the compiled ceilings (#91), the battery gate (#92) and board grants (ADR-0004/0005); `--write-config` also edits `/etc/turbopi/config.env` with its own regex instead of the strict parser.

- **Status:** they refuse to run at L0/L1 (exit 77), before importing the vendor SDK. Running one needs `JARVIS_LEGACY_ACTUATION_ACK` and an owner-created `JARVIS_L3_AUTHORIZATION_FILE` (see `_quarantine.py`). That is a speed bump; the authorization decision is the owner's (ADR-0012 L3).
- **Not shipped:** not in release tarballs, provisioning, services or tests (`src/hal/test_legacy_quarantine.py` enforces this, and that no new file imports the vendor SDK).
- **Replacement (before any L3 bench calibration, E6):** a calibration flow through the arbiter in BENCH mode with grants, compiled ceilings and the battery gate, writing a *candidate* calibration file that `python -m config.check` validates, never the live config. Tracked in #100 (remaining boxes) and #86.
- Do not run these on the robot. They were never run in this program.
