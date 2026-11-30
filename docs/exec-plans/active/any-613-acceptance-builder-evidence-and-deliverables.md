# Execution Plan: ANY-613 Acceptance Builder evidence and deliverables

## Status

- State: active
- Owner: agent
- Created: 2026-11-28
- Last updated: 2026-11-30
- Review date: 2026-11-30
- Next action: review and accept the local ANY-613 implementation; multilingual live acceptance is deferred to [ANY-614](https://linear.app/paveldik/issue/ANY-614).
- Blocker: none for the local implementation; the full-check environment failures remain recorded below.

## Goal

Publish only verbatim comparison evidence with separate explanations and preserve all named outputs and qualified capabilities in extraction.

## Scope and decisions

- Opt-in A11 strict mode; unchanged legacy callers and stored results.
- Check publication requires explanation; recap and clipboard share the existing presenter.
- Draft and Check extraction retain distinct outputs, desired capabilities and unresolved dependencies.
- No mapping DSL or model policy change without evidence.

## Implementation and validation

- [x] Shared schemas, cross-validator and retry tests
- [x] Check mapping, publication schema and prompt
- [x] Extraction prompt and mapping
- [x] Presenter and compatibility tests
- [x] API, fixtures and browser smoke
- [x] Multilingual semantic eval cases and reviewed positive/negative controls (no live results yet)
- [x] Browser smoke
- [x] Separate full frontend and product-suite checks
- [ ] Full check (attempted; three unrelated environment failures)
- Live acceptance (RU/EN/ES): deferred to [ANY-614](https://linear.app/paveldik/issue/ANY-614); not performed under ANY-613.

## Progress log

- Repository doctor passed with managed Python 3.12. System Python lacks required modules.
- Config, architecture, documentation and generated-document checks passed.
- Focused Python suite exited 0: 1,290 passed, 6 existing conditional skips. Executor retry and API retry/exhaustion/publication tests also passed separately (2 and 3 tests).
- Focused frontend suite exited 0: 119 passed.
- Browser smoke initially could not reach the default stack (existing PostgreSQL credentials did not match). A separate fresh Compose project `anytoolai-any613-check`, API port 18913 and DB port 16913, was created without deleting any existing data. Smoke exited 0: 12 passed, including expanded recap and clipboard.
- The live coverage suite contains 12 RU/EN/ES cases (dental and three named outputs, Draft and Check); actual generations and reviewer decisions are still pending. Automatic approval rejected starting the credentialed live stack because of possible paid provider calls. No live calls were made.
- Full check exited 1 after backend tests: 4,447 passed, 12 skipped, 723 deselected, 3 failed in unchanged runner tests. Two involve an existing local production env file interacting with mocked Compose responses (invalid environment JSON and timeout mismatch), and one requires passwordless sudo. No source changes were made to bypass them. Config, architecture, docs and generation gates were green.
- Full Freelancer Suite product tests separately exited 0: 1,733 passed.
- Final focused schema and executor checks exited 0: 4 passed.
- Full frontend check exited 0: workspace lint, typecheck, generated API types, build, 55 shared UI tests, 423 CE-kit tests, 349 Atom Lab browser tests and 1,214 web-mirror tests passed.
- Final retry test also verifies three physical provider ledger rows (one extraction, two comparison attempts) and failed session status without a result artifact.
- Final browser smoke repeated after the replay-source assertions: exit 0, 12 passed. Both test stacks were stopped without removing volumes. No model policy change, commit, push or Linear write was made.
- 2026-11-29: Owner deferred the credentialed multilingual live acceptance, including the coverage and verdict suites and semantic review, to [ANY-614](https://linear.app/paveldik/issue/ANY-614). It is no longer an acceptance blocker for ANY-613; no live pass is claimed.

- Review round 2: verify and address the strict evidence Unicode boundary. Reuse the existing authored-text predicate in the shared validator and publication schema; the evaluator inherits the publication check. Preserve original source text and historical read contracts. Run focused validator, publication and evaluator regressions.
- Review round 2: reproduced the invisible-only source-excerpt acceptance (four regression failures before the fix); fixed strict validation and publication using the existing authored-text boundary, without changing legacy reads or normalizing quotes. All five new/expanded checks passed after the fix. Focused backend/product/eval regression suite exited 0: 1,202 passed, 6 conditional skips. Doctor, config/docs validation and generated-document drift checks passed. Live acceptance remains in ANY-614.

- Review round 3 plan: reject impossible strict inputs before work, require authored text in both Check form/API fields, version Check evidence replay using recorded schema provenance, and address Windows UTF-8 and frontend focus timing failures. Preserve legacy reads and non-Check validation; verify targeted and shared runtime regressions.
- Review round 3: both P2 findings fixed. Check requires authored text in each field at the API and form boundaries; shared strict A11 rejects impossible quote inputs before calling a provider. Legacy A11 is unchanged. The collector now emits `verbatim-check-v1`; old `current` Check manifests use explanatory evidence only when their recorded schema fingerprint matches a known pre-ANY-613 worker/collector version, never based on the response shape. Unknown/current strict snapshots remain strict.
- CI review: previous Linux full-check and all product smokes passed remotely. Windows baseline failed on implicit encoding of the multilingual fixture; explicit UTF-8 was added on the changed reads. Frontend failed on a Brief Decoder focus race; shared runtime now focuses invalid fields after the React commit and unlock, with a regression that fires the animation frame synchronously. Local focused Python suite: 1,216 passed, 6 skipped; additional final replay/encoding checks: 7 passed under a non-UTF-8 default; input/schema boundary checks: 18 passed. Web Mirror: 1,215 passed, final deterministic focus checks: 2 passed. Typecheck, lint, config/docs and generated-doc checks passed. Remote CI needs a new run after push; no live calls made.

- Review round 4 plan: distinguish evidence validation from semantic relevance in a versioned review contract; generate all mandatory review decisions from one contract and grade exactly those keys. Keep previously reviewed manifests replayable. Complete the planned coverage/verdict matrices despite individual attempt failures, retain fail-fast diagnostics for other suites unless explicitly requested, and record the collection policy.
- Review round 4: replaced independent archive flags with one evidence-contract version used throughout validation, review sheet generation and report gating. New manifests and records use `verbatim-check-v2`; every strict Check quote has a mandatory `quote_relevance` decision, separate from authored language fields and case criteria. Judge whether each quote supports its own criterion, status and explanation. Null means pending, false fails, and missing/unexpected keys cannot certify a result. Prior `current`, `verbatim-check-v1`, and explicit ANY-761 archive reports retain their review keys. New record versions are included in the record digest and must match the manifest; relabeling a manifest alone cannot downgrade a new record.
- Review round 4: the collector now derives execution from one planned-attempt list. Coverage and verdict suites automatically use the complete-matrix policy; other suites remain fail-fast unless `--continue-on-error` is selected. Every failed attempt is persisted, later attempts continue, and any failure yields a nonzero aggregate exit. The policy is recorded in the manifest. ANY-614 commands remain valid unchanged. Regression checks cover quote decisions, version downgrade rejection, legacy reports, runtime and evidence failures followed by successful attempts, and unchanged fail-fast diagnostics. Local tests: 746 passed across evaluation and product suites; final brief-language suite 165 passed. No live calls.
