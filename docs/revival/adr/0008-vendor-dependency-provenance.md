# ADR-0008: Vendor dependency provenance and licensing before driver work

- Status: Proposed
- Date: 2026-12-21

## Context
The motion hardware is reached through the vendor's Python SDK. The vendor files contain no license terms. Project contributors, including the discovery agent, **have read the vendor source**. An implementation written by people who have read the source cannot be honestly described as "clean-room", even if no code is copied.

## Decision
1. **Preserve the vendor components privately.**
   - They are captured in the encrypted reference image and in an encrypted private archive.
   - They are never committed to this repository or included in release artifacts.
   - Provisioning may install them onto a device only from private storage, and only while an interim backend is needed.
2. **Before any implementation of our own:**
   - **Seek written terms** from the vendor covering use and redistribution of the SDK and protocol documentation.
   - **Collect documented protocol sources:** vendor manuals, the expansion-board introduction, protocol PDFs, and tutorial bundles. Record title, version, date, URL or source, and terms for each in `docs/revival/PROVENANCE.md` (to be created in E4). Documents themselves are not committed unless their terms permit.
   - **Choose a provenance model** (owner decision):
     - (a) *Licensed use*: rely on vendor permission.
     - (b) *Documented-interface implementation*: our own code written from the documented protocol. Every contributor's exposure to vendor source is disclosed in `PROVENANCE.md`, and no vendor identifiers, comments, or structure are reproduced.
     - (c) *Formal clean-room*: a separate implementer who has never seen the vendor source works only from a written specification produced by others. Only (c) may be called "clean-room".
   - Record the decision and an owner sign-off. Seek legal advice if the project intends to distribute widely.
3. **Interim:** a `vendor-private` backend inside `jarvis-board` (ADR-0004) may load the privately installed SDK. It is limited to BENCH mode on owner devices, is never distributed, and is enabled by an explicit config flag.
4. Third-party ML packages are evaluated for license compatibility before adoption. For example, AGPL components require an explicit decision.

## Consequences
- Driver work (E4, protocol stories) is blocked on step 2.
- The `jarvis-board` socket interface, the simulator, and the safety logic can proceed in parallel.

## Verification
- `PROVENANCE.md` exists, lists the sources, the terms, the chosen model, and the contributor exposure disclosures.
- A CI check rejects vendor file names and known vendor identifiers in the repository.
