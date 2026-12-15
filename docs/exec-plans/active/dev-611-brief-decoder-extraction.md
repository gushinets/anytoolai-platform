# Execution plan for DEV-611 Brief Decoder extraction

## Status

- State: active
- Owner: agent
- Starting SHA: `5b22593ec337c1315a529ce53f4d0bb095774016` on `feature/DEV-611`
- Created: 2026-12-14
- Last updated: 2026-12-14
- Review date: 2026-12-14
- Next action: local commit and review handoff.
- Blocker: none for the DEV-611 acceptance criteria.
- Starting worktree changes: modified `AGENTS.md` and pre-existing untracked entries. All are outside DEV-611 scope.

## Goal and scope

Extract explicitly stated users or readers, every distinct requested output, and
the requirements and limits that apply to the work. Classify the requested artifact
as a deliverable and its required behavior as constraints tied to that artifact.
Keep the existing workflow version, output contract, issue detection, question
recipient, and result projection. The generic validator continues to enforce shape
and missing-value consistency. Acceptance Builder already explicitly covers outputs
embedded in commercial clauses. Proposal AI and Client Update Writer do not use
this extraction contract.

## Implementation steps

- [x] Demonstrate focused Python regression failures for the current A01 config and registered prompt.
- [x] Clarify the A01 field descriptions and instruct extraction to verify coverage against the whole brief.
- [x] Check the Brief Decoder product tests, config, architecture, generated documents, and documentation.
- [x] Check the Brief Decoder API bundle tests.

## Acceptance criteria

The three checks specified in [DEV-611](https://linear.app/paveldik/issue/DEV-611) passed.

- [x] `test_config_owned_literals_agree_with_the_output_schema`
- [x] `validate-configs`
- [x] `generate-docs --check`

Live model behavior will be evaluated separately under the acceptance criteria of
[DEV-590](https://linear.app/paveldik/issue/DEV-590).

## Progress log

- System Python doctor lacked pytest and Pydantic. Doctor passed in the existing
  repository-managed Python 3.12 environment.
- All six new regressions failed on the original instructions and passed after the
  change. The focused product, deadline, and analysis-direction suites passed (1,396
  tests), including the workflow field and output schema agreement test. Config,
  architecture, documentation, generated-document drift, and lint checks passed.
- Refreshed the managed Python environment offline from the lockfile after the old
  environment lacked `langdetect`. The generated-document check then passed there.
- The API bundle suite stalled in the ASGI request inside the sandbox. The same
  suite completed outside the sandbox with all 36 tests passing on the managed
  Python environment and local fake provider fixtures.
- The isolated stack was stopped before any QA submission. The owner deferred
  live model verification to separate work.
