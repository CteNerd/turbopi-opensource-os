# Independent re-review packet: `docs/revival/` (revision 2)

Prepared 2026-12-22 for re-review after the **conditional approval**. Everything in this directory is intended to be **public-safe**. The following are deliberately excluded and kept in the owner's private storage:
- detailed owner procedures;
- unit configuration and calibration;
- vendor-derived specifics;
- network details;
- the security assessment.

## What changed since the first review
See [REVIEW_REMEDIATION_MATRIX.md](./REVIEW_REMEDIATION_MATRIX.md), which maps R01–R14 and P25 to their changes and acceptance criteria. In short:
- **New:**
  - ADR-0012 (authorization levels L0–L5);
  - board interface v2 (lease and replay semantics, config integrity, battery monitor);
  - Sprint 1 plan;
  - public summaries for the reference preservation method and the E1.5 containment.
- **Revised:**
  - ADR-0005 (provisional targets; `T_cmd0`/`T_out`/`T_stop`; matrix F-1…F-13; evidence binding);
  - ADR-0006 (WS tickets, revocation, replay, rate limits, authority separation, safe recovery);
  - ADR-0007 (epochs and authorized rollback);
  - ADR-0010 (Core parallelism and boundary);
  - provisioning (secret hygiene, target identity, reference-media deny-list, explicit authorization);
  - backlog (tracks, levels, E1.1 split, corrected E1 criteria, new E2.8/E4.8s/E4.10);
  - decision register.
- **Moved to private storage:** the step-by-step owner checklist and the full containment procedure v2. The procedure is available to the reviewer on request as a **separate private excerpt**; it is not part of this bundle.

## Read in this order
1. `REVIEW_REMEDIATION_MATRIX.md`
2. `adr/0012-hardware-authorization-levels.md`, `adr/0005-…` (rev 2)
3. `JARVIS_BOARD_INTERFACE.md` (v2)
4. `adr/0006-…`, `adr/0007-…`, `adr/0010-…`
5. `BACKLOG.md`, `SPRINT_01_SIMULATION.md`, `SIMULATION_WORKPLAN.md`
6. `E1_5_VENDOR_CONTAINMENT_SUMMARY.md`
7. `PROVISIONING_DESIGN.md`, `REGRESSION_TEST_PLAN.md`
8. `E1_RECOVERY_VERIFICATION.md`, `REFERENCE_PRESERVATION_METHOD.md`
9. `DECISIONS_PENDING.md`
10. Background: `JARVIS_REVIVAL_DISCOVERY.md` (point in time; superseded where noted), the remaining ADRs, and the "Revival Update" section of `docs/init/HIWONDER_TURBOPI_READINESS_PLAN.md`

## Questions for the re-reviewer
1. Does **lease loss → DISARMED** (interface §4.1) together with an explicit `stop`/`hold` give acceptable teleop ergonomics without weakening safety? Is ≤ 5 s right for a single-use arm grant?
2. Does ADR-0012 remove the circular dependency fully, including the E1.1a/E1.1b split? Is the L3 "validated minimum calibration" sufficient for the failsafe characterization itself?
3. Is failure matrix F-1…F-13 complete? Are `T_out` and `T_stop` measurable with the methods named?
4. Is the R04 treatment adequate, in particular the two options for the loss of vendor battery monitoring (P30)? The private procedure v2 can be supplied separately.
5. Is the epoch and authorized-rollback model (ADR-0007) sound, and is the evidence binding practical when the firmware may be unidentifiable?
6. Are the WS ticket design and the operator vs Core authority separation (ADR-0006 §8–§9) sufficient?
7. Is Sprint 1's scope and ordering right? Are its acceptance criteria issue-ready?
8. **Public-safety check:** is anything remaining too specific to publish?

## Known limitations
- Claims tagged [OBSERVED] rest on private evidence. Ask for a specific redacted excerpt if needed.
- Battery health is unresolved, and no threshold is validated.
- No hardware behaviour has been tested in the revival phase. The project is at L0, with the battery switch OFF throughout.
