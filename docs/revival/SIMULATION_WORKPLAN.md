# Simulation workplan: progress while hardware triage is deferred

- Status: revised 2026-12-22, reconciled with [BACKLOG.md](./BACKLOG.md) per review R09.
- The **current sprint** is [SPRINT_01_SIMULATION.md](./SPRINT_01_SIMULATION.md). This page is the wider plan of what can proceed at each track.
- Rule (R09): simulation work (track S, level L1) **never** depends on hardware triage, card flashing or any hardware level. Only track V (DEV deployment) and track P (physical) do.

## Track S / L1: no approvals needed beyond the guardrails

| Order | Story | Sprint |
|---|---|---|
| 1 | E2.2 API test isolation and CI reliability | S1-1 |
| 2 | E2.8 Strict configuration validation (R13) | S1-2 |
| 3 | E4.8s Simulated battery monitor (R14) | S1-3 |
| 4 | E2.4 / E2.5 Arbiter concurrency and defect regressions | S1-4 |
| 5 | E4.1 / E4.10 Versioned board interface, sessions, replay | S1-5 |
| 6 | E4.2 Simulated `jarvis-board` | S1-6 |
| deferred to MVP 3 | E7.1 Core contract, fake gateway, .NET scaffold (R12), still simulation-only (L1) | S1-7 (#96) |
| later | E4.3 Arbiter → board client (SIM) | Sprint 2 |
| later | E5.3 / E5.4 AuthN/Z, WS tickets, revocation, rate limits in SIM (ADR-0006 §8–§10) | Sprint 2 |
| later | E5.6 Signing, epochs and authorized-rollback logic in the updater, with tests (ADR-0007 rev 2) | Sprint 2 |
| later | E2.1 / E2.6 / E2.7 Truthful docs, hygiene guard, capability matrix | Sprint 2 |
| later | Recorded-frame simulator from our *own* protocol spec (E4.7 sim part; after the ADR-0008 decision) | Sprint 3 |

## Track S with a small approval (installs on the Mac)

| Item | Approval |
|---|---|
| Local Python 3.11 test runs | P28: install Python 3.11, or pull a `python:3.11` container image |
| Ansible lint and Molecule against a bookworm or trixie arm64 container (E3.2 skeleton) | Ansible install (approved in principle) plus an image pull |

## Track V: needs Gate G3 (DEV card flash)
- E3.1 OS compatibility spike (Raspberry Pi OS Lite 64-bit, current stable preferred, bookworm as the fallback).
- E3.5/E3.6 installs.
- E5 deployment.

## Track P: needs the ADR-0012 level entry conditions
- E1.1a battery triage (L0).
- E1.5 containment (L0, P21).
- E6.2 (L2), then E6.3+ (L3), then E6.8 (L4).
