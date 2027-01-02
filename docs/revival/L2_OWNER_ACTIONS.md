# First L2 session: everything still needed from the owner

- Prepared 2027-01-01 against main `b7bbd24` (#166 merged). Background: `L2_FIRST_SESSION_CHECKLIST.md`, ADR-0012, ADR-0008.
- **Authorizes nothing.** Hardware stays L0 and software L1. Every draft below takes effect only when the owner approves it.

## 1. Minimum owner actions, in order
| # | Action | Hardware? | Unblocks |
|---|---|---|---|
| 1 | ~~Decide #165 option B~~ **Approved 2027-01-01, L1 implementation and simulation only** (section 2) | No | Claude implements recovery at L1 |
| 2 | Decide **#108 option B** and commit the wording yourself (section 3) | No | Any powered session becomes possible |
| 3 | ~~Provide the **SDK material** for the private adapter~~ **Done 2027-01-01** (owner approved the interim private scope; adapter written, reviewed and hashed privately; section 4) | No | Adapter exists; installing it is a separate approval |
| 4 | **Battery triage** (E1.1a), switch OFF or pack disconnected; record go or no-go | L0 inspection | L2 entry |
| 5 | Approve the **battery protection plan** and **session protocol** (section 5) after filling in the blanks | No | L2 entry |
| 6 | Choose the **target**: clean DEV card (minimum plan: `DEV_CARD_PROVISIONING_PLAN.md`, not approved or run) or E1.5 containment on RECOVERY (on hold: P21, P24, P30) | Separate approval | L2 entry |
| 7 | Approve target preparation: `minisign`, owner public key, adapter, unit template, network isolation. Claude presents exact commands and rollback first | Separate approval | Preflight on the target |
| 8 | Approve and attend **A5**, then separately **A6** | Powered, separate approvals | Cutoff and battery evidence |

Actions 1 to 5 can start now. Action 6 has the longest lead time.

## 2. Decision #165: offline fault recovery (option B)
**Approved by the owner 2027-01-01 for L1 implementation and simulation testing only.** No physical fault clearing is authorized. Using it on the robot needs separate approval each time.

An offline command, separate from any session, that retires a latched state after the owner has investigated it.

| Rule | Detail |
|---|---|
| Distinct document | Type `jarvis-l2-recovery`, signed with the pinned owner key. A session document can never act as a recovery, or the reverse |
| Names exactly what it retires | SHA-256 of the latch file (or "absent"), its E-stop flag and fault codes, any incompletely saved latch, and whether `l2-open` is present. Any difference refuses |
| One incident only | Names the session history, so a spare or early signature cannot clear a later failure that looks the same |
| Bound and single use | This kernel boot, an expiry, a record ID for the physical check and a reason. The use is recorded durably before anything changes |
| Exclusive | Takes the same state lock as the daemon; refuses while one runs |
| Touches no hardware | Opens no device, loads no adapter, starts no session, has no socket operation |
| Keeps the evidence | The latch, the signed document and its signature are archived, never deleted. A pending record refuses every session until the whole recovery is confirmed on disk |
| Malformed latch file | Refused, and the L2 daemon never overwrites it. Needs its own decision; no procedure exists yet |
| Afterwards | The next session still needs its own authorization and must confirm zero and a valid first sample itself |
| P32 unchanged | No clear operation exists in telemetry-only mode |

Acceptance: a test for every refusal and for interruption at each step, plus an independent review. Until merged and separately approved for the robot, a latched state directory stays latched. Do not edit it by hand.

**Link loss at the cutoff (owner instruction, 2027-01-01):** an unexpected link loss is an **abort** until an approved protocol says otherwise. Consequence: if the cutoff always drops the board link, A5 stops at its first trial and needs recovery before the next one. The protocol would then have to be revised on that evidence.

## 3. Decision #108: battery-switch guardrail (option B, recommended)
Only the owner edits guardrails. In `CLAUDE.md`, replace the "physical battery switch" bullet under **Never** with the text below. `AGENTS.md` has no battery-switch rule of its own, so check that it still agrees:

> - Ask for, or assume, the physical battery switch being ON. It is OFF at L0/L1. It may be ON only during an owner-approved, owner-attended ADR-0012 **L2 or L3 bench session** (wheels lifted) whose entry conditions are met and whose physical battery-protection plan (R18) is in place. Each session needs its own approval. L3F, L4 and L5 remain prohibited until their separate evidence exists and the owner makes an explicit guardrail decision for each. No battery charging. Simulation never satisfies battery protection.

This makes a session possible; it does not approve one.

## 4. Private adapter: readiness and provenance
**State (2027-01-01): written and reviewed privately at L1; not installed; never run on a serial port.** P11 (D-A) allows an interim private adapter for BENCH only. The vendor SDK and the adapter stay in private storage and never enter this repository, its issues or CI. Provenance: `PROVENANCE.md` (interim entry); private record ID `ADAPTER-REC-20270101-A`.

| Item | Outcome |
|---|---|
| M1 to M4, M6 | Provided and recorded privately. No serial package is needed: the adapter supplies a stand-in for the serial module, so M4 reduces to Python 3.11 |
| M5, M7 | Not available; the protocol facts came from reading the SDK |
| Blocking question 1 (already-open descriptor) | **Yes, through the stand-in.** The vendor module is loaded unmodified after a SHA-256 check |
| Blocking question 2 (does open or construction actuate) | **The software sends nothing at import or construction** (read in full; tested). **Unknown on hardware:** whether the kernel's open or the line setup moves the control lines or resets the board. Settle it in the device-exclusivity record before the first session |
| Zero acknowledgement | None exists. "Confirmed" means the bytes were written and drained from the kernel queue, never that output is zero |
| Deadlines | The signed session must use `io_deadline_ms` >= 500 and `init_deadline_ms` >= 6000 |
| Read budget | Each read waits up to 0.3 s for a fresh frame. If the board reports more slowly, reads return `None`. Measure the cadence at A6, then adjust the budget (which changes the adapter hash) |
| After a failed zero | The adapter latches and refuses everything; a truncated frame may be on the wire. The owner's cutoff removes actuator power. The daemon persists the latch `BACKEND_ZERO_UNCONFIRMED` and **refuses every later L2 start while it stays latched, so a new session alone cannot recover**. Recovery requires a separately approved, owner-signed offline recovery first (§2: `jarvis-l2-recovery`, one incident, evidence archived; L1 only, not approved for the robot). Only after that does a new session, with its own authorization, become possible. Nothing is cleared by hand or by reinstalling the adapter |
| Physical gates | Control-line levels across open and line setup on the real UART; real cadence and staleness after a flush; zero-length reads on the real UART; the meter and cutoff evidence (A5); telemetry against the meter (A6); real start-up time |

**Material needed from the owner.** Copy it from the existing private archive of the reference card, not from the robot:
| # | Item | Why | Needed? |
|---|---|---|---|
| M1 | The board-controller SDK module that the legacy `src/hal/head.py` imports, as the unmodified original file | The battery read, zero command, constructor and close all come from it | Required |
| M2 | Every vendor file that M1 imports, including its package `__init__` | A missing or different helper changes behaviour | Required if any |
| M3 | SHA-256 of each file, and the archive it came from | Provenance; proves it is the version on the robot | Required |
| M4 | Versions of Python and the serial library on the target card | The adapter must behave the same there | Required; from the saved package baseline |
| M5 | Vendor documentation of the board's serial protocol, if you have it: battery report, motor command, any acknowledgement, and behaviour when the port opens or goes silent | Answers the blocking questions below without touching hardware | Strongly wanted |
| M6 | Any licence or terms text supplied with the SDK, or "none found" | ADR-0008 record | Required |
| M7 | Board firmware version, if printed or documented | Binds the evidence | If known |

Not needed: servo or camera calibration, vendor applications or startup scripts, network settings, keys, or a disk image.

**Hand-over:** a private folder outside any repository, readable only by the owner's account. Tell Claude the folder and give permission to read it. Do not paste the contents into chat, an issue or a PR. Whoever reads the files is recorded as exposed to vendor source (ADR-0008).

**Interface** (details in the checklist, section 1a): `create_backend(device_fd)` uses the descriptor it is given; construction does not actuate; `read_battery_mv` returns a fresh integer or `None`; `write_duty` accepts zero; `close` releases everything.

**Requirements that follow from the host process:**
- **Port:** the daemon already holds the port exclusively, so a second open by path fails. If the SDK opens the port itself, the adapter must give it an object built on the supplied descriptor and set the line parameters there.
- **Imports:** the process starts without the user's packages, environment or current folder. The adapter loads M1 and M2 from a fixed private path and **checks their SHA-256 before executing them**, because the session document covers only the adapter file.
- **Zero:** refuse any non-zero value, for wheels and head. Return only once the zero command is fully written, and raise on any error. If the board does not acknowledge it, record that: "confirmed" then means written, not obeyed.
- **Battery:** discard reports received before the call and return only a newer one; return `None` if none arrives in time. Validate the frame. Do not scale, smooth or clamp.
- **Nothing else:** no servo, buzzer, light or configuration command at construction, in use or at close.
- **Threads:** any SDK reader thread stops at `close`. It must be the only reader of the port.
- **Time:** every call finishes within the signed deadlines. Nothing retries forever.

**Order of work once M1 to M6 arrive:** review the SDK by reading only; answer the blocking questions; write the adapter in the private folder; test it against a pseudo-terminal in the isolated container with no device or network; get an independent review; record its SHA-256. No robot is involved.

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
