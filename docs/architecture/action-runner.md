# Action Runner

`ActionRunner` is the platform-core orchestration layer for one runnable action execution.

## Responsibility split

Runtime path:

```text
ActionRunner
  -> resolve action config / prompt / provider policy / schemas from ConfigRegistry
  -> validate input payload against action definition input schema
  -> create platform.action_runs row and emit action.started
  -> call executor selected by action definition executor id
  -> update platform.action_runs to succeeded or failed
  -> return ActionResult
```

`ActionRunner` owns:

- action config resolution by `action_type` + `action_config_id`
- input validation
- action-run lifecycle persistence
- action lifecycle events
- linking output artifacts back to `action_run`
- propagation of execution context dimensions through runtime calls

`ActionRunner` does not own:

- direct provider/model calls
- PydanticAI agent construction
- structured-output validation retries
- provider-call ledger persistence
- artifact persistence as a hidden side effect outside the structured-output path

## Boundaries

- `StructuredLlmActionExecutor` is the only allowed PydanticAI boundary.
- `ProviderGateway` is the only allowed physical provider-call boundary.
- Cached executor/provider objects may use only stable config keys, never run-specific ids.
- Run-specific ids and identity dimensions travel through `ExecutionContext`, action-run metadata,
  provider requests, artifacts, and events.

## First runnable atoms

The first generic runnable atoms are:

- `text.extract_structured_fields`
- `text.detect_issues_by_taxonomy`

For these atoms the repo now includes:

- action definitions in `configs/kernel/action_definitions/`
- kernel demo action configs in `configs/kernel/products/kernel_demo/action_configs.yaml`
- prompt refs in `configs/kernel/products/kernel_demo/prompts.yaml`
- concrete kernel schemas in `configs/kernel/schemas/`
- deterministic fake-provider fixtures in `tests/fixtures/provider/fake_provider_outputs/`

## Persistence and correlation

`ActionRunner` writes or links:

- `platform.action_runs`
- `platform.artifacts` through the structured-output finalizer path
- `platform.event_log` action lifecycle rows

When an executor or input-validation error is raised and the exception escapes the caller's
`transaction_boundary()`, `ActionRunner` still preserves durable action state through the shared
rollback-recovery contract. It first replays the final `platform.action_runs` row snapshot in a
row-recovery phase, then participates in workflow-owned ordered event backfill. The original
exception is still re-raised to the caller. If the caller catches the exception inside the active
transaction boundary, the normal in-transaction failed update/event path is committed instead.

Action event recovery is no longer treated as an isolated `action.failed` replay. For a recovered
action run, the durable event set must stay aligned with the recovered child runtime state:

- `action.started` comes from `action_runs.started_at`
- provider request events are backfilled from recovered `provider_calls`
- `artifact.created` is backfilled from recovered artifacts linked to the action run
- `action.succeeded` or `action.failed` comes from `action_runs.completed_at`

Missing events are emitted only when that specific durable event is absent. Existing action,
provider, or artifact events are not duplicated just because the recovery callback runs again.

Each `ActionRunner.run()` invocation clears any prior session-scoped cancellation and step
action-run markers before validating inputs so a caught `asyncio.CancelledError` from an earlier
action cannot leak into a subsequent action run on the same session, and records the active
`action_run_id` on the session as soon as `ActionRunService.start()` succeeds so workflow step
recovery retains `last_action_run_id` and `workflow.step_failed` correlation even if a later
database fault aborts or disconnects the workflow session. On all terminal paths (`failed`,
`cancelled`, and `succeeded`), `ActionRunner` registers rollback recovery before issuing fallible
terminal DB updates or terminal event writes, and if `ActionRunService.mark_failed()` or
`ActionRunService.mark_succeeded()` fails on a still-usable transaction (or `ActionRunService.start()`
fails while emitting `action.started`), it attempts an idempotent in-session event repair when the
row already holds the expected terminal status and otherwise marks the caller transaction
rollback-only so a caller that catches the error or cancellation inside `transaction_boundary()`
cannot commit a still-`running` action row or a missing action lifecycle event.

Canonical artifact linkage is also runner-owned: `output_artifact_id` may reference only an
existing `structured_output` artifact for the same `action_run`. Arbitrary executor metadata values
and raw debug artifacts must not become the canonical output pointer. Similarly, when hard-crash
job recovery (`SIGKILL` / `worker_lease_lost`) reconstructs rolled-back `action_runs` rows from
surviving durable `provider_calls` dimensions so every provider call remains joinable to an action
(`PROOF012`), reconstructed rows preserve `output_artifact_id = None` and never invent a missing
artifact. Late rollback-recovery callbacks (failure, success, skipped action, artifact, and
caller-mode provider-call row recovery) serialize on the owning `platform.jobs` row lock when
present and preserve any already-terminal `platform.jobs` or `platform.action_runs` row so a stale
worker resuming after lease recovery can never overwrite the winning `worker_lease_lost` history or
inject stale artifacts/actions into a terminal job.

Provider-attempt correlation remains gateway-owned through:

- `platform.provider_calls`
- `provider.request_started`
- `provider.request_succeeded`
- `provider.request_failed`

The required execution context for action runs includes:

- `tenant_id`
- `region`
- `product_id`
- `frontend_id`
- `scenario_session_id`
- `job_id`
- `workflow_id`
- `workflow_version`
- `step_id`
- `guest_id` / `user_id` where applicable
