# DEV-982 – Draft reset and explicit paid starts after Back

## Status

- State: completed
- Owner: agent
- Created: 2026-12-16
- Last updated: 2026-12-16
- Review date: 2026-12-16
- Next action: none
- Blocker: none

## Goal

Keep the user's edits and selected result through storage failures, reload
and browser history in ProposalAI and the three Client Update Writer modes.
Use the existing storage format and the existing retry UI.

## Implementation steps

- [x] Reproduce a landed but unreadable draft write followed by a failed reset.
  Preserve the previous and proposed revisions and distinguish a missing key.
- [x] Reproduce a paid start after returning to a cached document. Associate the
  active choice at return with a new explicit start. Preserve later choices,
  independent handoffs and the identity of older requests.
- [x] Exercise the 27 inline reports on [PR 324](https://github.com/gushinets/anytoolai-platform/pull/324)
  and all five acceptance criteria in repeated production Chrome runs with
  guest and simulated paid access as applicable.
- [x] Run frontend and repository checks and record verification limits.

## Validation

Check stored revisions, fields, session and artifact requests and start counts.
Require a persisted pageshow for cached returns. Verify the paid retry guard
and avoid real payments. Run the existing recovery suites and frontend checks.

## Decisions

The previous reset replaced the proposed run revision with an empty object.
If the write had landed but the removal had failed, the first successful edit
then copied the retired run. Compare the whole stored revision against each
known possibility. Only a successful read of a missing key proves absence.

A cached document must keep its original view of a link for older operations.
A new own request can supersede an explicit choice observed on return. Capture
that choice with the prepared request and release its priority only after the
pending record is verified. Refuse to send if the choice remains unreadable.
Use the same path for a new submission and a retry with edited input after a
definite rejection. The same prepared request keeps its original snapshot.

## Coverage by inline report

Numbers follow creation order on the PR. Shared checks use both guest and
paid access. Checks specific to a pending payment or guest draft use that
product path. The four forms are ProposalAI, Update, Reply Draft and Prepaid
Request. Only the last three share a mode selector.

| Report | Chrome check |
|---|---|
| 1 | Go Back to A and edit after B completed. Restore the edit with B and its original input. |
| 2 | Reset cached A while B is stored and draft reads and cleanup fail. Switch modes where available, edit and reload. |
| 3 | Drop the last edit's storage access, submit B and restore both the fields and submitted input. |
| 4 | Leave with a failed reset. The next document's run survives a later edit on the first page. |
| 5 | Hold a guest start across navigation. Acceptance preserves the other page's edit. |
| 6 | Refuse removal, interrupt the first read on paste and reload without sending. |
| 7 | Regenerate on a cached page without editing. Preserve the newer draft separately from the original input and time. |
| 8 | Save a missed edit on exit and undo it in the other document. A late start preserves the undo. |
| 9 | Reset and edit in the second document during a delayed rewrite. |
| 10 | Complete B and reset while the first guest request is pending. Late A stays retired. |
| 11 | A paid pending write lands without confirmation. Retry cannot overwrite another document's reset or accepted run. |
| 12 | Interrupt verification of the accepted operation. Restore bound fields without another start. |
| 13 | Interrupt the task check on acceptance after Back. Confirm the predecessor before binding a rewrite. |
| 14 | Deny removal of the paid operation. Edit or leave and verify cleanup on reload. |
| 15 | Silently refuse a first paid write. Retry sends once after confirmed absence. |
| 16 | Hold an unreadable accepted operation as pending through reset. Retry only its dismissal. |
| 17 | Reopen the result link, deny removal and retry on edit or exit. |
| 18 | Regenerate after Back during a guest draft outage. Recover the accepted replacement. |
| 19 | Deliver the older rejection before and after the other document accepts the same paid key. |
| 20 | Refuse the link write over an existing selection. Preserve a later choice when returning to the unsaved link. |
| 21 | Interrupt selection of the guest replacement. Reload both before and after reset. |
| 22 | Refuse the Writer mode save through start. Restore the new mode and respect intervening choices. |
| 23 | Hold paid verification reads through result display and restore the binding on edit or exit. |
| 24 | Reopen the same link with reads blocked through display or reset. Reload the clean edited form. |
| 25 | Interrupt each actual attachment read during reload. Restore the selected result over an older draft. |
| 26 | Lose verification of accepted A, deny reset and fallback, edit and reload. Also allow deletion while verification fails. |
| 27 | Open B over A, return from cache, start C and reload. Cover reset, regeneration, restored A and retry. |

## Acceptance criteria

| Criterion | What to verify on a full reload |
|---|---|
| AC1 | Block removal and the fallback save on New task, or prevent the terminal update. Restore storage, edit and reload before another submit. Repeat with a write that landed but could not be verified. |
| AC2 | All four forms show the edited fields and defaults. No retired result or error appears. No request fetches its session or artifact or starts a run. |
| AC3 | Writer modes retain independent fields. Running and completed sessions retain their submitted input and start time. A confirmed replacement survives a temporary outage and a return from cache. |
| AC4 | Compare healthy storage with transient and persistent faults. Guest input remains usable. A paid request requires a verified pending record. An unchanged retry preserves the idempotency key. |
| AC5 | Check the four opt-ins in product definitions. Edit and reload Brief Decoder and both Acceptance Builder modes in guest and paid access. They create no draft keys. |

If storage stays unavailable until reload, only the last saved record can
survive. An older document cannot discard a different accepted paid session.

## Regression evidence

On `1c8c1050`, 28 of the first 32 new route checks failed. The four guest
controls for the paid selection issue passed. The first implementation also
failed four additional cases for editing after a definite capacity rejection
and returning from another document. The final change covers both the submit
button and the retry button when the input defines a new request.

The permanent tests add 36 route cases across the four forms, four checks of
selection ownership and one check of returning to a link that could not be saved.
Chrome confirmed that the field is locked after an unverified pending write.
The browser check asserts that lock. The editable case uses a definite 429
response, a cached return and changed input. Only that new request gets a new
idempotency key.

With paid A cached and a separately accepted B in storage, resetting A must
leave B available. Both passes on all four forms restored B, offered the
unbound edit through Restore saved draft and issued no new start.

## Browser verification

Two passes on the same production build in headless Google Chrome 156.0.8078.73
passed 566 checks each. Each pass included the following checks and controls.

| Group | Checks per pass |
|---|---:|
| Recovery, delayed requests, terminal failures and products without drafts | 266 |
| Selection, mode persistence and unverified acceptance | 78 |
| Regeneration with another document's fields | 8 |
| Reopened links and interrupted selection reads | 64 |
| Cached reset, missed edit, undo, running sessions and sibling modes | 34 |
| Unverified reset and starting after Back | 68 |
| Additional paid replacement, mode switch and independent B | 20 |
| Guest starts with local API, worker and PostgreSQL 18.4 | 28 |

The local stack used cached service images and a test provider. The other
checks used API and Portal fixtures in Chrome. No live payments were made.
The totals include controls and repeated paths under different faults.
They exclude exploratory runs, including an attempt to edit a disabled
field. Both final passes checked the same cases and forms.

For report 25 the healthy mount read the selection once for guest ProposalAI,
twice for each guest Writer mode and three times for each paid form. All 19
positions were interrupted separately on each pass. Every reload fetched B's
artifact. A probe beyond the last read counts only as a control.

The repository frontend check passed lint, type checking, API type generation
checks, builds, 2,283 web tests, 455 SDK tests, 59 shared UI tests and 349 Atom
Lab browser tests. A separate rerun of 48 focused tests also passed.
