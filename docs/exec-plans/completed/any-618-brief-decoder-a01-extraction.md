# ANY-618 Brief Decoder A01 extraction

## Status

- State: completed
- Owner: agent
- Linear: ANY-618
- Created: 2026-12-01
- Last updated: 2026-12-03
- Review date: 2026-12-01
- Next action: none for implementation or CI; Linear acceptance remains In Review as of 2026-12-03.
- Blocker: none. All nine scoped v3 live attempts passed, all five required CI checks passed on
  final head `e076b4b4`, and [PR #302](https://github.com/gushinets/anytoolai-platform/pull/302)
  merged on 2026-12-03.

## Goal

Preserve the complete stated schedule and explicit project exclusions in the structured brief.
The December 1 baseline lost a late-script renegotiation clause in B05-3 and marked constraints
missing in B03-3 despite an explicit prohibition against inventing revenue or market size.
The stored A01 outputs showed both omissions before rendering or handoff.

## Implementation plan

### SDK parity and standalone A10

- Align the SDK handoff opt-in field with the loader and Core contract, including its boolean
  validation and default. Regress the actual product handoff declaration against the SDK.
- Restore the standalone A10 prompt from the merge base. Assert the meaningful localized
  readiness summary in the product prompt and the actual Atom Lab catalog, and retain the
  existing v3 workflow step sequence.
- Run the SDK/Core parity suite, product, Atom Lab and available baseline checks offline.

### Handoff public contract and frontend composition

- Keep artifact and stored preview formats compatible with v2. Each route keeps its existing
  content mapping and may explicitly opt into a closed readiness presentation contract
  (boolean readiness and nullable validated language tag). Apply the shared public-field
  validation and preview bounds to the selected payload.
- Use product-owned preview formatting supplied through the consent route composition,
  just as attach targets are supplied. Other products retain generic rendering.
- Verify route opt-in, safe extra fields, invalid types, forbidden nested keys, legacy snapshots,
  real Brief Decoder handoffs and locale switches. Preserve archived evidence and run offline.

### Result, presentation and evidence compatibility

1. Keep the closed v2 artifact content and stored handoff preview compatible with the previous
   API. Store the validated A01 language separately in artifact metadata. A single projection
   rebuilds all document text and the semantic readiness used by Result and Consent responses.
2. Use the supported analysis locale for generated labels and the selected UI locale when the
   tag is missing or unsupported. Format every missing field by name and keep A01/A04/A05 prose.
3. Grade v2 and v3 evidence against their actual step contracts, compare the v3 language with
   the plan and the ledger, and hash the projector from the running worker. Preserve archived
   evidence unchanged.
4. Reproduce the evaluator failures, exercise old and new results plus consent, and run the
   available baseline and browser checks with fake provider only. Keep the earlier live evidence
   tied to its revision. Current live acceptance requires separate authorization.

### Earlier document projection

Build overview, details, gaps, questions and readiness directly from A01, A04 and A05. A01
returns a required language tag, which is published separately from brief facts. Remove A10 from
new Brief Decoder runs. Keep the existing stored result schema version readable with an optional
language tag and use neutral markers for records without a supported tag. Verify B05, B01 and
the German legacy preview with temporary fake-provider data and replay the recorded fixtures.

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
Brief Decoder's extraction contract. Brief Decoder uses the structured A01 result for the
document, clipboard and consent.

## Validation

### Workflow v3 live acceptance (2 December 2026)

- Ran exactly nine fresh Russian Chromium browser journeys on the isolated local live profile
  at 16:51–16:54 UTC: three each for the exact B05, B01 and B03 inputs. The tested source
  was HEAD `055d0e4f` plus the round-six SDK and standalone A10 fixes. Both runtime profile
  checks passed, the worker key matched the dedicated live env file, and source hashes matched
  the running worker for the workflow, all four Brief Decoder prompts and the result projector.
  Profile fingerprint: `99e07123375eace1dbfb1e9b416cce919c219c85dba6d9be1e3b15f6693b83fc`.
- All nine passed the scoped source-fact checks, stored A01/result equality, structured result,
  exact copied text (including the actual plain-text paste), localized labels, question wording/order
  and count, and the consent preview. B05 preserved script owner, both deadlines, conditional
  delivery, late-script renegotiation, audio rights and exclusions. B01 preserved the existing
  domain, missing Tilda access and both exclusions. B03 preserved all four unresolved details
  and the no-fabrication constraint.

| Case | Attempts passed | Screen / clipboard question counts by attempt | Consent | OpenAI calls |
| --- | --- | --- | --- | --- |
| B05 | 3/3 | 1/1, 1/1, 1/1 | 3/3 | 9 |
| B01 | 3/3 | 3/3, 3/3, 2/2 | 3/3 | 9 |
| B03 | 3/3 | 5/5, 5/5, 5/5 | 3/3 | 9 |

- PostgreSQL joined the nine sessions to nine successful jobs, 27 successful actions and 27
  successful physical OpenAI calls (`gpt-6-luna`), each with a distinct response ID and positive
  token usage. Every session ran A01/A04/A05, without retries or A10. The ledger totals were
  48,231 input and 12,383 output tokens; estimated cost USD 0.00993848. All nine handoffs were
  viewed, none accepted, and no Acceptance Builder generation ran.
- Two non-blocking content observations: B05-2 omitted a mention of the missing contract number
  while retaining payment uncertainty; B03-3 used unnecessary hyphens between words in A04
  issue descriptions. Neither violated the scoped criteria or copy/preview parity.
  Preserve these as product-quality follow-ups rather than treating the live result as flawless.
- Per-attempt captures and the isolated database ledger were retained locally, without credentials.
  This is new v3 evidence, separate from the earlier v2 live and offline replay records.

### SDK parity and standalone A10

- The SDK now accepts the same strict boolean `preview_readiness` opt-in as Core. The default is
  false. The regressions cover default, explicit booleans, invalid types, round-trip serialization,
  and validation of the actual Brief Decoder handoff configuration.
- The standalone A10 prompt is byte-for-byte identical to the merge-base prompt. Atom Lab still
  offers it with the localized readiness-summary instructions. The registered v3 workflow still
  contains exactly A01/A04/A05, and its YAML was untouched.
- Passed 1,448 focused tests, 1,737 product tests, and 28 SDK/Core parity and Atom Lab catalog tests.
  Config, architecture, documentation and generated-document checks passed.
- Linux quick-check completed with 4,523 passed, 12 skipped and three local runner failures.
  Two runner tests passed in a clean source archive without the local production env file.
  The third requires passwordless sudo, which is unavailable here. Windows CI remains pending.
- No live requests were made during the round-six offline checks. See the later v3 live acceptance above.

### Handoff public contract and frontend composition

- The route opts into a fixed readiness presentation contract. Projector metadata for
  unselected routes remains private, and opted-in routes reject invalid types and internal
  keys. The stored preview mapping and its byte budget remain independent of presentation.
  Creation and readback use the same selection policy.
- The shared consent consumes a formatter supplied by the route composition. Brief Decoder
  owns the language and missing-field formatting. An architecture test guards shared imports
  across all product directories.
- Passed 68 handoff and preview-boundary tests (including PostgreSQL), 34 Brief Decoder API
  tests, 1,247 product and evaluator tests, 134 frontend tests and 11 Chromium smoke tests.
  Chromium covered the restored Russian result and unsupported-language German consent;
  the final public-field validation and storage-bounds changes were rechecked through backend
  tests. Config, architecture, documentation and generated-document checks passed.
- The test ledger contained only 42 fake provider calls. Current v3 live acceptance remains
  pending. No archived evidence was changed.

### Result, presentation and evidence compatibility

- The result schema is byte-for-byte identical to the pre-release v2 schema. The same test
  PostgreSQL database served a restored v2 result and a newly written v3 result to the API at
  `576439e3` and to the candidate API. Both returned HTTP 200 for results and saved consent.
  Both preserved the facts, questions and missing fields. The v3 preview agreed on readiness.
- All 173 evaluator tests pass, including the five regressions seen on Linux and Windows.
  The evaluator accepts v3 with and without A05, rejects the wrong language, and replays v2
  evidence under its original ledger contract. The collector verified a v3 result, the
  running projector hash and the matching fake provider ledger.
- Passed 1,737 Freelancer Suite tests, 1,220 web-mirror tests, 424 CE SDK tests and 11 Chromium
  smoke tests. The browser restored a v2 result in Russian and displayed an unsupported
  `zh-Hant-TW` result in German, with the same readable readiness and all five missing-field
  names in the document and consent.
- Linux quick-check passed 4,492 tests and skipped 12. Three runner tests failed in this
  environment. Two passed again with the same runner sources in an archive without the local
  production env file. The third requires passwordless sudo and was blocked by the local
  sandbox or interactive authentication. Windows was not run locally.
- Replayed all nine archived B05, B01 and B03 artifacts offline. The archived evidence stays
  tied to the earlier revision. No live calls were made for the v3 acceptance matrix.

### Earlier document projection

- API and worker regressions cover the B05 script owner, two delivery times, conditional schedule,
  audio rights and exclusions, and the B01 existing domain, pending Tilda access and exclusions.
  They replace the source artifact and saved preview with v2 records and verify that readback
  restores all sections from structured data. The German preview uses German copy for a
  `de-DE` result and neutral markers for a v2 result without a tag.
- Passed 1,863 Python tests across the Freelancer Suite product package and the Brief Decoder
  and Acceptance Builder API bundles, 127 frontend tests and nine Chromium smoke tests.
  Config, architecture, documentation and generated-document checks passed.
- Replayed all nine archived B05, B01 and B03 artifacts offline. Structured facts and the exact
  A05 questions were preserved. The browser test ledger had 36 fake provider calls. No live
  requests were made.
- The worker checks workflow versions. Complete queued v2 jobs before activating v3. Completed
  v2 results stay readable without rewriting stored artifacts.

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
