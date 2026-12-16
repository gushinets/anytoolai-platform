# Execution Plan: DEV-246 — Send-Ready web journey and runtime QA

## Status

- State: active
- Owner: agent
- Created: 2026-12-10
- Last updated: 2026-12-15
- Review date: 2026-12-15
- Blocker: three unrelated local-environment runner tests prevent full-check from passing.
- Next action: review the draft integrity checks and previous baseline failures.

## Goal

Expose the existing diagnosis and rewrite scenarios through the web registry. A confirmed gap
acknowledges the completed diagnosis; an explicit second submit starts rewriting. Keep the
canonical draft and gap unchanged, and copy individual variants through the shared runtime.

## Scope

- In scope: two web definitions, product-neutral completed result acknowledgement, product UI,
  localized text, tests and browser smoke registration.
- Out of scope: prompts, providers, workflow/DSL, new routes and cross-product handoffs.

## Relevant docs

- `docs/product-specs/mvp-a2-client-surfaces.md`
- `docs/architecture/frontend-boundaries.md`
- `docs/architecture/event-taxonomy.md`

## Contracts touched

- Frontend: both Send-Ready v1 input and output schemas; explicit checkpoint acknowledgement.
- Events: diagnosis-correlated `web.gap_selected`; existing clipboard activation.
- Backend: no new routes, DB, or config. Existing session and artifact contracts are reused.

## Implementation steps

- Prove registration and parse both canonical artifacts; validate original authored input.
- Add a product-neutral completed-result acknowledgement bound to the current artifact/checkpoint.
- Use the existing workspace and shared UI tokens: source and diagnosis first, native labelled
  radio choices, then a read-only confirmed draft/gap and explicit rewrite submit.
- Localize all UI strings; verify unit and browser journeys, including error and quota behavior.
- Register the smoke in the Python runner and CI, run repository gates, and record evidence.

## Progress log

- Baseline revision: b528197fa9e91c142ea7d57ebb26cd9c1ba5e07a (task analysis); working branch feature/DEV-246.
- Doctor passed with repository Python 3.12 virtual environment; system Python lacks pytest/pydantic.
- Existing backend bundle owns workflow, validation and provider selection. No backend changes planned.

## Validation

- Registry test reproduced the missing registration (two failures before implementation).
- Focused frontend tests: 228 passed across seven suites; baseline typecheck and production build passed.
- First Compose attempt failed migration because the existing PostgreSQL volume had incompatible credentials.
  Stopped it without deleting the volume; started a fresh isolated Compose project on the runner's ports.
- Browser smoke: four passed against real API/worker/PostgreSQL, including two canonical correlated runs
  and two different clipboard copies (one distinct activated rewrite session). Weak and terminal cases
  intercept only the artifact/session response. Real API rejects invisible input with 422.
- Final keyboard-driven smoke after attachment recovery changes: 4 passed (15.2 s).
  The correlated-runs report attachment records the following session/job/artifact IDs,
  and the activation query returned one distinct session:
  - Diagnosis: `scenario_session_01796888764959136573_0000000002_2263f1259237432fa2a75f5d9035556e`;
    `job_01796888764973813676_0000000004_5c48e44b7584461a9d1bbff23d3722cc`;
    `artifact_01796888765418264238_0000000021_9dca386ae9b645cca6db35c02df0249e`.
  - Rewrite: `scenario_session_01796888767898498602_0000000006_f70aa1c1101449c2b0c4b0d40d2a4e9d`;
    `job_01796888767910253354_0000000008_567cf944dd104868afb9d6cbdee0c78e`;
    `artifact_01796888768521993863_0000000037_c59724938bf84e7184f44ec382a01997`.
- Focused Python tests: 52 passed (19 bundle, 27 product contract, 6 runner configuration).
  A sandboxed LiteLLM import failed during remote model map startup; the local-cost-map retry
  outside the sandbox passed using the unchanged fake-provider behavior.
- Final focused Send-Ready product/parser: 30 passed, including exact Unicode length, schema
  drift, prepared rewrite retry and attachment recovery. The rewrite retry test initially
  omitted the shared automatic retry and was corrected to exhaust both ambiguous attempts.
