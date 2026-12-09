# Provider Gateway

All provider/model calls go through `ProviderGateway`.

The runtime boundary remains:

```text
Structured LLM Action
        ->
ProviderGateway
        ->
Resolve ProviderPolicy
        ->
Emit provider.request_started
        ->
Create provider_calls row
        ->
LiteLLM / fake adapter
        ->
Normalize response
        ->
Update provider_calls row
        ->
Emit terminal provider event
```

`ProviderGateway` is not replaced by LiteLLM or PydanticAI. It owns:

- provider-policy resolution
- runtime dimensions
- provider-call persistence
- provider event emission
- safe platform errors
- hard physical-call limits
- deterministic fake-provider behavior

## Boundaries

Runtime code must use:

```text
action/runtime code -> ProviderGateway -> provider adapter protocol -> concrete adapter
```

Direct `litellm` imports are allowed only inside provider adapters. Direct `pydantic_ai` imports are
allowed only inside the structured LLM execution layer under
`packages/backend/platform-actions/**/structured_llm*`.

Actions, workflows, products, scenarios, and executors must not call LiteLLM directly.

## Runtime DTOs

`ProviderRequest`

- carries runtime dimensions through `action_run_id`
- carries `provider_policy_ref`, `workflow_version`, prompt/messages, response schema, and safe
  metadata
- may carry a trusted run-local policy snapshot plus explicit model addressing/reasoning effort;
  this path is constructed only from a validated Atom Lab snapshot, never from ordinary clients

`ResolvedProviderRequest`

- is the adapter-facing request after policy resolution
- carries resolved provider/model settings plus ADR-0007 attempt fields:
  `semantic_attempt_index`, `transport_attempt_index`, `physical_call_index`
- carries nested `retry_policy`

`ProviderResponse`

- carries normalized provider/model/output
- carries usage, latency, estimated cost, safe failure data, `http_status`,
  `pydantic_run_id`, and `litellm_response_id` when available

## Retry Ownership

Provider policy is the only owner of retry intent.

The runtime contract is:

```text
retry_policy.transport.owner
retry_policy.transport.max_attempts
retry_policy.transport.litellm_num_retries_per_attempt

retry_policy.validation.owner
retry_policy.validation.max_attempts

retry_policy.hard_limits.max_physical_provider_calls_per_action
```

Ownership is split deliberately:

- `ProviderGateway` owns transport retries around LiteLLM SDK calls inside one semantic
  validation attempt.
- PydanticAI owns structured-output validation retries.
- `ProviderGateway` enforces the hard cap on total physical provider calls for one action run.

Legacy flat fields such as `max_retries` are not part of the contract anymore.

## Provider-Call Lifecycle

Provider-call persistence is gateway-owned. On PostgreSQL workers, `ProviderGateway` commits each
attempt through `DurableProviderCallLedger` using two short, independent `transaction_boundary()`
scopes backed by a small dedicated engine pool (`pool_size=2, max_overflow=0`, disposed on worker
shutdown so ledger commits cannot deadlock or starve the workflow ORM pool):

1. resolve `ProviderPolicy`
2. emit `provider.request_started` on the workflow session before inserting the durable row, so a
   start-event failure never creates or strands a `running` row
3. commit one `platform.provider_calls` row (`status=running`) on an independent connection and
   release that connection before invoking the adapter
4. invoke exactly one physical adapter call
5. conditionally commit the terminal outcome (`WHERE id = :id AND status = 'running'`) on an
   independent connection before returning, retrying a transport failure, or raising
6. emit the terminal provider event with deterministic correlation columns/properties on the
   workflow session

SQLite single-writer fixtures and direct callers with an injected `ProviderCallRepository` retain
caller-transactional persistence on the caller's session.

Invariant:

```text
one provider_calls row == one physical ProviderGateway attempt
```

The gateway must not:

- collapse multiple transport attempts into one row
- create synthetic rows from LiteLLM callbacks
- create synthetic rows for validation retries

## Persistence Contract

`platform.provider_calls` rows persist both success and failure paths.

### Durable PostgreSQL Worker Mode

