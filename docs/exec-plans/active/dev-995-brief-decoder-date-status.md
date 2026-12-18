# DEV-995 — Preserve date status in Brief Decoder findings and questions

## Status

- State: active
- Owner: agent
- Created: 2026-12-18
- Last updated: 2026-12-18
- Review date: 2026-12-18
- Blocker: none for DEV-995.
- Next action: review the implementation and deterministic test results.

## Goal and scope

Keep every date tied to its milestone, status and prerequisites throughout the analysis.
A preferred launch remains a preference. Preserve independent questions such as when
access will be available. Change only the two registered product prompts, evaluation
tool, multilingual examples and focused tests. No changes to A01, the
unused summary prompt, schemas, validators, workflow, provider settings, API or UI.

## Baseline

- Branch `feature/DEV-995` at `b35703545774ebf7452ee3caac6e5dbcbd98f9b1`. Existing
  local guidance edits and four unrelated untracked entries left untouched.
- Workflow `brief_decoder.decode_v1` v3 maps the original text directly to A04
  `source_text` and A05 `context`. A05 also receives the original indexed issues.
  No reference clock is supplied.
- Registered template SHA-256 before changes
  - `brief_decoder.detect_issues.v1` — `c97ad5e9d66b4b0779fda3af721de1e69d9c185f12e02132f4193627d1b6ae28`
  - `brief_decoder.generate_questions.v1` — `7a6cc9fa7298b8fc0ba9e7b361f13b0c919c781c2ada03f7e57d88697b2b6791`
- The archived DEV-612 browser run `B01-en--1` matches the input SHA-256
  `95e84ea68fc2526f3a2f7741be3b0f8c7c96a54030a78c8d060f97f05ef9ac2f`.
  A01 preserved “preferred”. Issue 1 quoted that qualifier while claiming the
  status was unclear. Question 1 and its rationale repeated the error. Issue 0
  and its question concerned the genuinely missing Tilda access date.

## Implementation and validation

- [x] Inspect registration, workflow mappings, original evidence and live policies.
- [x] Register six families in English, Russian and Spanish. Verify CLI selection,
  original inputs, year-only controls and review decisions.
- [x] Demonstrate failing prompt tests on the original templates.
- [x] Update A04 and A05 independently and check projected results.
- [x] Run config, quick, focused product/API/evaluation, docs, generated docs and full checks.

### Review round 1

- [x] Reproduce a positive report for a 2026 result assigned to a 2030 case.
  Check the original brief in the shared Brief Decoder evidence validation path.
- [x] Require a separate review decision on reconfirming the script prerequisite
  and preserve strict Spanish cutoffs in the scoring criteria.
- [x] Test the report and review decisions, check historical compatibility and verify
  that all 18 inputs remain unchanged.

### Review round 2

- [x] Require reviewers to check each clause for requests to reconfirm settled
  facts in B01, B05 and both future controls across English, Russian and Spanish.
- [x] Verify that questions about access and contract details remain eligible
  and that a rejected clause fails the review. Preserve all original inputs.

## Live acceptance in the parent task

The owner confirmed that the parent task covers live acceptance. DEV-995 supplies
the `date-status-questions` suite for `brief_decoder.decode_v1` with six families
in English, Russian and Spanish. Three repeats cover 27 archived-input attempts
and 27 controls. No post-change provider runs were made here. The nine failed
pre-change attempts below produced no semantic evidence.

Post-change template SHA-256 in the checkout

- A04 — `e96feae7d7aeba265b62529ae694139adcb71a078c5342c6ce110ce6a34972f7`
- A05 — `4cf3b283041be678907bcf3dd5498006158441845378a13840a2fdb331020325`

## Decision log

- Apply the rules at the two points that interpret the original brief, consistent with
  [platform boundaries](../../architecture/platform-boundaries.md) and the
  [LLM runtime](../../architecture/llm-runtime.md). Acceptance Builder has independent
  event and condition rules. ProposalAI and Client Update Writer have no A05 path.
- Review elapsed dates at each run's timestamp using explicit cutoffs and time zones.
  A yearless date, unresolved relative date or same-day date without a cutoff alone
  cannot establish expiry. A replacement target is optional only for a supported
  elapsed-date issue. No age justifies reopening a settled status. For the mixed
  controls require both the missing print deadline finding and a linked question.

## Progress log

- 2026-12-18 — System Python lacked pytest and Pydantic. Doctor passed with the
  repository-managed Python 3.12.13 environment. The 2030 controls are still future.