- Standalone frontend-check: workspace lint and typecheck passed; recursive tests stopped on
  the unchanged CE-kit ESLint fixture's 5-second timeout. An isolated unchanged-timeout retry
  reproduced it. No unrelated code or test timeouts were changed.
- Entire web-mirror suite (final): 1,287 passed across 44 files.
- Full-check baseline: 4,574 passed, 12 skipped, 782 deselected; three failures in unchanged
  runner deployment tests. The two production-stack tests intercept the Compose ps call but
  this checkout has a local production environment file, so an earlier environment-resolution
  call reaches their mock; the activation-marker test requires passwordless sudo as nobody.
  No production configuration, credentials, permissions or unrelated tests were changed.
- Standalone frontend-check retry passed end to end with workspace concurrency set to one:
  frozen install, all lint/typechecks, tests (including 426 CE-kit, 55 shared-ui, 349 Atom Lab
  browser and 1,287 web-mirror), generated API contract drift, and builds.
- Full-check downstream product suite run independently: 1,789 passed.
- Both smoke stacks were stopped without deleting their volumes. No deployment was performed.

### Acceptance evidence

| Acceptance | Evidence |
|---|---|
| Route and both scenario IDs | Registry and home tests; real smoke runtime-config and route. |
| Canonical diagnosis, exact input, verdict and selection | Parser and SendReadyProduct tests; real happy diagnosis and intercepted weak canonical fixture. |
| Checkpoint acknowledgement and no automatic rewrite | Shared test proves retry/duplicate/stale gating; real smoke asserts acknowledgement and one start before explicit submit. |
| Explicit rewrite with same strings and idempotency | Real happy smoke and prepared-retry product test. |
| Copy and activation | Real clipboard for two variants, database properties and distinct-session activation; controlled clipboard and event failures. |
| Input/error/recovery | Real API 422, local validation; product tests for 409, injected 429, unusable artifact, attachment, reset and locale; intercepted failed session. |
| Real unmetered backend path | Runtime-config null quota, no advisory quota calls in real smoke. |

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-10 | Retain action capability and checkpoint on displayed artifact, and invalidate on replacement/reset | Acknowledgement must not advance a different result. |
| 2026-12-10 | Explicit form submit after a successful acknowledgement | Acknowledgement records selection without starting A08. |

## Open questions

None.

## Follow-up debt

None required by this ticket.

## Review round 1 — lifecycle remediation

The owner approved Back to a prefilled source without an automatic diagnosis. Implement the
reviewed three-lifetime design: displayed-artifact copy, current-operation checkpoint and
safe-exit protection (including selected pending recovery before replay), and visit-owned
destination focus. Keep direct attached/reloaded recovery without a current-visit confirmed
source blank; preserve execution recovery. Add deterministic regression coverage and strengthen
actual browser keyboard transition evidence. No backend, provider or workflow changes.

- Red reproduction: all three new product regressions failed before source changes
  (retained Copy, Back/forward focus, New task focus).
- Implementation separates displayed copy from live, non-copy checkpoint acknowledgement,
  uses the shared navigation lock including selected pending replay boot, and carries a
  one-shot focus request through the visit's selection controller. Product Back retains
  exact confirmed source only within the current visit, with blank fallback for attachment
  or reload recovery. Same-mode reset clears the prefill snapshot.
- Focused shared/product/recovery/i18n suites: 231 passed. Final product suite: 33 passed,
  including snapshot reset and remount. Package lint/typecheck and production smoke build
  verified; a first build exposed a nested-callback TypeScript narrowing issue, corrected
  before the final run.
- Final Send-Ready smoke: 5 passed (21.9 s), real backend/worker/PostgreSQL. Assertions use
  actual browser focus before keyboard submit and verify Back before submit produces no
  new start and retains canonical source, even after editing the draft.
  Real two-run correlation:
  - Diagnosis: `scenario_session_01796894796697215058_0000000002_d36aeec037704dd89f890b8bb2e31a86`;
    `job_01796894796706306174_0000000004_940e92e6362642fb83c47652bd865e09`;
    `artifact_01796894797391221717_0000000021_8e1bb49c55534b7abd3b453b5b8c21d6`.
  - Rewrite: `scenario_session_01796894799287605940_0000000006_793f3b784b224953bd44e89c76f44a9e`;
    `job_01796894799293072276_0000000008_c7d2fe2fc324435dba106a23d5faaf3b`;
    `artifact_01796894799508385716_0000000037_91896f30c6784f2f81bb33b7137f3a79`.
  - Two clipboard copies, one distinct activated rewrite session. Weak/terminal fixture
    intercepts remain clearly labelled. Isolated smoke stack stopped without deleting data.
