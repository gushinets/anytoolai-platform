# LLM Runtime

This document is the repository-local source of truth for how AnytoolAI uses PydanticAI and LiteLLM in MVP-A.

The accepted decision is:

```text
Use both PydanticAI and LiteLLM.
Use LiteLLM as an in-process SDK, not LiteLLM Proxy, for MVP-A.
Keep both libraries behind AnytoolAI-owned gateway/executor interfaces.
```

This document exists so future agents do not need chat history to reconstruct the split.

## Runtime path

```text
WorkflowRunner
  -> ActionRunner
    -> StructuredLlmActionExecutor
      -> PydanticAI structured action run
        -> AnytoolAI ProviderGateway
          -> LiteLLM SDK acompletion(...)
            -> external model provider
```

The public platform contract is AnytoolAI-owned. Product bundles and extensions must never instantiate PydanticAI agents, call LiteLLM directly, or import provider SDKs.

## Responsibility split

| Concern | Owner | Rule |
|---|---|---|
| Workflow execution | AnytoolAI | `WorkflowRunner` remains the sequential MVP runner. |
| Action execution | AnytoolAI | `ActionRunner` calls registered executors by action type/config. |
| Structured LLM action ergonomics | PydanticAI | Use inside `StructuredLlmActionExecutor` only. |
| Typed output validation retry | PydanticAI | Validation retries are semantic retries, not transport retries. |
| Final output contract | AnytoolAI | `StructuredOutputValidator` final-validates before artifact persistence. |
| Provider/model abstraction | LiteLLM SDK | Provider calls use LiteLLM SDK through ProviderGateway. |
| Transport retries | AnytoolAI ProviderGateway loop over LiteLLM SDK | Each physical attempt is explicit and logged. |
| LiteLLM hidden retries | Disabled in MVP-A | Call LiteLLM SDK with `num_retries=0` per physical attempt. |
| Fallback/routing surface | LiteLLM SDK, later | Do not enable fallback until provider-call accounting and cost caps are proven. |
| Provider call ledger | AnytoolAI | One `platform.provider_calls` row per ProviderGateway physical attempt. |
| Action-level usage summary | PydanticAI result metadata | Store only as action summary, never as the canonical provider call ledger. |
| Artifacts/events/quota/handoff | AnytoolAI | Domain runtime state is never delegated to an LLM library. |
| Product-specific semantics | MVP-B configs/bundles | Never put Freelancer meaning in platform-core. |

## Retry policy

Do not pass one ambiguous `max_retries` to both libraries.

Provider policy must split retry budgets by failure type:

```yaml
retry_policy:
  transport:
    owner: provider_gateway_litellm_sdk
    max_attempts: 2
    litellm_num_retries_per_attempt: 0
  validation:
    owner: pydantic_ai
    max_attempts: 2
  hard_limits:
    max_physical_provider_calls_per_action: 4
```

Rules:

- transport failures include timeout, network, provider 5xx, and rate-limit failures;
- validation failures include invalid JSON, schema mismatch, and output validator failure;
- validation retries may create new provider attempts;
- AnytoolAI enforces the hard cap before each physical attempt;
- PydanticAI fallback models are not used while LiteLLM owns fallback/routing;
- LiteLLM SDK hidden retries stay disabled in MVP-A so the provider-call ledger is deterministic.

## Provider call granularity

`platform.provider_calls` is a gateway ledger, not a PydanticAI summary.

One row means:

```text
one AnytoolAI ProviderGateway physical attempt
```

Not:

```text
one PydanticAI agent run
one workflow step
one logical LiteLLM call with hidden SDK retries
```

Each provider call row should record at least:

```text
tenant_id
region
product_id
frontend_id
scenario_session_id
job_id
action_run_id
workflow_id
workflow_version
step_id
provider_policy_ref
gateway_backend = litellm_sdk
gateway_model
provider
model
semantic_attempt_index
transport_attempt_index
physical_call_index
status
failure_kind
error_code
http_status
input_tokens
output_tokens
total_tokens
estimated_cost
latency_ms
litellm_response_id
pydantic_run_id
started_at
completed_at
metadata
```

PydanticAI usage can be stored in `action_runs.metadata.llm_usage_summary`, but it must not replace per-attempt `provider_calls` rows.

