# DEV-982 – Preserve accepted runs across storage failures

## Status

- State: completed
- Owner: agent
- Created: 2026-12-16
- Last updated: 2026-12-16
- Review date: 2026-12-16
- Next action: none
- Blocker: none

## Goal

Keep the latest editable fields independent of the submitted input, time and session.
A temporary failure must be recoverable on the next save where ownership still matches.
A reset or definitive failure must survive a later edit and reload.

## Implementation steps

- [x] Reproduce the three regressions and cover the agreed recovery of accepted replacements.
- [x] Apply edits, binding, retirement and reset through one per-form v1 draft update.
- [x] Carry only attributable changes across document and mode transitions.
- [x] Keep a shared paid request recoverable across overlapping attempts.
- [x] Separate verified active selection from the URL and retained fallback.
- [x] Check the four forms, other consumers, browser history and complexity.

## Validation

Use focused Vitest suites and the repository frontend and docs checks. Compare real
browser reloads and cached navigation with healthy controls. Check the original input,
time, current fields, mode and network requests independently. Keep the
[frontend boundaries](../../architecture/frontend-boundaries.md) current.

## Recovery decisions

The original [draft recovery work](../completed/dev-982-draft-recovery.md)
recorded the behavior at the time of those tests. This pass supersedes its
rules for unsaved replacement runs and separate task markers.

- A confirmed replacement B can outlive a failed read or write. The next
  successful edit saves its original input and start time as long as the task
  and predecessor still match. Only the editable fields follow the edit.
- The reset must still own the old record before it can replace it. Edits and
  runs made after that reset use the new task, even if persistence is delayed.
  When another page takes ownership first, a fresh edit after Back keeps that
  page's run. A pending edit cannot undo an intervening edit and reversal.
- A response rejecting one attempt cannot cancel a different document's
  replay. The product visit owns the right to release a rejected key. The
  request keeps its original body and key across mode changes and page exit.
- An explicit link may display for the current visit while storage still holds
  an earlier selection. Only a confirmed selection consumes the URL. A later
  selection or mode change survives an earlier lookup finishing in the
  background. A cleanup retry checks both the role and ID it originally saw.

## Verification map