Because PostgreSQL workers execute workflows inside a long-lived workflow transaction while
`DurableProviderCallLedger` commits attempt start and terminal state independently:

- Earlier completed attempts in a multi-step workflow and the in-flight `running` attempt survive
  an abrupt worker kill (`SIGKILL`) and PostgreSQL connection rollback.
- Durable mode does not register the `provider_rows` row-snapshot overwrite callback on the
  workflow session; it keeps only the `provider_events` rollback callback, which replays missing
  events from the committed `platform.provider_calls` row by ID.
- A conditional finish (`WHERE id = :id AND status = 'running'`) handles zero updated rows by
  reading back the stored row: an identical terminal outcome is idempotent, while a missing or
  conflicting terminal state raises without overwriting or redispatching.
- On an ambiguous finish commit error, the durable writer reads back the row on a fresh connection
  by ID; if the intended terminal outcome is already committed (treating two `NaN` unknown-cost
  sentinels as equivalent), the gateway treats the write as committed and continues normal outcome
  handling (returning the original response on success, or normal failure handling on error) without
  raising a ledger error or redispatching.
- Independent ledger-write failures raise `ProviderCallLedgerError` (`provider_ledger_start_failed`
  or `provider_ledger_finish_failed`), kept outside adapter exception classification and bypassing
  transport retry, policy fallback, and workflow step retry. The ledger error is also recorded on
  the workflow session and marks any active caller transaction rollback-only so a broken DB
  connection raising a `SQLAlchemyError` during unwinding, a propagating `asyncio.CancelledError`,
  or a caller that catches `ProviderCallLedgerError` inside `transaction_boundary()` cannot mask the
  ledger failure identity or commit an orphaned `provider.request_started` event. Post-finish
  terminal-event emission failures similarly raise `ProviderCallEventError`
  (`provider_event_emit_failed`), recorded on the workflow session and bypassing transport retry,
  policy fallback, and workflow step retry so a bookkeeping failure never overwrites a committed
  durable outcome or triggers an extra provider dispatch. Terminal-event emission failures in
  durable mode apply the same idempotent in-session repair-or-rollback-only guard as
  caller-transactional mode (resolving the caller session either from `session=` or from the
  configured `event_emitter` repository) so a direct durable caller that catches
  `ProviderCallEventError` or `asyncio.CancelledError` inside `transaction_boundary()` cannot
  commit `provider.request_started` without its matching terminal event (during cooperative
  cancellation,
  cancellation intent is recorded on the workflow session before fallible SQL cleanup so a ledger,
  repository, or terminal-event DB failure — including an aborted workflow transaction or lost
  PostgreSQL connection — never masks `asyncio.CancelledError` through rollback and fresh-session
  handler recovery, while preserving any recorded ledger finish error and never overriding an
  already-committed terminal decision). When any job commits
  terminal state (normal success, failure, or cancellation, as well as rollback recovery for
  success, failure, or cancellation), any remaining still-`running` rows for that job are closed (on
  failure/cancellation) and all missing started/terminal provider events for the job's provider
  calls are replayed atomically in the same transaction as job terminalization and reservation
  finalization, where applicable (consumption on successful canonical publication; release without
  debit on failure, cancellation, or lease loss; preserving any already-terminal idempotent
  decision):
  - `failure_kind = 'not_dispatched'`, `error_code = 'provider_ledger_start_failed'` (preserving
    `estimated_cost = 0.0`) when an ambiguous start commit occurred before dispatch was prevented;
  - `failure_kind = 'outcome_unknown'`, `error_code = 'provider_ledger_finish_failed'` (recording
    unknown non-finite `estimated_cost` — `NaN` on PostgreSQL — so interrupted attempts are never
    treated as confirmed zero cost) when the post-dispatch finish write failed to commit (including
    during cancellation recovery, while preserving canceled job/quota semantics);
  - `failure_kind = 'outcome_unknown'` (also recording unknown non-finite `estimated_cost`) with the
    job's failure `error_code` (or `'workflow_execution_cancelled'` during cancellation) for any
    other still-`running` row of the job.