On PostgreSQL workers, `ProviderGateway` commits each physical attempt through `DurableProviderCallLedger` using two short, independent transactions (pre-dispatch `running` commit before invoking the adapter and conditional terminal finish after observing the outcome) so earlier completed rows and the in-flight attempt survive an abrupt worker crash (`SIGKILL`). See `docs/architecture/provider-gateway.md` for the full persistence and replay contract:

- Query `status = 'failed' AND failure_kind = 'outcome_unknown'` to find attempts whose upstream outcome could not be recorded (`error_code = 'worker_lease_lost'` after lease recovery or `error_code = 'provider_ledger_finish_failed'` after a durable finish write failure; closed with non-finite unknown `estimated_cost` — `NaN` on PostgreSQL — rather than `0.0`), and `status = 'failed' AND failure_kind = 'not_dispatched'` for ambiguous pre-dispatch start-commit errors (`error_code = 'provider_ledger_start_failed'`, keeping `estimated_cost = 0.0`).
- A process kill can happen between the durable `running` start commit and upstream provider dispatch, so `failure_kind = 'outcome_unknown'` does not prove upstream acceptance or billing; provider receipts or invoices are needed to establish billable usage in that window.
- Customer quota semantics stay separate: quota is charged only by workflow finalization on success, while crashed or ledger-failed jobs release their reservation.
- Historical calls lost before durable worker ledger commits were enabled cannot be reconstructed from this ledger.

## Structured-output ownership

PydanticAI owns structured-output generation inside the executor:

- `output_type` / typed output binding;
- output validators;
- validation retry/reflection;
- native/tool/prompted structured-output mode selection where supported.

In MVP-A the typed binding is `TextOutput`: PydanticAI hands the raw model text to the platform's own
parser and validator (tolerant of a raw newline inside a JSON string, with a retry message that names
the offending field and rule) and receives the normalized object. `PromptedOutput` is not used,
because PydanticAI's own JSON parsing rejects a raw newline or a reply without the JSON wrapper
before any output validator runs, so the platform's validation and retry message would never be
reached. The schema reaches the model through the gateway's schema guidance message.

LiteLLM does not independently enforce a second JSON schema for the same action. If PydanticAI chooses a provider-native schema transport, the gateway may pass that through to LiteLLM, but AnytoolAI must not configure a conflicting LiteLLM `response_format` separately.

AnytoolAI still owns final validation because artifacts, user-safe errors, and action contracts are platform behavior. The final validator persists raw provider output for debugging and normalized output for downstream steps.

### Unfilled placeholders in composed text

The cross-validators of `compose_persuasive_text` (A06) and `compose_reply` (A07) reject a
fill-in-the-blank slot in square brackets (`[Your Name]`, `[Contact Information]`, `[Ваше имя]`) in
`text` and, for A07, in `call_to_action`. The reason (`text_contains_unfilled_placeholder:<slot>`)
goes to PydanticAI as a validation retry; after the last validation attempt the action fails, as it
does for length and markup violations. The check is a two-part contract, so its boundary is known
up front:

1. What is read: the text the reader sees in the requested format. `html` is reduced to its visible
   text, `markdown` is rendered first, `plain_text` is read literally. Formatting inside the brackets
   disappears (`[**Your Name**]`, `[<b>Your Name</b>]` read as `[Your Name]`), a line break or block
   boundary is whitespace (`[Your<br>Name]`), and invisible format characters such as a zero-width
   space are dropped. A genuine Markdown link
   loses its brackets. An undefined reference or a definition without a destination stays literal
   and is checked. Code (`<code>`, `<pre>`, Markdown code spans and blocks) is not read, and visible
   code breaks a label. Hidden content (`<template>`, `<script>`, `<style>`, ...) is not read and
   breaks nothing: `[Your<template><code>x</code></template> Name]` reads as `[Your Name]`.
2. What is a slot: a bracketed label made only of slot words and blank or separator characters
   (whitespace, `/ , & . : - _ …`), with at least one word that names a field. Slot words are a
   closed English and Russian vocabulary of field words (`name`, `price`, `deadline`, `имя`, `срок`,
   ...) and fillers (`your`, `client`, `full`, `here`, `insert`, `ваш`, `укажите`, ...), so
   `[Price:]`, `[Your Name: ____]` and `[YOUR_NAME]` are slots. Any other character means a filled
   value or prose: a word outside the vocabulary (`[Price is fixed]`, `[Client update]`,
   `[Project brief]`, `[sic]`, `[FYI]`) or a digit or sign (`[Price: $100]`, `[Rate: 5%]`).