- 2026-12-18 — All four suite tests passed. Eight new registered-prompt assertions
  failed against the original templates and passed after the changes. Configuration
  validation passed. The first quick check found a missing state marker in this log.
  Added the state and the review, blocker and next action metadata required by DOC005.
- 2026-12-18 — The first live API baseline verified both original prompt hashes and
  profile `b36612879ca728d5564e5b06dfd839f8a07c865dc0bf5da347344fb092bb504e`.
  The configured default was Luna medium. Authentication failed due to an expired
  provider credential, followed by router cooldown. All nine distinct sessions
  failed at extraction (three per language, two transport attempts per session,
  zero validation retries). The report failed 9/9. No output was available for
  semantic review. Session references and technical reviews are retained locally.
- 2026-12-18 — All 1,651 focused tests passed across Brief Decoder product,
  deadline status, Acceptance Builder draft risks, the API bundle and the
  evaluation tool. Another 2,154 extraction, detection, question schema and
  cross-validation tests passed. Verified that empty issues skip A05 and seed
  an empty question list, the missing-task marker produces no questions,
  and eligible questions can number fewer than five with the original references
  and priority ordering. Documentation and generated-document checks passed.
- 2026-12-18 — Reprojected the original failing output. Its next steps matched
  the browser capture exactly. In a constructed control retaining only issue 0
  and its question, key details retained the preference, gaps retained the
  Tilda access risk, next steps contained just the access question and
  `presentation.ready` stayed false. This checks projection only.
- 2026-12-18 — Host quick check finished with 8,480 passed, 12 skipped,
  818 deselected and three failures in unchanged runner tests. Local production
  environment resolution invokes Compose before the mocked stack query in
  `test_prod_stack_running_reflects_compose_ps_output` and
  `test_prod_stack_running_propagates_timeout`. The user-switch check
  `test_activation_marker_is_readable_by_non_root_api_user` requires passwordless
  sudo, unavailable on this host. Collected sanitized diagnostics.
- 2026-12-18 — Stopped the first disposable full check after five setup failures
  (no Git index, no Compose CLI and execution as root). Repeated using a clean
  copy of the same revision and DEV-995 changes with Git metadata, Compose,
  a non-root test user, Python 3.12 and Node 24. All eight affected tests passed
  individually there. No deployment configuration changes in the checkout.
- 2026-12-18 — The clean container's `full-check` passed the entire backend
  baseline (8,483 passed, 12 skipped, 818 deselected) and frontend lint and
  type checks. It stopped at Playwright because the Chromium headless shell
  was absent. The final Freelancer Suite phase ran separately on the host
  and passed all 1,810 tests. The first host frontend run reached the
  five-second CE Kit ESLint test timeout. Retried with workspace concurrency
  limited to two and unchanged test timeouts.
- 2026-12-18 — Host `frontend-check` passed with two concurrent workspaces,
  including all 349 Playwright cases, generated API type checks and builds.
  All deterministic phases passed across these runs. There was no single
  successful end-to-end `full-check` invocation. The live stack was stopped.
  The original evidence SHA-256 remained
  `8dee2100e5a09edacfe1252f3d33d3e05b0ca0d115926bb9d8289e0b0a7133d6`.
- 2026-12-18 — Review round 1. Seven regression cases reproduced the three
  findings before the fix. Collection and reporting now check the verbatim
  brief for both supported Brief Decoder versions. The positive review test
  uses the matching B01 result and artifact. All 18 inputs stayed unchanged.
  Future conditional cases require a decision on reconfirmation in all three
  languages. Spanish B02, B05 and the conditional control retain strict cutoffs.
- 2026-12-18 — 1,720 focused evaluator, product and API tests passed. A separate
  offline CLI check used archived B01 and B05 outputs with synthetic ledgers
  and affirmative reviews. All six matching pairs passed and all six year
  mismatches failed on `brief_text` across English, Russian and Spanish.
  This verifies the evaluator. Live acceptance stays with the parent task.
- 2026-12-18 — Review round 2. Six paired tests failed on the missing criteria
  before the change. All 1,649 focused tests passed afterward. An offline
  check of all 12 affected cases retained questions about Tilda access and
  contract details. For compound questions with a redundant second clause,
  leaving the new decision open yielded PENDING and marking it false yielded
  FAIL. Reviewers assess the meaning of each clause. All 18 input texts and
  the six unrelated cases matched the previous commit.
