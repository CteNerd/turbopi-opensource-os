# Provenance record

Status: **interim entry only.** The full E4.5 record (documented sources, chosen model for E4.7, vendor terms) is still open: see [ADR-0008](./adr/0008-vendor-dependency-provenance.md), P10 and P11 in [DECISIONS_PENDING.md](./DECISIONS_PENDING.md). This file holds no vendor file names, identifiers, hashes, paths or addresses; those stay in the owner's private records.

## 1. Vendor board-controller SDK: interim private use (ADR-0008 §3, P11)

| Item | Record |
|---|---|
| Scope | Owner-approved (P11, 2026-12-29) interim `vendor-private` adapter. BENCH mode only (wheels lifted), on owner-owned devices, installed privately, never distributed |
| In this repository | Nothing from the vendor. The repository holds only the adapter interface, the loader and a fake adapter. The adapter that calls the SDK stays in private storage outside every repository |
| Source | The SDK as shipped on the owner's reference card, preserved in the owner's encrypted private archive. Its SHA-256 and archive identity are recorded privately |
| Terms | No license or terms text was found with the files. Written terms have been sought (P10) and are unresolved. Redistribution is prohibited until terms are obtained |
| Provenance model | **Interim private use.** No clean-room and no documented-interface claim is made. The model for E4.7 (ADR-0008 §2) is undecided, and this entry does not waive step 2 for E4.7 or for any distribution |
| Private adapter record | Kept privately beside the adapter, with an opaque record ID that a session document may quote (`L2_OWNER_ACTIONS.md` §4) |

## 2. Contributor exposure to vendor source (ADR-0008 §1)

Everyone who has read the vendor SDK or vendor application source is listed here, by role. None of them may be described as a clean-room implementer.

| Who | When | What was read |
|---|---|---|
| Project owner | Throughout | SDK and vendor applications |
| Claude Code (automated assistant) sessions acting for the owner | December 2026 (discovery) and 2027-01-01 | The vendor SDK source and related vendor application code, read from the owner's private archive |
| Independent Claude review session for the private adapter (separate from the author) | 2027-01-01 | The private adapter and the vendor SDK it wraps, read from the owner's private storage |

Every reviewer or author added later is appended with the same three fields.

## 3. Rules that follow

- No vendor file, derived private adapter, extracted configuration or calibration enters this repository, its issues, PRs, review comments or CI.
- Public text refers to the private adapter only by its opaque record ID.
- A CI hygiene check (E2.6) rejecting vendor file names and identifiers is still to be built and is not claimed here.
