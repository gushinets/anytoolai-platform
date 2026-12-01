# ANY-618 Brief Decoder A01 extraction

## Status

- State: active
- Owner: agent
- Linear: ANY-618
- Created: 2026-12-01
- Last updated: 2026-12-01
- Review date: 2026-12-01
- Next action: user review of the verified A01 and A10 changes.
- Blocker: none.

## Goal

Preserve the complete stated schedule and explicit project exclusions in the structured brief.
The December 1 baseline lost a late-script renegotiation clause in B05-3 and marked constraints
missing in B03-3 despite an explicit prohibition against inventing revenue or market size.
The stored A01 outputs showed both omissions before rendering or handoff.

## Implementation plan

### A10 result consistency

1. Register a Brief Decoder result projector at the composition boundary. Build the questions
   section from A05 and compute readiness from the structured issues, missing fields and questions.
   A10 selects the language for the fixed verdict and keeps writing the other sections.
2. Share the projector across publication, canonical result readback, and consent preview. Resolve
   already-created previews from their original result and omit stale readiness if it is unavailable.
3. Inject the contradictory A10 response through the API and worker tests. Verify the persisted
   result, restored legacy result, and existing consent preview, including multiline questions.

1. Align the Brief Decoder A01 prompt and workflow field descriptions on conditional schedules
   and stated scope exclusions, including exclusions phrased as things the client does not request.
2. Add focused Python regressions for the two A01 instructions and run the existing product,
   schema and workflow checks.
3. Run three local browser attempts for each original Russian case. Verify source facts, question
   parity, localized clipboard labels, and consent. Match the nine scenario IDs to OpenAI ledger
   rows and confirm the worker uses the authorized dedicated key.

Acceptance Builder uses the shared atom with its own extraction fields. Proposal AI and Client
Update Writer use different action inputs for commercial terms. The two failures concern the
Brief Decoder's extraction contract. Its result mapping already sends the A01 output to the
summary, clipboard and consent.

## Validation

### A10 result consistency

- The fake-provider API regression sends A10's false-ready sentence and removes one question.
  The worker stores all four A05 questions, including the multiline final item, and publishes the
  computed not-ready verdict. The result API and the consent API agree after both records are
  replaced by their legacy versions.
- Passed 1,385 product and prompt tests, 51 focused API and SDK tests, 112 PostgreSQL workflow,
  result and handoff tests, and 127 frontend tests. The package wheel and config, architecture,
  documentation and generated-document checks passed. Ruff reported the same four findings as
  the base commit in the changed files.
- The projector also preserved all A05 questions in the nine stored Russian live artifacts and
  selected the Russian verdict for each. This check reused the existing evidence.

### A01 extraction

- Four focused prompt and field-description regressions failed before the change and passed after
  it. The focused product and prompt suites passed 1,385 tests. The API bundle passed 31 tests.
  Config, architecture, documentation and generated-document checks passed.
- The updated local profile passed all nine Russian browser attempts on 2026-12-01 at
  11:10–11:13 UTC. All three B05 extracts kept the instructions for a late script, all three B03
  extracts retained the no-fabrication constraint, and B01 passed all three domain and exclusions
  checks. Clipboard and consent passed in all nine attempts.
- The worker's mounted prompt and workflow matched the edited sources by SHA-256. The worker
  loaded the dedicated OpenAI key. PostgreSQL linked all nine sessions to 36 successful
  `openai/gpt-6-luna` calls with unique response IDs and positive token usage. Stored A01 outputs
  matched the final structured briefs in all nine sessions.
