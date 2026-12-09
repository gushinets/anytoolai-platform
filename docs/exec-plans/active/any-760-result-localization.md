# Execution Plan: ANY-760 Brief Decoder result localization

## Status

- State: active
- Owner: agent
- Created: 2026-12-04
- Last updated: 2026-12-09
- Review date: 2026-12-09
- Next action: publish the second-review fix and confirm branch CI.
- Blocker: local full-check has unrelated environment-dependent runner failures; use branch CI for the clean gate.

## Goal

Localize fixed summary titles without changing authored content or either copy contract.

## Scope

Brief Decoder web presenter, seven product dictionaries, renderer documentation and Brief Decoder / Acceptance Builder regression tests. No Python projector, schema, prompt or design token changes. Review follow-up also marks deterministic Acceptance Builder recap headings and summary with their wording language.

## Relevant docs

- [Client surfaces](../../product-specs/mvp-a2-client-surfaces.md)
- [Platform boundaries](../../architecture/platform-boundaries.md)
- [Coding conventions](../../agent/coding-conventions.md)

## Contracts touched

- Frontend/config: summary titles use supported analysis-language primary subtag, otherwise current UI locale. Reconstructed fallback body uses UI locale; metadata-free content remains intact.
- UI controls and full copy labels use UI locale; questions-only copy preserves authored questions in order. Acceptance Builder recap and copy use analysis language or neutral fallback.
- API, database, event accounting: unchanged.
- Accessibility: deterministic summary headings and summary text declare their actual dictionary language; unknown and neutral text use an empty language attribute without inventing a language. Mixed authored section bodies and UI headings remain unchanged. Draft summary language must describe the actual chosen summary text, not the section-title dictionary: mixed authored gap summaries inherit UI language rather than receiving an unsupported explicit tag.

## Implementation steps

- [x] Reproduce fixed English headings in Russian UI at baseline.
- [x] Add section-ID dictionaries and resolve all display paths.
- [x] Extend language, copy, and restored-session regression tests.
- [x] Run repository and browser validation; record the remaining environment blockers.
- [x] Review follow-up: carry known heading and summary language from both product presenters into HTML and extend the mixed-language regression matrix.

- [x] Second review follow-up: track summary language independently from title wording, preserve authored gaps and add regression coverage for all summary sources.

## Validation

- [x] `python scripts/agent/runner.py doctor` (managed Python 3.12 passes)
- [ ] `python scripts/agent/runner.py full-check` (attempted; environment-specific backend failures below)
- [x] `python scripts/agent/runner.py brief-decoder-smoke` (13/13 on isolated real API, worker and PostgreSQL)
- [x] `python scripts/agent/runner.py acceptance-builder-smoke` (13/13; Draft, Check and handoff)

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-04 | Keep wire titles canonical English; translate at presentation boundary | Covers stored artifacts and live UI fallback without schema migration. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-12-04 | Baseline f9244772: presenter preserves wire titles on all paths. System Python doctor lacks dependencies; managed Python 3.12 doctor passed. | Reproduce via rendered test. |
| 2026-12-04 | Original Russian rendered regression failed on all four English headings; 12 existing tests passed. After the fix, the targeted Brief Decoder, Acceptance Builder and i18n suites passed (247 tests total). Rendered English, Russian and Spanish controls and both supported/fallback UI switches passed. | Browser verification. |
| 2026-12-04 | Full-check reached backend pytest: 4573 passed, 3 failed, 12 skipped, 782 deselected. Config, architecture, documentation and generated docs passed. The two production-stack tests in `tests/test_runner.py` encounter the local production env file before their subprocess mocks; the activation-marker test requires unavailable passwordless sudo. Brief Decoder and Acceptance Builder bundle tests had no failures. | Run frontend gate separately. |
| 2026-12-04 | Frontend gate passed frozen install, workspace lint and typecheck; stopped on the existing CE-kit ESLint integration test exceeding 5 seconds. Targeted changed-file ESLint passed. | Run product tests and smokes separately. |
| 2026-12-04 | Default dev-up failed on credentials for an existing PostgreSQL volume. Fresh isolated Docker application build failed downloading a Python dependency. Host API/worker with fresh PostgreSQL and local LiteLLM cost map worked. Next build stalled fetching Google Fonts. Retrying with genuine Google Fonts CSS/font files cached outside the repository. | Complete browser verification or report remaining blockers. |
| 2026-12-04 | All 42 web-mirror test files passed (1268 tests). The previously timed-out CE-kit test passed on an isolated retry (2.44s). | Finish browser suites. |
| 2026-12-04 | Brief Decoder smoke passed all 13 cases, no skips or flaky tests. Production Next.js build succeeded using cached original fonts. | Acceptance Builder smoke. |
| 2026-12-04 | Acceptance Builder smoke passed all 13 cases, no skips or flaky tests, including accepted and declined handoff. Both product smoke commands exited successfully. | Commit task changes and verify branch CI. |
| 2026-12-08 | Review finding: localized labels previously inherited the UI language in both products. Added DOM language assertions; 31 failed before the change. Both presenters now expose the selected wording language, with explicit unknown for neutral or legacy text. | Run targeted and frontend validation. |
| 2026-12-08 | Review follow-up: 247 targeted tests passed; all 42 web-mirror test files passed (1268 tests); final focused language suites passed (80 tests) including neutral Draft and Check. Typecheck, changed-file lint and docs validation passed. | Commit and CI after owner approval. |
| 2026-12-09 | Second review: the Draft fallback summary could contain authored issue descriptions and evidence; two new DOM tests reproduced the wrong Russian language attribution on the previous commit. Keep summary text and language together; separate fixed and authored gap lines without changing their order or Copy. Verified two authored-gap fixtures against the Draft schema, 254 targeted tests and all 1275 web-mirror tests passed. Typecheck, changed-file lint and docs validation passed. | Commit and CI after owner approval. |
| 2026-12-09 | Re-review checked remote HEAD 9023d56f before the local second-review fix was published; the reported defect was still present in that revision. Revalidated the local fix on top of 9023d56f: 254 targeted and 1275 total web-mirror tests passed; typecheck, changed-file lint and docs passed. | Publish the verified fix to the task branch. |

## Browser observations

Playwright rendered the following fixed titles in order, scoped to the summary region:

| Locale | Overview | Details | Gaps | Questions |
|---|---|---|---|---|
| English (current result) | Project overview | Key details | Gaps and risks | Questions to ask |
| Russian (restored v2) | Обзор проекта | Ключевые детали | Пробелы и риски | Вопросы клиенту |
| Spanish (restored v2) | Resumen del proyecto | Detalles clave | Información faltante y riesgos | Preguntas para el cliente |
| German (unsupported analysis tag) | Projektübersicht | Wichtige Details | Lücken und Risiken | Fragen an den Auftraggeber |

Restored-session cases read both full-copy and questions-only text from the actual Chromium
clipboard, compare the complete strings, and assert one copy activation per action, unchanged
result-view accounting and no new start. These checks are separate from the DOM test callbacks.
The browser build used the original Google Fonts CSS and font binaries cached in temporary
storage to avoid stalled external requests; no font substitutions or repo source changes.

## Open questions

None.

## Follow-up debt

No implementation debt. The clean repository-wide gate remains to be confirmed by CI; no unrelated runner, environment, or test changes were introduced.
