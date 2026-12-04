# ANY-609: Verbatim issue evidence

## Status

- State: active
- Owner: agent
- Created: 2026-12-03
- Last updated: 2026-12-03
- Review date: 2026-12-03
- Next action: Review live semantic caveats and rerun quick-check in a clean CI environment.
- Blocker: Local quick-check has three unrelated runner failures (existing production env file and unavailable passwordless sudo).

## Goal

A04 prompts require a nonblank, exact, contiguous source excerpt that supports the
specific issue, or omission of evidence. Findings concern the commissioned work,
not directions to the analyzer.

## Scope

- Brief Decoder, Kernel Demo and Acceptance Builder Draft prompts.
- Authored fake-provider and evaluation fixtures, including ProposalAI's quote.
- Source-based fixture and bundle tests; retain historical live captures.
- No runtime validator/retry changes (ANY-610), model configuration changes or full
  live acceptance matrix (ANY-614).

## Implementation steps

- [x] Align prompts while preserving existing taxonomy and task-presence behavior.
- [x] Correct fixtures and re-review changed decision keys.
- [x] Verify exact membership and case-specific evidence omissions, including negative controls.
- [x] Run focused Python tests, quick-check and isolated live checks.

## Validation

- Repository doctor passed using the existing managed Python 3.12 environment.

- Focused product tests: 1,190 passed (including authored contradiction and negative controls).
- Focused API/evaluation tests: 214 passed; PostgreSQL action runner tests subsequently ran
  in disposable databases on the isolated local PostgreSQL instance: 39 passed.
- Brief Decoder Luna (medium): 14 successful workflow runs, 50 issues, and all 41 supplied
  evidence excerpts were exact nonblank source substrings. B01, B04 core conflicts, short
  commission budget/deadline, clean brief and junk marker met the targeted checks.
- B03 still sometimes quotes a bare noun rather than the phrase establishing uncertainty;
  B04 sometimes treats a requested date and an unapproved date as a contradiction.
  These are semantic, not substring, defects; compare available backend models before
  deciding whether another prompt iteration is worthwhile.

- Canonical quick-check exited 1: 4,484 passed, 3 failed, 12 skipped, 779 deselected.
  Config, architecture, documentation and generated-doc checks passed. The three failures
  are in unchanged runner tests: the existing local production env file interferes with
  two mocked Compose queries, and the non-root marker test requires passwordless sudo.
  No runner test or environment file was changed to hide these failures.

### Model comparison on B03/B04

All six RU/EN/ES cases ran once per model at medium reasoning, against the same
prompt revision (base commit `3863c4cddc8b88cd5de7d706d97eed8e4979d6b5` plus ticket
changes). All supplied quotes were exact source substrings.

| Model | Successful workflows | Exact quotes | Ledger cost (USD) | Median workflow seconds |
| --- | ---: | ---: | ---: | ---: |
| gpt-6-luna | 6/6 | 27/27 | 0.01391 | 19.8 |
| gpt-6.1-sol | 6/6 | 33/33 | 0.24154 | 41.2 |
| gpt-6.1-terra | 6/6 | 32/32 | 0.10793 | 35.5 |

Sol preserved the complete uncertainty statement on B03 across the three languages.
Terra improved some excerpts but still quoted bare parameters in Spanish. Sol and
Terra also treated B04's unapproved target date as uncertainty rather than a
contradiction. Sol is a candidate for further A04-specific evaluation, not a justified
whole-workflow policy change from six cases. Neither model is a semantic guarantee.
The temporary worker router was restored; canonical provider config is untouched.

### Remaining semantic caveats from Luna

- B03 RU: source says “Пока не определились с числом слайдов, языком, финансовыми
  показателями и датой встречи.” The excerpts “финансовыми показателями” and
  “датой встречи” drop the uncertainty qualifier. EN uses “meeting date yet”;
  ES uses “el idioma” and “la fecha de la reunión”. The descriptions correctly
  identify uncertainty, but the excerpts do not establish it on their own.
- Short commission RU/EN/ES: both missing-budget and missing-deadline findings omit
  evidence. The generic “Нужен сайт для моего бизнеса.”, “I need a website for my
  business.” and “para mi negocio” excerpts on other missing-details findings are
  weak evidence for an absence.
- B04 RU/EN/ES preserves the three real conflicts and no analysis-format issue.
  Luna labels the requested 10 October date and the statement that the delivery date
  has not been approved as an additional contradiction. A requested date need not
  be approved; this is timing uncertainty, not another direct contradiction.

These residuals do not justify declaring semantic live acceptance complete.

### Acceptance Builder Draft

The configured Sol profile (medium reasoning) completed adjacent and separated
contradiction controls once each in RU, EN and ES. All 14 excerpts were nonblank
exact source substrings; each of the six outputs retained one contradiction with
both alternatives in its description and a linked language-choice question.
Adjacent excerpts include both sentences without a manufactured separator.
Separated excerpts either cover the entire span or cite one supporting clause.
Some ancillary missing-content findings still cite the generic landing-page
request rather than omit evidence for silence.

Combined live evidence: 32 successful workflows and 120/120 exact supplied
quotes. This is a spot check, not the full repeated acceptance matrix under
ANY-614. The runtime rejection policy remains ANY-610. No model policy change.

### Review round 1 — historical response preservation

The borscht canonical entry is an exact reviewed live response from ANY-761, not
an authored fixture. Restore it byte-for-byte; keep its historical replay separate
from current evidence assertions and add an independent authored commissioned-work
case for explicit uncertainty and omission on silence.

Validation: 1,416 focused tests passed, documentation and lint checks passed.
The historical canonical file is byte-identical to the merged main revision.

### Review round 2 — distinguish missing deadline from its status

The authored case has no date or duration. Match the A01 contract by marking
both deadline and budget missing, while retaining the verbatim A04 timeline evidence.
Assert both absent fields and the rendered clarification list.

Validation: 1,645 focused tests passed; lint and documentation checks passed.

### Review round 3 — align browser smoke input with fake-provider evidence

Share the existing API happy-path brief as a single test input with both browser
smoke suites. Assert exact quote membership independently of result-fixture equality.
No UI or runtime behavior changes.

Both smoke workflows watch the shared input file. Validation: 1,247 focused
Python tests and both standalone Playwright evidence checks passed, as did
TypeScript checks, lint, architecture and documentation validation. Full browser
smokes are deferred to CI; the existing local stack is live-backed and was left
untouched.