The numbered groups follow the chronological inline reports in
[PR 324](https://github.com/gushinets/anytoolai-platform/pull/324).

| Reports | Checks | Regression coverage |
|---|---|---|
| 1–3, 6, 8, 13, 18 | Failed reset, unavailable read, unsaved edits, accepted replacement, original input and time, intervening undo | `draftStorage` and `OwnRunRecovery` |
| 4, 5, 7, 9, 10 | Both document orders, late first start or replacement, independent modes, terminal failure | `OwnRunRecovery`, `ClientUpdateWriterProduct`, `ProposalAIProduct` and `ProductRunPage` |
| 11, 12, 14–16, 19 | Pending write proof, owner changes, accepted readback, session dismissal, frozen request and both 429 orders | `paidStartRecovery`, `paidProductJourney` and `paidDraftRecovery` |
| 17, 20 | Failed active write or cleanup, newer link, competing own start and independent fallback | `paidResultSelection`, `attachSession` and `OwnRunRecovery` |
| Additional navigation case | Reset stays blocked through exit, another document accepts B, then Back and edit. Check B and the new fields. Also cover an unchanged second document. | `OwnRunRecovery` and `paidDraftRecovery` |

## Scope and complexity

Compared the same seven production modules on the common base, previous PR head
and reviewed tree. The count includes TypeScript `if`, conditional expressions
and case clauses. It does not measure all possible paths.

| Measure | 1fc8ffbd | cf8c2d60 | Reviewed tree |
|---|---:|---:|---:|
| Lines | 2,592 | 2,887 | 3,029 |
| Branches | 333 | 399 | 398 |
| Branches in draft storage | 13 | 64 | 45 |
| Storage writes and removals | 8 | 10 | 8 |

The draft record replaces the sidecar task key, history of retired sessions
and serialized field comparisons. Explicit handling of paid replay and
verified result selection adds code. Overall size increased by 142 lines and
the number of branches across all seven modules changed by one.

## Browser checks

The production build used the same sources as the reviewed tree. Tests exercised
ProposalAI and Client Update Writer's Update, Reply Draft and Prepaid Request
forms in Chrome 156. A cached return counted only if `pageshow.persisted` was true.

The guest checks used the local API, worker, PostgreSQL 18 and deterministic
provider. Four fault sequences and two controls across four forms passed twice
(48 of 48). Half of these executions returned through the browser history cache.
The other half exercised reset with successful removal, refused removal, or
refusal of both removal and fallback. They checked the fields and request log
after a full reload before a new submission, then made a deliberate new start.

The other Chrome scenarios used simulated API and Portal responses to control
network ordering, prior selections and terminal states. No payment or live
provider call was made. One pass covered 52 scenario variants and 15 controls,
giving 208 scenario executions and 58 control executions across applicable forms.
The three passes recorded 266/266, 265/266 and 266/266. In the second pass,
Reply Draft timed out waiting for B after another document replaced a pending
paid request. There was no second POST in that failed trace. All 12 isolated
repeats of the replacement scenario passed across the four forms, followed by
the clean third pass on the same build. The timeout's cause is unconfirmed.

An additional 16 checks exercised the exact regeneration sequence from report 7
on all four forms with guest and simulated paid access, twice each. A second
document edited the fields. After Back, the first document regenerated without
editing. In all 16 cases the submitted input matched the original form, the
start time was between the click and the held request, and the reload showed
the second document's fields and fetched only B.

| Acceptance criterion | Observed behavior |
|---|---|
| AC1 | Blocked removal, a failed fallback write and a failed terminal update all recover on the next successful edit. Reload before resubmission leaves only the current fields. |
| AC2 | All four forms restore the expected text and defaults. The old result and error are absent. The reload log has no session or artifact GET and no start POST. |
| AC3 | Modes retain independent drafts. Running and completed sessions recover with the original input and time. A confirmed B replaces A after either read or write failure. A later selection survives a slow response. |
| AC4 | Guest editing and submission worked while the draft key remained unavailable during the visit. An unverified paid request never sends. If storage remains unavailable through reload, persistence cannot be guaranteed. |
| AC5 | Brief Decoder and both Acceptance Builder modes create no product draft in either access mode. The shared runtime still has exactly four opted-in form definitions. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-12-16 | Managed Python 3.12 doctor passed. Reviewed 20 reports and the additional navigation case on cf8c2d60. | Establish regression tests. |
| 2026-12-16 | Regression tests against cf8c2d60 had 22 expected failures and 259 passes. An independent rerun confirmed the failures and 19 controls. | Check recovery in both access modes. |
| 2026-12-16 | A blocked reset before another document's run must preserve it. A new reset after returning to the first document applies to the current slot. The two orderings and a transient initial read passed independent checks. | Verify acceptance during a blocked reset. |
| 2026-12-16 | A capacity rejection may still need cleanup after switching modes. After page exit a protected retry uses the original body even if the form changed before leaving. | Verify paid recovery and later explicit links. |
| 2026-12-16 | Independent checks covered 102 storage and visit cases, 34 selection probes and 88 focused selection tests. The final review confirmed the initial read and deferred guest priority fixes. | Check one production build twice in Chrome. |
| 2026-12-16 | Both local guest passes and two complete simulated passes succeeded. One intervening timeout is recorded above. | Confirm the frontend and documentation checks. |
| 2026-12-16 | The focused rerun passed 984 web tests and 39 paid recovery tests. The full frontend check passed lint, type checks, workspace tests, generated API type checks and builds. It included 1,763 web, 442 ce-kit, 55 shared UI and 349 Atom Lab browser tests. | Complete. |
