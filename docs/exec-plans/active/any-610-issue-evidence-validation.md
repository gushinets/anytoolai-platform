# Execution Plan: ANY-610 A04 issue evidence validation

## Status

- State: active
- Owner: agent
- Created: 2026-12-04
- Last updated: 2026-12-04
- Review date: 2026-12-04
- Next action: owner review of the browser-smoke fix; re-run quick-check in clean CI.
- Blocker: local quick-check has three pre-existing environment-related runner failures; live acceptance pending under ANY-614.

## Goal

Reject A04 evidence that is not a contiguous excerpt of its input source, using existing semantic retries and final validation.

## Scope

- Shared validator, regression tests, historical replay and all A04 consumers.
- No changes to prompts, schemas, retry policies, frontend, stored artifacts or live model selection unless consumer verification establishes a need.
- Credentialed live acceptance belongs to ANY-614.

## Relevant docs

- `docs/architecture/structured-output.md`
- `docs/architecture/llm-runtime.md`

## Contracts touched

- A04 semantic output validation; fixed failure reason `issue_evidence_must_be_contiguous_source_excerpt`.
- No API, DB, config, event or frontend contract changes.

## Implementation steps

- [x] Reproduce missing evidence constraint in validator tests.
- [x] Implement normalized contiguous substring validation independent of taxonomy.
- [x] Verify retry recovery, exhaustion, finalization and historical replay.
- [x] Verify all A04 consumers and repository checks; document live acceptance handoff.

## Validation

- [x] Focused validator and product bundle tests
- [x] Executor tests (PostgreSQL/slow)
- [x] Consumer and kernel matrices
- [ ] `python scripts/agent/runner.py quick-check` — completed with three unrelated runner failures
- [x] PostgreSQL gate and atoms-proof

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-04 | Normalize case, whitespace and typographic quote styles only | Preserve punctuation, accents, word order and original output; ellipses are literal. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-12-04 | Doctor passed using managed Python 3.12; system Python lacks dependencies. Docker socket not accessible with default permissions. | Establish red regression tests. |
| 2026-12-04 | All 17 negative regression cases failed before the fix. Implemented one local normalization helper and shared check; unchanged schema and retry policies. | Verify retries, consumers and PostgreSQL proof. |
| 2026-12-04 | Focused suite: 1,052 passed, 27 slow cases deselected. Brief Decoder historical replay failed at A04 with the intended reason and no result; authored replay succeeded. Acceptance Builder, ProposalAI and Send-Ready passed their actual workflow tests; no prompt or fixture changes needed. Kernel matrices: 17 passed, including 11 standalone atoms and 3 composites with PostgreSQL 18. | Run executor module in PostgreSQL gate; await broader gates and isolated HTTP proof. |
| 2026-12-04 | Executor module: 27 passed on PostgreSQL 18, including validation retry, exhaustion, exact diagnostic metadata and default action-type finalization. Production validator lint and diff checks passed; unrelated existing test lint findings left intact. | Await broader gates. |
| 2026-12-04 | PostgreSQL gate: 776 passed, no skips. Isolated HTTP atoms-proof on fresh PostgreSQL 18, API and worker: 11/11 atoms and 3/3 composites passed. Temporary processes and DB stopped. | Complete handoff. |
| 2026-12-04 | Canonical quick-check: 4,573 passed, 3 failed, 12 skipped, 782 deselected. Config, architecture, docs, generated-doc drift passed. Same failures recorded in ANY-609: two mock Compose tests affected by existing local production env file, and non-root activation marker test requires passwordless sudo. No unrelated tests or environment files modified. | Recheck in clean CI; owner review. |

| 2026-12-04 | Review round 1: CI found a P1 browser smoke mismatch; the fixed default fake response contains bakery evidence, but the correction test sent junk and a recipe. Owner approved splitting backend and renderer proof. Align both real starts with the happy input, keep first-only result override and all correction assertions, and verify two persisted successful sessions. Broader audit found no other affected real A04 browser inputs. | Run affected browser, component and backend suites. |

| 2026-12-04 | Review fix validation: 1,096 backend tests passed without skips (A04 validator, executor, all affected product bundles, kernel matrices and Atom Lab config); all 1,252 web-mirror tests passed. Isolated HTTP browser suites passed: Brief Decoder 12/12, Acceptance Builder 13/13 (both handoff paths), ProposalAI 11/11. All three smoke TypeScript checks, Brief Decoder lint and documentation validation passed. No production validation or fixtures changed. | Owner review. |

## Open questions

None.

## Follow-up debt

ANY-614 owns live evidence rejection-rate measurement on the fixed build.

## Live acceptance handoff (ANY-614)

1. Deploy the committed fix to the isolated credentialed live stack. Confirm the
   running worker build matches the handoff SHA; record the actual backend model
   and reasoning effort. The default and Sol text policies allow two semantic
   attempts each; the deterministic fake policy allows one.
2. Through Brief Decoder's web form, submit the exact B01–B05 inputs in
   [ANY-614](https://linear.app/paveldik/issue/ANY-614) three times each, with
   fresh scenario sessions. Keep those 15 original-case attempts separate from
   translated RU/EN/ES runs and the short-brief regression.
3. Record startup outcome, session/job IDs, terminal status and A04 semantic
   attempt indices from the provider-call ledger (not total physical calls).
   For a failed started job count an evidence rejection only if its A04
   `structured_output_debug_raw` artifact has
   `metadata.reason == "issue_evidence_must_be_contiguous_source_excerpt"`.
   For successful retries, attribute the cause only when attempt-specific
   evidence confirms it; otherwise record unknown.
4. Report A04 evidence-specific failures divided by **all started runs** in
   each cohort, plus startup failures separately. Independently assess whether
   each excerpt supports the issue; substring membership cannot establish
   semantic relevance or correctness of the description.
5. Use `scripts/agent/brief_language_eval.py run` with the actual isolated
   Compose project and API URL, a new output directory, `--repeats 3` and
   `--continue-on-error` for the separate multilingual Brief Decoder fixture
   suite. For Acceptance Builder use the coverage and verdict commands in
   ANY-614 and complete the review files before generating the report.
   These are supplementary cohorts, not replacements for the exact B01–B05
   web-form runs. Prior prompt-only live results do not measure this fix.
