# DEV-982 – Reconcile draft changes after an unverified write

## Status

- State: completed
- Owner: agent
- Created: 2026-12-16
- Last updated: 2026-12-16
- Review date: 2026-12-16
- Next action: none
- Blocker: none

## Goal

Preserve the latest editable fields and the correct accepted session when
storage recovers after a failed reset. Keep modes and paid operations isolated.

## Implementation steps

- [x] Reconcile pending changes against a single draft observation per key.
- [x] Keep selection independent of unrelated draft reads.
- [x] Add 168 combinations, 32 explicit submissions after Back and three
  regressions across the applicable forms and access modes.
- [x] Verify the 30 inline reports and five acceptance criteria twice in
  production Chrome and run the frontend and documentation checks.

## Decisions

The empty task written during a reset can be real even when verification
fails. Keep the last confirmed and attempted revisions together. Compare
edits against fields and accepted runs against their predecessor. Reuse an
unverified reset ID while reads fail in the same document. No new storage
format or keys are required.

The first version still lost an explicit start after Back if the draft could
only be read after submission. Mark actions taken since the last page exit
until the next successful read. This lets a fresh start replace the current
run while a delayed response still needs a matching predecessor. Recheck
the paid operation when saving a delayed binding.

## Coverage

The [first 27 reports and AC1–AC5](dev-982-reset-and-return.md) retain their
original numbering. The [additional cases](https://github.com/gushinets/anytoolai-platform/pull/324#issuecomment-7780662569)
use the same four forms. Each pair includes a control.

| Report | Variants per pass | Check after opening a fresh document |
|---|---:|---|
| 28 | 96 | Accept B after a failed reset and lose verification. Reset again, replace B with C before or after recovery, edit after C, or let B fail or expire. Only the current run may be fetched. |
| 29 | 60 | Lose verification of the first characters. Finish typing, erase, submit or switch Writer modes. Keep the full final values, including empty fields. |
| 30 | 12 | Return from each other Writer mode. With no competing attachment, restore the selected run without reading the other draft. |
| Back | 32 | Return to A after B, with or without an edit, with readable or unreadable storage. Explicitly submit C. Keep C's input and time separate from the current fields. |

The three additional regressions cover two consecutive resets without a
confirmed read, C after B was first saved with an unverified edit, and
dismissal of B in another document before a deferred paid save. The first
two run on all four forms for guest and paid access. The last runs on all
four paid forms.

## Validation

All 220 added route tests passed. The original matrix covers 60 edits, 96
run changes and 12 mode transitions. The remaining cases cover Back and
the three regressions. Run the file with
`pnpm --dir apps/web-mirror exec vitest run test/OwnRunRecovery.test.tsx`.

Chrome 156.0.8078.73 ran two passes against a production build of the same
frontend sources. Each pass had 864 checks and a separate identity check.
The 28 local guest checks per pass used the API, worker, PostgreSQL 18.4
and a deterministic provider. The rest used simulated API responses and,
for paid access, simulated Portal sessions. No live charges were made.
The build used cached fonts. Both passes had the same cases and forms.

- AC1 and AC2 covered cleanup failure, unverified writes, exact text,
  empty fields and terminal results. Reload issued no requests for retired
  sessions or artifacts and no automatic start.
- AC3 covered running and completed sessions, original input and time,
  mode changes, links, later edits, Back and delayed responses. All 19
  attachment reads observed across the eight controls were individually
  interrupted in each pass.
- AC4 covered unavailable drafts, paid retry with a frozen request, owner
  changes and dismissal. With an unreadable attachment, a guest can edit.
  A paid tab without a pending request can retry selection when access
  returns. Blocking all tab storage also prevents owner identification.
  Both identity checks showed Portal after reload, outside AC4.
- AC5 confirmed four draft opt-ins. Brief Decoder and both Acceptance
  Builder modes created no drafts in either access mode.

The browser totals exclude two superseded batches. The Writer check
initially read the sibling through its own fault injector. The paid outage
check expected immediate input even when selection was unavailable. Both
batches ran twice again with independent inspection of the sibling and
separate checks for draft loss and selection loss.

The full `frontend-check` passed with 2,503 web tests, 455 SDK tests,
59 shared UI tests and 349 Atom Lab checks. It also checked lint, types,
the generated API contract and production builds. Two earlier timeouts
under parallel browser load cleared on rerun with the original limits.
