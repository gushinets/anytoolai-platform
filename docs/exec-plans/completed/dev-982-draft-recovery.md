# DEV-982 – Keep retired runs out of saved drafts

## Status

- State: completed
- Owner: agent
- Created: 2026-12-14
- Last updated: 2026-12-15
- Review date: 2026-12-15
- Next action: none
- Blocker: none

## Goal

After New task or definitive retirement, the next successful value save must prevent
the retired result or error from returning on reload. Preserve valid accepted runs
with their original input and start time.

## Scope and contracts

ProposalAI and all three Client Update Writer modes share the browser draft runtime.
Keep the v1 envelope, separate paid request recovery, owner and scenario isolation,
handoff priority, UI and backend contracts unchanged. See
[frontend boundaries](../../architecture/frontend-boundaries.md).

## Implementation steps

- [x] Reproduce failed cleanup followed by a successful edit and fresh visit.
- [x] Share the visit's eligibility rule between guest resume and draft saves, including paid submit.
- [x] Verify valid recovery, replacement, attachment and owner isolation. Document storage limitations.

## Validation

- [x] Run focused storage, product, paid recovery and attachment tests.
- [x] Run frontend-check, validate-docs and git diff --check.
- [x] Verify healthy and transient-failure guest reloads in a production build.

### Guest browser evidence

Tested the DEV-982 changes on base `5b22593ec337c1315a529ce53f4d0bb095774016`
with `draftStorage.ts` at Git blob `2965f125` and `ProductRunPage.tsx` at `5e8523ee`.
Chrome 156.0.8078.73 ran against a production Next.js 15.5.28 build with Node 24.22.1,
pnpm 10.34.1, the local API and worker, PostgreSQL 18.4 and the deterministic provider.

| Guest form | Healthy cleanup | Failed removal | Failed removal with a mode round trip and a sibling draft |
|---|---|---|---|
| ProposalAI | Pass | Pass | Single mode |
| Update | Pass | Pass | Pass |
| Reply Draft | Pass | Pass | Pass |
| Prepaid Request | Pass | Pass | Pass |

Each case used a fresh guest context. The injected failure affected only the active
draft's removal during New task. Its old run remained until the first edit. In all
11 cases the saved v1 record then held only editable values. A full same-tab reload
restored the selected mode, replacement text, empty untouched fields and default
controls. No old result, error or previous-details notice appeared. The network log
showed zero retired session or artifact reads and zero automatic starts. A deliberate
replacement produced distinct session and artifact IDs and resumed alone after another reload.

The short ProposalAI profile failed automatic language detection on the first attempt.
The local language validator also left both short Prepaid Request notes unresolved.
For generation only, the checks selected English for experience gaps and request language.
Both selectors returned to Auto on reset and stayed there through the clean reload.
A navigation timeout before the final Prepaid Request case was retried with a longer
page-load timeout. All three Prepaid Request cases passed on that run. Paid coverage
used component tests with deferred API responses.

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-14 | Select the validated stored run during the value write. | A separate cleanup may fail. |
| 2026-12-15 | Retain only the IDs this visit superseded or retired per mode. | Another document can save a valid binding while the page is cached. An ID mismatch alone says nothing about which session is newer. |
| 2026-12-15 | Record an unresolved change only when reading and resetting or replacing the key both failed. | An empty key, an unavailable key and a successful overwrite have different recovery guarantees. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-12-14 | Confirmed four opt-ins and two value-save sites at 5b22593e. Repo doctor passed with Python 3.12.13. System Python lacks pytest and pydantic. | Reproduce the stale binding. |
| 2026-12-14 | Confirmed all four reset regressions with passing healthy controls. Reproduced stale bindings for five terminal outcomes, two resume failures, a rejected proposal, a matching attachment and both paid save paths. | Share the selector. |
| 2026-12-14 | Applied the selector to guest resume, edits and paid submit. Preserved original run input and time, and documented the limit when storage remains unavailable. | Verify browser reloads and the full frontend. |
| 2026-12-14 | All 450 focused tests and 11 production browser cases passed. The frontend check requires local Chromium access and the default API URL for its Next.js configuration test. | Run the complete check with those settings. |
| 2026-12-14 | Full frontend-check passed, including 349 Atom Lab browser tests, 1,478 web host tests, generated API type checks and production builds. Documentation and whitespace checks passed. | None. |
| 2026-12-15 | Reproduced the history navigation failure in all four component cases and in Chrome for ProposalAI and Update. | Check both fresh and stale bindings. |
| 2026-12-15 | Confirmed all four forms preserve a later run after Back. Verified failed replacement and reset across Back for each form. | Complete repository checks. |
| 2026-12-15 | Passed 484 focused tests and the full frontend check with 349 Atom Lab browser tests, 1,491 web host tests, generated API type checks and production builds. Architecture, documentation and whitespace checks passed. | None. |
| 2026-12-15 | Reproduced eight failures across four forms when both reading and changing the key failed. Chrome reproduced both failures on ProposalAI and Update. | Verify recovery and repeat the history tests. |
| 2026-12-15 | Passed 520 focused tests and all 12 history navigation cases with the production build. | Run the full frontend and documentation checks. |
| 2026-12-15 | Frontend check passed with 1,527 web host tests, 349 Atom Lab browser tests, API type verification and production builds. Architecture, documentation and whitespace checks passed. | None. |