- Final sequential frontend-check passed: frozen dependencies, all lint/typechecks,
  426 CE-kit tests, 55 shared-ui tests, 349 Atom Lab browser tests, 1,310 web-mirror
  tests across 44 suites (23 more than the original implementation), generated API
  drift check and builds. The final 26 paid recovery continuity cases are green,
  including retained multi-mode radio focus.
- Full-check baseline: 4,574 passed, 3 failed, 12 skipped, 782 deselected. The same
  three unchanged local deployment tests failed as before (both prod-stack tests
  encountering an existing production environment file and activation marker requiring
  passwordless sudo). Config, architecture, docs and generated-doc checks passed.
  Independent downstream Python product suite: 1,789 passed. No production files,
  credentials, permissions or unrelated tests were changed.
- All review-specific acceptance and real browser checks passed; await owner push approval.

## Review round 2 — failed confirmation focus

The focused confirmation button is temporarily disabled while acknowledgement is pending.
On failure, restore its focus after re-enabling only if it originally had focus and the
user has not moved focus to another control. Success still uses the destination-focus
intent from round 1. No shared runtime or backend change.

- The lost-focus regression failed before the fix; the moved-focus case passed.
- Focused product, ResultView, shared runtime, paid recovery and i18n suites: 244 passed.
- Full web-mirror suite: 44 files, 1,311 passed. Changed package lint/typechecks passed.
- Real Chromium smoke: 6 passed, including a delayed controlled 409 with actual focus
  loss to body, focus restoration, then a real acknowledgement by keyboard without
  an extra start. The original real two-run and Back/New task cases remain green.
  Isolated smoke stack stopped without removing its volumes.
- Production web build passed through smoke. Full backend check was not rerun for this
  UI-only P3; prior full-check environment failures remain documented.

## Review round 3 — new submission versus recovery

A direct session attachment can display a rewrite without supplying the original immutable
source and confirmed gap. A new start requires both; continuing an existing execution or
reading/copying its result does not. Use the same product-owned input predicate for the
read-only field presentation and the shared submit guard, including direct form submission.
Resolve Retry from the existing recovery operation first, then from the ability to submit
new values. The default for editable products is unchanged: ordinary field validation
still applies to a fresh form. No new recovery mechanism or backend change.

| State | New submission | Recovery / exit |
|---|---|---|
| Fresh or attached editable diagnosis | Available with ordinary validation | Existing attachment rules |
| Confirmed rewrite with valid source and gap | Available subject to the existing operation lock and quota | Back preserves current-visit source; New task clears it |
| Attached or recovered rewrite without the input pair | Not offered; direct form submission ignored | Copy valid result; Back to blank diagnosis once unlocked |
| Unresolved saved start without the input pair | Not offered | Replay exact frozen request/key; Back locked while unresolved |
| Attached or accepted session with transient poll/artifact failure | Not offered without the input pair | Retry same session/artifact; Back locked until safe |
| Terminal failure or missing/unusable artifact without the input pair | Not offered; no fresh Retry | Error remains visible; Back once safe |
| Recovery-only boot (runtime config unavailable) | Not offered for missing input | Existing recovery remains usable without new admission |

- Eight regressions failed on the original code; the editable diagnosis case stayed green.
- Final focused suites: 256 passed. Full web-mirror suite: 44 files, 1,321 passed.
  Web-mirror and Send-Ready smoke lint/typechecks passed.
- Production web build and all six Chromium smoke tests passed (34.1 s). The real two-run
  case now reopens the rewrite via `?session=`, verifies no generation control, copies the
  canonical variant, and returns to the focused blank diagnosis without a third start.
  Controlled recovery failures also verify identical request/key, session and artifact IDs.
- Full backend check not rerun for this frontend-only change; no provider, workflow,
  dependency or production configuration changes. Isolated smoke stack stopped, volumes kept.

## Review round 4 — result identity and safe transitions

