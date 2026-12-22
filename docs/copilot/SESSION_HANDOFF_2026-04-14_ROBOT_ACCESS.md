# Session Handoff - Robot Access (2026-04-14)

## Current status
- You successfully identified the active robot host as <robot-ip>.
- SSH on <robot-ip> is reachable and reports OpenSSH_9.2p1 (Debian).
- (Historical observation of SSH auth methods removed; key-only SSH is the target, ADR-0006.)
- You are now able to proceed with setup over SSH.

## Important findings from this session
- <robot-ip>: active robot host (OpenSSH_9.2p1).
- <other-lan-host>: OpenSSH_7.6, key-only auth (likely prior target/alternate host state).
- <other-lan-hosts>: Dropbear-based appliance/router-like endpoints, not the main robot shell target for this flow.
- <vendor-default-ap-ip> was not reachable during this phase.

## SSH commands that worked for diagnosis
- ping -c 1 <robot-ip>
- nc -v -w 2 <robot-ip> 22
- ssh pi@<robot-ip>

## Next setup steps on robot (from repo root)
1. Home Wi-Fi setup:
   - cd /home/pi/turbopi-opensource-os/system
   - sudo ./install-home-wifi.sh
2. Runtime service install:
   - sudo ./install-services.sh
3. Start runtime services now:
   - sudo systemctl start turbopi-api.service turbopi-ui.service turbopi-updater.service
4. Verify:
   - sudo systemctl status turbopi-home-wifi.service --no-pager
   - sudo systemctl status turbopi-api.service turbopi-ui.service turbopi-updater.service --no-pager
   - ip -4 addr show wlan0
   - ip -4 addr show wlan1

## Optional SSH hardening / lockout prevention
- (Removed 2026-12-22: advice to enable SSH password authentication. Use key-only SSH; see docs/revival ADR-0006.)

## SCP this handoff file to robot
From your Mac, run:
- scp docs/copilot/SESSION_HANDOFF_2026-04-14_ROBOT_ACCESS.md pi@<robot-ip>:/home/pi/

Then on robot:
- cat /home/pi/SESSION_HANDOFF_2026-04-14_ROBOT_ACCESS.md

## Resume checklist later
- Confirm robot IP still <robot-ip>
- SSH in as pi
- Run install-home-wifi.sh
- Run install-services.sh
- Verify services and interface IPs
- Open UI on port 8081 from same network