## Review follow-up – history navigation

An older page restored from the browser back/forward cache can still show A after
a second document in the same tab has saved B. Editing A must preserve B's session,
original input and start time. A failed replacement write must still exclude its
predecessor. These cases are indistinguishable from the selected ID alone.

- [x] Reproduce the two-document edit and reload, including Writer mode switches.
- [x] Scope invalidation to the identities displaced by acceptance, reset or terminal failure.
- [x] Check guest and paid recovery, storage failures, and production browser navigation.

A replacement or explicit reset retires the active session and the binding read
from the same draft key during the change. A targeted failure retires only its
session. The visit remembers these IDs across mode switches even if saving fails.
The v1 storage format stays unchanged. No timestamp comparison or history event
handler is needed.

### Browser verification after the review

Chrome 156.0.8078.73 ran the production build on base `33754385` with
`draftStorage.ts` at Git blob `c078d2a5` and `ProductRunPage.tsx` at `d1eb9ec2`.
The local API, worker, PostgreSQL 18 and deterministic provider served guest runs.
A direct load of ProposalAI sometimes reloaded on Back due to the response cache
policy. Opening the form from the tool directory allowed Chrome to cache it.
Every case below verified `pageshow.persisted` before editing the restored page.

| Guest form | Later run from a second document | Failed replacement write | Failed New task removal |
|---|---|---|---|
| ProposalAI | Pass | Pass | Pass |
| Update | Pass | Pass | Pass |
| Reply Draft | Pass | Pass | Pass |
| Prepaid Request | Pass | Pass | Pass |

A fresh load after editing restored the revised fields. In the first column it
requested only the later session and its artifact, once each, and indicated that
the result used earlier details. In the fault cases the previous binding remained
in storage until the edit. Reload then made zero session or result requests.
None of the 12 reloads issued a new start. Paid recovery used component tests.

## Recovery when a draft cannot be read

A cached form can show A while its tab holds B. If both reading and removing B
fail, remembering A alone cannot enforce the user's reset. Acceptance has the same
failure mode when replacing an unreadable draft. A terminal failure still applies
only to its specific session.

- [x] Reproduce a reset and an accepted replacement with both storage operations blocked.
- [x] Distinguish an unavailable read from an empty draft, and observe whether a change committed.
- [x] Keep incomplete invalidation scoped to the mode and owner. Reconcile it on reliable
  storage evidence across resume, edits, paid submission and subsequent acceptance.
- [x] Check the failure combinations, later unrelated bindings, mode switches, reloads and real history navigation.

### Storage outcomes

| Previous draft | Reset or replacement | Effect on recovery |
|---|---|---|
| Readable | Saved | Respect the new contents. |
| Readable | Failed | Exclude the displaced ID, if present. A later unrelated run stays eligible. |
| Unreadable | Saved | The new contents supersede the unknown predecessor. |
| Unreadable | Failed | Keep the change pending for that form and mode. |

The first reliable read converts a pending change into an ID-specific decision.
An accepted session matching that ID remains eligible for idempotent replay.
An empty read, successful deletion or overwrite also ends the uncertainty.
A failed attempt to save the edited fields retains the decision for subsequent
edits and mode switches. A terminal failure can only retire its own ID.

The v1 envelope contains no ordering proof for a write from another document
during a completely unobserved gap. The first unknown candidate after a failed
reset is conservatively excluded. Ordinary edits leave an unreadable binding
intact and stay in the form until a later save. No new storage keys or clocks
are required.

### Combined storage failure checks

Chrome 156.0.8078.73 ran the production build from `28937f59` with
`draftStorage.ts` at Git blob `9bf330a9` and `ProductRunPage.tsx` at `0b5e2877`.
The guest checks used the local API, worker, PostgreSQL 18 and deterministic
provider. The first page completed A, the second completed B in the same tab,
and Back restored the first page with `pageshow.persisted` set. The stored
binding still pointed to B.

| Form | Read and reset both failed | Read and replacement both failed | Ordinary edit |
|---|---|---|---|
| ProposalAI | Pass | Pass | Pass |
| Update | Pass | Pass | Pass |
| Reply Draft | Pass | Pass | Pass |
| Prepaid Request | Pass | Pass | Pass |

Each injection targeted only the current draft key. The checks confirmed both
operations threw and B remained on disk. After restoring storage, each Writer
mode was switched away and back. No old session or result was fetched on the
mode switch or after editing and reloading. Ordinary edits preserved B and its
original input and time. Reload then requested B and its artifact exactly once.
No reload issued a start. Paid edit and submit paths used component tests.