Bind session reads and completed artifacts to the request before using their data.
Keep selected results recoverable until a destination is available. Separate rejected
checkpoint requests from a failed local continuation and preserve recovery-only copy.
Verify the shared rules with negative tests and positive controls, then run all six
web product journeys, handoff and repository checks. Keep the existing provider,
workflow, quota and storage contracts.

### Decisions and regression evidence

- Session reads verify the requested ID in the shared client. Polling, result fetch
  and retry carry one target with both IDs, the checkpoint and allowed actions.
  A foreign session snapshot leaves the original read recoverable. A mismatched
  completed artifact cannot reach parsing, field errors, display or analytics.
  A failed replacement leaves the previous verified result copyable.
- Selection checks the destination against the product's enabled web configuration
  before leaving a result. Paid recovery with unavailable configuration retains
  storage or the URL fallback. A missing mode leaves other configured modes usable.
  Read-only replay without current form values cannot produce a stale-input warning.
- Acknowledgement requires the current completed session and the same artifact.
  A rejected request permits a retry. Ambiguous responses and a failed local
  transition offer no repeat action. The POST has no idempotency key, so transport
  loss cannot establish exactly-once delivery across reloads.
- The final variant groups Copy and New task. Schema tests pin score, commentary,
  variant and best-pick limits. The browser verifies the actual short draft POST
  with an intercepted start. A separate intercepted result exercises weak output
  rendering because the default provider fixture quotes a different draft.
- Before the fix, 16 web regressions and one shared client regression failed.
  Chromium passed all 56 cases across Send-Ready (7), ProposalAI (11),
  Brief Decoder (12), Task Finder (7), Client Update Writer (4), Acceptance
  Builder (13) and client handoff (2).
- Sequential `frontend-check` passed, including lint, type checks, 1,344 web-mirror
  tests, 427 ce-kit tests, 55 shared-ui tests, generated API type checks and builds.
  Final Send-Ready and Acceptance Builder reruns passed. The isolated stack was
  stopped with volumes retained. Documentation and generated files are current.
- The product and quick-check Python suites passed all 1,789 tests. The baseline
  stage of `full-check` reported 4,574 passed, 12 skipped and three runner failures.
  All three reproduced at `ab9ab292`. An ambient production environment file causes
  two mocked Compose tests to fail even with an empty file. Both passed without it.
  The remaining permission test requires passwordless sudo to switch users.

## Review round 5 — recoverable artifact reads and real weak input

Treat a response for another session or artifact as an inconclusive read. Keep
the requested target and attachment available for retry, and let an overlapping
valid response complete the read. Verify initial, restored and replacement runs
alongside the existing terminal-error cases. Submit the short draft through the
real browser, API and worker, then check the visible outcome and retained input.

- This supersedes round 4's terminal handling of mismatched IDs. Only a response
  for the requested artifact and session can reach schema and output validation.
  Definitive missing or unavailable responses still retire the run.
- Eight regressions failed before the change and passed afterwards. The full
  web-mirror suite passed 1,551 tests in 45 files, including paid recovery with
  and without configuration. Both affected packages passed type checks and
  changed-file lint. The Python Send-Ready bundle passed 19 tests.
- Production build and all six Chromium cases passed. One real weak-input run
  replaces the intercepted start and separate simulated terminal failure. The
  browser submitted “Can you help?” once. The default fixture quoted another
  draft, so the job failed with `structured_output_validation_failed`. The UI
  preserved the text and showed a safe error without offering gap selection.
  The job had no result artifact and the session had no view event. The separate
  weak diagnosis rendering test still intercepts the result explicitly.

## Review round 6 — retry paid configuration reads

Reproduce the failed first configuration read on both paid mode selectors.
Retry the configuration in the mounted runtime, keeping unverified destinations
disabled and any existing session, result or saved start intact. Check repeated
failures, partial configuration, recovery and the distinction from execution retry.

- A transient paid configuration failure now offers a manual retry. A recovered
  run keeps its form and result mounted, with a separate control for loading
  settings. A missing product or disabled web frontend still blocks new starts.
- Five regression cases failed before the fix. The full web-mirror suite passed
  all 1,556 tests in 45 files, including separate retries for a failed session
  read and a network failure loading settings. TypeScript, ESLint and the
  production build passed.
