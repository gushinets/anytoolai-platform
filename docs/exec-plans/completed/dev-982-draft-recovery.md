# DEV-982 – Keep retired runs out of saved drafts

## Status

- State: completed
- Owner: agent
- Created: 2026-12-14
- Last updated: 2026-12-16
- Review date: 2026-12-16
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
| 2026-12-15 | Only field edits can supply draft values. Retry a missed edit until it is saved, superseded or discarded. | A submission can belong to a cached form. Even an unchanged snapshot can contain newer fields. |
| 2026-12-15 | Check pending keys at pagehide at the product visit level. | A document can leave with pending resets in inactive modes. The next document may replace their bindings. |
| 2026-12-15 | Compare the previous binding with the current one on acceptance. | New task removes the previous session even when an edit immediately creates a new draft. |
| 2026-12-15 | Require the matching pending key on paid retry, replay and acceptance. | A second document can replay a pending operation and dismiss it before the first response arrives. |
| 2026-12-15 | Retain a missed edit per mode and retry on pagehide and product unmount. | A reload may occur before the next submission. The All tools link also unmounts the product without pagehide. |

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
| 2026-12-15 | Reproduced 19 failing cases with missed edits and history navigation. Chrome confirmed both failures in Update, including an inactive mode. | Test fresh acceptance, paid replay and navigation. |
| 2026-12-15 | All 19 production browser cases passed. The focused and frontend suites hit timeouts while running together with Chrome. All 542 focused tests passed separately with unchanged timeouts. | Repeat frontend-check separately. |
| 2026-12-15 | The ce-kit ESLint test timed out during parallel workspace tests and passed alone in 2.83 seconds. | Run frontend-check with `npm_config_workspace_concurrency=1` and `VITEST_MAX_WORKERS=1`. |
| 2026-12-15 | The sequential frontend check passed with 1,549 web host tests, 349 Atom Lab browser tests, API type verification and production builds. Architecture, documentation and whitespace checks passed. | None. |
| 2026-12-15 | Reproduced 12 failures on 03a6c32d across four forms. The earlier tests waited for acceptance before navigating, or submitted again before reloading. | Check independently ordered edits and responses. |
| 2026-12-15 | All 12 production browser cases passed with pagehide. Chrome still lost an Update edit when leaving through All tools in the same document. | Test both navigation paths. |
| 2026-12-15 | All 16 production browser cases and 35 targeted tests passed. Type checking and lint passed again for the final changes. | Complete the frontend and documentation checks. |
| 2026-12-15 | Frontend check passed with 1,582 web host tests, 349 Atom Lab browser tests, API type verification and production builds. Architecture, documentation and whitespace checks passed. | None. |
| 2026-12-15 | Reproduced 20 regressions on d35ab961. The paid cases lost text before the start response. | Separate draft edits from session binding. |
| 2026-12-15 | A further paid replay test found that late acceptance recreated a cleared paid operation. Chrome reproduced this on Update for both a first start and a rewrite. | Verify ownership in the shared client before updating the draft. |
| 2026-12-15 | Verified the first save of an empty draft, delayed acceptance, reset and paid replay. The full web suite passed after the final change. | None. |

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
The v1 storage format stays unchanged. Recovery uses session identity without a timestamp comparison.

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
during a completely unobserved gap, including an unavailable read at pagehide.
The first unknown candidate after a failed reset is conservatively excluded.
Ordinary edits leave an unreadable binding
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

## Editable fields and document navigation

- [x] Reproduce a missed edit followed by acceptance, and a reset followed by another document's run.
- [x] Separate the source of editable values on a fresh submission from the saved fields used during paid replay.
- [x] Keep recovery decisions for all draft keys at the product visit level. Observe unresolved changes
  at pagehide before another document can replace their bindings, including inactive Writer modes.
- [x] Test reads that recover or stay blocked, edits and reloads, paid replay, and real same-tab navigation.

Chrome 156.0.8078.73 ran the production build on base `fa8062bc` with Git blobs
`c6f39290` (draftStorage), `c768d994` (ProductRunPage), `9a639137` (useProductSelection)
and `6d0b3046` (MultiModeProduct). The guest checks used the local API, worker,
PostgreSQL 18 and deterministic provider.

| Form | Last edit unreadable | Last edit unwritable | Failed reset removal then unreadable edit | Back after unresolved reset | Back with inactive mode |
|---|---|---|---|---|---|
| ProposalAI | Pass | Pass | Pass | Pass | Single mode |
| Update | Pass | Pass | Pass | Pass | Pass |
| Reply Draft | Pass | Pass | Pass | Pass | Pass |
| Prepaid Request | Pass | Pass | Pass | Pass | Pass |