So a slot is missed only when its label holds a word or character outside the contract
(`[Your Awesome Name]`, `[Price: TBD]`), and prose is rejected only when it is made of slot words and
separators alone (`[Project Price]` as a heading), which the contract defines as a slot. Only ASCII
square brackets are read. A slot is rejected even when the action input carries it: a
`[Client Name]` in the brief is still unfilled in the reply.

Curly and angle brackets and `%NAME%` are not checked by default because they are legitimate in code
and HTML; a product opts in through A06 `constraints.forbidden_patterns`. This check backs up the
prompt rule against placeholders and does not replace it.

## In-process SDK decision

MVP-A uses LiteLLM SDK in-process.

Benefits:

- fewer deployable services;
- simple local development;
- provider abstraction without introducing a gateway server;
- easier MVP harness and quick-check path.

Constraints:

- ProviderGateway owns physical attempt accounting;
- LiteLLM SDK calls use `num_retries=0` in MVP mode;
- any SDK callback behavior is treated as auxiliary telemetry, not as the source of truth;
- shared clients/model adapters are cached and closed through application lifecycle hooks.

Scale path:

- LiteLLM Proxy may replace the in-process SDK later if centralized keys, distributed rate limits, proxy-level budgets, or cross-service gateway logs become necessary.
- The AnytoolAI `ProviderGateway` interface must make that replacement local to the provider layer.

## Model string coupling

LiteLLM-format model strings are allowed only in provider policy/model registry files, except for a
server-validated Atom Lab model stored in that run's immutable snapshot.

Allowed:

```yaml
provider_policy_ref: structured_fast_v1
```

```yaml
id: structured_fast_v1
gateway_backend: litellm_sdk
model_ref: fast_structured_primary
gateway_model: anthropic/claude-sonnet-4-20250514
```

Not allowed in product/action configs:

```yaml
gateway_model: anthropic/claude-sonnet-4-20250514
```

Product configs reference `provider_policy_ref`. If LiteLLM is replaced later, only provider policy/model registry entries should need migration.

The Atom Lab exception is internal-only and run-local: the worker verifies the saved definition
bundle against the registry, then the provider adapter invokes the exact selected, adapter-addressable
model. It does not mutate the shared Router, substitute an alias, enable fallback, or silently drop
model/reasoning parameters. Ordinary jobs cannot supply this override.

When an Atom Lab A04 or A06 run requests language validation, admission records a hash of the
contextual review prompt and schema. If the generated response needs adjudication, the worker
checks those definitions and uses the run's selected model and reasoning effort. The review
consumes one physical call from the saved action budget. The ledger records its purpose separately
from generation, and a failed or unavailable review prevents publication.

## Client lifecycle

Do not create clients, providers, models, or agents inside every `agent.run`.

Cache by stable configuration keys:

```text
provider_policy_ref
model_ref
output_schema_version
action_config_id
```

Never cache run-specific data in model/agent objects:

```text
scenario_session_id
job_id
action_run_id
guest_id
user input
artifact IDs
```

Run-specific data travels through execution context/dependencies.

## Telemetry

There are three different logging surfaces:

1. AnytoolAI domain logging: `event_log`, `action_runs`, `provider_calls`, `artifacts`.
2. LiteLLM SDK telemetry/callbacks: provider-facing operational metadata.
3. PydanticAI instrumentation: structured action trace/debug data.

MVP-A production default:

```text
AnytoolAI domain logging: on
LiteLLM SDK callback telemetry: optional helper, not source of truth
PydanticAI external tracing/Logfire: off unless explicitly enabled for dev/evals
```

Avoid double telemetry in production. Correlation identifiers must be passed through the stack:

```text
scenario_session_id
job_id
action_run_id
workflow_id
step_id
provider_policy_ref
physical_call_index
pydantic_run_id
litellm_response_id
```

## Dependencies and pinning

Use slim dependency surfaces and pin hot-path libraries.

MVP-A dependency intent:

```text
pydantic-ai-slim with only required extras
litellm==1.105.1 (exact pin)
pydantic 2.x pinned by the backend lockfile
```

