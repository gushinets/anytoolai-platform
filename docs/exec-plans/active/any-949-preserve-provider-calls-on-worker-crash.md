# Execution Plan: ANY-949 Preserve provider call records after worker crashes

## Status

- State: active
- Owner: agent
- Created: 2026-11-30
- Last updated: 2026-11-30
- Review date: 2026-11-30
- Next action: await user review/commit authorization and let CI run full-check and the remaining PostgreSQL shards.
- Blocker: none.

## Goal

Ensure `platform.provider_calls` records survive hard worker crashes (`SIGKILL`) once a worker dispatches a provider request, and close interrupted running attempts explicitly during lease recovery and ledger-write failure handling without changing quota semantics or risking duplicate provider dispatches.

## Scope and decisions

- **Two short ledger transactions on PostgreSQL workers:** In `apps/platform-worker/src/anytoolai_platform_worker/composition.py`, when `engine_from_session_factory(session_factory).dialect.name == "postgresql"`, compose `ProviderGateway` with a `DurableProviderCallLedger` backed by a small dedicated engine pool (`pool_size=2, max_overflow=0, pool_pre_ping=True`, disposed via `RunWorkflowHandler.dispose()` so ledger commits never deadlock or starve the workflow ORM pool). The ledger commits the `running` row before adapter dispatch and commits the terminal outcome (`succeeded`, `failed`, `timed_out`) via conditional update (`status == running`) after outcome observation, releasing the ledger connection before waiting on the provider.
- **Caller-owned mode preserved:** Retain the existing session-bound `ProviderCallRepository` for non-PostgreSQL fixtures and direct injected-repository callers, keeping both rollback recovery phases (`provider_rows` and `provider_events`). In durable mode, skip `provider_rows` snapshot overwrite and keep only `provider_events` replay from the committed ledger row by ID.
- **Ledger infrastructure error (`ProviderCallLedgerError`):** One `PlatformError` subclass carrying `provider_call_id` with safe codes `provider_ledger_start_failed` and `provider_ledger_finish_failed`. Start-write failures prevent dispatch; finish-write failures verify via fresh readback against intended terminal data before failing and never trigger transport retry, policy fallback, or workflow step retry.
- **Explicit row closure under job lock:**
  - Lease recovery (`worker_lease_lost`) in `RunWorkflowHandler._persist_running_failure()` closes only this job's still-running `provider_calls` rows with `status=failed`, `failure_kind="outcome_unknown"`, `error_code="worker_lease_lost"`, safe message `"Worker stopped before the provider outcome was recorded."`, and `completed_at`, then replays provider events in start order inside the same transaction as job terminalization, reservation release, and scenario failure.
  - Ledger-write failures close the implicated running row by `(job_id, provider_call_id)` atomically in the transaction that commits job failure (`WorkflowJobService.mark_failed()`, `_recover_failed_workflow_row_after_rollback()`, and `_persist_running_failure()`), classifying start failures as `failure_kind="not_dispatched"` and finish failures as `failure_kind="outcome_unknown"`.
- **No schema or quota changes:** Existing `platform.provider_calls` columns and API types already support all statuses and failure kinds; user quota charging remains exclusively at workflow finalization.

## Implementation and validation

- [x] Step 1: Add PostgreSQL provider-reached `SIGKILL` regression tests (1-call paid and 2-call guest) and observe red failure on unpatched code
- [x] Step 2: Add `DurableProviderCallLedger` and conditional/closure repository methods; wire PostgreSQL workers in `composition.py` with a dedicated small ledger pool disposed on worker shutdown
- [x] Step 3: Add `ProviderCallLedgerError`, isolate ledger bookkeeping from adapter retry/fallback/step-retry, and verify ambiguous-commit readback
- [x] Step 4: Close interrupted rows during lease recovery and ledger-error job failure with event replay
- [x] Step 5: Update `docs/architecture/provider-gateway.md` and `docs/architecture/llm-runtime.md`, and run focused PostgreSQL suites plus config/architecture/docs/lint validations

## Progress log