- On worker lease recovery (`worker_lease_lost`) and any terminalization/recovery path
  (`close_and_reconcile_job_provider_calls()`), under the job row lock in the same transaction as
  job failure/cancellation, scenario failure, and reservation release (where applicable):
  1. only that job's still-`running` ledger rows are closed to `status = 'failed'`,
     `failure_kind = 'outcome_unknown'`, `error_code = 'worker_lease_lost'` (or the applicable
     failure/cancellation code) with unknown non-finite `estimated_cost`, preserving all earlier
     completed rows byte-for-byte;
  2. any rolled-back `platform.action_runs` rows (and missing `atom_lab_runs.action_run_id` links
     where applicable) and `jobs.metadata.workflow_state.steps` entries are idempotently
     reconstructed and terminalized from durable `provider_calls` dimensions without overwriting
     existing terminal rows or inventing missing `output_artifact_id` values (`output_artifact_id`
     stays `None`);
  3. missing `workflow.started`, `workflow.step_*`, `action.*`, and `provider.request_*` events
     are replayed in causal monotonic order strictly before the terminal `workflow.failed` /
     `workflow.canceled` event, keeping every `provider_calls.action_run_id` joinable to
     `platform.action_runs` (`PROOF012`) and every replayed event correlated (`PROOF014`/`PROOF015`).
- To prevent a stale worker's independent durable start from racing with lease recovery or any other
  terminalization, both `DurableProviderCallLedger.create()` and `close_job_provider_calls()`
  (invoked inside `close_and_reconcile_job_provider_calls()`) acquire a domain-separated per-job
  transaction-scoped advisory lock (`pg_advisory_xact_lock`, independent of `platform.jobs` row
  locks so live workflow transactions never self-deadlock). Under that lock, `create()` requires an
  existing committed `platform.jobs` row with `status = 'running'` and rejects missing, uncommitted,
  or non-`running` jobs before inserting or dispatching; any in-flight start that acquired the lock
  first commits before terminalization's close `UPDATE` runs, so no `running` row can be stranded
  after a terminal job commit.

Querying ambiguous or interrupted attempts:

```sql
SELECT *
FROM platform.provider_calls
WHERE status = 'failed'
  AND failure_kind = 'outcome_unknown';
```

Filter additionally by `error_code = 'worker_lease_lost'` for crashed workers or
`error_code = 'provider_ledger_finish_failed'` for durable finish-write failures. Query
`status = 'failed' AND failure_kind = 'not_dispatched'` for ambiguous pre-dispatch start-commit
failures where dispatch never began.

Important boundaries:

- A hard process kill can occur in the window between the durable `running` start commit and
  upstream provider dispatch, or while waiting for the upstream response. A row closed with
  `failure_kind = 'outcome_unknown'` records only that the worker did not record a terminal
  outcome — it does not prove whether the provider accepted, billed, or rejected the request.
  Provider receipts or invoices are required to establish billable usage for rows in that window.
- Customer quota semantics remain separate: user/guest quota is charged only through workflow
  finalization on success; crashed or ledger-failed jobs release their reservation.
- Historical calls lost before durable worker ledger commits were enabled cannot be reconstructed
  from `platform.provider_calls`.

### Caller-Transactional Mode

For SQLite fixtures and direct callers using a session-bound `ProviderCallRepository`, if a later
action-layer exception escapes the caller's `transaction_boundary()` and rolls back the main unit
of work, `ProviderGateway` still preserves each already-executed physical attempt by replaying the
final `platform.provider_calls` row snapshot in the shared row-recovery phase (`provider_rows`),
followed by event backfill (`provider_events`).

In caller-transactional mode, start-row creation, terminal-row update, and terminal-event emission
faults follow a single fail-closed contract across start, success, failure, and cancellation paths
(without retrying the provider or invoking policy fallback solely for those row or terminal-event
write errors, while keeping genuine upstream errors eligible for configured transport retries and
fallback; a recoverable pre-insert `provider.request_started` emission failure before the row is
inserted or any adapter is dispatched can still follow the existing fallback policy):

