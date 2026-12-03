# Config Model

In MVP-A definitions live in YAML/Markdown and runtime state lives in PostgreSQL.

Definitions:

- product
- frontend
- scenario
- workflow
- action definition
- action configuration
- prompt
- provider policy
- quota policy
- handoff definition

Source of truth in MVP-A:

```text
Product / Scenario / Workflow / Action Config / Prompt = repo config.
Runtime state / Events / Artifacts / Sessions = database.
```

Registry ownership is explicit and read-only:

- `product.yaml` owns product identity, platform, scenario list, explicit `quota_policy_ref`,
  `commercial_admission_enabled`, and `usage_metrics`.
- `frontends.yaml` is required for every product and is the only allowed source of frontend definitions.
- `analytics.yaml` is optional; when analytics are configured it is the only allowed source of analytics definitions.
- `prompts.yaml` owns prompt ids and prompt asset paths for each product.
- `schemas.yaml` owns schema ids and schema asset paths for kernel and product-local schemas.
- Loader-level silent fallback, hidden merge, and hidden default behavior are not allowed for registry-owned definitions.

Prompt registry entries live in repo manifests plus Markdown assets and must expose:

- `prompt_ref`
- version
- `template_path`
- input variables
- `output_schema_ref`

Schema registry entries live in repo manifests plus JSON assets and must expose:

- `schema_ref`
- version
- `file_path`

Provider policy entries must explicitly declare:

- `temperature`
- `timeout_seconds`
- `retry_policy`
- `structured_output_mode`

See the provider policy section below and
`packages/backend/platform-sdk/src/anytoolai_platform_sdk/contracts/provider.py`:
retry configuration belongs under `retry_policy`, and old flat retry fields such
as `max_retries` are invalid.

Frontend must not see system prompts or choose prompt versions.

Quota policy is repo-configured and product-owned:

- `product.yaml` references `quota_policy_ref`;
- product-local `quotas.yaml` defines the referenced policy;
- the current quota contract supports `scenario_run` and the periods `lifetime`, `calendar_day`, `calendar_week`, `calendar_month`
  (fixed UTC calendar windows, see `quota-model.md`);
- each quota policy must declare `dimension: product` or `dimension: scenario`;
- `product` dimension shares one quota counter across all scenarios for the guest/product;
- `scenario` dimension creates one quota counter per guest/product/scenario;
- runtime enforcement uses `guest_id + product_id + quota_policy_id + quota_dimension +
  dimension_key + period_key`, scoped by tenant and region.

Config validation must run in CI and before runtime startup. Broken references must fail startup.
Missing owned files and missing explicit fields must fail validation with structured diagnostics.

## Technical capability declarations

Every product explicitly declares `commercial_admission_enabled` (a boolean) and
`usage_metrics` (a list, including `[]` for products with no metrics):

```yaml
commercial_admission_enabled: false
usage_metrics:
  - metric_key: proposal_ai.test_generations
    unit: generation
    enabled: false
```

Each metric has exactly `metric_key`, `unit`, and `enabled`. Ownership derives from its
containing product; a separate `product_id` in a metric declaration is rejected. Product ids,
metric keys and units must be nonblank strings, and flags must be actual booleans. Metric keys
are unique across the complete composed registry, even when disabled. Invalid declarations
prevent registry construction with structured file/field diagnostics. Core/SDK mirror these
typed declarations; the Core registry freezes the metric list and nested definitions.

The ordinary seven-product configuration keeps commercial admission disabled for every product.
ProposalAI (`proposal_ai.test_generations`, unit `generation`) and Brief Decoder
(`brief_decoder.test_analyses`, unit `analysis`) retain their disabled TEST-ONLY metrics.
ANY-766 also declares four disabled production metrics: `proposal_ai.generations`
(`generation`), `client_update_writer.messages` (`message`), `brief_decoder.analyses`
(`analysis`) and `acceptance_builder.results` (`result`). These declarations do not
enable sales or approve commercial quantities or LBX associations.
Guest quota, frontend enablement, scenarios and deployment product allowlists do not imply
commercial admission or metrics. Deployment-profile copying preserves the declarations.

`scenarios.yaml` owns the optional `paid_metric_key` on Core/SDK `ScenarioDefinition`.
When present, it must be a nonblank string referencing a metric declared by that
scenario's product; missing and foreign metric references fail registry loading even
when commercial flags are disabled. Unbound scenarios retain `None` and their existing
guest behavior. The binding itself does not enable paid HTTP admission.

ProposalAI's `generate_v1` binds to `proposal_ai.generations`; Client Update Writer's
`update_v1`, `prepaid_request_v1` and `reply_draft_v1` share
`client_update_writer.messages`; Brief Decoder's `decode_v1` binds to
`brief_decoder.analyses`; Acceptance Builder's `draft_v1` and `check_v1` share
`acceptance_builder.results`. One successful final scenario result is one declared
unit; internal workflow steps, provider calls and retries add no units. ANY-766
Step 6 connects these bindings to the existing paid admission and finalization
path. Client Update Writer's absent guest quota policy and Task Finder's existing
surfaces are unchanged.

