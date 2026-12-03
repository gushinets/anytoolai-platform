# Execution Plan: ANY-230 Send-Ready bundle and workflow

## Status

- State: active
- Owner: agent
- Created: 2026-12-02
- Last updated: 2026-12-02
- Review date: 2026-12-09
- Next action: User review / push authorization; coordinate peer fixture synchronization.
- Blocker: Local deployment-runner environment failures and pending peer fixture synchronization.

## Goal and scope

Register Send-Ready with independent diagnosis (A04 → A03) and explicit-gap rewrite (A08)
starts. Supply strict product schemas, prompts, renderer contract, deterministic runtime proof
and updated capability inventory. No core/DSL changes, web implementation (ANY-246), paid
metrics, deployment, or peer edits.

## Implementation steps

- [x] Register package root, scenarios, schemas and workflows.
- [x] Add prompts, renderer contract and deterministic fixtures.
- [x] Verify schema boundaries, explicit checkpoint and separate API/worker runs.
- [x] Update current capability fixtures and independent digest pins; preserve history.
- [x] Run repository checks and record evidence (limitations below).

## Decisions

Use the requested v1 rubric (clarity, tone, actionability), score cutoff 7, authored text up to
4,000 characters, three conservative rewrites and exact selected-gap text. Commercial
admission is disabled; no guest quota is specified. No automatic rewrite or prior-session
authorization is implied by selecting a gap.

## Progress

- System Python doctor lacked pytest/pydantic; managed Python 3.12 doctor passed.

### Local acceptance evidence

- Config, architecture, documentation and generated documentation checks passed.
- Focused API, capability, config and architecture tests: 415 passed.
- Freelancer Suite tests excluding the slow wheel build: 1,759 passed (including 27
  new product schema/renderer cases and both bundle inventory checks).
- Offline capability contract checker passed; current semantic digest pins:
  - default: `sha256:c5d0c1925d89e14383143cdea5fe90df6b17ba7b352bb97e4e54002381fe04c5`
  - test enabled: `sha256:58e89b86705b7a9258f7920553813bb0a2a98b06337a2273d4fc8023de950150`
- Historical fixtures are unchanged. Both current Portal fixture files at
  `5681ae7cb907a269f2981aff2cbb538affa7fe5c` match the previous Kernel bytes.
  The offline peer comparison correctly fails until the owner updates those copies.
  Paired HTTP conformance is pending; the peer Python environment is also absent.

Both deterministic journeys use the real default API and worker composition, with
two provider calls in diagnosis and one in rewrite. The published schemas are
`send_ready.diagnose_output_v1` and `send_ready.rewrite_output_v1`, both version 1.
The test confirms the separate sessions, jobs and artifacts, selected-gap equality,
no job from acknowledging selection, and the copy next-action event. Synthetic
session IDs from the focused SQLite run:

| Fixture variant | Diagnosis session | Rewrite session |
|---|---|---|
| Default (second issue selected) | `scenario_session_01796240138762412760_0000000000_b83201548290403b8ec52279fc521056` | `scenario_session_01796240139689227341_0000000030_6ddc025ec260453dae0829f96fefd00c` |
| Weak input | `scenario_session_01796240140870282654_0000000050_094a45d194124eeeb6dbb66cea791aa9` | `scenario_session_01796240141753128327_0000000080_e6e03744d97b4d5b955f2426735bff6f` |

Malformed rewrite responses fail before canonical publication: duplicate variant
text and out-of-range best pick fail structured output validation; invisible
explanation fails final workflow output validation. Invalid starts queue no jobs or
provider calls. No browser or live-model quality evidence is claimed.

### Broader checks

- Final focused Send-Ready API rerun: 19 passed (including explicit validation error
  codes and provider-ledger assertions for each failed result).
- Wheel packaging test: 1 passed.
- Frontend-check: passed (locked install, lint, typecheck, tests including 349 Atom
  Lab browser cases, generated API types and production builds). This is regression
  evidence only; ANY-246 has not implemented a Send-Ready browser journey.
- Quick-check: 4,500 passed, 12 skipped, 724 deselected, 3 failed. The three failures
  were reproduced in isolation in unchanged deployment runner tests:
  `test_prod_stack_running_reflects_compose_ps_output` and
  `test_prod_stack_running_propagates_timeout` use subprocess mocks incompatible
  with the local existing production env file; and
  `test_activation_marker_is_readable_by_non_root_api_user` requires passwordless
  sudo to run as nobody, which is unavailable. No deployment config or tests were
  changed to hide these failures.
- Full-check was attempted; its managed editable-package installation initially
  failed on sandbox DNS access to PyPI. A permitted quick-check retry restored the
  environment and ran the full backend baseline above. The independent frontend
  and suite checks subsequently passed. Full-check remains non-green because the
  baseline is non-green; rerunning it would stop at that same gate.
- Staged diff whitespace check passed. No pre-existing untracked files included.

Implementation is complete locally. User review and permission to push remain;
peer fixture synchronization and paired conformance remain separate follow-up.
Do not mark paired acceptance complete until it is actually verified.
