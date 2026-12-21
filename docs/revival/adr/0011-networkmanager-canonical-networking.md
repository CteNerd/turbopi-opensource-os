# ADR-0011: NetworkManager-canonical networking with single-radio recovery AP

- Status: Proposed
- Date: 2026-12-21

## Context
The repository's raw `wpa_supplicant` home Wi-Fi unit conflicts with NetworkManager, which actually manages the radio. The emergency AP design assumes two radios, but the robot has one.

## Decision
- NetworkManager is the sole network manager. The raw supplicant unit and the hostapd/dnsmasq AP scripts are retired.
- Home Wi-Fi uses an NM profile rendered by provisioning from encrypted secrets.
- **Recovery AP:** an NM AP-mode profile (shared IPv4) activated by `jarvis-netwatch` in either of two cases:
  - No home connectivity within N seconds of boot.
  - A physical key long-press.

  The password is random per device (ADR-0006). The AP exposes only the TLS UI and the pairing endpoints. It returns to client mode on owner action or reboot.
- **Ethernet recovery:** an NM profile with DHCP plus link-local fallback, so a direct cable to the Mac always works. This applies to DEV images only. The reference environment is not touched.
- mDNS hostname `jarvis-<shortid>.local`.

## Consequences
- AP and client cannot run at the same time on one radio. Recovery mode is exclusive.
- A USB Wi-Fi adapter remains an optional future enhancement.

## Verification
- `NRestarts=0` for network units over 24 h.
- The AP appears within N seconds when the home network is absent.
- Ethernet access works with Wi-Fi disabled.