LiteLLM is pinned exactly because each release changes its model registry and parameter handling:
an upgrade is its own ticket, never a side effect of `uv lock --upgrade`. Its wire behaviour is
locked by the `test_litellm_wire_*` tests in `platform-core/tests/unit/test_litellm_adapter.py`,
which run the real SDK against a mocked HTTP transport and assert the request body: the reasoning
effort and temperature per model, and one HTTP attempt per adapter call.

LiteLLM 1.105.1 (ANY-659) brings `boto3`/`botocore`, the HTTP/2 stack (`h2`, `hpack`,
`hyperframe`) and `pydantic-settings` as transitive dependencies; no AnyToolAI code uses them.
Its registry now lists `gpt-6-luna` and `gpt-6.1-sol`, but `allowed_openai_params:
[reasoning_effort]` stays in the adapter and `litellm_router.yaml` as the guard for the next model
the registry does not list yet.

PydanticAI is not a LiteLLM dependency and was not upgraded with it (ANY-659). ANY-680 raised it
to 2.58.0 (lower bound `>=2.53.0`) because every `pydantic-ai-slim` version below 2.53.0 has an open
security advisory (web chat UI, `web_fetch`, SSRF, remote content, concurrency-limited models, OTel
events), and to align the previously mixed 2.2/2.9/2.40 locks. None of those paths is used: our code
runs a `FunctionModel` that calls ProviderGateway, so it never sees LiteLLM or PydanticAI's HTTP
clients. The same change moves the transitive `httpx2`/`httpcore2` to 2.15.1. Validation retries are
covered by the `platform-actions` tests in `test_pydanticai_runner.py` (schema mismatch, malformed
JSON and cross-validator retries) and
`test_structured_llm_executor_shares_physical_call_budget_across_validation_retries`;
`atoms-proof` is the deterministic fake-provider smoke of structured results and workflows and does
not retry.

Rules:

- use `uv add`, not manual lockfile edits;
- avoid the full PydanticAI meta-package unless a required provider path proves it necessary;
- keep PydanticAI and LiteLLM imports behind the gateway/executor boundary;
- dependency upgrades must include structured-output and provider-call accounting smoke tests.

## Import boundary

Allowed imports:

```text
packages/backend/platform-core/**/providers/**
  may import litellm
  may import provider SDKs: openai, anthropic, google.genai, @google/genai, cohere, mistralai

packages/backend/platform-actions/**/structured_llm/**
  may import pydantic_ai

packages/backend/platform-actions/**/structured_llm_executor/**
  may import pydantic_ai
```

Forbidden everywhere else unless this document and the architecture validator are updated in the same PR:

```text
pydantic_ai
litellm
openai
anthropic
google.genai
@google/genai
cohere
mistralai
```

Extensions and product bundles must use platform contracts only.

## Atom Lab model catalog refresh

Catalog refresh is metadata I/O, not an LLM action or generation call. The existing worker loop
services one durable PostgreSQL refresh request before taking each workflow job. It reads account
model IDs from OpenAI and the LiteLLM metadata JSON through the provider boundary, then publishes a
fully validated last-good snapshot. It creates no scenario/job/action/provider-call rows, performs
no paid probes, and never exposes `OPENAI_API_KEY` to platform-api or the browser.
Credential-free workers do not install the refresh hook, so local/default deployments do not create
a perpetual failed-refresh loop. Configured workers use a read-only due check on ordinary polls and
enter the locking claim path only for an initial, requested, expired-lease, or TTL-due refresh.
Both response bodies and fetch deadlines are bounded. Deployment validation requires the durable
lease to outlive both upstream fetch deadlines, and the refresh service also applies a
lease-relative overall deadline before it can publish a fenced snapshot. PostgreSQL time owns lease
expiry at claim and publication; the deadline reserves both a relative ten-percent margin and at
least one second for catalog construction and the fenced publish transaction.

## Acceptance tests to add with implementation

Before the LLM runtime slice is considered complete:

- retry accounting: one validation retry plus one transport retry does not exceed `max_physical_provider_calls_per_action`;
- hidden retry guard: LiteLLM SDK is called with `num_retries=0` in MVP mode;
- provider-call granularity: every ProviderGateway physical attempt creates one `provider_calls` row;
- structured-output ownership: PydanticAI owns validation retry and AnytoolAI final-validates artifacts;
- import boundary: forbidden LLM/provider imports fail architecture validation outside allowed modules;
- client lifecycle: repeated action runs reuse cached clients/model adapters;
- telemetry duplication: production config enables only one external infra telemetry path.