- In Chromium against the production build, simulated a 503 followed by a
  successful configuration response for Acceptance Builder at 1280 px and
  Client Update Writer at 390 px. Keyboard retry and mode selection worked
  without reloading. Each visit made two configuration reads, recorded one
  view and issued no start. The omitted Prepaid Request mode stayed disabled.

## Review round 7 — manual retries and keyboard focus

Cover HTTP 408 and 429 for paid settings reads with and without a JSON error
body. Keep unverified modes disabled and preserve the separate rules for
scenario starts. Reuse the selection hook's one-shot focus request after
discarding an unavailable attachment. Verify both paid mode selectors with
delayed settings, with and without a user focus change, then run the web suite
and repeat the checks in Chromium.

- Eight cases reproduced the failures before the fix. All 1,566 web-mirror
  tests in 45 files passed afterwards. The suite checks that HTTP 408 and 429
  never trigger automatic start retries and that repeated settings failures
  preserve both pending and accepted recovery. TypeScript, ESLint and the
  production build passed.
- All 18 Chromium checks passed against the production build with intercepted
  API responses. Both products allowed a keyboard retry after 408, 429 and 503,
  kept unverified modes disabled and offered no retry on 404. Each visit
  recorded one view and no starts. Focus stayed on the language selector when
  the user moved it. Otherwise the selected mode received focus, including
  Client Update Writer's restored Reply Draft mode.

## Review round 8 — checkpoint ownership and result validation

1. Reproduce a delayed confirmation, an attached guest diagnosis without a
   usable identity and paid recovery across independent settings and result
   retries. Check both retry orders and a changed configuration.
2. Let the shared runtime own the pending checkpoint for the current result.
   Protect draft writes until it settles. Preserve explicit reset, replacement,
   focus recovery and the canonical source. Require a usable start identity
   for both offering and posting a continuation.
3. Capture the output contract at start or recovery and carry it through
   session polling and artifact reads. Validate before invoking product code
   or recording a view. Keep the same contract across settings retries.
4. Verify the shared runtime and product suites, type checks, lint, production
   build, browser journeys and documentation.

- Seven regression cases failed on the previous revision. The shared runtime
  now owns the pending confirmation for the displayed result. It blocks draft
  edits while waiting, releases the editor on rejection and ignores late replies
  after reset or replacement. A guest without an identity can read a diagnosis
  and recover it on reload. Confirmation requires the same identity as a start.
- A prepared start, its session and its result carry one expected schema.
  Settings changes during a retry only affect future runs. Every product
  checks the artifact against the run's contract before rendering or tracking it.
- All 1,582 web-mirror tests across 45 files, 428 ce-kit tests, 55 shared-ui
  tests and 19 Send-Ready API tests passed. TypeScript, ESLint, the production
  build, architecture and configuration checks passed.
- Six Chromium checks with intercepted paid responses passed across Send-Ready
  and ProposalAI. Both retry orders rejected incompatible v2 results without
  exposing Copy or recording a view. A valid v1 result remained available after
  reloading settings. Each case issued one start, one poll and two result reads.
- Three additional Chromium checks delayed a real successful acknowledgement
  until after attempted typing, a reset or a replacement diagnosis. Back restored
  the diagnosed source. Late replies left new draft text intact in both the
  reset and replacement cases.
- All 59 browser smoke cases passed against the isolated local stack with the
  fake provider and targeted response interception. Send-Ready passed all 7
  cases on rerun after narrowing the alert locator to exclude Next.js route
  announcements. ProposalAI passed 12, Brief Decoder 13, Client Update Writer 7,
  Acceptance Builder 13 and Task Finder 7. The guest outage case recorded zero
  checkpoint events before reload and one afterwards, with a single diagnosis.

## Review round 9 — preserve edits and retire unavailable actions

1. Reproduce the loss of edits before confirmation on new, linked and recovered
   diagnoses. Cover empty, unchanged and different text, including whitespace.
   Verify cancellation preserves the form, selection and recovery handle.
2. Compare the editable draft with the canonical diagnosis before sending
   `select_gap`. Use the same comparison for the previous-details notice.
   Require explicit consent to discard a different draft and keep the original
   source for rewrites and Back. Keep the pending edit lock from round 8.