The edit cases restored storage before submission. The history cases blocked both
reading and removal during New task, confirmed A was readable at `pagehide`,
completed B in another document and verified `pageshow.persisted` before editing.
All 19 reloads restored the exact fields and fetched B and its artifact once each.
The saved binding retained B's input and start time. No reload fetched A or started
a new session. Component tests covered continued read failures and paid replay with
independently edited fields, including a failed draft read at acceptance.

## Delayed acceptance and missed edits

- [x] Reproduce a late acceptance after another document edits the draft, and a missed edit followed directly by reload.
- [x] Give edits and accepted sessions independent ownership. Keep failed edits per draft and retry them before navigation.
- [x] Check concurrent edits, failures, retries, resets, paid recovery and inactive modes across the four forms.
- [x] Verify the production browser journeys and document the persistence boundaries.

Chrome 156.0.8078.73 exercised the production build on base `03a6c32d` with
Git blobs `d1fdbac8` (draftStorage), `e1b39b01` (ProductRunPage) and
`4b5a9f95` (useProductSelection). The guest checks used the local API, worker,
PostgreSQL 18 and deterministic provider.

| Guest form | Delayed acceptance after Back | Missed read then reload | Missed write then reload | Missed read then All tools |
|---|---|---|---|---|
| ProposalAI | Pass | Pass | Pass | Pass |
| Update | Pass | Pass | Pass | Pass |
| Reply Draft | Pass | Pass | Pass | Pass |
| Prepaid Request | Pass | Pass | Pass | Pass |

The browser held the real start response before delivering it to the application.
The user journey opened the directory and product in new documents in the same tab,
edited the form, went Back twice and verified `pageshow.persisted`. After acceptance,
reload restored the later fields and fetched the original session and artifact once
each. The binding retained the original input and dispatch time.

The other cases failed removal during New task and blocked the next edit's read or
write for that draft alone. The tests confirmed the old record was still present
before leaving. Reload or reopening via All tools restored the exact replacement
text without any session or artifact request. All tools kept the same document.
None of the 16 returns started a run. Paid cases used component tests.

## Independent field edits and run recovery

- [x] Reproduce stale regeneration, a second edit restoring the initial text, and New task during a rewrite across all four forms.
- [x] Restrict field writes to edits and retries of missed edits. Compare only the previous session binding on acceptance.
- [x] Exercise guest and paid recovery repeatedly, including replay, blocked storage, navigation and reload.
- [x] Verify production browser journeys and run frontend, architecture and documentation checks.

All 20 new four-form cases failed on `d35ab961`. They cover regeneration from
a cached guest or paid page, undoing a missed edit in a second document and
starting a new task while a rewrite is pending, with successful or failed removal.
The storage tests also force the first successful retry at submission, page exit
or acceptance. The initial 600 tests in nine focused web suites passed twice.

Chrome 156.0.8078.73 ran two passes of 32 guest cases on a production build
with the local API, worker, PostgreSQL 18 and deterministic provider. Each form
passed regeneration, undo, both reset variants, delayed acceptance, missed reads,
missed writes and client navigation. The tests checked the actual history restore,
the reloaded fields and session requests. No reload sent a new start.

With a simulated Portal identity and API responses, Chrome also reproduced a
dismissed paid session returning after replay. The paid fix passed two runs
of 12 paid cases. All four forms kept newer fields on regeneration and respected
New task after replay of either a first start or a rewrite. A dismissed operation
produced zero start, session or artifact requests on reload. These checks did
not exercise a live Portal or billing service.

A broader matrix found three failures when the first successful field save
created a previously absent key. The guard now checks for deletion separately
from a change of session ID. All 24 combinations of initial draft, first
successful save and intervening edit passed. Chrome repeated the first-save
case twice on each guest form and repeated all 12 paid cases on this build.

The repository frontend check passed, including 349 Atom Lab browser tests,
generated API types and builds. After the last storage change the web build,
type check, lint and all 1,628 web tests passed. All 429 shared client tests
passed twice. An additional concurrent run hit the ESLint fixture timeout.
The isolated rerun passed with the original timeout.

## Task identity and paid write confirmation

- [x] Cover delayed first starts and paid verification failures before changing the implementation.
- [x] Identify a draft task independently of its editable values and session. Invalidate outstanding work on New task.
- [x] Require ownership after writing a paid request, including an inconclusive verification. Confirm the exact accepted record before binding.
- [x] Repeat guest and paid flows, check history restoration and reload, and run repository checks.

