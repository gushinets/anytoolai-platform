# ANY-938 — Preserve prompt cache usage in the provider call ledger

## Status

- State: active
- Owner: agent
- Created: 2026-12-04
- Last updated: 2026-12-09
- Review date: 2026-12-18
- Next action: code review and CI validation.
- Blocker: local quick-check has three deployment-runner environment failures (see validation).

## Goal and scope

Preserve reported cache read/write token counts in successful LiteLLM response metadata and
the provider-call ledger for alias and direct model addressing. Missing/null counts stay absent;
explicit zero stays present. No accounting, schema, policy, or retry changes.

## Implementation and validation

- [x] Extend the HTTP mock and add a durable PostgreSQL regression for both routes and six usage cases.
- [x] Observe the regression on the unchanged normalizer.
- [x] Normalize the two optional non-negative integer counters; test invalid values at the adapter boundary.
- [x] Document the metadata contract in `docs/architecture/provider-gateway.md`.
- [x] Run focused tests, quick-check, postgresql-check and validate-docs.

## Decision log

- Use flat `cached_tokens` and `cache_write_tokens` under `response_metadata.usage`; preserve the existing inclusive aggregate counts.


## Validation

- Regression before fix: 8 missing-counter assertions failed and 4 missing-details cases passed.
- Adapter and durable-ledger focused tests: 73 passed, including all 12 HTTP/PostgreSQL cases
  and 10 invalid-count cases.
- PostgreSQL gate (18.4): 785 passed, no skips.
- Documentation, configuration, architecture and generated-document checks passed.
- Quick-check: 4556 passed, 12 skipped, 3 failed in unchanged deployment-runner tests.
  An existing local production env file interferes with the two compose-stack mocks, and
  passwordless sudo is unavailable for the non-root activation-marker test. No deployment
  settings or permissions were changed.

No live provider calls were made.

## Review correction (2026-12-08)

The SDK coerces invalid cache counts before the normalizer sees them. Add HTTP regressions
for both routes, preserve raw usage types through an OpenAI-specific response type, and
filter cache counts before LiteLLM converts usage. Scope the SDK response-type override to
OpenAI; test that it is consumed locally and never sent as an HTTP header. Verify durable
ledger omission and unchanged aggregate counts, then run focused and repository checks.

Validation for review correction:
- Before fix: 20 HTTP cases failed and 8 passed, across both addressing modes and both counters.
- Adapter and gateway suites: 145 passed, including 28 HTTP invalid-count cases and
  18 durable PostgreSQL cache-usage cases; aggregate SDK parsing remains unchanged.
- Architecture, configuration, documentation and generated-document checks passed.
- Responses-only models are excluded by the current Atom Lab catalog; the SDK response type
  applies to the supported OpenAI Chat Completions paths. Non-OpenAI deployments are unchanged.
- After guarding against LiteLLM's cache-creation mirror restoring an omitted write count,
  re-ran all 89 adapter tests and all 18 durable cache cases successfully.
- Quick-check: 4611 passed, 12 skipped, 3 unchanged deployment-runner environment failures
  (local production env file affects the two compose mocks; passwordless sudo is unavailable).

## Review correction #2 (2026-12-09)

The first correction incorrectly filtered pricing inputs and rejected explicit null headers.
Replace destructive usage filtering with a separate raw-counter capture consumed only by
ledger metadata normalization. Add paired HTTP comparisons against the standard SDK parser
for both routes and all header configuration states, and verify persisted costs. The earlier
claim of unchanged cost accounting was not supported by the tests and is superseded here.

Validation for review correction #2:
- Reproduced the pricing difference and null-header initialization failure before the fix.
- 109 adapter tests passed, including 16 paired pricing comparisons, four header states,
  four paired SDK fractional-count rejection checks and strict metadata omission cases.
- 58 gateway tests passed on PostgreSQL 18.4, including 20 cache cases with persisted cost
  equality and inclusive token accounting assertions.
- Configuration, architecture and documentation validators passed; diff whitespace check passed.
- Full quick-check and live provider calls were not repeated for this correction.

The original SDK rejects fractional counts such as 2.5. The first correction inadvertently
turned those errors into successful responses by deleting pricing inputs; the new tests
explicitly preserve the SDK's failure behavior. Accepted responses keep their original price,
while invalid raw counter types are omitted only from ledger metadata.