- **Start-row persistence failure (`repository.create()`):** wraps the fault in
  `ProviderCallLedgerError` (`provider_ledger_start_failed`), records it on the caller session,
  marks the caller transaction rollback-only (so any already-flushed `provider.request_started`
  event cannot commit as an orphan), and re-raises without dispatching the provider or falling back.
- **Terminal-row update failure (`repository.update()` on success, failure, or cancellation):**
  retains the observed terminal snapshot (`succeeded`, `failed`, `timed_out`, or canceled) in the
  registered rollback-recovery state, wraps the fault in `ProviderCallLedgerError`
  (`provider_ledger_finish_failed`), records it on the caller session, and marks the caller
  transaction rollback-only before raising `ProviderCallLedgerError` (or re-raising
  `asyncio.CancelledError` chained from `ProviderCallLedgerError` during cancellation).
- **Terminal-event emission failure (`provider.request_succeeded` or `provider.request_failed` on
  success, failure, or cancellation):** attempts an idempotent repair of the missing terminal event
  on the still-usable caller session from the updated terminal row before raising
  `ProviderCallEventError` (`provider_event_emit_failed`) or re-raising `asyncio.CancelledError`.
  If repair cannot complete, the gateway marks the caller transaction rollback-only with
  `ProviderCallEventError`.

In all rollback-only cases, an escaped exception or cancellation rolls back and runs registered
rollback recovery unchanged, whereas a caller that catches `ProviderCallLedgerError`,
`ProviderCallEventError`, or `asyncio.CancelledError` inside a still-usable transaction (such as
after a SQLite statement-level `RAISE(ABORT)`) fails closed before `COMMIT`
(`ProviderCallLedgerError` or `ProviderCallEventError`): `transaction_boundary()` and
`session.begin()` roll back automatically on exit, whereas callers invoking raw `Session.commit()`
must explicitly roll back or close the session instead of committing an orphaned start event, a
still-`running` row, or an incomplete row/event pair. This keeps the ledger and normal-commit
event-completeness contracts intact without swallowing the original exception or cancellation.

Escaped rollback recovery and lease recovery both enforce an event-completeness contract. Every
persisted `platform.provider_calls` row with `status=failed` or `status=timed_out` must have a
matching `provider.request_failed` event, and every succeeded row must have its matching
`provider.request_succeeded` event. Row existence alone is not treated as proof that the matching
provider event already exists.

Key ledger fields:

- `workflow_version`
- `provider_policy_ref`
- `gateway_backend`
- `gateway_model`
- `semantic_attempt_index`
- `transport_attempt_index`
- `physical_call_index`
- `failure_kind`
- `http_status`
- `total_tokens`
- `pydantic_run_id` nullable
- `litellm_response_id` nullable

Required execution dimensions gate persistence. If required dimensions such as `tenant_id` or
`region` are invalid, the gateway must not persist a provider-call row.

## Event Emission

When the shared event emitter is configured, the gateway emits:

- `provider.request_started`
- `provider.request_succeeded`
- `provider.request_failed`

The event log remains the domain source of truth. LiteLLM callbacks and PydanticAI tracing are
auxiliary only.

During escaped rollback recovery and worker lease recovery, provider events are backfilled from
committed ledger rows in start order using their original timestamps and requested gateway routing
identity (`gateway_backend` / `gateway_model`, matching live emission) when available:

- `provider.request_started` from `provider_calls.started_at`
- terminal provider events from `provider_calls.completed_at`

Replay is idempotent at the event level. If the ledger row already exists but one matching provider
event is missing, recovery emits only the missing event and does not duplicate the rest of that
provider call's history.

Provider-event correlation data is persisted both in top-level `event_log` columns and in
`event_log.properties`. It includes:

- `provider_call_id`
- `action_run_id`
- `provider_policy_ref`
- `physical_call_index`
- `semantic_attempt_index`
- `transport_attempt_index`
- `pydantic_run_id` when present
- `litellm_response_id` when present

## LiteLLM Responsibilities

LiteLLM stays inside `providers/adapters/litellm.py`.

It owns:

- provider transport
- router/deployment selection from `configs/kernel/litellm_router.yaml`
- provider response normalization inputs such as usage, model ids, and response ids
- per-attempt transport retry count through
  `retry_policy.transport.litellm_num_retries_per_attempt`
