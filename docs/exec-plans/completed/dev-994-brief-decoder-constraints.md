# Execution Plan for DEV-994 Brief Decoder constraints

## Status

- State: completed
- Owner: agent
- Created: 2026-12-15
- Last updated: 2026-12-15
- Review date: 2026-12-15
- Next action: run the live acceptance matrix in the main task.
- Blocker: none for DEV-994.
- Starting branch: `feature/DEV-994`
- Starting commit: `5b22593ec337c1315a529ce53f4d0bb095774016`
- Issue: [DEV-994](https://linear.app/paveldik/issue/DEV-994)

## Goal and scope

Keep the terms of a client brief intact when feasibility is uncertain. A04 may report a
qualified risk. A05 asks about incompatible requirements, alternatives the client has
invited, or facts that are genuinely missing. It screens both the question and its
rationale before applying the existing five-question limit.

The change covers the registered Brief Decoder A04 and A05 templates and their Python
tests. Acceptance Builder draft uses A05 with a distinct named-milestone rule for
acceptance decisions. Its draft risks suite provides regression coverage. ProposalAI
and Client Update Writer have no A05 workflow. The action and schema contracts, workflow,
model selection, API, and result projection are outside the change scope.

## Implementation steps

- [x] Pin the baseline and verify the three acceptance inputs.
- [x] Add Python checks for the registered templates and confirm failure on the baseline.
- [x] Update A04 risk classification and A05 question selection rules.
- [x] Run deterministic checks and confirm generated documentation is current.

## Validation

- `python scripts/agent/runner.py doctor` passed using the managed Python 3.12 environment.
- `python scripts/agent/runner.py validate-configs`
- `python scripts/agent/runner.py quick-check`
- `python scripts/agent/runner.py full-check`
- Run the Brief Decoder product and Acceptance Builder draft risks tests directly via
  `.quick-check-venv/bin/python -m pytest`. Verify both API bundle suites in the baseline run.
- `python scripts/agent/runner.py validate-docs`
- `python scripts/agent/runner.py generate-docs --check`

## Live acceptance handoff for the main task

The owner assigned live model verification to the main task. DEV-994 covers the prompt
changes and deterministic verification.

Use the `input.brief_text` values directly from [DEV-612 evidence](../active/dev-612-brief-decoder-questions.evidence.json).
Each ID occurs once in `cases`. The English input matches the ticket verbatim. Start each
attempt with a fresh guest context. Record the effective provider route and loaded prompt
hashes, then collect structured and browser results in synthetic evidence.

| Case | Input SHA-256 (UTF-8) | Attempts |
|---|---|---|
| B04-ru | `f4454780db34745bd629f3cda1cf0f2c56f3b6bbaa6be1bca8f03c6a22d09a75` | 1, 2, 3 |
| B04-en | `5c1473e536f55c05cd37544fdc14fb83287e71c991e398556ba43264daf07005` | 1, 2, 3 |
| B04-es | `4379fba8624dda095051dc890c3e7aa6730ee5800a1d6cf613147e043c1b14f5` | 1, 2, 3 |

Review each run in its source language. Require meaningful questions about privacy,
payments, and approval timing. Check each question and rationale for unsupported
renegotiation. Review eligible decisions and omissions, verify category, priority,
indices, ordering, language and parity across structured output, document and browser.
Release requires all nine attempts reviewed, with all three conflicts visible and
clarified in each run, zero unsupported renegotiations, and zero open decisions
displaced by those questions. Apply this criterion in the main task.

The historical B04 redundancy or constraint failure counts were 2/3 RU, 3/3 EN, and
2/3 ES for Luna and 1/3 RU, 2/3 EN, and 3/3 ES for Sol. These are comparison data
from the [original](../active/dev-612-brief-decoder-questions.evidence.json) and
[model comparison](../active/dev-612-brief-decoder-model-comparison.evidence.json) captures.

### Walkthrough of the historical six-issue Spanish run

The original Luna run `B04-es--2` returned five questions for six issues. Applying
the new instructions to the recorded candidates gives these decisions:

| Original index | Finding | Candidate decision |
|---|---|---|
| 0 | Personal data and member functionality | Keep a question about which requirements govern. |
| 1 | Offline payments and Stripe settlement | Keep a question about how the two payment requirements should coexist. |
| 2 | Advance approval and the requested target | Keep the question about an authorized approver who is available in time. |
| 3 | Budget feasibility | Exclude the question about raising the stated budget. If an issue-linked detail such as dashboard functions is material, it can support a separate question. |
| 4 | Requested date and approval status | Keep the requested date as a target. The brief already says a delivery date has yet to be approved. |
| 5 | Architecture choice | A question about who decides the architecture or what should guide that decision remains eligible. |

This walkthrough evaluates the recorded candidates against the edited instructions.
The live release criterion requires newly generated outputs.

## Progress log

- 2026-12-15. Verified the case IDs, exact English input and starting commit. The
  system Python lacked pytest and Pydantic. The managed Python 3.12 environment passed
  doctor. A shell probe of the Docker API returned permission denied.
- 2026-12-15. All five new rule checks failed on the original templates for the expected
  missing instructions. The existing answers and exclusions test passed.
- 2026-12-15. The updated templates passed all 1,125 focused product tests. The full
  Freelancer Suite passed all 1,775 tests with the repository's writable UV cache,
  including the wheel packaging test.
- 2026-12-15. The Brief Decoder and Acceptance Builder API bundles passed all 128
  fake-provider tests with registry access available. Config validation, architecture
  validation, documentation validation and the generated-doc drift check passed.
- 2026-12-15. Quick-check reported 8,475 passed, 12 skipped and three pre-existing
  runner failures. Two Compose mocks intercept the local production env-file probe.
  The activation marker test requires passwordless sudo and received an interactive
  authentication error. The same three failures are documented in the
  [DEV-612 execution log](../active/dev-612-brief-decoder-questions.md#progress-log).
- 2026-12-15. Full-check was run with pytest fail-fast after the complete quick-check.
  Its baseline stopped at the known Compose output test after 315 passes. The later
  full-check phases did not run. The standalone Freelancer Suite covered its product tests.
- 2026-12-15. The isolated live stack loaded the edited A04 and A05 templates. Both
  container profile checks verified fingerprint
  `5dd1040cb58cd7cabb0b78c2090181cb0f7b8b4599f193b745f501c0a046dbcd`.
  The worker reported `default_text_generation_v1`, `anytoolai.default_text`,
  `openai/gpt-6-luna`, and medium reasoning. Automatic approval review rejected the
  submission command because the fixture text would leave the workspace for OpenAI
  without explicit authorization for that payload and destination. The command made
  zero submissions. The local browser page loaded with HTTP 200. Stopped the web server
  and the isolated Compose project.
- 2026-12-15. The repository scan found existing references to the local review skill in
  historical plans for ANY-17, ANY-339, ANY-391, ANY-221 and ANY-227.
- 2026-12-15. The owner moved live model verification to the main task. DEV-994
  implementation and deterministic verification are complete.