`products.capabilities.project_capability_manifest` is a pure Core projection of all registered
products and declared metrics, including disabled entries. It takes an explicit scope and
returns immutable semantics without storage, provider, network or clock access. The semantic
`manifest_version` is `sha256:` plus the SHA-256 of compact UTF-8 JSON (`ensure_ascii=False`),
with object keys sorted recursively, products sorted by `product_id`, and metrics sorted by
`metric_key`. Only `schema_version`, `tenant_id`, `region`, `products` and `usage_metrics` enter
the hash. A generation timestamp and the digest itself are excluded. The API serves this projection
through its authenticated internal manifest route in the validated trusted tenant/region scope. See the
[receiver configuration](../../infra/deployment/README.md#portal-capability-manifest-receiver-any-711).
The [producer contract](../contracts/kernel-capability-manifest/v1/README.md) publishes the generated
serialization schema, canonical positive/negative fixtures, byte checksums and independent digest
checks. The same contract documents the isolated real Portal TCP HTTP harness
and current inventory fixtures.

## Provider policy ownership

Provider/model routing and transport settings belong to provider policy or model-registry-owned files
only.

Current MVP-A provider policies expose:

- `provider_policy_ref`
- `provider`
- `model`
- `temperature`
- `timeout_seconds`
- `retry_policy.transport.owner`
- `retry_policy.transport.max_attempts`
- `retry_policy.transport.litellm_num_retries_per_attempt`
- `retry_policy.validation.owner`
- `retry_policy.validation.max_attempts`
- `retry_policy.hard_limits.max_physical_provider_calls_per_action`
- `fallback_policy` optional
- `structured_output_mode`

MVP-A rules:

- `retry_policy.transport.owner` must be `provider_gateway_litellm_sdk`
- `retry_policy.validation.owner` must be `pydantic_ai`
- `retry_policy.transport.litellm_num_retries_per_attempt` must be exactly `0`
- old flat retry fields such as `max_retries` are invalid

Product, frontend, scenario, workflow, action, and prompt-owned configs must not define raw
provider/model/LiteLLM request fields such as `provider`, `model`, `temperature`,
`timeout_seconds`, `max_retries`, `response_format`, `response_schema`, or `litellm_*`.
Those configs may reference `provider_policy_ref` where the runtime contract allows it.

## Public contract models

Public DTOs live in `packages/backend/platform-sdk/src/anytoolai_platform_sdk/contracts`.
They are the shared boundary for backend composition, CE kit usage, and web mirror/runtime-config
shapes. Internal `platform-core` models may use a different implementation, but must keep the
same field names and enum values for the same concepts.

A01 defines these public models:

- `ProductDefinition`
- `FrontendDefinition`
- `ScenarioDefinition`
- `WorkflowDefinition`
- `WorkflowStepDefinition`
- `ActionDefinition`
- `ActionConfiguration`
- `PromptRef`
- `ProviderPolicy`
- `QuotaPolicy`
- `HandoffDefinition`
- `EventEnvelope`

All public DTOs include:

- `schema_version`, defaulting to `1`;
- `metadata`, a JSON object for non-contract annotations.

Unknown top-level fields are rejected. Future optional annotations belong under `metadata` until
they are promoted to explicit contract fields.

## Current enum values

Enums are closed per SDK version. Adding a value is an explicit additive contract update with docs
and tests.

- frontend type: `chrome_extension`, `web`
- action executor: `structured_llm`
- structured output mode: `json_schema`
- transport retry owner: `provider_gateway_litellm_sdk`
- validation retry owner: `pydantic_ai`
- quota unit: `scenario_run`
- quota period: `lifetime`, `calendar_day`, `calendar_week`, `calendar_month`
- quota dimension: `product`, `scenario`
- scenario session status: `started`, `waiting_for_user`, `running`, `completed`, `failed`, `expired`
- job status: `created`, `running`, `succeeded`, `failed`, `canceled`
- handoff status: `created`, `viewed`, `accepted`, `declined`, `consumed`, `expired`, `failed`
- handoff target start policy: `immediate`, `deferred`

Future frontend types such as mobile clients should be added by extending `FrontendType`, updating
tests, and then allowing configs to use the new value. Future human-input job states require the
same enum update plus separate runtime work for persistence, timeout handling, APIs, and events.

## Handoff definitions

An MVP-A handoff definition explicitly owns `handoff_id`, source product/scenario, target
product/frontend/scenario, `consent_required`, `target_start_policy`, `context_mapping`, and
`preview_mapping`. Consent must be true. Mapping values may read only
`artifact.content_json...`; context fields become target input and preview fields become the
separately bounded public preview. `context_mapping` sources may alternatively use a
`literal:<json>` prefix to inject a fixed config-owned JSON constant instead of an artifact path;
`preview_mapping` does not permit `literal:` sources and the loader rejects it there. Mapping
target paths must not duplicate or prefix one another:
siblings such as `summary.title` and `summary.fields` are valid, while `summary` together with
`summary.title` is rejected during config loading.

Cross-reference validation requires both scenarios to be owned by their declared products and the
target frontend to exist, belong to the target product, and be enabled. Both mappings are required.
The optional boolean `preview_readiness` opts the route into the closed readiness presentation
contract; the `presentation` mapping destination is then reserved.
The target start policy is config-owned; runtime code must not infer it from product ids or frontend
behavior.