3. Give the runtime a positive rule for retrying a rejected checkpoint action.
   Retire unavailable and uncertain actions while preserving the readable result,
   editor, copy and fresh diagnosis. Check missing sessions, disallowed actions,
   retryable conflicts, malformed responses, late replies and resets.
4. Run the shared client and web suites, type checks, lint, production build,
   six browser smoke suites and focused recovery checks. Verify documentation.

- Fifteen focused cases failed before the fix. Send-Ready now compares the
  current editor value with the diagnosed source even when the session has no
  local input. A native confirmation protects every different nonempty string,
  including edits to spacing. Cancellation leaves the draft and choice intact
  and sends no request. Empty and identical drafts need no confirmation.
- The runtime permits a manual retry only for a parsed HTTP 409 with
  `scenario_checkpoint_conflict`. The client distinguishes this response from
  a forbidden action or an inactive checkpoint. The runtime retires the action
  for all other responses, including a missing session, and invalidates retained
  callbacks. A fresh diagnosis has its own actions.
- All 1,595 web-mirror tests across 45 files, 429 ce-kit tests and 55 shared-ui
  tests passed. The first web run exposed a race in a paid denial focus test.
  The assertion now waits for React to focus the expected heading. All 37
  Send-Ready bundle and scenario runtime API tests passed with PostgreSQL.
  TypeScript, ESLint, production build, generated API type, configuration and
  architecture checks passed.
- All 27 additional Chromium cases with intercepted paid responses passed.
  They covered linked, accepted and pending diagnoses, unchanged and different
  drafts, cancellation, confirmation, 404, 409, 503 and all seven languages.
  Six more checks delayed successful responses from the local API, with and
  without prior edits, through normal confirmation, reset and replacement.
- All 61 Chromium smoke cases passed on the isolated API, worker and PostgreSQL
  stack with the fake provider and targeted interceptions. Send-Ready passed 9,
  ProposalAI 12, Brief Decoder 13, Client Update Writer 7, Acceptance Builder 13
  and Task Finder 7. Cancelling on a linked diagnosis sent no selection request.
  Accepting recorded one action. An intercepted 404 left the old diagnosis
  readable and only a fresh check enabled another selection.

## Review round 10 — keyboard focus after repeated settings failures

1. Reproduce a delayed second HTTP 503 with and without a recovered result.
   Cover keyboard activation, moving focus to Language and activation without
   focus. Keep the settings request independent from session and result retries.
2. Share the retry control and its focus request across both settings error
   views. Remember whether the control had focus before loading. On settlement,
   consume the request once and restore lost focus only if retry remains available.
3. Check repeated Enter in Chromium across all six pages and with recovered
   results. Run the web and shared UI tests, type checks, lint, production build
   and documentation checks.

- Three tests reproduced focus loss before the fix on a fresh page, a pending
  replay and an accepted session. All nine cases now pass, including moving
  focus to Language and activating a button that did not have focus. The same
  retry control handles remounting and re-enabling after a settings request.
- Chromium reproduced the issue on all six fresh product pages and restored
  Send-Ready and ProposalAI results. All 22 checks with intercepted responses
  passed after the fix. Enter retried only the settings request, including
  after HTTP 408 and 429. Moving focus to Language preserved it there.
  Four additional checks paired a failed result read with failed settings.
  Each keyboard retry sent only the request for the selected control.
- All 1,604 web-mirror tests across 45 files and 55 shared-ui tests passed.
  TypeScript, ESLint, production build, architecture and configuration checks
  passed.
- All 61 product smoke cases passed in Chromium on the isolated API, worker
  and PostgreSQL stack with a fake provider and targeted interceptions.
  Send-Ready passed 9, ProposalAI 12, Brief Decoder 13, Acceptance Builder 13,
  Client Update Writer 7 and Task Finder 7.

## Review round 11 — one activation per Enter press

1. Trace every action button and implicit form submission. Reproduce key repeat
   across a successful confirmation, a checkpoint conflict and a settings retry.
2. Cancel native activation on repeated Enter at the shared control boundary.
   Keep focus restoration, normal keyboard navigation, typing and clicks intact.
3. Use Chromium to hold Enter through focus changes and release it before the
   next press. Assert request counts, including restored sessions. Run unit,
   type, lint, build and browser checks across all six products.