On `c3ea28cb`, all 12 new form checks and three shared client regressions failed.
The reproduction covered the first guest start, a paid pending write followed by
a read error, and an accepted write followed by a read error. The initial solution
also failed four cases with every storage mutation blocked during New task.

A cached edit or submission now carries the task ID it observed at page exit.
The ID is independent of the session and survives edits. Reset invalidates the
ID and retries blocked invalidation on a successful save or exit. A paid handle
requires its own key as soon as the pending write returns. After acceptance,
only a confirmed record for the current identity can bind the original input
and start time. A transient read error allows one more read.

Chrome 156 ran against a production build with draft storage at `e0e4b08b`,
ProductRunPage at `c741f33b`, paid start recovery at `3a19e1fa` and prepared
starts at `d066f2a8`. All 28 guest cases passed with the local API, worker,
PostgreSQL 18 and deterministic provider. The short ProposalAI profile and
Prepaid Request notes required English for generation. Both selectors returned
to Auto on reset. Each form covered the first delayed start with and without a
reset, blocked removal, a complete storage outage during reset and a subsequent
successful edit. Reload after reset sent no start, session or artifact requests.

An independent set of 49 component scenarios passed twice, including paid
retries across all seven forms. Paid tests used a simulated Portal identity
and API responses. No live billing service was involved.

Chrome also passed all 20 paid cases with simulated services and 40 guest cases
with routed API responses. The latter include controls for continuous storage
failure, in which the current form stays usable but the old record remains.
One of the 16 controls lost a static chunk during a concurrent Next.js rebuild.
All 16 passed together after the build finished.

All 639 targeted web tests passed. A concurrent run timed out waiting for a
selected result. It passed three isolated runs and the full suite. The first
frontend check timed out opening Atom Lab. The repeat passed with the original
timeouts, including 349 Atom Lab tests, 437 shared client tests, 1,646 web tests,
generated API types and builds. The changed web files also passed lint and type
checks after the reset retry change.

## Storage outcomes and paid dismissal

- [x] Reproduce a transient read during guest acceptance, failed paid dismissal, and a refused fresh paid write.
- [x] Distinguish confirmed storage state from unavailable evidence for both guest and paid recovery.
- [x] Keep an unconfirmed paid dismissal for the product visit. Retry only against the operation it belongs to.
- [x] Exercise same-key retries, conflicting changes, remounts and actual browser history, then verify the frontend and docs.

At `8887b42d`, 16 form cases and one client case reproduced all three reports.
The read of a draft or task marker can throw once without changing the saved
record. A second read now supplies evidence for the existing comparison.
A missing marker, a changed predecessor or continued failure after navigation
still prevents a delayed response from taking over.

Paid dismissal and prepared starts now share the same ownership check. A failed
result dismissal retains only its identity for the visit. Edits and exits can
retry it across modes without removing someone else's request. Pending writes
are verified in the same function that writes them. An unchanged slot permits
another fresh attempt. Inconclusive verification keeps the original key guard.

Testing found that reading again after releasing a definitely rejected request
could lose the release when the read threw. Verification of removal now applies
only to accepted results. Chrome confirmed that the same input retries with the
original key and edited input uses a new one in all four draft-enabled forms.

The expanded web suite passed 720 tests. All 439 shared client tests and 83
additional component cases across the seven paid forms passed twice.
Chrome 156 passed 40 guest checks across two runs with the local API, worker,
PostgreSQL 18 and deterministic provider. Both runs covered transient failures
on the marker and draft keys in all four forms. Reload fetched only the new
session and its artifact, preserving the original input and start time.

Chrome also passed 20 focused checks, an 80-case regression run and 44 final
checks with simulated services. These include repeated cases. Paid checks used
a test Portal identity without live billing. Persistent storage failure can
still prevent cleanup through reload. No retry may erase an unrelated operation.

The frontend check passed lint, type checks and 349 Atom Lab browser tests.
It stopped on a paid-denial test that checked focus before the React effect
ran. The test now waits for focus on the same heading. All 1,669 web tests
then passed, including a separate repeat of the 360 cases in the four changed
web suites. Generated API types, workspace builds and web lint and type checks
also passed when run separately.

## Dismissal across recovery paths

- [x] Reproduce failed cleanup through the original paid request and through an explicitly opened result link on both revisions.
- [x] Keep the operation-specific cleanup for the product visit and retry outstanding work on edit or exit.
- [x] Preserve a different paid key, another attachment and valid fallback results across modes and history.
- [x] Verify request counts and restored fields in the React routes and production Chrome, then repeat the client and repository checks.

