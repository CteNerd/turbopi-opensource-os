# ADR-0001: Raspberry Pi OS Lite as the base OS

- Status: Accepted (direction). The specific release is Proposed.
- Date: 2026-12-21

## Context
The robot runs a vendor image derived from the full Raspberry Pi OS desktop (2023-12-05). It carries a desktop environment, remote-desktop and printing services, and about 2.5 GB of vendor development payloads. The goal is a reproducible, supported, headless foundation. We are not building a new distribution or kernel.

## Decision
Use **Raspberry Pi OS Lite 64-bit** with the stock Raspberry Pi kernel and firmware. Select the release through a compatibility spike on the DEV card (E3):
- **Preferred:** the current stable Lite release (Debian 13 based at the time of writing; verify at build time).
- **Fallback:** the Bookworm-based Lite release, which matches today's Python 3.11.

## Consequences
- Python moves from 3.11 to the release's system Python (3.13 on a Debian 13 base). CI must test that version.
- Library API drift must be handled: the websockets handler signature, the libgpiod v2 API, NetworkManager versions.
- The desktop, VNC, CUPS, and vendor ML stacks are absent by default.

## Alternatives
- Keep the vendor image: rejected, not reproducible.
- Ubuntu Server: viable, but drops Raspberry Pi tooling and support alignment.
- Custom Yocto/Buildroot: out of scope.

## Verification
The E3 spike must pass all of the following:
- The UART0 device node appears with the boot parameter set.
- The UVC camera streams.
- I2C bus 1 is present.
- The full test suite passes on the system Python.
- The service starts with `sim` backends.