### Results

- The previous keyboard checks used separate presses. Holding Enter reproduced
  the unwanted rewrite and the second selection after HTTP 409 both before and
  after round 10. Restoring settings focus in round 10 also let four repeats
  after HTTP 429 send four more requests on every product.
- All 20 button call sites in the web host and shared UI use the same primitive.
  The shared guard cancels native activation only for repeated Enter. The product
  form also uses it for implicit submission from inputs. Chromium reproduced
  this path when validation focused the empty amount in Client Update Writer.
  Repeated newlines in notes and fresh Enter in the amount field still work.
- A separate observation pass over the web tests dispatched keyboard events on
  enabled shared buttons across 118 combinations of type and label, including
  translations and test fixtures. Every combination cancelled repeated Enter
  and left fresh Enter, repeated Space and repeated Tab uncancelled.
- Two button tests and five Chromium cases exposed the defects before the fix.
  The settings assertion counts requests from the first manual retry, since
  initial recovery reads the session for both scenario selection and polling.
- Fourteen additional Chromium checks with intercepted responses passed.
  Fresh and linked diagnoses sent no rewrite before release and exactly one
  after a new press. A conflict required a new press to retry. Four repeats
  added no settings requests on six fresh pages, restored Send-Ready and
  ProposalAI results, a pending Send-Ready replay or a linked Send-Ready result.
- All 1,604 web-mirror tests and 57 shared UI tests passed. TypeScript, ESLint
  and the production build passed. Configuration, architecture and documentation
  checks passed. Generated documentation matched using the local LiteLLM cost
  map after the background import failed in the sandbox.
- All 65 product smoke cases passed in Chromium with the isolated API, worker,
  PostgreSQL and fake provider, including targeted HTTP interceptions.
  Send-Ready passed 12, ProposalAI 12, Brief Decoder 13, Acceptance Builder 13,
  Client Update Writer 8 and Task Finder 7.

## Review round 12 — preserve drafts across focus changes

1. Reproduce Enter repeats reaching a textarea after Back, New task, validation
   and dismissal of an unavailable session. Check the exact value after release
   and the ability to submit a restored 4,000-character draft.
2. Let a textarea accept repeats only when it received the first Enter keydown
   during this focus. Clear that permission on release, blur or remount.
   Preserve ordinary multiline editing, focus management and caller callbacks.
3. Check all six products in Chromium, including the two mode selectors that
   receive focus after session dismissal. Run unit tests, lint, type checks,
   production build, smoke suites and documentation checks.

### Results

- Both the previous revision and the round 11 fix allowed a held Enter to edit
  the destination textarea. The button and input checks missed the transition
  into a multiline editor. Two shared UI tests and four Chromium cases failed
  on the round 11 revision and passed with the new guard.
- The shared textarea tracks whether it received the initial Enter keydown.
  The flag survives a controlled rerender and clears on blur or Enter release.
  A new editor starts with no active press. No document listener, timer or
  product-specific focus change is needed.
- Chromium verified the exact 4,000-character draft after Back and the same
  text in the next diagnosis request. New task after diagnosis and after
  rewrite left the editor empty. With a missing session, a fresh Enter in the
  editor followed by four repeats still inserted five line breaks.
- The additional six-product pass covered 20 focus transitions. Validation
  and New task preserved the expected values on every product. After a
  controlled HTTP 404, focus went to the mode radio in Acceptance Builder and
  Client Update Writer and to the first textarea in the other four products.
  Send-Ready also covered Back and resetting a completed rewrite. All six
  editors accepted local repeats. In ProposalAI and Task Finder, changing
  fields and returning during a press left both fields unchanged until the
  next press.
- All 14 additional confirmation and settings checks from round 11 passed.
  The local API, worker, PostgreSQL and fake provider smoke run passed all
  67 Chromium cases, including targeted HTTP interceptions. Send-Ready passed
  14, ProposalAI 12, Brief Decoder 13, Acceptance Builder 13, Client Update
  Writer 8 and Task Finder 7.
- All 1,604 web-mirror tests and 59 shared UI tests passed. TypeScript,
  ESLint, production build, configuration, architecture, documentation and
  generated documentation checks passed. The repository-wide full check
  was not rerun in this round.
