# First L2 session: everything still needed from the owner

- Prepared 2027-01-01 against main `b7bbd24` (#166 merged). Background: `L2_FIRST_SESSION_CHECKLIST.md`, ADR-0012, ADR-0008.
- **Authorizes nothing.** Hardware stays L0 and software L1. Every draft below takes effect only when the owner approves it.

## 1. Minimum owner actions, in order
| # | Action | Hardware? | Unblocks |
|---|---|---|---|
| 1 | Decide **#165 option B** (section 2) | No | Claude implements recovery at L1 |
| 2 | Decide **#108 option B** and commit the wording yourself (section 3) | No | Any powered session becomes possible |
| 3 | Provide the **private adapter** and its provenance record (section 4) | No | The session document can name an adapter |
| 4 | **Battery triage** (E1.1a), switch OFF or pack disconnected; record go or no-go | L0 inspection | L2 entry |
| 5 | Approve the **battery protection plan** and **session protocol** (section 5) after filling in the blanks | No | L2 entry |
| 6 | Choose the **target**: clean DEV card (provisioning not built yet) or E1.5 containment on RECOVERY (on hold: P21, P24, P30) | Separate approval | L2 entry |
| 7 | Approve target preparation: `minisign`, owner public key, adapter, unit template, network isolation. Claude presents exact commands and rollback first | Separate approval | Preflight on the target |
| 8 | Approve and attend **A5**, then separately **A6** | Powered, separate approvals | Cutoff and battery evidence |

Actions 1 to 5 can start now. Action 6 has the longest lead time.

## 2. Decision #165: offline fault recovery (option B, recommended)
**Approval text:** "I approve #165 option B as specified in `L2_OWNER_ACTIONS.md` section 2, for implementation and testing at L1 only. Using it on the robot needs separate approval each time."

An offline command, separate from any session, that retires a latched state after the owner has investigated it.

| Rule | Detail |
|---|---|
| Distinct document | Type `jarvis-l2-recovery`, signed with the pinned owner key. A session document can never act as a recovery, or the reverse |
| Names exactly what it retires | SHA-256 of the latch file (or "absent"), its E-stop flag and fault codes, and whether `l2-open` is present. Any difference refuses |
| Bound and single use | This kernel boot, an expiry, a record ID for the physical check and a reason. The use is recorded durably before anything changes |
| Exclusive | Takes the same state lock as the daemon; refuses while one runs |
| Touches no hardware | Opens no device, loads no adapter, starts no session, has no socket operation |
| Keeps the evidence | The latch is archived, never deleted. `l2-open` is retired last, so an interrupted recovery still refuses the next session |
| Malformed latch file | Refused. Needs its own decision |
| Afterwards | The next session still needs its own authorization and must confirm zero and a valid first sample itself |
| P32 unchanged | No clear operation exists in telemetry-only mode |

Acceptance: a test for every refusal and for interruption at each step, plus an independent review. Until approved and merged, a latched state directory stays latched. Do not edit it by hand.

**Link loss at the cutoff (owner instruction, 2027-01-01):** an unexpected link loss is an **abort** until an approved protocol says otherwise. Consequence: if the cutoff always drops the board link, A5 stops at its first trial and needs recovery before the next one. The protocol would then have to be revised on that evidence.

## 3. Decision #108: battery-switch guardrail (option B, recommended)
Only the owner edits guardrails. In `CLAUDE.md`, replace the "physical battery switch" bullet under **Never** with the text below. `AGENTS.md` has no battery-switch rule of its own, so check that it still agrees:

> - Ask for, or assume, the physical battery switch being ON. It is OFF at L0/L1. It may be ON only during an owner-approved, owner-attended ADR-0012 **L2 or L3 bench session** (wheels lifted) whose entry conditions are met and whose physical battery-protection plan (R18) is in place. Each session needs its own approval. L3F, L4 and L5 remain prohibited until their separate evidence exists and the owner makes an explicit guardrail decision for each. No battery charging. Simulation never satisfies battery protection.

This makes a session possible; it does not approve one.

## 4. Private adapter: readiness and provenance
**State: not written.** P11 (D-A) allows an interim private adapter for BENCH only. It needs the vendor SDK, which stays in private storage, so the owner decides who writes it and where. It never enters this repository, its issues or CI.

**Interface** (details in the checklist, section 1a): `create_backend(device_fd)` uses the descriptor it is given; construction does not actuate; `read_battery_mv` returns a fresh integer or `None`; `write_duty` accepts zero; `close` releases everything.

**Keep this record privately, next to the adapter:**
| Field | Content |
|---|---|
| Record ID | An opaque ID, the only part that may be quoted publicly |
| Adapter SHA-256 | Must equal the value in the session document |
| SDK source | Where the vendor files came from, version or date, and SHA-256 of each file used |
| Terms | What the vendor's terms say, or "none found" (ADR-0008) |
| Author and exposure | Who wrote it and whether they have read the vendor source |
| Dependencies | Every module imported. The session checks the hash of the adapter file only, so anything it imports must be listed and hashed here |
| Side effects | What opening the port and constructing the SDK object does to motors, servos, buzzer and lights, and how that was established |
| Zero command | Which call sends zero, and whether the board acknowledges it |
| Timing | Evidence behind the proposed I/O and init deadlines |
| Reviewer | Who checked it against this list, and when |

**Blocking questions for the adapter:** can the SDK use an already-open descriptor, and does opening the port or constructing the SDK object actuate anything? A "yes, it actuates" or "unknown" on the second means no session.

**Preflight.** `python -m board.l2_preflight --adapter FILE --device NODE [--authorization FILE]` checks the verifier, owner key, state directory, adapter file, device node and the signed document. It never opens the device or runs adapter code. Run it as the daemon user. `OWNER` in its output marks what that user cannot see; settle it in the device-exclusivity record. Running it on the robot is robot access and needs approval (action 7).

## 5. Drafts to approve
### 5a. Battery protection plan (R18)
Owner present throughout. Before power: per-cell readings recorded and within the limits from the pack's own documentation: `____`. External meter on the pack for the whole session. Cutoff within reach. Time limit `____` minutes. Stop voltage `____`, from pack documentation. No charging. No software, ours or the vendor's, counts as battery protection.

### 5b. Session protocol (E6.1, A5 and A6 only)
**Setup:** wheels lifted and free, head clear, network isolated, suspend disabled, meter connected, timer ready. Preflight shows no `FAIL`, and every `OWNER` line is settled by a record.

**A5, cutoff verification:**
1. Confirm the meter shows no actuator power with the cutoff open.
2. Owner closes the cutoff and turns the switch ON.
3. Start the signed session. Start the recorder.
4. Confirm zero commanded output and no movement or sound.
5. Owner operates the cutoff. Record the meter reading for actuator power and whether the link stayed up.
6. Repeat for `____` trials, only while the link stays up and nothing has aborted.
7. Stop the daemon, cutoff open, switch OFF, pack disconnected.

**Pass:** actuator power is removed on every trial while commanded output stays zero.

**A6, battery telemetry** (separate approval, only after A5 passes): rested pack; record paired meter and telemetry readings at `____` intervals for `____` samples. Thresholds are then *proposed* from that evidence.

**Abort both on:** link loss, any fault or E-stop, recorder abort, non-zero output, movement, sound, heat, smell, stop voltage or time limit. Action: open the cutoff, switch OFF, disconnect the pack, keep the state directory untouched, record what happened.

### 5c. Physical E-stop key plan (E4.9)
No software E-stop key is relied on at L2; the physical cutoff is the stop. Wiring, polarity and liveness of the key are checked in a later, separately approved step.

## 6. Entry records
The session document needs one private record ID for each: `battery_triage_go` (action 4), `battery_protection_plan` (5a), `vendor_containment` (action 6), `security_or_isolation` (action 7), `device_exclusivity` (preflight plus section 4 side effects), `estop_key_plan` (5c), `session_protocol` (5b), `owner_session_approval` (action 8).