- 2026-11-30: `runner.py doctor` passed with `.quick-check-venv/bin/python` (Python 3.12.13). Created execution plan.
- 2026-11-30: Added provider-reached `SIGKILL` PostgreSQL regression tests and verified red failure on unpatched code (`0 == 1` paid 1-call, `0 == 2` guest 2-call).
- 2026-11-30: Implemented durable ledger, `ProviderCallLedgerError`, retry/fallback/step-retry isolation, lease-recovery + ledger-error row closure, and dedicated small PostgreSQL ledger engine (`pool_size=2, max_overflow=0`, disposed via `RunWorkflowHandler.dispose()`) after catching a `pool_size=1, max_overflow=0` deadlock in `test_worker_claim_postgresql.py`.
- 2026-11-30: Verified 146/146 tests passing across `test_execution_finalization_postgresql.py`, `test_worker_claim_postgresql.py`, `test_worker_lease_recovery_postgresql.py`, `test_provider_gateway.py`, `test_workflow_runner.py`, and `test_structured_llm_executor.py`; 80/80 passing across `apps/platform-worker/tests` and `packages/backend/platform-actions/tests` (`-m postgresql`); `validate-configs`, `validate-architecture`, `validate-docs`, `generate-docs --check`, and `ruff check` on modified production files all passed. Full `full-check` and remaining unrelated `postgresql-check` shards deferred to CI per user request.
- 2026-11-30: Addressed code-review (#1) findings structurally: (1) emitted `provider.request_started` before durable row creation so start-event failures never strand a `running` row or dispatch the adapter; (2) preserved `ProviderCallLedgerError` on workflow `session.info` + exception chain and added defense-in-depth `close_and_replay_job_provider_calls()` under the job row lock across `WorkflowJobService.mark_failed()`, `_recover_failed_workflow_row_after_rollback()`, and `RunWorkflowHandler._persist_running_failure()`; (3) replayed provider events atomically in phase-40 job-failure rollback recovery (eliminating the phase-40/phase-70 crash window). Added the 3 requested regression tests.
- 2026-11-30: Addressed code-review (#2) finding: made `close_and_replay_job_provider_calls()` replay all job provider events unconditionally (removing `replay_all_job_calls`) and extended atomic phase-40 / terminalization event replay across failure, cancellation, and success rollback recovery (`replay_job_provider_events()`), with regression tests covering downstream-failure, cancellation, and success phase-40 crash windows.
- 2026-11-30: Addressed code-review (#3) finding: added `_estimated_costs_match()` in `providers/repository.py` so two `NaN` unknown-cost sentinels match during ambiguous finish-commit readback verification (while `NaN` vs finite values still mismatch), and added a PostgreSQL regression test for lost finish ack on a successful unknown-cost response.
- 2026-11-30: Addressed code-review (#4) finding: threaded session-recorded `ProviderCallLedgerError` through all cancellation recovery and persistence paths (`SequentialWorkflowRunner._run_started_job` -> `_register_cancellation_recovery` -> `_recover_canceled_workflow_row_after_rollback`, `WorkflowJobService.mark_canceled`, and `RunWorkflowHandler.handle` -> `_persist_handler_cancellation`) into `close_and_replay_job_provider_calls()`, preserving `provider_ledger_finish_failed` on the implicated row while keeping canceled job/quota semantics and `workflow_execution_cancelled` for other running rows. Added PostgreSQL regression tests covering both rollback cancellation recovery and handler cancellation fallback.
- 2026-11-30: Addressed code-review (#5) finding: serialized `DurableProviderCallLedger.create()` and `close_and_replay_job_provider_calls()` on PostgreSQL via a domain-separated per-job `pg_advisory_xact_lock` (`acquire_provider_ledger_job_xact_lock`, independent of `platform.jobs` row locks to avoid self-deadlock against the long-lived workflow transaction) and checked committed `platform.jobs.status == running` before inserting a `running` provider call row. Added PostgreSQL concurrency regressions covering both interleavings (recovery before start -> zero dispatch / zero rows; uncommitted start holding lock while sweeper blocks -> sweeper closes row on commit with zero stranded running rows) plus normal PostgreSQL worker execution.
- 2026-12-01: Addressed code-review (#6) finding: synced `docs/architecture/runtime-storage.md` with `docs/architecture/provider-gateway.md` to document both caller-transactional `ProviderCallRepository` mode and the explicit PostgreSQL worker `DurableProviderCallLedger` commit exception.
- 2026-12-01: Addressed code-review (#7) finding: synced `docs/architecture/event-taxonomy.md` (opening contract and provider-events section) and `docs/architecture/workflow-model.md` (single-transaction rollback summary) with the narrow durable PostgreSQL `DurableProviderCallLedger` exception and atomic terminalization event replay while preserving the same-transaction guarantee for caller-transactional mode, job/quota transitions, and all other runtime events.
- 2026-12-01: Addressed code-review (#8) finding: clarified reservation finalization wording in `docs/architecture/event-taxonomy.md` and `docs/architecture/provider-gateway.md` (consumption on successful canonical publication vs release without debit on failure/cancellation/lease loss, preserving already-terminal idempotent decisions) and qualified `docs/architecture/workflow-model.md` to distinguish independently committed durable ledger rows from atomic provider-event backfill inside `finalize_success` / terminalization recovery.



