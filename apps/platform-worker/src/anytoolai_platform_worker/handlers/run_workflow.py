"""DB-backed workflow job handler."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from anytoolai_platform_core.actions.executor import RunLocalActionSettings
from anytoolai_platform_core.actions.repository import ActionRunRepository
from anytoolai_platform_core.atom_lab.repository import AtomLabRunRepository
from anytoolai_platform_core.atom_lab.snapshots import (
    AtomLabSnapshotCompatibilityError,
    load_run_local_action_settings,
)
from anytoolai_platform_core.common.errors import PlatformError
from anytoolai_platform_core.common.metadata import metadata_str
from anytoolai_platform_core.common.time import utc_now
from anytoolai_platform_core.config.registry import ConfigRegistry
from anytoolai_platform_core.context.execution_context import ExecutionContext
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.providers.gateway import (
    ProviderCallLedgerError,
    ProviderGatewayExecutionError,
)
from anytoolai_platform_core.providers.gateway.recovery import (
    UNRECORDED_PROVIDER_OUTCOME_MESSAGE,
    WORKER_LEASE_LOST_PROVIDER_MESSAGE,
    extract_ledger_error,
    extract_provider_event_error,
    extract_session_cancellation,
)
from anytoolai_platform_core.quotas.finalization import SCENARIO_TERMINAL_ERROR
from anytoolai_platform_core.scenarios.correlation import (
    build_scenario_identity_metadata,
    enrich_job_metadata_with_scenario_identity,
)
from anytoolai_platform_core.scenarios.models import (
    ScenarioSessionRecord,
    ScenarioSessionStatus,
)
from anytoolai_platform_core.scenarios.repository import ScenarioSessionRepository
from anytoolai_platform_core.scenarios.runtime_scope import is_atom_lab_session
from anytoolai_platform_core.scenarios.service import ScenarioSessionService
from anytoolai_platform_core.storage.transactions import transaction_boundary
from anytoolai_platform_core.workflows.models import JobConsumptionMode, JobRecord, JobStatus
from anytoolai_platform_core.workflows.repository import JobRepository
from anytoolai_platform_core.workflows.runner import (
    SequentialWorkflowRunner,
    WorkflowJobService,
    close_and_reconcile_job_provider_calls,
    reconcile_job_provider_history,
)
from sqlalchemy.orm import Session, sessionmaker

from anytoolai_platform_worker.lease import JobLease, NullJobLease

logger = logging.getLogger(__name__)


class ScenarioInputMissingError(PlatformError):
    def __init__(self) -> None:
        super().__init__("scenario_input_missing", "Scenario input is missing.")


class ScenarioInputInvalidError(PlatformError):
    def __init__(self) -> None:
        super().__init__("scenario_input_invalid", "Scenario input must be an object.")


class JobScenarioSessionInvalidError(PlatformError):
    def __init__(self) -> None:
        super().__init__(
            "job_scenario_session_invalid",
            "Job scenario session linkage is invalid.",
        )


class JobScenarioNotRunnableError(PlatformError):
    def __init__(self) -> None:
        super().__init__(SCENARIO_TERMINAL_ERROR, "Scenario is no longer runnable.")


class AtomLabSnapshotInvalidError(PlatformError):
    def __init__(self) -> None:
        super().__init__(
            "atom_lab_snapshot_incompatible",
            "Atom Lab run snapshot is missing or incompatible with the current registry.",
        )


RunnerFactory = Callable[[Session], SequentialWorkflowRunner]


class RunWorkflowHandler:
    """Claim and execute one workflow job using caller-owned runtime composition."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        runner_factory: RunnerFactory,
        lease: JobLease | None = None,
        config_registry: ConfigRegistry | None = None,
        enabled_product_ids: frozenset[str] | None = None,
        on_dispose: Callable[[], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._runner_factory = runner_factory
        self._lease = lease if lease is not None else NullJobLease()
        self._config_registry = config_registry
        self._enabled_product_ids = enabled_product_ids
        self._on_dispose = on_dispose

    async def handle(self, job_id: str) -> JobRecord | None:
        try:
            claimed = self._claim(job_id)
        except asyncio.CancelledError:
            raise
        except (JobScenarioSessionInvalidError, JobScenarioNotRunnableError) as exc:
            self._persist_created_job_failure(job_id, exc)
            return self._get(job_id)
        if claimed is None:
            # The job is already past `created` (a prior call already claimed/ran it, or
            # it doesn't exist). If a prior run left the job succeeded but its scenario
            # un-reconciled (e.g. mark_completed failed both on the happy path and on
            # the recovery attempt below), this is the only remaining path that ever
            # revisits it -- without this, that scenario would stay `running` forever.
            self._try_reconcile_succeeded_job_scenario(job_id)
            self._sync_atom_lab_runtime_ids(job_id)
            return self._get(job_id)

        active_session: Session | None = None
        try:
            with transaction_boundary(self._session_factory) as session:
                active_session = session
                job = JobRepository(session).get(job_id)
                if job is None:
                    raise LookupError(f"job not found after claim: {job_id}")
                if job.status is not JobStatus.running:
                    return job

                scenario = self._load_scenario(session, job)
                input_payload, run_local_settings = self._resolve_execution_input_and_settings(
                    session, job, scenario
                )
                context = self._execution_context(
                    job, scenario, run_local_settings=run_local_settings
                )
                runner = self._runner_factory(session)
                await runner.run_claimed_job(job, input_payload, context)
                updated_job = JobRepository(session).get(job_id)
                if updated_job is None:
                    raise LookupError(f"job not found after execution: {job_id}")
                if run_local_settings is not None:
                    self._bind_atom_lab_terminal_runtime_ids(
                        session,
                        run_local_settings.run_id,
                        updated_job,
                    )
                if updated_job.status is JobStatus.succeeded:
                    refreshed_scenario = self._load_scenario(session, updated_job)
                    self._complete_scenario_if_still_running(
                        session, updated_job, refreshed_scenario
                    )
        except asyncio.CancelledError as exc:
            self._persist_handler_cancellation(
                job_id,
                ledger_error=extract_ledger_error(exc, session=active_session),
            )
            raise
        except Exception as exc:
            ledger_error = extract_ledger_error(exc, session=active_session)
            cancelled = extract_session_cancellation(exc, session=active_session)
            if cancelled is not None:
                self._persist_handler_cancellation(
                    job_id,
                    ledger_error=ledger_error,
                )
                raise cancelled from exc
            provider_event_error = (
                None
                if ledger_error is not None
                else extract_provider_event_error(exc, session=active_session)
            )
            self._persist_handler_failure(
                job_id,
                provider_event_error if provider_event_error is not None else exc,
                ledger_error=ledger_error,
            )
        finally:
            self._lease.release(job_id)
            self._sync_atom_lab_runtime_ids(job_id)

        return self._get(job_id)

    def terminate_orphaned_job(self, job_id: str) -> None:
        """Fail a `running` job whose lease-holder is gone (see `reconciliation.py`).

        Never raises: called from a sweep over multiple candidate jobs, and one
        failure here must not abort the rest of the pass.
        """
        try:
            self._persist_running_failure(
                job_id,
                error_code="worker_lease_lost",
                error_message_safe=("Worker holding this job's lease was lost (crash or restart)."),
            )
        except Exception:
            logger.exception(
                "run_workflow.terminate_orphaned_job_failed",
                extra={
                    "event": "run_workflow.terminate_orphaned_job_failed",
                    "fields": {"job_id": job_id},
                },
            )

    def cancel(self, job_id: str) -> JobRecord | None:
        try:
            with transaction_boundary(self._session_factory) as session:
                repository = JobRepository(session)
                emitter = EventEmitter(EventLogRepository(session))
                job = repository.get(job_id, for_update=True)
                if job is None or job.status is not JobStatus.created:
                    return job

                scenario = self._load_scenario(session, job)
                metadata = enrich_job_metadata_with_scenario_identity(job.metadata, scenario)
                return WorkflowJobService(repository, emitter).cancel_created(
                    job_id,
                    metadata=metadata,
                ) or repository.get(job_id, for_update=True)
        except JobScenarioSessionInvalidError as exc:
            # Same poison-job handling as handle()/_claim(): a job whose scenario
            # linkage is missing/mismatched can't be cancelled cleanly either, so it
            # gets terminalized as failed instead of leaking the exception to the
            # caller (Worker.cancel_job() has no try/except of its own).
            self._persist_created_job_failure(job_id, exc)
            return self._get(job_id)

    def dispose(self) -> None:
        """Release handler-owned lease and ledger pools. Call once at shutdown."""
        try:
            self._lease.dispose()
        finally:
            if self._on_dispose is not None:
                self._on_dispose()

    def _claim(self, job_id: str) -> JobRecord | None:
        # `lease_acquired` is tracked outside the transaction below so the except
        # clause can also cover failures in transaction_boundary's own commit/
        # rollback-recovery machinery, not just the body -- a failure there would
        # otherwise leak the lease forever, since it's already past the code that
        # would normally release it.
        lease_acquired = False

        def _claim_in_transaction() -> JobRecord | None:
            nonlocal lease_acquired
            with transaction_boundary(self._session_factory) as session:
                repository = JobRepository(session)
                emitter = EventEmitter(EventLogRepository(session))
                scenario_service = ScenarioSessionService(
                    ScenarioSessionRepository(session),
                    emitter,
                )
                job = repository.get(job_id)
                if job is None or job.status is not JobStatus.created:
                    return None

                # The queue may hand the same created row to multiple workers. Take
                # the same lease for disabled jobs as for normal claims, then reread
                # after acquiring it so a stale created row cannot emit twice.
                if not self._lease.acquire(job_id):
                    return None
                lease_acquired = True
                job = repository.get(job_id, for_update=True)
                if job is None or job.status is not JobStatus.created:
                    return None

                if (
                    self._enabled_product_ids is not None
                    and job.product_id not in self._enabled_product_ids
                ):
                    scenario = self._load_scenario(session, job)
                    WorkflowJobService(repository, emitter).mark_failed_from_created(
                        replace(
                            job,
                            status=JobStatus.failed,
                            metadata=enrich_job_metadata_with_scenario_identity(
                                job.metadata, scenario
                            ),
                            error_code="product_disabled",
                            error_message_safe="Product is disabled.",
                            completed_at=job.completed_at or utc_now(),
                        ),
                        error_code="product_disabled",
                    )
                    if job.consumption_mode is not JobConsumptionMode.reserved:
                        scenario_service.mark_failed(
                            scenario,
                            error_code="product_disabled",
                            context=self._execution_context(job, scenario),
                        )
                    return None

                # Held until handle()'s finally releases it after execution.
                scenario = self._load_scenario(session, job)
                if (
                    job.consumption_mode is JobConsumptionMode.reserved
                    and scenario.status is not ScenarioSessionStatus.started
                ):
                    raise JobScenarioNotRunnableError()
                metadata = enrich_job_metadata_with_scenario_identity(
                    job.metadata,
                    scenario,
                )
                claimed = WorkflowJobService(repository, emitter).claim_created(
                    job_id,
                    metadata=metadata,
                )
                if claimed is None:
                    return None
                scenario_service.mark_running(scenario)
                return claimed

        try:
            claimed = _claim_in_transaction()
            if claimed is None and lease_acquired:
                self._lease.release(job_id)
            return claimed
        except BaseException:
            if lease_acquired:
                self._lease.release(job_id)
            raise

    def _get(self, job_id: str) -> JobRecord | None:
        with transaction_boundary(self._session_factory) as session:
            return JobRepository(session).get(job_id)

    def _load_scenario(self, session: Session, job: JobRecord) -> ScenarioSessionRecord:
        if not isinstance(job.scenario_session_id, str) or not job.scenario_session_id:
            raise JobScenarioSessionInvalidError()
        scenario = ScenarioSessionRepository(session).get(
            job.scenario_session_id,
            tenant_id=job.tenant_id,
            region=job.region,
            product_id=job.product_id,
            frontend_id=job.frontend_id,
        )
        if scenario is None:
            raise JobScenarioSessionInvalidError()
        return scenario

    def _scenario_input(self, scenario: ScenarioSessionRecord) -> dict[str, Any]:
        if "input" not in scenario.metadata:
            raise ScenarioInputMissingError()
        input_payload = scenario.metadata["input"]
        if not isinstance(input_payload, Mapping):
            raise ScenarioInputInvalidError()
        return dict(input_payload)

    def _resolve_execution_input_and_settings(
        self,
        session: Session,
        job: JobRecord,
        scenario: ScenarioSessionRecord,
    ) -> tuple[dict[str, Any], RunLocalActionSettings | None]:
        scenario_input = self._scenario_input(scenario)
        if not is_atom_lab_session(scenario):
            return scenario_input, None
        if self._config_registry is None:
            raise AtomLabSnapshotInvalidError()
        record = AtomLabRunRepository(session).get_by_scenario_session_id(scenario.id)
        if (
            record is None
            or record.job_id != job.id
            or record.workflow_id != job.workflow_id
            or record.workflow_version != job.workflow_version
            or record.input_payload != scenario_input
        ):
            raise AtomLabSnapshotInvalidError()
        try:
            settings = load_run_local_action_settings(self._config_registry, record)
        except AtomLabSnapshotCompatibilityError as exc:
            raise AtomLabSnapshotInvalidError() from exc
        return dict(record.input_payload), settings

    def _bind_atom_lab_terminal_runtime_ids(
        self,
        session: Session,
        run_id: str,
        job: JobRecord,
    ) -> None:
        record = AtomLabRunRepository(session).get(run_id)
        if record is None:
            raise AtomLabSnapshotInvalidError()
        action_runs = ActionRunRepository(session).list_for_job_step(job.id, record.step_id)
        action_run = action_runs[-1] if action_runs else None
        if action_run is not None or job.result_artifact_id is not None:
            AtomLabRunRepository(session).bind_runtime_ids(
                run_id,
                action_run_id=None if action_run is None else action_run.id,
                artifact_id=job.result_artifact_id,
            )

    def _sync_atom_lab_runtime_ids(self, job_id: str) -> None:
        try:
            with transaction_boundary(self._session_factory) as session:
                repository = AtomLabRunRepository(session)
                record = repository.get_by_job_id(job_id)
                if record is None:
                    return
                action_runs = ActionRunRepository(session).list_for_job_step(job_id, record.step_id)
                action_run = action_runs[-1] if action_runs else None
                job = JobRepository(session).get(job_id)
                artifact_id = (
                    job.result_artifact_id
                    if job is not None and job.result_artifact_id is not None
                    else None
                    if action_run is None
                    else action_run.output_artifact_id
                )
                if action_run is not None or artifact_id is not None:
                    repository.bind_runtime_ids(
                        record.id,
                        action_run_id=None if action_run is None else action_run.id,
                        artifact_id=artifact_id,
                    )
        except Exception:
            logger.exception(
                "run_workflow.atom_lab_runtime_id_sync_failed",
                extra={
                    "event": "run_workflow.atom_lab_runtime_id_sync_failed",
                    "fields": {"job_id": job_id},
                },
            )

    def _execution_context(
        self,
        job: JobRecord,
        scenario: ScenarioSessionRecord,
        *,
        run_local_settings: RunLocalActionSettings | None = None,
    ) -> ExecutionContext:
        identity = build_scenario_identity_metadata(scenario)
        return ExecutionContext(
            tenant_id=job.tenant_id,
            region=job.region,
            product_id=job.product_id,
            frontend_id=job.frontend_id,
            scenario_session_id=scenario.id,
            job_id=job.id,
            workflow_id=job.workflow_id,
            workflow_version=job.workflow_version,
            guest_id=identity["guest_id"],
            user_id=identity["user_id"],
            scenario_chain_id=identity["scenario_chain_id"],
            handoff_id=metadata_str(job.metadata, "handoff_id"),
            acquisition_source=metadata_str(job.metadata, "acquisition_source"),
            run_local_action_settings=run_local_settings,
        )

    def _persist_handler_failure(
        self,
        job_id: str,
        exc: Exception,
        *,
        ledger_error: ProviderCallLedgerError | None = None,
    ) -> None:
        effective_ledger_error = ledger_error or extract_ledger_error(exc)
        effective_event_error = (
            None if effective_ledger_error is not None else extract_provider_event_error(exc)
        )
        effective_exc = (
            effective_ledger_error
            if effective_ledger_error is not None
            else effective_event_error
            if effective_event_error is not None
            else exc
        )
        self._persist_running_failure(
            job_id,
            error_code=_safe_error_code(effective_exc),
            error_message_safe=_safe_error_message(effective_exc),
            ledger_error=effective_ledger_error,
        )

    def _persist_running_failure(
        self,
        job_id: str,
        *,
        error_code: str,
        error_message_safe: str,
        ledger_error: ProviderCallLedgerError | None = None,
    ) -> None:
        # The runner's own rollback-recovery callback may already have restored the job
        # to succeeded in an independent transaction (e.g. mark_completed itself raised
        # after the workflow succeeded). Reconciling the scenario for that case needs its
        # own isolated transaction/try-except (see _try_reconcile_succeeded_job_scenario)
        # so a repeat failure there can't escape this method mid-transaction and leave
        # the session in a broken state -- so it's deferred to after this transaction
        # exits cleanly, rather than being called from inside it.
        reconcile_succeeded_job = False
        with transaction_boundary(self._session_factory) as session:
            repository = JobRepository(session)
            job = repository.get(job_id, for_update=True)
            if job is None:
                return
            emitter = EventEmitter(EventLogRepository(session))
            if job.status is JobStatus.running:
                job = WorkflowJobService(repository, emitter).mark_failed(
                    replace(
                        job,
                        status=JobStatus.failed,
                        error_code=error_code,
                        error_message_safe=error_message_safe,
                        completed_at=job.completed_at or utc_now(),
                    ),
                    error_code=error_code,
                    ledger_error=ledger_error,
                )
                scenario_error_code = error_code
            elif job.status is JobStatus.succeeded:
                reconcile_job_provider_history(
                    session,
                    job_id=job.id,
                    emit_terminal_workflow_event=True,
                )
                reconcile_succeeded_job = True
            elif job.status is JobStatus.canceled:
                close_and_reconcile_job_provider_calls(
                    session,
                    job_id=job.id,
                    completed_at=job.completed_at,
                    ledger_error=ledger_error,
                    fallback_error_code="workflow_execution_cancelled",
                    emit_terminal_workflow_event=True,
                )
                return
            elif job.status is not JobStatus.failed:
                return
            else:
                matching_ledger_error = (
                    ledger_error
                    if ledger_error is not None and job.error_code == ledger_error.code
                    else None
                )
                replay_error_code = job.error_code or error_code
                close_and_reconcile_job_provider_calls(
                    session,
                    job_id=job.id,
                    completed_at=job.completed_at,
                    ledger_error=matching_ledger_error,
                    fallback_error_code=replay_error_code,
                    fallback_error_message_safe=(
                        WORKER_LEASE_LOST_PROVIDER_MESSAGE
                        if replay_error_code == "worker_lease_lost"
                        else UNRECORDED_PROVIDER_OUTCOME_MESSAGE
                    ),
                    emit_terminal_workflow_event=True,
                )
                # A different error_code than what's already stored means this call
                # didn't come from a repeat `terminate_orphaned_job` on the same
                # orphan -- execution kept running past its lease being reclaimed and
                # only now reached a terminal outcome of its own, colliding with the
                # sweep's already-committed `failed`/worker_lease_lost. Known residual
                # race (see docs/exec-plans/active/any-147-worker-lease-recovery.md); not
                # auto-fixed, just made observable.
                if job.error_code == "worker_lease_lost" and error_code != "worker_lease_lost":
                    logger.warning(
                        "worker.job_completed_after_lease_lost",
                        extra={
                            "event": "worker.job_completed_after_lease_lost",
                            "fields": {"job_id": job_id, "late_error_code": error_code},
                        },
                    )
                scenario_error_code = job.error_code or error_code

            if (
                not reconcile_succeeded_job
                and job.consumption_mode is not JobConsumptionMode.reserved
            ):
                scenario = ScenarioSessionRepository(session).get(
                    job.scenario_session_id,
                    tenant_id=job.tenant_id,
                    region=job.region,
                    product_id=job.product_id,
                    frontend_id=job.frontend_id,
                )
                if scenario is not None and scenario.status in {
                    ScenarioSessionStatus.started, ScenarioSessionStatus.running,
                    ScenarioSessionStatus.waiting_for_user,
                }:
                    ScenarioSessionService(
                        ScenarioSessionRepository(session),
                        emitter,
                    ).mark_failed(
                        replace(
                            scenario,
                            completed_at=job.completed_at or utc_now(),
                        ),
                        error_code=scenario_error_code,
                        context=self._execution_context(job, scenario),
                    )

        if reconcile_succeeded_job:
            self._try_reconcile_succeeded_job_scenario(job_id)

    def _complete_scenario_if_still_running(
        self,
        session: Session,
        job: JobRecord,
        scenario: ScenarioSessionRecord,
    ) -> None:
        # Only the scenario's own `running` state (set by `_claim()`'s mark_running
        # right before this job started) is safe to advance to `completed` here. Any
        # other status means something else -- an independent expiry sweep, a prior
        # completion/failure -- already moved the scenario on, and blindly overwriting
        # it back to `completed` would clobber that and emit a stale scenario.completed
        # event. Shared by both the happy path and the rollback-recovery reconciliation
        # path below so a future change to this guard only has to be made once.
        if job.consumption_mode is JobConsumptionMode.reserved:
            return
        if scenario.status is not ScenarioSessionStatus.running:
            return
        ScenarioSessionService(
            ScenarioSessionRepository(session),
            EventEmitter(EventLogRepository(session)),
        ).mark_completed(
            replace(scenario, completed_at=job.completed_at or utc_now()),
            context=self._execution_context(job, scenario),
        )

    def _reconcile_succeeded_job_scenario(self, session: Session, job: JobRecord) -> None:
        scenario = ScenarioSessionRepository(session).get(
            job.scenario_session_id,
            tenant_id=job.tenant_id,
            region=job.region,
            product_id=job.product_id,
            frontend_id=job.frontend_id,
        )
        if scenario is None:
            return
        self._complete_scenario_if_still_running(session, job, scenario)

    def _try_reconcile_succeeded_job_scenario(self, job_id: str) -> None:
        """Best-effort, safe to call repeatedly (e.g. from a later `handle()` call).

        Never lets a failure here escape to the caller: a job that already succeeded
        must not be reported as a fresh handler failure just because its scenario
        reconciliation is still stuck, and swallowing it here is what keeps this
        retryable from _persist_handler_failure and handle()'s claimed-is-None path
        instead of a repeat failure permanently wedging the scenario in `running`.
        """
        try:
            with transaction_boundary(self._session_factory) as session:
                job = JobRepository(session).get(job_id)
                if job is None or job.status is not JobStatus.succeeded:
                    return
                self._reconcile_succeeded_job_scenario(session, job)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "run_workflow.scenario_reconciliation_failed",
                extra={
                    "event": "run_workflow.scenario_reconciliation_failed",
                    "fields": {"job_id": job_id},
                },
            )

    def _persist_created_job_failure(self, job_id: str, exc: Exception) -> None:
        error_code = _safe_error_code(exc)
        error_message_safe = _safe_error_message(exc)
        with transaction_boundary(self._session_factory) as session:
            repository = JobRepository(session)
            job = repository.get(job_id, for_update=True)
            if job is None or job.status is not JobStatus.created:
                return
            emitter = EventEmitter(EventLogRepository(session))
            WorkflowJobService(repository, emitter).mark_failed_from_created(
                replace(
                    job,
                    status=JobStatus.failed,
                    error_code=error_code,
                    error_message_safe=error_message_safe,
                    completed_at=job.completed_at or utc_now(),
                ),
                error_code=error_code,
            )

    def _persist_handler_cancellation(
        self,
        job_id: str,
        *,
        ledger_error: ProviderCallLedgerError | None = None,
    ) -> None:
        with transaction_boundary(self._session_factory) as session:
            repository = JobRepository(session)
            job = repository.get(job_id, for_update=True)
            if job is None:
                return
            emitter = EventEmitter(EventLogRepository(session))
            if job.status is JobStatus.running:
                job = WorkflowJobService(repository, emitter).mark_canceled(
                    job,
                    ledger_error=ledger_error,
                )
            elif job.status is JobStatus.canceled:
                close_and_reconcile_job_provider_calls(
                    session,
                    job_id=job.id,
                    completed_at=job.completed_at,
                    ledger_error=ledger_error,
                    fallback_error_code="workflow_execution_cancelled",
                    emit_terminal_workflow_event=True,
                )
            elif job.status is JobStatus.failed:
                matching_ledger_error = (
                    ledger_error
                    if ledger_error is not None and job.error_code == ledger_error.code
                    else None
                )
                replay_error_code = job.error_code or "workflow_execution_failed"
                close_and_reconcile_job_provider_calls(
                    session,
                    job_id=job.id,
                    completed_at=job.completed_at,
                    ledger_error=matching_ledger_error,
                    fallback_error_code=replay_error_code,
                    fallback_error_message_safe=(
                        WORKER_LEASE_LOST_PROVIDER_MESSAGE
                        if replay_error_code == "worker_lease_lost"
                        else UNRECORDED_PROVIDER_OUTCOME_MESSAGE
                    ),
                    emit_terminal_workflow_event=True,
                )
                return
            elif job.status is JobStatus.succeeded:
                reconcile_job_provider_history(
                    session,
                    job_id=job.id,
                    emit_terminal_workflow_event=True,
                )
                return
            else:
                return
            if job.consumption_mode is JobConsumptionMode.reserved:
                return
            scenario = ScenarioSessionRepository(session).get(
                job.scenario_session_id,
                tenant_id=job.tenant_id,
                region=job.region,
                product_id=job.product_id,
                frontend_id=job.frontend_id,
            )
            if scenario is not None and scenario.status in {
                    ScenarioSessionStatus.started, ScenarioSessionStatus.running,
                    ScenarioSessionStatus.waiting_for_user,
                }:
                ScenarioSessionService(
                    ScenarioSessionRepository(session),
                    emitter,
                ).mark_failed(
                    replace(
                        scenario,
                        completed_at=utc_now(),
                    ),
                    error_code="workflow_execution_cancelled",
                    context=self._execution_context(job, scenario),
                )


def _safe_error_code(exc: Exception) -> str:
    if isinstance(exc, ProviderGatewayExecutionError):
        return exc.error_code
    if isinstance(exc, PlatformError):
        return exc.code
    return "workflow_execution_failed"


def _safe_error_message(exc: Exception) -> str:
    if isinstance(exc, ProviderGatewayExecutionError):
        return exc.message
    if isinstance(exc, PlatformError):
        return _redact(str(exc))
    return "Workflow execution failed."


def _redact(message: str) -> str:
    normalized = message.strip() or "Workflow execution failed."
    if any(secret in normalized.casefold() for secret in _SECRET_KEYS):
        return "[redacted workflow error]"
    return normalized[:_MAX_SAFE_ERROR_MESSAGE_LENGTH]


_MAX_SAFE_ERROR_MESSAGE_LENGTH = 256
_SECRET_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "bearer",
        "password",
        "secret",
        "token",
    }
)
