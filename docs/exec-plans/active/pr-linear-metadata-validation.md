# Execution Plan: PR Linear Metadata Validation

## Status

- State: active
- Owner: agent
- Created: 2026-09-03
- Last updated: 2026-12-16
- Review date: 2026-12-16
- Next action: verify the Linear check on the draft PR before review.
- Blocker: none

## Goal

Make PR-to-Linear issue resolution deterministic from a canonical PR title and one full Linear URL.

## Scope

### In scope

- Require `DEV-<number> - <summary>` PR titles and keep existing `ANY` references valid.
- Require one full Linear issue URL in the PR template's Linear issue section.
- Compare the title and URL ticket identifiers in a credential-free GitHub Actions check.
- Add focused parser and validator tests.

### Out of scope

- Linear API access, AI review, comments, approvals, secrets, rulesets, and application behavior.

## Relevant docs

- Linear: `https://linear.app/paveldik/issue/ANY-409/enforce-deterministic-pr-to-linear-metadata-contract`
- `AGENTS.md`
- `docs/agent/harness-engineering-map.md`

## Contracts touched

- API: none
- DB: none
- Config: GitHub PR template and workflow metadata only
- Events: none
- Frontend: none

## Implementation steps

- [x] Add failing tests for valid metadata and each required invalid case.
- [x] Implement the minimum standard-library validator and make focused tests pass.
- [x] Update the PR template and add the PR metadata workflow.
- [x] Run focused tests and the repository baseline.

## December 2026 follow-up

- [x] Reproduce the rejection of matching DEV metadata.
- [x] Accept DEV and legacy ANY keys only when the full key matches in both places.
- [x] Run focused tests and check the open PRs without editing their metadata.

The team changed its key from ANY to DEV. The validator still requires the same key and
number in both places. The 41 focused tests passed. A read-only local run on eight open
PRs accepted both matching DEV references and rejected the six titles without issue keys.
The workflow uses the validator from the base branch, so the DEV change takes effect after merge.

## Validation

- [x] `python scripts/agent/runner.py doctor`
- [x] focused PR metadata tests: 10 passed
- [x] Clean GitHub baseline: Ubuntu, Windows, `full-check`, PostgreSQL, atoms proof, and both
  Compose smoke jobs passed on PR #98.

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-09-03 | Parse exactly one valid URL from the dedicated `## Linear issue` section. | Keeps the PR-ticket contract deterministic while allowing unrelated Linear links in follow-up debt. |
| 2026-09-03 | Use only Python's standard library. | The validation is small, deterministic, and needs no new dependency. |
| 2026-09-03 | Do not rewrite open PRs; validate them on their next edited, synchronize, or reopened event. | The workflow changes enforcement without mutating existing PR metadata or rulesets. |
| 2026-09-03 | Run the workflow via `pull_request_target` and check out only the base SHA. | PR-head code must not be able to weaken its own metadata gate. |
| 2026-09-03 | Ignore fenced Markdown and require exactly one rendered Linear section. | Code examples and duplicate sections must not create ambiguous metadata. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-09-03 | Design approved; repository and payments-portal precedent inspected. | Run doctor and start the failing-test cycle. |
| 2026-09-03 | Added the template contract, stdlib validator, workflow, and focused tests; scoped checks pass. | Rerun the full baseline from a clean checkout. |
| 2026-09-03 | Clean GitHub CI passed; review identified three metadata bypasses. Added trusted-base execution and two parser regressions. | Merge after review. |

## Open questions

None.

## Follow-up debt

None.