Chrome 156 reproduced both reports on the PR head `b93b0e98` and its merge
base `1fc8ffbd`. Each revision failed 12 cases across ProposalAI and the three
Client Update Writer modes and passed all 12 controls. A completed paid start
could still be recorded as pending. The previous retry lost its key. A consumed
result link could also restore the dismissed session independently of the draft.

The visit now retains each unsuccessful guarded removal across modes. A newer
key or different attachment survives. A known rejection can release its key
until retry or page exit. A history navigation test caught the need to end this
permission when another document can start replaying that key.

Two production Chrome runs passed the same 48 checks each with simulated API
and Portal responses. After a temporary failure, reload restored the edited
fields without starting or fetching the dismissed run. The checks also covered
page exit, edited and unchanged retries after a capacity rejection, and Back
while the next page was replaying a request. No live payments were made.

The frontend check passed, including 1,703 web tests, 439 client tests, 349
Atom Lab browser tests, generated API type checks and builds. A concurrent
repeat of the client tests timed out on the ESLint fixture. The entire package
passed again in isolation with the original timeout.

## Ownership across navigation

- [x] Reproduce a reset whose draft read and removal fail through page exit, followed by another document's acceptance and a cached edit in all four guest and paid forms.
- [x] Give each operation a known target. Bound unresolved work to its document and carry only identified ownership across navigation. Keep submitted input separate from editable values.
- [x] Recheck all 17 review cases and the five acceptance criteria, including unrelated modes, terminal outcomes, paid retries, links and repeated browser reloads.

### Coverage by review round

| Review | Cases | Required behavior on reload |
| --- | ---: | --- |
| 1 | 1 | Editing an older page keeps the newer session and its original input. |
| 2 | 1 | A reset in the active tab still applies when reading and removing the draft both fail. |
| 3 | 2 | A missed edit reaches the replacement run. Exiting a reset page cannot revoke a later document's run. |
| 4 | 2 | Delayed acceptance preserves newer fields. Page exit retries a missed edit without a new submission. |
| 5 | 3 | Regeneration preserves later edits. An undo after a successful retry stays undone. A reset followed by edits supersedes a delayed rewrite. |
| 6 | 3 | Reset also supersedes a delayed first start. Paid retry requires the original pending key after an uncertain write. A verified accepted session restores the form. |
| 7 | 3 | A transient task read retries. A failed paid dismissal retries against the same session. A confirmed missing first write allows retry. |
| 8 | 2 | Dismissal can still identify an accepted operation stored as pending. Clearing a link retries against only the original session. |

The additional history case keeps the read failure active through page exit.
The next page accepts B in the same mode. On Back, the older page edits its
reset form. Reload must restore that edit together with B's original input,
time and result. The guest must poll only B. The paid form must restore its
fields automatically from the matching binding without another start.

### Acceptance evidence

| Criterion | Check |
| --- | --- |
| Transient storage failures | The shared storage and route tests inject removal and write failures, edit, then remount with the same storage before another submission. |
| Correct fields and network behavior | Chrome checks all four forms after reset and after failed or expired sessions, missing artifacts, unavailable results and invalid results. Reload must restore exact fields and issue no retired session or artifact GET and no start POST. |
| Valid execution and sibling recovery | Mode round trips preserve sibling drafts. Running and completed sessions retain the submitted input and start time. A deliberate replacement recovers independently. |
| Controls and persistent failure | The local API, worker, PostgreSQL 18 and deterministic provider exercise guest resets, temporary faults and replacement. Simulated responses cover paid identity and repeatable timing. A blocked guest draft still permits generation. Paid requests require durable recovery before sending. |
| Existing consumers | ProposalAI and the three Client Update Writer modes are the only opt-ins. Brief Decoder and Acceptance Builder keep their existing behavior. |

### Verification results

On `7ff460ff` all eight new route cases failed. With task ownership recorded on
the binding, all eight pass. Ten additional storage cases cover reset and
replacement across page exit with the same, newer, legacy or unreadable binding.

Verified 400 successful Chrome 156 cases, including repetitions, with 100 per
form. The set includes 40 runs against the local deterministic API and 360 with
simulated services. The paid cases used a test Portal identity without billing.
Four timed-out control navigations were repeated. The terminal checks first
counted Next.js's empty route announcer as an alert. After inspecting it, both
passes verified that no application alert or nonempty announcement remained.

The frontend check passed lint, types and 439 client tests. One unrelated
Atom Lab test timed out after 348 passed. That test passed three times with
the original timeout. The remaining steps passed separately, including 1,721
web tests, generated API type verification and workspace builds. A separate
repeat passed all 499 tests across seven recovery suites and all 36 paid
start tests.
