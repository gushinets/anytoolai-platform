# DEV-1089 — Platform Kernel public guest quota

## Status

- State: completed
- Owner: mixed
- Created: 2026-12-25
- Last updated: 2026-12-28
- Review date: 2026-12-28
- Next action: Portal integrates the public terms in part 3 of DEV-1089.
- Blocker: none for the Kernel implementation.

Step 1 was completed on 2026-12-28. The four ASGI responses matched the Handoff
examples. The public quota tests passed with commercial admission both off and on.
The focused suite passed 70 cases and the commercial suites passed 32.
The live HTTP recheck remains pending because `127.0.0.1:31075` refused connections.
Ruff formatting passed for the changed lines. The existing activation test still
has a formatting difference.

Use the dedicated Kernel worktree on `codex/DEV-1089` from `origin/main`. The local overrides described below belong to the separate runtime checkout. Keep them there and leave the shared test services running undisturbed.

## Final Expected Outcome

The Payments Portal backend can read the configured free allowance for each of four web tools through the existing `GET /v1/products/{product_id}/runtime-config`. Kernel returns the same policy for guest and signed-in pages, including products without offers. Reading it requires no identity, reserves no capacity and consumes no runs.

This is PR 2 of 3 for [DEV-1089](https://linear.app/paveldik/issue/DEV-1089), section 2. Deliver regression tests and the Kernel integration guide only. **The existing API is sufficient.** [DEV-1042](https://linear.app/paveldik/issue/DEV-1042) section 1.4 covers public terms. Working screens, guest continuity, balances and exhaustion belong to sections 2.1–2.2. PromptTune PR 1 is independent. Portal integrates both sources in PR 3.

## Verified baseline and decisions

**Kernel base** — In `anytoolai-platform`, `HEAD`, `main` and the local `origin/main` ref coincide at DEV-1043(`7a2ed43b`), which accepts DEV and ANY issue keys in PR metadata. Paths below are relative to this repository unless marked otherwise.

**Local overrides to preserve.** Under `packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/<product_id>/`, all four `product.yaml` files change `commercial_admission_enabled` from `false` on main to `true` locally. Four `action_configs.yaml` files replace `default_fake_provider_v1` with `default_text_generation_v1` for Brief Decoder and ProposalAI or `sol_text_generation_v1` for Acceptance Builder and Client Update Writer. The usage metrics remain disabled. Guest policy references and quota definitions are unchanged. Exclude all eight files and the untracked `docs/exec-plans/active/local-portal-integration.md` from the PR. Preserve them in place.

### How the policy reaches the response

1. `apps/platform-api/src/anytoolai_platform_api/bootstrap.py` composes `FreelancerSuiteBundle` in `build_runtime`. Under each product directory, `product.yaml` selects scenarios and the optional `quota_policy_ref`. The matching `quotas.yaml` entry supplies the policy. `scenarios.yaml` defines the individual modes. Client Update Writer has neither a reference nor a quota file. Use the actual counts. A Brief Decoder YAML comment suggests parity with ProposalAI, but their configured counts differ.
2. In `packages/backend/platform-core/src/anytoolai_platform_core/`, `config/loader.py` validates references and builds the immutable `ConfigRegistry`. `bootstrap/runtime_config.py` projects the registered product through `build_product_runtime_config` and `_build_quota_summary`. A missing reference returns `None`. The helper also returns `None` on a failed lookup, but a dangling reference fails ordinary registry validation. `scripts/agent/validate_configs.py::_transform_live_product` can remove a policy in an unmetered deployment profile. Portal must trust the serving Kernel, even if its response differs from these examples.
3. In `apps/platform-api/src/anytoolai_platform_api/`, `routers/runtime_config.py::get_runtime_config` depends on `require_enabled_product` and `get_config_registry` in `dependencies.py`. The deployment allowlist `ANYTOOLAI_ENABLED_PRODUCT_IDS` controls visibility. `products/capabilities.py::project_capability_manifest` in Core uses commercial flags separately. Neither a manifest entry nor an LBX offer is required for this GET. `schemas.py` validates the frontend-safe projection as `RuntimeConfigResponse`.
4. Actual guest admission resolves the same reference in `quotas/service.py::GuestQuotaService.validate_accepted_start`. With no reference this check returns `None`. See `_resolve_dimension`, `quotas/repository.py::_usage_dimension_filters`, `quotas/periods.py::resolve_quota_period`, `quotas/execution_service.py` and `quotas/finalization.py` for the scope and accounting described in Handoff. The public handler has no path to identity creation, storage, execution or payment.

### Evidence collected on December 25, 2026

- **Running Kernel** at `http://127.0.0.1:31075` returned two identical anonymous HTTP 200 bodies per product. The complete responses are in Handoff. `missing_product` returned 404 with `product_not_found`. The live OpenAPI operation, both response models and all three quota enums matched `docs/generated/openapi.json`.
- **Main configuration** returned the same four complete bodies via in-process HTTPX ASGI with `create_app(database_url="")` and no session factory. The probe supplied the eight original YAML blobs from `git show main:<path>` in memory to the ordinary loader. All four admission flags were false. The storage-free run and dependency path establish that reads do not consume quota. Identical responses alone would not prove that.
- **Current tests** passed 66 cases in the prepared environment using the focused selection below. `validate-configs` and `generate-docs --check` passed. The loopback and ASGI checks ran on the local host after a loopback connection failure and an asyncio stall. No live scenario, personal read, paid operation or production check was performed.
- **Existing limitations** — `validate-docs` reports `DOC003` solely for the untracked local plan. Ruff reports two `E501` lines at the existing OpenAPI assertions (272–273) and formatting differences there and in the activation test. Record these before editing. Keep unrelated formatting intact and verify documentation again on the clean PR tree.

### Existing coverage and gaps

| Existing proof | Remaining work in this PR |
|---|---|
| `apps/platform-api/tests/test_runtime_config.py` checks the demo summary, safe output, unknown and disabled products, preactivation, CORS and OpenAPI examples. | Cover the four real products through the same public route, including explicit null, without any storage dependency. |
| Freelancer Suite tests in `tests/test_{brief_decoder,proposal_ai,acceptance_builder}_product.py` check raw policies. Only ProposalAI pins the exact number there. `test_paid_metric_bindings.py` checks guest references and `test_capability_projection.py` separates commercial flags. | Tie actual registry entries and today's business expectations to HTTP responses and vary the commercial flag independently. |
| `test_schemas_enum_validation.py` and `tests/test_docs_generation.py` cover invalid enum values and generated schema references. CE-kit parses the summary and `apps/web-mirror/test/ProductRunPage.test.tsx` covers skipping the guest quota read on null. | Protect the required, nullable producer field and explain its meaning to Portal. Keep existing clients intact. |
| Core `tests/unit/test_quota_service.py::test_product_dimension_shares_quota_across_scenarios` and API `test_execution_{admission,finalization,readback}_postgresql.py` cover sharing, reservations, publication and release. | Reuse these guarantees. No new database, worker, model or purchase scenario is needed to test this read. |

## Step 1 — Verify the four public responses and document consumption

Cover all three acceptance items in DEV-1089 section 2 with one change. Limit implementation changes to the two files below.

### API tests

In `apps/platform-api/tests/test_runtime_config.py` implement the following checks.

1. Reuse the existing `asyncio.run`, `httpx.ASGITransport` and `create_app` pattern with default bundles. Use `database_url=""` to disable database discovery. Keep the real registry, product gate, router and serialization. Use the existing `get_session_factory` dependency override pattern to fail if storage is requested. Issue two anonymous GETs per product against the same app without credentials, guest ID, query parameters or body. Require HTTP 200, stable bodies, matching `product_id` and the public scenario IDs in Handoff. Reuse `_collect_response_keys` and `FORBIDDEN_RESPONSE_TOKENS`. Exclude identity, usage, reservation, balance and commercial data.
2. Use four named test cases. Compare the required `data["quota_summary"]` directly with the exact five-field expectations in Handoff and the policy resolved from `app.state.runtime.config_registry` via `get_product` and `get_quota_policy`. Use raw policy values independently of the projection helper. Pin the three observed integer counts in the test cases alongside `scenario_run`, `lifetime` and `product`. Both Acceptance Builder scenarios share one summary. For all three Client Update Writer modes check the absent reference and explicit JSON null. A missing key must fail. Keep example values confined to tests and documentation.
3. Recheck each product with only its commercial flag inverted. Follow `test_capability_projection.py` and use `dataclasses.replace` on the product and registry in an isolated app, supplying the copy via `get_config_registry`. Keep the allowlist, guest policy and metric flags fixed. Expect the same status and summary, including null, regardless of the initial local flag. Do not edit YAML or call a commercial service.
4. Extend `test_openapi_contains_runtime_config_endpoint` to check the sole required path input, anonymous operation and required nullable `quota_summary` referencing `RuntimeQuotaSummaryResponse`. Keep the existing success and 404 examples. Avoid a snapshot of unrelated UI metadata.

### Integration guide

In `docs/integrations/payment-portal.md` add a short public guest policy section near **Ownership and sources**, separate from service authentication and paid usage. Document the request, five fields, null, errors, shared modes, read-only guarantee and ownership using Handoff. Include dated examples for all four products, clearly marked as observations. Link relatively to `../generated/openapi.json`, `../architecture/config-model.md` and `../architecture/quota-model.md`. Use HTTPS for peer links. Preserve historical checkpoints. No changes to runtime code, schemas, generated files, policy, admission, providers, clients, Portal, PromptTune, dependencies or infrastructure.

### AI execution prompt

```text
Implement only Step 1 of DEV-1089 section 2, the second of three PRs,
in the dedicated anytoolai-platform worktree on codex/DEV-1089 from main.
Read the Kernel base in the approved plan at
docs/exec-plans/completed/DEV-1089-implementation-plan.md
and follow Handoff and Final Verification & Review. Neither peer PR
is a prerequisite. Read DEV-1089 section 2 and the DEV-1042
decisions for 1.4 and 2.2. Check branch, HEAD, tracked and untracked work,
AGENTS.md and its required reading, CONTRIBUTING.md, coding conventions,
the config and quota architecture docs and the integration map before edits.
Follow the repository rules and run doctor in the prepared environment. Recheck any drift from main.
Keep the eight YAML edits and local-portal-integration.md in the
separate runtime checkout. Do not use their settings
as release defaults. Defer work that requires an unavailable base.

Read the API bootstrap, dependencies, routers/runtime_config.py, schemas.py,
Core bootstrap/runtime_config.py, the four product definitions and policies,
the existing tests cited in the plan and docs/generated/openapi.json.
Change only apps/platform-api/tests/test_runtime_config.py and
docs/integrations/payment-portal.md. Follow Step 1. Exercise the real
anonymous ASGI route twice per product with storage forbidden. Compare
the five fields to the loaded policies and explicit expectations, protect
the shared modes, required null, safe responses and OpenAPI, and prove
independence from commercial admission with isolated registry copies.
Document the public read, null, failures and Portal boundaries. Preserve
the API, product configs, accounting, paid access and existing clients.

Run the applicable checks in Final Verification & Review, including local
anonymous HTTP verification. Observe workspace restrictions on data,
network and checks. Do not install dependencies or use the local services for
execution, credentialed calls or destructive tests. Investigate discrepancies
first. Resolve what the agreed scope and evidence settle. Fix regressions
you introduced and rerun affected checks. For any needed public contract
change or unresolved decision, pause affected work, explain the evidence,
options, consequences and recommendation, request clarification and
continue independent work within the step.

Report behavior, files, limitations and remaining manual QA. Separate
passed, failed and unrun checks with reasons and acceptance impact.
This prompt grants no staging, commits, push, branch changes, merge,
rebase, changes to other worktrees, publishing or deployment. Mutations
in external or production systems require explicit permission.
```

**Proposed commit**

`DEV-1089 - Verify public guest quota summaries for Payments Portal`

## Final Verification & Review

From `anytoolai-platform` use the already prepared Python 3.12 environment. Run `doctor` before editing. The focused pytest selection below covers the 66 baseline cases plus the new cases after implementation.

```bash
PY=.quick-check-venv/bin/python
"$PY" scripts/agent/runner.py doctor
"$PY" -m pytest -q \
  apps/platform-api/tests/test_runtime_config.py \
  apps/platform-api/tests/test_schemas_enum_validation.py \
  apps/platform-api/tests/test_paid_metric_bindings.py::test_guest_policies_and_unbound_products_remain_unchanged \
  packages/backend/platform-core/tests/unit/test_quota_periods.py \
  packages/backend/product-platforms/freelancer-suite/tests/test_{brief_decoder,proposal_ai,acceptance_builder}_product.py::test_quota_policy_ref_resolves_to_the_declared_lifetime_product_quota \
  tests/test_validate_docs.py tests/test_docs_generation.py
"$PY" scripts/agent/runner.py validate-configs
"$PY" scripts/agent/runner.py validate-docs
"$PY" scripts/agent/runner.py generate-docs --check
.quick-check-venv/bin/ruff check apps/platform-api/tests/test_runtime_config.py
.quick-check-venv/bin/ruff format --check apps/platform-api/tests/test_runtime_config.py
git diff --check
git status --short --branch --untracked-files=all
```

- Require passing contract tests including both flag values, unchanged safe 404s, matching examples and no generated drift. Review Ruff differences against the recorded baseline. Format only touched code.
- On a clean main-based PR checkout run the docs checks and `"$PY" -m pytest -q apps/platform-api/tests/test_paid_metric_bindings.py apps/platform-api/tests/test_capability_projection.py`. These suites expect commercial admission disabled. Do not reset the local changes, relax assertions or suppress validator findings. If only the modified checkout is available, report clean-tree verification as pending until the checks run on the PR tree.
- Use `python scripts/agent/runner.py quick-check` in authorized CI or with explicit dependency setup permission. It always runs `uv sync` and editable installs. The normal CI gates retain PostgreSQL coverage. Full CI, PostgreSQL accounting and the future tests were not run during planning.
- Repeat the following against the running local Kernel. Compare the two 200 bodies per ID with Handoff and the **serving** configuration. Compare the operation and response schemas in `/openapi.json` with `docs/generated/openapi.json`. Confirm HTTP 404 with `error.code = product_not_found` for the unknown ID. Disabled-product behavior is covered in ASGI. If HTTP is unavailable, record the missing real-service evidence and rerun when reachable. Do not substitute a fixture for a live observation.

```bash
base=http://127.0.0.1:31075
for id in brief_decoder proposal_ai acceptance_builder client_update_writer; do
  for attempt in 1 2; do
    curl -q --noproxy '*' -fsS --max-time 10 -w '\nHTTP %{http_code}\n' \
      "$base/v1/products/$id/runtime-config"
  done
done
curl -q --noproxy '*' -sS --max-time 10 -w '\nHTTP %{http_code}\n' \
  "$base/v1/products/missing_product/runtime-config"
```

Review the entire PR diff against main. Check that the implementation touches only the two Step 1 files alongside this plan. Follow `.github/pull_request_template.md` with DEV-1089 and its [Linear URL](https://linear.app/paveldik/issue/DEV-1089), the test results, observed responses and outstanding checks. In **Peer impact**, record the inspected Portal revision and PR 3 follow-up. This change documents existing behavior and adds tests. It does not change the paid journey or require a new paired paid-runtime run. Portal page acceptance and test LBX payment/activation remain open for the wider ticket.

## Handoff — Payments Portal developer

### Public API contract

Use the configured Kernel API origin and `GET /v1/products/{product_id}/runtime-config`. The sole parameter is the required string path segment `product_id`. Send no body, user credentials, cookies, service token, installation or guest identifier. A successful read returns `200 application/json`. Match the returned product before displaying terms.

`RuntimeConfigResponse` requires `product_id`, `frontend_ids`, `frontends`, `scenario_ids`, `scenarios`, `quota_summary` and `allowed_ui_capabilities`. Read the allowance from `quota_summary` only. `quota_summary` is a **required key** with value `null` or a `RuntimeQuotaSummaryResponse` object. All five object fields are required. Both models forbid extra properties. See [the producer schema](../../generated/openapi.json).

| Field | Wire type and meaning |
|---|---|
| `quota_policy_id` | String identifying the referenced Kernel policy. Treat as opaque. It is separate from product, paid metric and offer IDs. |
| `unit` | `scenario_run`. One successful scenario run consumes one unit when its accessible final result is published. Admission reserves capacity. Failure or cancellation releases it. Clicks, reads, internal actions and provider retries add no units. |
| `limit_count` | Integer configured for the whole window, independent of personal use and reservations. The three observed amounts are positive. OpenAPI declares no minimum. |
| `period` | `lifetime` for these products means one allowance per guest policy with no scheduled renewal. Kernel also supports fixed UTC `calendar_day`, `calendar_week` (ISO, starting Monday) and `calendar_month`. No reset timestamp is returned here. |
| `dimension` | `product` pools all scenarios of a product for the same guest. `scenario` would separate them by scenario ID. This field describes grouping. Guest identity is implicit in enforcement. |

Kernel keys usage by tenant, region, opaque `guest_id`, product, policy, dimension, dimension key and period key. Here the dimension key is the product ID and the period key is `lifetime`. Show a one-time allowance for that guest. Do not promise a per-account, per-device or cross-browser grant. Signing in creates no additional free allowance in Portal.

### Observed HTTP 200 examples

| Product | Public terms on the verified profile |
|---|---|
| Brief Decoder | 3 runs, no renewal |
| ProposalAI | 10 runs, no renewal |
| Acceptance Builder | One pool of 3 runs for draft and check in any combination, with no renewal |
| Client Update Writer | No configured guest quota across update, prepaid request and reply draft |

The complete response bodies below are examples for review and tests. Never copy their amounts into Portal configuration, translations or fallback logic.

<details>
<summary>Full JSON responses for all four products</summary>

#### Brief Decoder — `brief_decoder`

```json
{
  "product_id": "brief_decoder",
  "frontend_ids": ["web_mirror"],
  "frontends": [{"frontend_id":"web_mirror","type":"web","enabled":true}],
  "scenario_ids": ["brief_decoder.decode_v1"],
  "scenarios": [
    {
      "scenario_id": "brief_decoder.decode_v1", "version": 1,
      "allowed_next_actions": ["copy_result"],
      "input_renderer_hint": {"renderer":"json_schema","schema_ref":"brief_decoder.decode_input_v1","schema_version":1},
      "output_renderer_hint": {"renderer":"json_schema","schema_ref":"brief_decoder.decode_output_v1","schema_version":2}
    }
  ],
  "quota_summary": {
    "quota_policy_id": "brief_decoder.guest_quota_v1",
    "unit": "scenario_run",
    "limit_count": 3,
    "period": "lifetime",
    "dimension": "product"
  },
  "allowed_ui_capabilities": ["copy_result","render_input","render_output"]
}
```

#### ProposalAI — `proposal_ai`

```json
{
  "product_id": "proposal_ai",
  "frontend_ids": ["web_mirror"],
  "frontends": [{"frontend_id":"web_mirror","type":"web","enabled":true}],
  "scenario_ids": ["proposal_ai.generate_v1"],
  "scenarios": [
    {
      "scenario_id": "proposal_ai.generate_v1", "version": 1,
      "allowed_next_actions": ["copy_result"],
      "input_renderer_hint": {"renderer":"json_schema","schema_ref":"proposal_ai.generate_input_v1","schema_version":2},
      "output_renderer_hint": {"renderer":"json_schema","schema_ref":"proposal_ai.generate_output_v1","schema_version":1}
    }
  ],
  "quota_summary": {
    "quota_policy_id": "proposal_ai.guest_quota_v1",
    "unit": "scenario_run",
    "limit_count": 10,
    "period": "lifetime",
    "dimension": "product"
  },
  "allowed_ui_capabilities": ["copy_result","render_input","render_output"]
}
```

#### Acceptance Builder — `acceptance_builder`

```json
{
  "product_id": "acceptance_builder",
  "frontend_ids": ["web_mirror"],
  "frontends": [{"frontend_id":"web_mirror","type":"web","enabled":true}],
  "scenario_ids": ["acceptance_builder.draft_v1","acceptance_builder.check_v1"],
  "scenarios": [
    {
      "scenario_id": "acceptance_builder.draft_v1", "version": 1,
      "allowed_next_actions": ["copy_result"],
      "input_renderer_hint": {"renderer":"json_schema","schema_ref":"acceptance_builder.draft_input_v1","schema_version":1},
      "output_renderer_hint": {"renderer":"json_schema","schema_ref":"acceptance_builder.draft_output_v1","schema_version":1}
    },
    {
      "scenario_id": "acceptance_builder.check_v1", "version": 1,
      "allowed_next_actions": ["copy_result"],
      "input_renderer_hint": {"renderer":"json_schema","schema_ref":"acceptance_builder.check_input_v1","schema_version":1},
      "output_renderer_hint": {"renderer":"json_schema","schema_ref":"acceptance_builder.check_output_v1","schema_version":1}
    }
  ],
  "quota_summary": {
    "quota_policy_id": "acceptance_builder.guest_quota_v1",
    "unit": "scenario_run",
    "limit_count": 3,
    "period": "lifetime",
    "dimension": "product"
  },
  "allowed_ui_capabilities": ["copy_result","render_input","render_output"]
}
```

#### Client Update Writer — `client_update_writer`

```json
{
  "product_id": "client_update_writer",
  "frontend_ids": ["web_mirror"],
  "frontends": [{"frontend_id":"web_mirror","type":"web","enabled":true}],
  "scenario_ids": ["client_update_writer.update_v1","client_update_writer.prepaid_request_v1","client_update_writer.reply_draft_v1"],
  "scenarios": [
    {
      "scenario_id": "client_update_writer.update_v1", "version": 1,
      "allowed_next_actions": ["copy_result"],
      "input_renderer_hint": {"renderer":"json_schema","schema_ref":"client_update_writer.update_input_v1","schema_version":1},
      "output_renderer_hint": {"renderer":"json_schema","schema_ref":"kernel.schemas.compose_reply_output_v1","schema_version":1}
    },
    {
      "scenario_id": "client_update_writer.prepaid_request_v1", "version": 1,
      "allowed_next_actions": ["copy_result"],
      "input_renderer_hint": {"renderer":"json_schema","schema_ref":"client_update_writer.prepaid_request_input_v1","schema_version":1},
      "output_renderer_hint": {"renderer":"json_schema","schema_ref":"kernel.schemas.compose_reply_output_v1","schema_version":1}
    },
    {
      "scenario_id": "client_update_writer.reply_draft_v1", "version": 1,
      "allowed_next_actions": ["copy_result"],
      "input_renderer_hint": {"renderer":"json_schema","schema_ref":"client_update_writer.reply_draft_input_v1","schema_version":1},
      "output_renderer_hint": {"renderer":"json_schema","schema_ref":"kernel.schemas.compose_reply_output_v1","schema_version":1}
    }
  ],
  "quota_summary": null,
  "allowed_ui_capabilities": ["copy_result","render_input","render_output"]
}
```

</details>

### Portal integration

- **Valid summary** — Show the confirmed base amount, localized unit, renewal rule and grouping identically for guests and signed-in visitors. Keep confirmed free terms visible when commercial admission is off, the catalog has no sale or LBX is unavailable. A valid free policy says nothing about paid availability, prices or paid quantities.
- **Explicit null** — A successful configuration read supplies no guest quota policy for display. Omit the numeric allowance and counter. Preserve the guest path. Never infer zero, exhaustion, unlimited usage, a purchase requirement or a guarantee that a specific run will succeed.
- **Unavailable information** — Missing or malformed fields, an unsupported value, mismatched product, or an unknown or allowlist-disabled product (404 `product_not_found`) do not confirm a policy. Distinguish these from explicit null. Keep descriptions, examples and independently confirmed commercial information. Allow retry on timeout or temporary service failure and use a fresh valid response after recovery.
- **No alternative counters** — For public terms never create a guest or use `GET /v1/products/{product_id}/quota?guest_id=…`, `/paid-usage`, the capability manifest, LBX, a mockup or a locally calculated balance. Public reads and static examples must never start a scenario. Kernel owns admission and accounting.

### Comparison with PromptTune PR 1

Portal was inspected at DEV-1071(`dc6c7a28`), the workshop navigation fix, via the local branch ref. `ARCHITECTURE.md` and `docs/integrations/platform-kernel.md` assign enforcement to the product backend. The inspected `apps/api/app/` has no consumer of these two public quota objects yet. See DEV-1089 section 1 and the PromptTune plan at `docs/superpowers/plans/2026-12-28-dev1089.md` in the PromptTune repository (Public API contract and Handoff).

| Meaning | Kernel, available now | PromptTune, planned in PR 1 |
|---|---|---|
| Source | Per-product `runtime-config` → `quota_summary` | `prompt_optimizer` via `GET /v1/config` → `free_quota` |
| Base quantity | `limit_count` successful `scenario_run` units | `limit_count` successful `improvement` units, currently 50, excluding the email bonus |
| Renewal | `lifetime` for these policies | `monthly` anchored to the installation date at Moscow midnight, clamped to the last day of shorter months |
| Identity and grouping | Guest policy with `quota_policy_id` and `dimension: "product"` | `scope: "installation"` identifies the allowance holder. No Kernel policy ID or dimension |
| Absence | Explicit `null` is valid | PR 1 requires a non-null object. The current legacy HTTP 200 with only `prompt_input_max_chars` leaves quota information unavailable |

Parse each source independently before composing localized terms. Do not map `scope` to `dimension` or `monthly` to Kernel's UTC `calendar_month`. Never use PromptTune's personal `/v1/limits`. PR 3 should verify both services on their actual versions, including legacy PromptTune, Kernel null, missing sales and independent source failure and recovery. Neither PR 1 delivery nor a configured LBX is a prerequisite for this Kernel PR.
