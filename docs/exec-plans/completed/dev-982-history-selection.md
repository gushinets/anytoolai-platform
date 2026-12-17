# DEV-982 – Restore the selected result after Back

## Status

- State: completed
- Owner: agent
- Created: 2026-12-17
- Last updated: 2026-12-17
- Review date: 2026-12-17
- Next action: none
- Blocker: none

## Goal

An accepted start after Back should reopen with its fields and result.
Protect a later link or mode selection from work already in flight.

## Implementation steps

- [x] Cover 24 guest link variants and 12 Writer mode variants.
- [x] Refresh the observations for fresh actions on a persisted return.
  Keep the comparison for each pending action independent of that refresh.
- [x] Check the opposite ordering, including a later selection of the same
  link or mode.
- [x] Repeat all 32 reports and AC1–AC5 in Chrome on the final sources,
  using guest and paid access where applicable. Verify the frontend and docs.

## Decision

The draft already distinguishes a new submission from a delayed acceptance
after a history traversal. Apply that ordering to the other two choices.
The link and mode each have their own revision. Neither can stand in for
the other or for the editable draft.

- Observe both choices on a persisted return while the identity is current.
- At guest submission, use the current link choice, including an empty
  slot. Fall back to the observation on return only for a failed read.
- Capture the predecessor of a missed mode write with that write. Refreshing
  the observation for a new action must leave the pending comparison intact.

The paid operation remains the authority for resuming paid execution.
These changes require no new storage keys, formats or migrations.

## Route tests

Run `pnpm --dir apps/web-mirror exec vitest run test/OwnRunRecovery.test.tsx`.
The 36 new cases reproduced 11 failures on `e3c2abe4`. All 36 passed with
the change. Four more cases cover the same link selected again between
submission and acceptance.

| Report | Variants | Required outcome after reload |
|---|---:|---|
| 31 | 4 forms × reset or rewrite × 0, 1 or 2 failed link reads | After opening B and returning to A, submitting C opens C with its fields. Only C is fetched. |
| 32 | 3 Writer modes × healthy, read, write or both failures | After editing another mode and returning, rewriting selects the original mode and its new result. The sibling draft stays intact. |

## Browser checks

Repeat the [first 27 reports](dev-982-reset-and-return.md) and the
[edit, replacement, mode and Back cases](dev-982-reconcile-drafts.md).
Exercise reports 31 and 32 with guest and paid access. Confirm persisted
history returns in Chrome. Compare the fields and submitted input, start
time, session, artifact and network activity after a full reload.

The paid checks distinguish an explicit form switch from resuming the
accepted operation on reload. A cached page displaying A cannot dismiss
another document's accepted paid B. The guest checks include all six
ordered Writer mode pairs with a result in both modes.

## Validation

The frontend check passed, including 2,543 web-mirror tests, lint, type
checking, API contract verification and production builds. The builds
used cached fonts.

Chrome 156.0.8078.73 ran the same 645 cases twice on the production
build. Each pass included 333 guest and 312 simulated paid cases. Of
these, 229 used persisted browser history. The 35 local guest cases used
the API, worker, PostgreSQL 18.4 and a deterministic provider. The rest
used controlled API responses. No paid charge was made.

- AC1 and AC2 covered blocked removal with and without a fallback, missed
  edits, failed and expired sessions, missing or unavailable artifacts and
  malformed results. Reload after a successful edit restored the fields
  without fetching a retired run or starting another one.
- AC3 covered running and completed sessions, replacement, independent
  modes and delayed responses. All 19 attachment reads across the eight
  reload controls were interrupted individually. Later selections survived,
  including a second selection of the same link.
- AC4 covered working storage, intermittent faults, ongoing draft failure
  and retries. The two paid attempts across history reused the request and
  key. A late rejection left the replay intact. Total loss of tab storage
  prevented identity recovery and led to Portal, outside draft recovery.
- AC5 covered the four opt-ins and verified that Brief Decoder and both
  Acceptance Builder modes still create no drafts.

For the history checks, enter through the catalog and verify
`pageshow.persisted`. Direct navigation can reload a new document.
For short local inputs, set the proposal, profile and request languages
to English where applicable. Verify that New task restores automatic
language selection. Trial runs with undetected input language or a fresh
document in place of a history return were excluded.
