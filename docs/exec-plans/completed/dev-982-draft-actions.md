# DEV-982 – Preserve the scope of deferred draft actions

## Status

- State: completed
- Owner: agent
- Created: 2026-12-17
- Last updated: 2026-12-17
- Review date: 2026-12-17
- Next action: none
- Blocker: none

## Goal

An accepted replacement that fails before the first readable draft must
retire its predecessor on the same visit. Discarding an unavailable link
can clear only the matching run. Later edits and starts have their own
ownership checks.

## Implementation steps

- [x] Reproduce both reports and their controls on all four forms.
- [x] Resolve a conditional discard before judging later changes. Preserve
  submission ownership through acceptance and terminal failure.
- [x] Check another page exit, a newer run, failed writes and removal.
- [x] Repeat all 34 reports and AC1–AC5 twice in Chrome. Compare case IDs,
  fields, stored bindings and requests on reload. Validate frontend and docs.
- [x] Document a finite search scope for follow-up reviews.

## Reproduction and decision

The route tests reproduced 36 failures on `be76a738`. The 28 controls
passed. The same 64 cases passed after the change. The two faults depend
on the order of events, including when reads resume.

| Report | Route cases | What distinguishes the cases |
|---|---:|---|
| [33](https://github.com/gushinets/anytoolai-platform/pull/324#discussion_r4959970799) | 24 | Complete A and B in different documents, return to A, submit C. Resume reads before failure, after failure or after expiry. Edit and reload. Keep the edit without fetching B or C. |
| [34](https://github.com/gushinets/anytoolai-platform/pull/324#discussion_r4959970813) | 40 | Discard a missing link, then edit or submit. Allow reads or block them until the edit or submission finishes. Include a different saved guest run. Reload with the new fields and only the accepted replacement when submitted. |

Both use ProposalAI and all three Writer modes. Report 33 covers guest and
paid access. Report 34 has 32 cases across both access types and eight with
a different saved guest run. A different paid operation follows paid recovery.

A matching terminal event continues the submission that created the
pending binding, including its scope after Back. A failed operation
cannot publish the success callback. A stale whole-task reset invalidates
its dependent changes. An unrelated link cleanup has no such authority.
The storage tests check both rules with and without a further page exit.

## Browser checklist

The fixed set consists of the previous 645 cases, these 64 cases and four
additional sequences on each form for guest and paid access (32 cases).

| Start from | Additional fault or action | Required outcome on reload |
|---|---|---|
| Failed C after Back | Block the draft write on the next edit, restore writes before exit | Preserve the edit and fetch no old result |
| Failed C after Back | Leave again while reads fail, accept D in a different document and return | Keep D and its fields |
| Discard an unreadable missing link | Restore reads at submission and block writes through acceptance | Save C with its input when storage recovers |
| Discard an unreadable missing link | Restore reads after editing and block the following edit's write | Preserve the latest edit without starting a run |

## Follow-up verification for PR 324

Use the following scope when requesting a verification pass on this fix.

1. Pin the head and read the change against the last reviewed revision.
   The checklist is AC1–AC5, [reports 1–27](dev-982-reset-and-return.md),
   [28–30](dev-982-reconcile-drafts.md),
   [31–32](dev-982-history-selection.md) and 33–34 above.
2. Use the existing tests and the recorded browser cases. For the two
   latest reports, run the focused commands below. Allow **zero newly
   generated scenarios** in this pass. Do not vary the fault timing,
   add navigation steps, combine cases, fuzz, or branch from a failure
   into a new search.
3. If a listed case fails, reproduce that exact sequence and record the
   first divergent state. Report any independently observed defect with
   its evidence. Continue through the remaining checklist once and stop.
   Missing evidence stays unverified. A new search needs a separate scope,
   such as a concrete user reproduction or a change to a recovery path.

This bounds scenario generation for a requested verification pass.
Normal CI and review of the diff still apply. The checklist does not
change the acceptance criteria or suppress findings.

From the repository root, run the following commands.

```sh
pnpm --dir apps/web-mirror exec vitest run test/OwnRunRecovery.test.tsx -t 'deferred draft actions'
pnpm --dir apps/web-mirror exec vitest run test/draftStorage.test.ts
```

## Results

Chrome 156.0.8078.73 passed the same 741 cases twice on a production build
with matching source hashes. Each pass included 385 guest and 356 simulated
paid cases. Of these, 269 confirmed a persisted history return. The 35 local
guest cases used the API, worker, PostgreSQL 18.4 and a deterministic provider.
Other cases used controlled API responses. No live charges were made.

- AC1 and AC2 covered failed cleanup, terminal results, exact edited values,
  empty fields and no requests for retired sessions or artifacts on reload.
- AC3 covered running and completed sessions, original input and time,
  replacements after Back, missing links and independent Writer modes.
- AC4 covered controls, transient and persistent faults, and safe paid
  retries. If storage remains unavailable, only persisted changes can
  survive reload. A complete loss of identity storage leads to Portal
  and is outside the draft recovery check.
- AC5 verified the four opt-ins. Brief Decoder and both Acceptance Builder
  modes retained their existing behavior.

The frontend check passed, including 2,611 web-mirror tests, lint, type
checks, API contract verification and production builds using cached fonts.
