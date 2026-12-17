# Execution Plan: DEV-12 Send-Ready web product

## Status

- State: active
- Owner: agent
- Created: 2026-12-17
- Last updated: 2026-12-17
- Review date: 2026-12-17
- Next action: Coordinator to confirm DEV-246 acceptance before closing DEV-12.
- Blocker: DEV-246 acceptance remains pending. Three deployment tests require a clean runner environment.
- Issue: [DEV-12](https://linear.app/paveldik/issue/DEV-12)

## Goal

Keep the two explicit Send-Ready runs. A language change after loss of a paid session
must request authorization without a React warning, guest fallback or new requests.
Only Send-Ready diagnosis decides when to report a confirmed gap.

## Scope

### In scope

Form availability and live identity guards for Send-Ready, Acceptance Builder and
Client Update Writer. Product-owned gap tracking and regression coverage.

### Out of scope

Python behavior, workflow mappings, prompts, models, Portal and billing contracts,
activation rules, shared UI tokens, handoffs and extensions.

## Relevant docs

- `docs/product-specs/mvp-b-freelancer-validation-bundle.md`
- `docs/architecture/frontend-boundaries.md`
- `docs/architecture/event-taxonomy.md`
- `docs/integrations/payment-portal.md`

## Contracts touched

- API, DB and config remain unchanged.
- Events retain the existing allowlist and identifier-only request body.
- The frontend separates render eligibility from action-time checks. The product
  can supply a typed web event on a verified result action acknowledgement.

## Implementation steps

- [x] Verify the baseline, caller set and separate diagnosis and rewrite contracts.
- [x] Reproduce the warning independently on all three paid routes.
- [x] Use the boundary's client snapshot during render and synchronize after commit.
  Keep live checks before mutations and after asynchronous work.
- [x] Move gap event selection to the diagnosis branch.
- [x] Verify the product journeys and record results.

## Validation

- [x] Focused Vitest coverage of selection, recovery, rendering and event submission.
- [x] Both Send-Ready Python suites.
- [ ] Python 3.12 runner `full-check` failed in three deployment tests on this host.
- [x] Independently verify the remaining frontend and product-suite stages.
- [x] Runner `validate-docs`, `generate-docs --check` and `git diff --check`.
- [x] Isolated fake-provider `dev-up`, `send-ready-smoke`, `acceptance-builder-smoke`,
  `client-update-writer-smoke` and `dev-down`, preserving volumes.

### Focused checks

```bash
pnpm --filter @anytoolai/web-mirror exec vitest run test/paidRecoveryContinuity.test.tsx test/MultiModeAttachment.test.tsx test/SendReadyProduct.test.tsx test/parseSendReady.test.ts test/productRunEventTracking.test.tsx test/paidRecoveryAvailability.test.tsx
python -m pytest apps/platform-api/tests/test_send_ready_bundle.py packages/backend/product-platforms/freelancer-suite/tests/test_send_ready_product.py
```

The six web suites cover same-session draft and mode retention, stale mode, Back
and Confirm clicks, stale acknowledgements, rejection and cancellation. They also
cover the ready verdict with no gaps, a weak but valid result, pending edits,
schema drift in both retry orders, and clipboard refusal without activation.
Only a verified diagnosis acknowledgement carries `web.gap_selected`. The tracker
ignores an undecorated `select_gap` and sends only identifiers on the wire.

### Browser and database evidence

The Python runner used an isolated checkout of tracked sources with the updated
web files, locked dependencies and a fresh Compose project. The API and worker
used the default fake provider and PostgreSQL 18. Chromium passed 14 Send-Ready,
13 Acceptance Builder and 8 Client Update Writer cases with zero skips or retries.
After `dev-down` both the pre-existing and new database volumes were present.

```bash
python scripts/agent/runner.py dev-up
python scripts/agent/runner.py send-ready-smoke
python scripts/agent/runner.py acceptance-builder-smoke
python scripts/agent/runner.py client-update-writer-smoke
python scripts/agent/runner.py dev-down
```

| Check | Evidence |
|---|---|
| Diagnosis | The multiline draft produced one start, a matching session, job and v1 artifact, issues, three scores and a review verdict. Runtime config returned null quota and the page made zero quota requests. |
| Confirmation | Selecting “Specify what the recipient should confirm.” posted only `{"checkpoint_id":"result_ready"}`. PostgreSQL recorded one `select_gap` action and one `web.gap_selected` on the diagnosis session with no draft or gap text. Held Enter left the start count at one. |
| Rewrite | A fresh action sent the exact source and gap. The second session, job and artifact each had distinct IDs. All three variants appeared, with the second recommended. Two copies activated one distinct rewrite session. Copying after reattachment added a third copy action without another start. |
| Failure | The default fake response for “Can you help?” failed with `structured_output_validation_failed`. The draft remained. Database readback confirmed no result artifact, view, gap event or selection action. A separate intercepted valid weak result rendered successfully. |
| Paid pages | Additional Chromium checks on each route at 375×812 and 812×375 used a simulated Portal session, local API configuration and intercepted events. After removing the session and switching to Spanish, all six showed authorization, removed the form and made zero additional API requests. |

### Repository validation

- Config, architecture, documentation and generated documentation checks passed.
- `python scripts/agent/runner.py full-check` stopped at the backend pytest stage.
  It reported 8,476 passed, 3 failed, 12 Windows-only skips, 818 deselected and
  3 warnings. The gate started before the branch fast-forward. The Python and
  runner sources were unchanged. The focused suites, validators, workspace
  frontend checks and browser runs were repeated on the updated base.
- `python scripts/agent/runner.py frontend-check` passed frozen installation, lint
  and type checking. One CE Kit ESLint configuration test exceeded five seconds.
  Running the remaining steps with reduced test concurrency and the original timeout
  passed all workspace tests, generated API type checks and builds. This included
  2,621 web tests in 45 files. Other suites still emit Node timeout warnings for
  far-future fixtures. The focused run was warning-free.

  ```bash
  export npm_config_workspace_concurrency=1 NEXT_TELEMETRY_DISABLED=1
  taskset -c 0,1 pnpm -r test
  pnpm -r --if-present generate-api-types:check
  pnpm -r build
  ```

- The 19 API and 27 product tests passed again with seven web boundary and renderer
  contract checks. The independent downstream command
  `python -m pytest packages/backend/product-platforms/freelancer-suite/tests tests/test_quick_check.py`
  passed 1,802 tests.
- In `tests/test_runner.py`, `test_prod_stack_running_reflects_compose_ps_output`
  and `test_prod_stack_running_propagates_timeout` intercept Compose status calls
  but encounter an earlier environment lookup because this checkout has local
  production settings. `test_activation_marker_is_readable_by_non_root_api_user`
  requires passwordless `sudo -u nobody`. All three failures reproduced separately
  and passed unchanged in a disposable Python 3.12 container with sudo and no local
  production settings. No host permissions or production settings changed.

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-17 | Retain the generation-keyed boundary and existing event transport. | The identity guard can notify subscribers. Only the product knows the meaning of its action ID. |
| 2026-12-17 | Fast-forward the task branch to `10bcab3c35d531301bd0292234f054704b05d22f` and reapply the changes. | [PR #324](https://github.com/gushinets/anytoolai-platform/pull/324) changed the same selector and Send-Ready props. Keep its draft, dismissal and paid-start recovery behavior behind the live guard. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-12-17 | Baseline `2b0416956669419217f7f8db40b98cce9c91cf52` on `feature/DEV-12`. System Python 3.14 lacked pytest and pydantic. The repository's Python 3.12.13 passed `python scripts/agent/runner.py doctor` with Node 24.22.1. Confirmed A04 and A03 diagnosis and a separate A08 rewrite using the exact selected gap. | Reproduce on each route. |
| 2026-12-17 | Ran the locale regression separately per route with `pnpm --filter @anytoolai/web-mirror exec vitest run test/paidRecoveryContinuity.test.tsx -t "reauthorizes '<product_id>' on a locale change"`. Each failed with one matching React warning (expected zero) after reaching authorization, removing the form and making no additional requests. All six unchanged-session and stale-click controls passed. | Separate render and live checks. |
| 2026-12-17 | All three isolated reruns passed. Before moving event selection, the tracker sent one request for an undecorated acknowledgement and the diagnosis callback lacked the event type. After both changes the six focused Vitest files passed all 237 tests. | Verify repository gates and browser flows. |
| 2026-12-17 | Both Python suites passed 46 tests. On the first base, Chromium passed 14 Send-Ready, 13 Acceptance Builder and 8 Client Update Writer cases. The initial docs check required three plan metadata fields, added before restarting the gate. | Recheck after the draft recovery update. |
| 2026-12-17 | With updated locked dependencies the six focused files passed all 237 tests again. The backend, runner and smoke specs were unchanged upstream. | Verify the refreshed browser build and workspace checks. |
| 2026-12-17 | Repeated all 35 browser cases on the updated base and verified six paid-page checks in portrait and landscape. The frontend and product-suite stages passed independently. | Coordinator to confirm DEV-246 acceptance. |

## Open questions

[DEV-230](https://linear.app/paveldik/issue/DEV-230) is Done.
[DEV-246](https://linear.app/paveldik/issue/DEV-246) is Ready for Acceptance.
The coordinator must confirm acceptance before closing DEV-12.

## Follow-up debt

Commercial admission and the optional DEV-238 extension remain outside this verification.
