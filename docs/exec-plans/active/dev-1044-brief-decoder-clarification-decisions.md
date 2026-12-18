# DEV-1044 Brief Decoder clarification decisions

## Status

- State: active
- Owner: implementation agent
- Last updated: 2026-12-18
- Review date: 2026-12-18
- Next action: Publish the staged changes after explicit GitHub write authorization
- Blocker: The local activation-marker test requires passwordless sudo
- Starting branch: `feature/DEV-1044`
- Starting commit: `b35703545774ebf7452ee3caac6e5dbcbd98f9b1`

## Goal

Ask the client about each material open decision supported by an issue, within the five-question budget. Keep the original issue index on each question and preserve the generated order through the result, document, and clipboard.

## Baseline

The [historical run archive](dev-612-brief-decoder-questions.evidence.json) contains the original client briefs under `cases` and the paired A04 and A05 outputs under `runs`. Both briefs commission six clinic website articles, promise approved outlines and photos, name the medical director and marketing lead as reviewers, and require medical sign-off before publication.

| Run | A04 coordination issue | A05 original issue indices | Material decisions still open |
| --- | --- | --- | --- |
| `long-en--2` | Index 2 flags unsettled communication channels and revision rounds and cites prior conflicting feedback. | `[0, 1, 2]` covers budget, timing, and who resolves conflicting feedback. | How to deliver consolidated feedback and which revisions are included. |
| `long-es--2` | Index 0 flags the process for resolving conflicting feedback and organizing communication and revisions. | `[1, 0, 2]` covers budget, who resolves conflicting feedback, and timing. | How to deliver consolidated feedback and which revisions are included. |

Both runs used three of five slots. Their document and browser checks match the workflow output, and their ledger projection matches. A04 exposed both missing decisions in each run, so the archived evidence supports an A05 prompt change. Acceptance Builder draft has the same one-question preference in its active A05 prompt, which is a risk identified from the code.

## Implementation steps

- [x] Prove on the baseline that the real worker, Result API and document preserve multiple distinct questions with the same issue index.
- [x] Update both product prompts to select, ground, deduplicate and rank independently answerable decisions. Preserve each product's existing constraints and the Brief Decoder missing-task path.
- [x] Run config, backend, frontend and documentation checks and record their outcomes.

## Validation

- [x] Repository doctor with the managed Python 3.12 environment. The system interpreter lacked `pytest` and `pydantic`.
- [x] Targeted Brief Decoder and Acceptance Builder API and product suites. All 1,603 tests passed.
- [x] `python scripts/agent/runner.py validate-configs`
- `python scripts/agent/runner.py quick-check` completed with 8,477 passed, 12 skipped and three existing runner-test failures. The two mocked Compose tests passed when rerun with `ANYTOOLAI_PROD_ENV_FILE` pointing to an absent file. The activation-marker test failed because the local account lacks passwordless sudo.
- [x] `python scripts/agent/runner.py frontend-check` passed with `npm_config_workspace_concurrency=1` and `VITEST_MAX_WORKERS=1`. Earlier runs timed out in the CE Kit lint-configuration test, which also passed in isolation.
- [x] Web Mirror Brief Decoder suite. All 64 tests passed. The result view renders the array in order, question copy uses one logical line per question, and full-result copy numbers them in the same order.
- [x] `python scripts/agent/runner.py validate-docs`

The live multilingual acceptance matrix is tracked under DEV-1045.
