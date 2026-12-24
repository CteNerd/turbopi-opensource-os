# UI Behavior Specification

## Pages
- Setup
- Control
- Vision
- System
- Updates
- Voice Settings

## Update Page
- Check updates
- Update Now
- Restart Services
- Reboot Bot
- Explain differences clearly

## Safety Indicators
- Armed / Disarmed
- E-Stop Active
- Control Mode

## Control Page
- Arm button calls POST /control/arm
- Disarm button calls POST /control/disarm
- E-Stop button calls POST /control/estop
- Reset E-Stop button calls POST /control/estop/reset
- Start Follow button calls POST /control/follow/start with optional target_id
- Stop Follow button calls POST /control/follow/stop
- UI polls GET /control/follow/state to display follow enabled/lost-target state
- Joystick uses WebSocket control channel (/ws/control)
- Joystick release sends stop command
- WebSocket disconnect or heartbeat timeout must stop motion immediately; a control WebSocket disconnect or takeover also disarms (S1-4), so after reconnecting the operator must arm again
- UI polls control state to display Armed, E-Stop latched, and deadman status
- `UI_DRIVE_INVERT_STEERING=true` flips joystick steering in the UI for kits with mirrored left/right turning behavior

## Vision Page
- UI displays live MJPEG stream from GET /video/stream
- FPS is visible in the UI during streaming
- On stream error (for example API restart), UI automatically reconnects

## Voice Settings Page
- UI allows TTS preview text entry and playback test via POST /voice/tts
- UI exposes volume slider and mute toggle for TTS playback
- TTS volume/mute controls affect browser playback, not motor/safety control

## Conversation Panel
- UI sends chat messages to POST /voice/conversation and renders assistant replies
- UI can optionally speak assistant replies through POST /voice/tts
- Conversation guardrail responses are shown explicitly in the chat alert area
- Conversation mode cannot execute motor/control actions

## System Status Page
- UI displays expanded health data from GET /health (uptime, temperature, memory, disk, services)
- UI refreshes system status automatically while page is open
- "Download Diagnostics Bundle" triggers GET /diagnostics/bundle
- Diagnostics bundles must contain redacted logs/configuration data

## Telemetry sheet (E4.8, MVP 2)
Tapping the battery chip opens a read-only sheet listing what `/control/state` reported: source (SIMULATED or HARDWARE), telemetry age, link, control state and E-stop, battery state, voltage, sample age, latch reason, whether the battery permits arming, whether thresholds are set (null thresholds read "NOT SET: every hardware start is refused"), rejected samples, motor degradation, disabled channels and arm epoch. Missing values read `n/a`; nothing is inferred. "Physical protection" always reads NOT verified unless the API says otherwise: simulation is never battery protection (R18, P24). The sheet is capped to end above the E-STOP, so it never covers it. IMU and physical key state are not in the board contract v1 snapshot and are not shown; the physical E-stop key appears as an E-stop latch (E4.9).

**Telemetry sheet safety rules (review hardening).** Source is judged from both the motor and head backends: only "both sim" reads SIMULATED; mixed or unknown is shown as hardware-like. Physical protection is credited only for a fresh snapshot from verified hardware that itself reports it; simulated, mixed, unknown or stale inputs read NOT verified even if the API field says otherwise. Data older than the freshness deadline or with the link lost is labelled STALE (last known), keeps ageing while the sheet is open, and shows no positive indication. Sign-out discards the snapshot and closes the sheet. The E-STOP sits above the sheet (z-index) and the sheet re-fits on every layout change; if there is not enough room it closes instead of shrinking. Opening the sheet releases any held pad, any touch outside the sheet closes it (and is not consumed), and pressing E-STOP closes it.
