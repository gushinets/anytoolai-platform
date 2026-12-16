# DEV-982 – Preserve recovery choices through storage failures

## Status

- State: completed
- Owner: agent
- Created: 2026-12-16
- Last updated: 2026-12-16
- Review date: 2026-12-16
- Next action: none
- Blocker: none

## Goal

Restore the user's selection across reloads. A failed read cannot establish
absence or authorize removal. A confirmed reset must survive a later edit.

## Implementation steps

- [x] Give the route and resolver the same attachment observation. Retain the
  identity of a displayed link until dismissal or a change of document.
- [x] Pass the selected paid request to the runtime. Preserve safe retry and
  avoid sending a second request to recover an accepted session.
- [x] Check draft and mode mutations, including a storage API that returns
  normally without applying the mutation.
- [x] Exercise each recovery storage operation, both access modes and the four
  draft forms. Check the original reset and terminal failures, healthy controls,
  navigation, later choices, locked starts and products without draft storage.

## Recovery model

The route, mode selector and runtime could each observe a different version
of the same selection. A lookup failure then allowed the older draft to win.
Use one observation for each decision. Check it again after asynchronous work
and before changing the stored record. An exception leaves the choice unknown.
It cannot establish that the slot is empty.

For an unverified mutation, retain the previous and attempted revisions. The
next successful read must identify one of them. A new task has a new identity.
An edit is conditional on the field revision. Acceptance depends on the
predecessor and preserves intervening edits. A reset checks both. A different
session or a later explicit selection, even of the same ID, wins over stale
cleanup. An unreadable link cannot gain ownership from a later document.

## Regression map

Numbers follow the chronological inline reports on
[PR 324](https://github.com/gushinets/anytoolai-platform/pull/324).

| Reports | Behavior checked | Test suites |
|---|---|---|
| 1–10, 13, 18 | Draft reset, lost writes, late responses, cached pages, regeneration and a newer task or edit | draftStorage, OwnRunRecovery, ClientUpdateWriterProduct |
| 11, 12, 14–16, 19, 23 | Paid pending and accepted records, owner checks, dismissal, replay, rejection order and delayed confirmation | paidStartRecovery, paidDraftRecovery, paidProductJourney |
| 17, 20, 21, 24 | Link reopened during an outage, refusal of a write or removal, replacement, independent fallback and same-ID reselection | attachSession, paidResultSelection, OwnRunRecovery |
| 22 | Consecutive mode switches during an outage and a later selection by another visit | draftStorage, OwnRunRecovery |
| 25 | Open B over A, consume the URL and reload. Inject a failure at each actual attachment read. Check the artifact and absence of a start. | OwnRunRecovery |

Additional cases cover a missing session or missing scenario before runtime
boot, failure of the first paid lookup, a write that succeeds before reads
fail, and a deletion followed by failed verification and a blocked fallback.
Use the same tab for reloads. Count a cached return only when the browser
reports a persisted page. Check the original input, start time, visible text,
selected mode, URL and session, artifact and start requests.

## Verification

The original branch failed 13 of 56 link checks in Chrome. Eight reopened
links returned after New task and five reloads restored A instead of B. The
final link suite also holds the outage through New task until the next edit.
All 64 checks passed on each of three runs. Some old lookup positions disappeared when the
route and resolver began sharing a read. The permanent regression test first
counts the reads on a healthy mount, then interrupts each position and
asserts that the interruption happened.

| Criterion | Evidence |
|---|---|
| AC1 | Deny removal and the fallback save on New task, or deny the terminal update. Edit and reload before resubmitting. Also exercise deletion that succeeds but cannot be verified. |
| AC2 | ProposalAI, Update, Reply Draft and Prepaid Request restore the edited text and defaults. All 40 terminal Chrome cases observed no session, artifact or start request on reload. |
| AC3 | A healthy running or completed result retains its input and start time. Switching modes preserves sibling drafts. A cached page regenerating while a later edit exists restores B and the latest fields. |
| AC4 | Guest input stays usable during an outage. A paid replay requires the matching frozen request. Unverified ownership allows a retry without a competing start. |
| AC5 | Only those four forms opt in. Brief Decoder and both Acceptance Builder modes retain their existing behavior. Send-Ready and Task Finder share the runtime without opting into draft storage. |

The independent probes used local API and Portal fixtures. They checked each
storage access along representative routes, including exceptions before and
after a mutation, silently refused writes and removals, consecutive failed
reads and retries. The checks compared the selected result, field values and
network requests with healthy runs. The paid checks used no live charges.

| Local fault injection on the final sources | Reads | Writes | Removals | Cases passed |
|---|---:|---:|---:|---:|
| Fields, own runs and selected mode | 476 | 112 | 8 | 1,312 |
| Active selection and fallback | 237 | 44 | 16 | 654 |
| Draft and mode mutations followed by failed verification | — | 112 | 8 | 360 |

The first two groups inject a single exception and a two-read outage at each
read. Each mutation fails before applying, is ignored, or throws after applying.
The third group also blocks both verification reads. In 29 of the double-read
cases the user had to retry a session lookup. The retry repeated only status
requests and never started another run. Separate checks exercised the paid
SDK (658 checks) and paid UI including pending request replay (215 checks).
These counts describe the local experiment,
not the number of permanent tests.

The existing Writer test for switching away from an empty form caught an
ordering error. Capture the form after its last boot-time draft read. Only
values actually displayed in that mode supersede the stored draft.

The production build passed all 416 distinct Chrome scenarios including
retries. The first run on that build passed 411. Four timed out waiting for
a cached return before the injected read failure. Chrome later reported
`response-cache-control-no-store-with-js-network-request` for those
transitions. The cached-return checks passed 24 times in isolation and the
specific read failure passed 12 more times on the same build. One guest
ProposalAI check timed out waiting for B under continuous storage denial.
The cause of that timeout remains unknown. All 24 targeted repeats across
the four forms passed with the same denial.

The repository frontend check passed lint, type checking, API contract checks,
builds, 2,242 web tests, 455 SDK tests, 59 shared UI tests and 349 Atom Lab
browser tests. The build used cached Google font assets. Architecture and
documentation validation passed and generated documentation was current.

If the tab cannot save any change before a reload, the next document can see
only the last persisted data.