- direct adapter addressing for a validated Atom Lab model selection; direct mode calls the exact
  selected LiteLLM model string and does not resolve a static router alias or fallback

For successful LiteLLM attempts, both alias and direct addressing preserve optional prompt-cache
token counts at `metadata.response_metadata.usage.cached_tokens` (cache reads) and
`metadata.response_metadata.usage.cache_write_tokens` (cache writes) in the provider-call ledger.
Each is a non-negative integer when reported; explicit zero is retained. Missing keys, including
in historical rows, mean unknown rather than zero. Both counts describe portions of the inclusive
`input_tokens` count; they do not add to it or change the existing cost accounting. For example,
12 input tokens with 5 cached tokens and 2 cache-write tokens still count as 12 input tokens.

OpenAI Chat Completions capture the two raw counters separately from the usage consumed by
LiteLLM. Only ledger metadata is filtered: strings, booleans, floats, negative counts and null
are omitted independently. An empty capture is authoritative. Pricing receives the original
usage, including its cache-creation alias; SDK validation failures remain failures.
The pinned OpenAI SDK's internal response-type override is consumed before HTTP dispatch;
HTTP regression tests compare pricing and errors with the standard SDK for both routes.
Other providers retain validation at the normalized LiteLLM response boundary.

LiteLLM does not own:

- provider-policy resolution
- runtime persistence
- event emission
- structured-output validation
- hard physical-call limits

Model catalog discovery also stays inside the provider boundary, but it is not generation and does
not pass through the provider-call ledger. The worker performs only two bounded read operations:
OpenAI `GET /v1/models` for account-visible IDs and the LiteLLM JSON metadata snapshot. Platform
Core validates and merges those inputs with repository YAML overrides; precedence is override,
then metadata, then explicit unknown. Native JSON Schema support is not an admission requirement
because Atom Lab retains prompted output. A LiteLLM `openai`/`chat` record confirms the current
prompted text path even when the optional output-modalities field is absent. Confirmed
audio-output, realtime, image-generation, and other non-chat specializations are excluded; a
GPT-shaped account ID with incomplete metadata remains visible as `unknown` rather than being
guessed from its name.

## Atom Lab run-local settings

Ordinary jobs continue to resolve immutable registry policy and router model aliases. For an
internal Atom Lab job, the worker may attach `RunLocalActionSettings` only after it reloads and
validates the durable run snapshot. `ActionRunner`, the structured executor, and `ProviderGateway`
pass those typed settings without mutating shared registry or Router state.

The run-local policy is the admitted server-side snapshot of timeouts and retry/hard limits. The
selected model is adapter-addressed directly and fallback remains disabled, so a static alias cannot
replace it. Reasoning effort is forwarded only when explicitly present; absence does not inherit a
static `medium` value. Unsupported parameters are not silently dropped. Validation retries and
gateway transport retries reuse the same immutable settings and retain their existing ownership and
per-physical-call ledger semantics.

## PydanticAI Responsibilities

PydanticAI stays inside the structured LLM execution layer in `platform-actions`.

It owns:

- structured-output validation
- JSON Schema enforcement
- validation retry loops
- propagation of `pydantic_run_id` when available

It does not replace the gateway persistence boundary. Structured executors call `ProviderGateway`
through AnytoolAI request/response DTOs, and each actual model call still flows through
gateway-managed row creation, row update, and event emission.

## Fake Provider

The fake provider remains deterministic and does not inspect prompt text for fixture selection.

Selection order:

1. explicit `fixture_key`
2. `request.metadata["fixture_key"]`
3. `action_config_id`
4. `request.metadata["action_config_id"]`

Fixture files live in `tests/fixtures/provider/fake_provider_outputs/`.

## Config Split

Provider policy intent lives in `configs/kernel/provider_policies.yaml`.

It owns:

- provider selection
- model-group selection
- timeout policy
- retry policy
- structured-output mode

LiteLLM router config lives separately in `configs/kernel/litellm_router.yaml`.

It owns:

- deployments
- routing strategy
- credentials
- provider-specific transport settings
