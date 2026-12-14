from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from sqlalchemy.orm import Session

from anytoolai_platform_core.actions.models import ActionRunRecord, ActionRunStatus
from anytoolai_platform_core.actions.repository import ActionRunRepository
from anytoolai_platform_core.actions.runner import ActionRunner, _emit_recovered_action_events
from anytoolai_platform_core.artifacts.correlation import (
    build_artifact_correlation_metadata,
)
from anytoolai_platform_core.artifacts.models import ArtifactRecord, ArtifactStatus
from anytoolai_platform_core.artifacts.repository import ArtifactRepository
from anytoolai_platform_core.artifacts.service import ArtifactService
from anytoolai_platform_core.atom_lab.repository import AtomLabRunRepository
from anytoolai_platform_core.common.errors import PlatformError
from anytoolai_platform_core.common.metadata import metadata_str
from anytoolai_platform_core.common.time import utc_now
from anytoolai_platform_core.config.registry import ConfigRegistry
from anytoolai_platform_core.context.execution_context import ExecutionContext
from anytoolai_platform_core.events.emitter import EventEmitter, enrich_event_context
from anytoolai_platform_core.events.replay import (
    ReplayTimestampSequencer,
    sequence_existing_replay_event,
)
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.providers.gateway import (
    ProviderCallLedgerError,
    ProviderGatewayExecutionError,
)
from anytoolai_platform_core.providers.gateway.recovery import (
    UNRECORDED_PROVIDER_OUTCOME_MESSAGE,
    WORKER_LEASE_LOST_PROVIDER_MESSAGE,
    clear_session_cancellation,
    clear_session_ledger_error,
    clear_session_provider_event_error,
    clear_session_step_action_run,
    close_job_provider_calls,
    extract_ledger_error,
    extract_provider_event_error,
    extract_session_cancellation,
    extract_session_step_action_run_id,
    is_session_step_action_succeeded,
    record_session_cancellation,
    replay_job_provider_events,
)
from anytoolai_platform_core.providers.models import (
    CONTEXTUAL_REVIEW_PURPOSE,
    ProviderCallRecord,
    ProviderCallStatus,
)
from anytoolai_platform_core.providers.repository import ProviderCallRepository
from anytoolai_platform_core.quotas.exhaustion import enqueue_exhaustion
from anytoolai_platform_core.quotas.finalization import finalize_success, release_execution
from anytoolai_platform_core.quotas.models import FinalExecutionResult, ReservationState
from anytoolai_platform_core.results.validation import resolve_available_workflow_result
from anytoolai_platform_core.scenarios.correlation import build_scenario_identity_metadata
from anytoolai_platform_core.storage.db import action_runs_table
from anytoolai_platform_core.storage.transactions import (
    RollbackRecoveryPhase,
    is_session_rollback_only,
    mark_session_rollback_only,
    register_rollback_recovery_callback,
    transaction_boundary,
)
from anytoolai_platform_core.structured_output.schemas import (
    normalize_mapping,
    normalize_schema_mapping,
    publication_schema,
)
from anytoolai_platform_core.workflows.errors import (
    WorkflowExecutionError,
    WorkflowInputValidationError,
    WorkflowOutputValidationError,
)
from anytoolai_platform_core.workflows.mappings import (
    apply_output_mapping,
    resolve_step_input,
    resolve_when_condition,
)
from anytoolai_platform_core.workflows.models import (
    JobConsumptionMode,
    JobRecord,
    JobStatus,
    WorkflowDefinition,
    WorkflowRunResult,
    WorkflowStepDefinition,
)
from anytoolai_platform_core.workflows.repository import JobRepository

FINALIZATION_RECOVERY_ERROR = "workflow_finalization_failed"


class WorkflowJobService:
    def __init__(self, repository: JobRepository, event_emitter: EventEmitter) -> None:
        self._repository = repository
        self._event_emitter = event_emitter

    def start(self, record: JobRecord) -> JobRecord:
        if record.status is JobStatus.created:
            record = replace(
                record,
                status=JobStatus.running,
                started_at=record.started_at or utc_now(),
            )
        stored = self._repository.create(record)
        self._event_emitter.emit(
            "workflow.started",
            _context_from_record(stored),
            properties={"workflow_version": stored.workflow_version},
        )
        return stored

    def claim_created(
        self,
        job_id: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> JobRecord | None:
        """Claim and emit the start event inside the caller's transaction."""

        stored = self._repository.claim_created(job_id, metadata=metadata)
        if stored is None:
            return None
        self._event_emitter.emit(
            "workflow.started",
            _context_from_record(stored),
            properties={"workflow_version": stored.workflow_version},
        )
        return stored

    def cancel_created(
        self,
        job_id: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> JobRecord | None:
        """Cancel and emit the terminal event inside the caller's transaction."""

        stored = self._repository.cancel_created(job_id, metadata=metadata)
        if stored is None:
            return None
        if stored.consumption_mode is JobConsumptionMode.reserved:
            release_execution(self._repository.session, stored.id)
        self._event_emitter.emit(
            "workflow.canceled",
            _context_from_record(stored),
            result_status=stored.status.value,
            properties={"workflow_version": stored.workflow_version},
        )
        return stored

    def mark_succeeded(self, record: JobRecord) -> JobRecord:
        if record.consumption_mode is JobConsumptionMode.reserved:
            raise RuntimeError("reserved success must use finalize_success")
        updated = self._repository.mark_succeeded(record)
        replay_job_provider_events(self._repository.session, job_id=updated.id)
        self._event_emitter.emit(
            "workflow.succeeded",
            _context_from_record(updated),
            result_status=updated.status.value,
            properties={"workflow_version": updated.workflow_version},
        )
        return updated

    def mark_failed(
        self,
        record: JobRecord,
        *,
        error_code: str,
        ledger_error: ProviderCallLedgerError | None = None,
    ) -> JobRecord:
        replay = self._metered_terminal_replay(record, expected=JobStatus.running)
        if replay is not None:
            return self._reconcile_already_terminal_job(
                replay,
                fallback_error_code=error_code,
                completed_at=replay.completed_at or record.completed_at,
                ledger_error=ledger_error,
            )

        if ledger_error is not None and record.consumption_mode is not JobConsumptionMode.reserved:
            current = self._repository.get(record.id, for_update=True)
            if (
                current is not None
                and current.status is JobStatus.failed
                and current.error_code == ledger_error.code
            ):
                return self._reconcile_already_terminal_job(
                    current,
                    fallback_error_code=current.error_code or error_code,
                    completed_at=current.completed_at or record.completed_at,
                    ledger_error=ledger_error,
                )

        failed_record = replace(
            record,
            status=JobStatus.failed,
            error_code=error_code,
            error_message_safe=(record.error_message_safe or "Workflow execution failed."),
            completed_at=record.completed_at or utc_now(),
        )
        updated = self._repository.mark_failed(failed_record)
        reconciliation = close_and_reconcile_job_provider_calls(
            self._repository.session,
            job_id=updated.id,
            completed_at=updated.completed_at,
            ledger_error=ledger_error,
            fallback_error_code=error_code,
            fallback_error_message_safe=(
                WORKER_LEASE_LOST_PROVIDER_MESSAGE
                if error_code == "worker_lease_lost"
                else UNRECORDED_PROVIDER_OUTCOME_MESSAGE
            ),
            emit_terminal_workflow_event=False,
        )
        if reconciliation.job is not None:
            updated = reconciliation.job
        if updated.consumption_mode is JobConsumptionMode.reserved:
            release_execution(self._repository.session, updated.id)
        updated, terminal_timestamp = self._advance_terminal_timestamp(
            updated, reconciliation.timestamp_sequencer
        )
        self._event_emitter.emit(
            "workflow.failed",
            _context_from_record(updated),
            result_status=updated.status.value,
            properties={
                "error_code": error_code,
                "workflow_version": updated.workflow_version,
            },
            timestamp=terminal_timestamp,
        )
        return updated

    def mark_failed_from_created(self, record: JobRecord, *, error_code: str) -> JobRecord:
        replay = self._metered_terminal_replay(record, expected=JobStatus.created)
        if replay is not None:
            return replay

        failed_record = replace(
            record,
            status=JobStatus.failed,
            error_code=error_code,
            error_message_safe=(record.error_message_safe or "Workflow execution failed."),
            completed_at=record.completed_at or utc_now(),
        )
        updated = self._repository.mark_failed_from_created(failed_record)
        if updated.consumption_mode is JobConsumptionMode.reserved:
            release_execution(self._repository.session, updated.id)
        self._event_emitter.emit(
            "workflow.failed",
            _context_from_record(updated),
            result_status=updated.status.value,
            properties={
                "error_code": error_code,
                "workflow_version": updated.workflow_version,
            },
        )
        return updated

    def mark_canceled(
        self,
        record: JobRecord,
        *,
        ledger_error: ProviderCallLedgerError | None = None,
    ) -> JobRecord:
        replay = self._metered_terminal_replay(record, expected=JobStatus.running)
        if replay is not None:
            return self._reconcile_already_terminal_job(
                replay,
                fallback_error_code="workflow_execution_cancelled",
                completed_at=replay.completed_at or record.completed_at,
                ledger_error=ledger_error,
            )

        updated = self._repository.mark_canceled(record)
        reconciliation = close_and_reconcile_job_provider_calls(
            self._repository.session,
            job_id=updated.id,
            completed_at=updated.completed_at,
            ledger_error=ledger_error,
            fallback_error_code="workflow_execution_cancelled",
            emit_terminal_workflow_event=False,
        )
        if reconciliation.job is not None:
            updated = reconciliation.job
        if updated.consumption_mode is JobConsumptionMode.reserved:
            release_execution(self._repository.session, updated.id)
        updated, terminal_timestamp = self._advance_terminal_timestamp(
            updated, reconciliation.timestamp_sequencer
        )
        self._event_emitter.emit(
            "workflow.canceled",
            _context_from_record(updated),
            result_status=updated.status.value,
            properties={"workflow_version": updated.workflow_version},
            timestamp=terminal_timestamp,
        )
        return updated

    def _reconcile_already_terminal_job(
        self,
        stored: JobRecord,
        *,
        fallback_error_code: str,
        completed_at: datetime | None,
        ledger_error: ProviderCallLedgerError | None,
    ) -> JobRecord:
        if stored.status is JobStatus.failed:
            matching_ledger_error = (
                ledger_error
                if ledger_error is not None and stored.error_code == ledger_error.code
                else None
            )
            replay_error_code = stored.error_code or fallback_error_code
            reconciliation = close_and_reconcile_job_provider_calls(
                self._repository.session,
                job_id=stored.id,
                completed_at=completed_at,
                ledger_error=matching_ledger_error,
                fallback_error_code=replay_error_code,
                fallback_error_message_safe=(
                    WORKER_LEASE_LOST_PROVIDER_MESSAGE
                    if replay_error_code == "worker_lease_lost"
                    else UNRECORDED_PROVIDER_OUTCOME_MESSAGE
                ),
                emit_terminal_workflow_event=True,
            )
            return reconciliation.job or stored
        if stored.status is JobStatus.canceled:
            reconciliation = close_and_reconcile_job_provider_calls(
                self._repository.session,
                job_id=stored.id,
                completed_at=completed_at,
                ledger_error=ledger_error,
                fallback_error_code="workflow_execution_cancelled",
                emit_terminal_workflow_event=True,
            )
            return reconciliation.job or stored
        reconciled_job, _ = reconcile_job_provider_history(
            self._repository.session,
            job_id=stored.id,
            fallback_error_code=fallback_error_code,
            emit_terminal_workflow_event=True,
        )
        return reconciled_job or stored

    def _advance_terminal_timestamp(
        self,
        updated: JobRecord,
        timestamp_sequencer: ReplayTimestampSequencer | None,
    ) -> tuple[JobRecord, datetime | None]:
        if timestamp_sequencer is None:
            return updated, None
        terminal_timestamp = timestamp_sequencer.next(updated.completed_at or utc_now())
        if updated.completed_at is None or updated.completed_at < terminal_timestamp:
            updated = self._repository.update(replace(updated, completed_at=terminal_timestamp))
        return updated, terminal_timestamp

    def _metered_terminal_replay(
        self, record: JobRecord, *, expected: JobStatus
    ) -> JobRecord | None:
        if record.consumption_mode is not JobConsumptionMode.reserved:
            return None
        current = self._repository.get(record.id, for_update=True)
        if current is None:
            raise LookupError(f"job not found: {record.id}")
        if current.status is expected:
            return None
        if current.status not in {JobStatus.failed, JobStatus.canceled, JobStatus.succeeded}:
            raise RuntimeError("unexpected metered terminal transition")
        release_execution(self._repository.session, current.id)
        return current


class SequentialWorkflowRunner:
    def __init__(
        self,
        *,
        session: Session,
        config_registry: ConfigRegistry,
        job_service: WorkflowJobService,
        action_runner: ActionRunner,
        artifact_service: ArtifactService,
        event_emitter: EventEmitter,
        job_repository: JobRepository | None = None,
        action_run_repository: ActionRunRepository | None = None,
    ) -> None:
        self._session = session
        self._config_registry = config_registry
        self._job_service = job_service
        self._action_runner = action_runner
        self._artifact_service = artifact_service
        self._event_emitter = event_emitter
        self._job_repository = job_repository or JobRepository(session)
        self._action_run_repository = action_run_repository or ActionRunRepository(session)

    async def run(
        self,
        workflow_id: str,
        input_payload: Mapping[str, Any],
        context: ExecutionContext,
    ) -> WorkflowRunResult:
        workflow = self._require_workflow(workflow_id)
        normalized_input = normalize_mapping(dict(input_payload))
        now = utc_now()
        job = self._job_service.start(
            JobRecord(
                tenant_id=context.tenant_id,
                region=context.region,
                product_id=context.product_id,
                frontend_id=context.frontend_id,
                scenario_session_id=self._require_context(
                    context.scenario_session_id, "scenario_session_id"
                ),
                workflow_id=workflow.workflow_id,
                workflow_version=workflow.version,
                status=JobStatus.running,
                started_at=now,
                metadata={
                    **build_scenario_identity_metadata(context),
                    "handoff_id": context.handoff_id,
                    "acquisition_source": context.acquisition_source,
                    "input_schema_ref": workflow.input_schema_ref,
                    "output_schema_ref": workflow.output_schema_ref,
                    "workflow_state": {
                        "steps": {},
                        "context": {},
                    },
                },
            )
        )

        job_context = ExecutionContext(
            tenant_id=context.tenant_id,
            region=context.region,
            product_id=context.product_id,
            frontend_id=context.frontend_id,
            scenario_session_id=job.scenario_session_id,
            job_id=job.id,
            workflow_id=workflow.workflow_id,
            workflow_version=workflow.version,
            guest_id=context.guest_id,
            user_id=context.user_id,
            scenario_chain_id=context.scenario_chain_id,
            handoff_id=context.handoff_id,
            acquisition_source=context.acquisition_source,
        )

        return await self._run_started_job(
            workflow=workflow,
            normalized_input=normalized_input,
            job=job,
            job_context=job_context,
        )

    async def run_claimed_job(
        self,
        job: JobRecord,
        input_payload: Mapping[str, Any],
        context: ExecutionContext,
    ) -> WorkflowRunResult:
        """Execute an already-claimed job without creating a second job row."""

        if job.status is not JobStatus.running:
            raise ValueError(f"job {job.id} is not running")
        if context.scenario_session_id != job.scenario_session_id:
            raise ValueError("job and execution context scenario_session_id do not match")
        if context.job_id not in (None, job.id):
            raise ValueError("job and execution context job_id do not match")
        if context.workflow_id not in (None, job.workflow_id):
            raise ValueError("job and execution context workflow_id do not match")
        if context.workflow_version not in (None, job.workflow_version):
            raise ValueError("job and execution context workflow_version do not match")
        for field_name in ("tenant_id", "region", "product_id", "frontend_id"):
            if getattr(context, field_name) != getattr(job, field_name):
                raise ValueError(f"job and execution context {field_name} do not match")

        workflow = self._require_workflow(job.workflow_id)
        if workflow.version != job.workflow_version:
            raise ValueError("job workflow version does not match the loaded workflow")

        metadata = {
            **dict(job.metadata),
            **build_scenario_identity_metadata(context),
            "handoff_id": context.handoff_id,
            "acquisition_source": context.acquisition_source,
            "input_schema_ref": workflow.input_schema_ref,
            "output_schema_ref": workflow.output_schema_ref,
            "workflow_state": {
                "steps": {},
                "context": {},
            },
        }
        job = self._job_repository.update(replace(job, metadata=metadata))
        job_context = replace(
            context,
            tenant_id=job.tenant_id,
            region=job.region,
            product_id=job.product_id,
            frontend_id=job.frontend_id,
            scenario_session_id=job.scenario_session_id,
            job_id=job.id,
            workflow_id=workflow.workflow_id,
            workflow_version=workflow.version,
        )
        return await self._run_started_job(
            workflow=workflow,
            normalized_input=normalize_mapping(dict(input_payload)),
            job=job,
            job_context=job_context,
        )

    async def _run_started_job(
        self,
        *,
        workflow: WorkflowDefinition,
        normalized_input: dict[str, Any],
        job: JobRecord,
        job_context: ExecutionContext,
    ) -> WorkflowRunResult:
        state = _WorkflowExecutionState(
            scenario_input=normalized_input,
            step_outputs={},
            context={},
            step_state={},
        )
        clear_session_ledger_error(self._session)
        clear_session_provider_event_error(self._session)
        clear_session_cancellation(self._session)
        success_recovery_registered = False
        try:
            self._validate_workflow_input(
                workflow,
                normalized_input,
                schema_ref=workflow.input_schema_ref,
            )
            for step in workflow.steps:
                job = await self._run_step(
                    workflow=workflow,
                    step=step,
                    job=job,
                    job_context=job_context,
                    state=state,
                )

            final_payload, final_source = self._select_final_output(state)
            final_payload, presentation = self._config_registry.project_result(
                workflow.workflow_id, final_payload
            )
            final_artifact = self._create_final_artifact(
                workflow=workflow,
                job=job,
                payload=final_payload,
                presentation=presentation,
            )
            state.final_output_source = final_source
            state.result_artifact_id = final_artifact.id
            if job.consumption_mode is JobConsumptionMode.reserved:
                candidate = replace(
                    job,
                    status=JobStatus.succeeded,
                    result_artifact_id=final_artifact.id,
                    completed_at=utc_now(),
                    metadata={
                        **dict(job.metadata),
                        "workflow_state": self._workflow_state_metadata(state),
                    },
                )
                resolve_available_workflow_result(
                    artifact=final_artifact, job=candidate, config_registry=self._config_registry
                )
                final_result = deepcopy(FinalExecutionResult(candidate, final_artifact))
                replay_job_provider_events(self._session, job_id=job.id)
                self._register_success_recovery(final_result.job, final_result=final_result)
                success_recovery_registered = True
                transition = finalize_success(
                    self._session, job.id, final_result, config_registry=self._config_registry
                )
                enqueue_exhaustion(self._session, transition)
                job = self._job_repository.get(job.id)
                assert job is not None
            else:
                job = self._persist_job_state(
                    replace(job, result_artifact_id=final_artifact.id, completed_at=utc_now()),
                    state,
                )
                job = self._job_service.mark_succeeded(replace(job, status=JobStatus.succeeded))
                self._register_success_recovery(job)
            return WorkflowRunResult(
                job_id=job.id,
                workflow_id=job.workflow_id,
                workflow_version=job.workflow_version,
                status=job.status,
                output_payload=final_payload if job.status is JobStatus.succeeded else None,
                result_artifact_id=job.result_artifact_id,
                metadata={"workflow_state": self._workflow_state_metadata(state)},
            )
        except asyncio.CancelledError as exc:
            if success_recovery_registered:
                raise
            record_session_cancellation(self._session, exc)
            ledger_error = extract_ledger_error(exc, session=self._session)
            self._register_cancellation_recovery(
                self._build_cancellation_recovery_record(job, state),
                failed_step=state.failed_step,
                ledger_error=ledger_error,
            )
            raise
        except Exception as exc:
            if success_recovery_registered:
                raise
            ledger_error = extract_ledger_error(exc, session=self._session)
            cancelled = extract_session_cancellation(exc, session=self._session)
            if cancelled is not None:
                self._register_cancellation_recovery(
                    self._build_cancellation_recovery_record(job, state),
                    failed_step=state.failed_step,
                    ledger_error=ledger_error,
                )
                raise cancelled from exc
            event_error = extract_provider_event_error(exc, session=self._session)
            effective_exc = (
                ledger_error
                if ledger_error is not None
                else event_error
                if event_error is not None
                else exc
            )
            error_code = self._error_code_for_exception(effective_exc)
            failed_job = self._build_failed_job_record(
                job,
                state,
                error_code=error_code,
                error_message_safe=self._safe_error_message_for_exception(effective_exc),
            )
            self._register_failure_recovery(
                failed_job,
                error_code=error_code,
                failed_step=state.failed_step,
                ledger_error=ledger_error,
            )
            self._job_service.mark_failed(
                failed_job,
                error_code=error_code,
                ledger_error=ledger_error,
            )
            raise

    async def _run_step(
        self,
        *,
        workflow: WorkflowDefinition,
        step: WorkflowStepDefinition,
        job: JobRecord,
        job_context: ExecutionContext,
        state: _WorkflowExecutionState,
    ) -> JobRecord:
        action_config = self._require_action_config(step.action_config_id)
        step_event_context = enrich_event_context(
            job_context,
            step_id=step.step_id,
            action_type=action_config.action_type,
            action_config_id=step.action_config_id,
        )
        if step.when is not None:
            try:
                should_run = resolve_when_condition(
                    step.when,
                    scenario_input=state.scenario_input,
                    step_outputs=state.step_outputs,
                    context=state.context,
                )
            except Exception as exc:
                state.step_state[step.step_id] = self._build_step_state(
                    step=step,
                    action_type=action_config.action_type,
                    status=ActionRunStatus.failed.value,
                    started_event_emitted=False,
                    attempt_count=0,
                    last_action_run_id=None,
                    output_artifact_id=None,
                    skip_reason=None,
                    error_code=self._error_code_for_exception(exc),
                )
                self._remember_failed_step(
                    state,
                    step=step,
                    action_type=action_config.action_type,
                    attempt_count=0,
                    error_code=self._error_code_for_exception(exc),
                    action_run_id=None,
                    started_event_emitted=False,
                )
                self._emit_step_failed(
                    step_event_context,
                    step=step,
                    attempt_count=0,
                    error_code=self._error_code_for_exception(exc),
                    action_run_id=None,
                )
                raise
            if not should_run:
                skip_reason = f"`when` path `{step.when}` resolved to a falsy value."
                skipped_action_run = self._persist_skipped_action_run(
                    job=job,
                    workflow=workflow,
                    step=step,
                    action_type=action_config.action_type,
                    guest_id=job.metadata.get("guest_id"),
                    user_id=job.metadata.get("user_id"),
                    skip_reason=skip_reason,
                )
                self._register_skipped_action_run_recovery(skipped_action_run)
                state.step_state[step.step_id] = self._build_step_state(
                    step=step,
                    action_type=action_config.action_type,
                    status=ActionRunStatus.skipped.value,
                    started_event_emitted=False,
                    attempt_count=0,
                    last_action_run_id=skipped_action_run.id,
                    output_artifact_id=None,
                    skip_reason=skip_reason,
                )
                job = self._persist_job_state(job, state)
                self._event_emitter.emit(
                    "workflow.step_skipped",
                    enrich_event_context(step_event_context, action_run_id=skipped_action_run.id),
                    result_status=ActionRunStatus.skipped.value,
                    properties={
                        "step_id": step.step_id,
                        "retry_count": step.retry_count,
                        "skip_reason": skip_reason,
                    },
                )
                return job

        self._event_emitter.emit(
            "workflow.step_started",
            step_event_context,
            properties={
                "step_id": step.step_id,
                "retry_count": step.retry_count,
            },
        )

        try:
            step_input = resolve_step_input(
                input_mapping=step.input_mapping,
                scenario_input=state.scenario_input,
                step_outputs=state.step_outputs,
                context=state.context,
            )
        except Exception as exc:
            state.step_state[step.step_id] = self._build_step_state(
                step=step,
                action_type=action_config.action_type,
                status=ActionRunStatus.failed.value,
                started_event_emitted=True,
                attempt_count=0,
                last_action_run_id=None,
                output_artifact_id=None,
                skip_reason=None,
                error_code=self._error_code_for_exception(exc),
            )
            self._remember_failed_step(
                state,
                step=step,
                action_type=action_config.action_type,
                attempt_count=0,
                error_code=self._error_code_for_exception(exc),
                action_run_id=None,
                started_event_emitted=True,
            )
            self._emit_step_failed(
                step_event_context,
                step=step,
                attempt_count=0,
                error_code=self._error_code_for_exception(exc),
                action_run_id=None,
            )
            raise

        for attempt_index in range(1, step.retry_count + 2):
            action_context = step_event_context
            clear_session_step_action_run(self._session)
            try:
                result = await self._action_runner.run(
                    action_config.action_type,
                    step.action_config_id,
                    step_input,
                    action_context,
                )
            except asyncio.CancelledError as exc:
                record_session_cancellation(self._session, exc)
                job, _ = self._record_failed_step_attempt(
                    job=job,
                    step=step,
                    action_type=action_config.action_type,
                    step_event_context=step_event_context,
                    state=state,
                    attempt_index=attempt_index,
                    exc=exc,
                    is_cancellation=True,
                )
                raise
            except Exception as exc:
                cancelled = extract_session_cancellation(exc, session=self._session)
                if cancelled is not None:
                    job, _ = self._record_failed_step_attempt(
                        job=job,
                        step=step,
                        action_type=action_config.action_type,
                        step_event_context=step_event_context,
                        state=state,
                        attempt_index=attempt_index,
                        exc=cancelled,
                        is_cancellation=True,
                    )
                    raise cancelled from exc
                job, should_retry = self._record_failed_step_attempt(
                    job=job,
                    step=step,
                    action_type=action_config.action_type,
                    step_event_context=step_event_context,
                    state=state,
                    attempt_index=attempt_index,
                    exc=exc,
                    is_cancellation=False,
                )
                if should_retry:
                    continue
                raise

            state.step_outputs[step.step_id] = _normalize_output_payload(result.output_payload)
            try:
                applied_outputs = apply_output_mapping(
                    step.output_mapping,
                    step_id=step.step_id,
                    step_output=state.step_outputs[step.step_id],
                    context=state.context,
                    scenario_input=state.scenario_input,
                )
            except Exception as exc:
                error_code = self._error_code_for_exception(exc)
                state.step_state[step.step_id] = self._build_step_state(
                    step=step,
                    action_type=action_config.action_type,
                    status=ActionRunStatus.failed.value,
                    started_event_emitted=True,
                    attempt_count=attempt_index,
                    last_action_run_id=result.action_run_id,
                    output_artifact_id=result.output_artifact_id,
                    skip_reason=None,
                    error_code=error_code,
                )
                self._remember_failed_step(
                    state,
                    step=step,
                    action_type=action_config.action_type,
                    attempt_count=attempt_index,
                    error_code=error_code,
                    action_run_id=result.action_run_id,
                    started_event_emitted=True,
                )
                try:
                    job = self._persist_job_state(job, state)
                    self._emit_step_failed(
                        step_event_context,
                        step=step,
                        attempt_count=attempt_index,
                        error_code=error_code,
                        action_run_id=result.action_run_id,
                    )
                except Exception as cleanup_error:
                    mark_session_rollback_only(self._session, cleanup_error)
                raise
            state.last_successful_step_id = step.step_id
            state.last_successful_output = state.step_outputs[step.step_id]
            state.last_successful_output_artifact_id = result.output_artifact_id
            state.step_state[step.step_id] = self._build_step_state(
                step=step,
                action_type=action_config.action_type,
                status=result.status.value,
                started_event_emitted=True,
                attempt_count=attempt_index,
                last_action_run_id=result.action_run_id,
                output_artifact_id=result.output_artifact_id,
                skip_reason=None,
                output_mapping_applied=applied_outputs,
            )
            job = self._persist_job_state(job, state)
            artifact_context = (
                step_event_context
                if result.output_artifact_id is None
                else enrich_event_context(step_event_context, artifact_id=result.output_artifact_id)
            )
            self._event_emitter.emit(
                "workflow.step_succeeded",
                enrich_event_context(artifact_context, action_run_id=result.action_run_id),
                result_status=result.status.value,
                properties={
                    "step_id": step.step_id,
                    "retry_count": step.retry_count,
                    "attempt_count": attempt_index,
                    "output_artifact_id": result.output_artifact_id,
                },
            )
            return job

    def _create_final_artifact(
        self,
        *,
        workflow: WorkflowDefinition,
        job: JobRecord,
        payload: dict[str, Any],
        presentation: dict[str, Any],
    ) -> ArtifactRecord:
        self._validate_workflow_output(
            workflow,
            payload,
            schema_ref=workflow.output_schema_ref,
        )
        artifact = ArtifactRecord(
            artifact_type="structured_output",
            status=ArtifactStatus.stored,
            tenant_id=job.tenant_id,
            region=job.region,
            product_id=job.product_id,
            frontend_id=job.frontend_id,
            scenario_session_id=job.scenario_session_id,
            job_id=job.id,
            action_run_id=None,
            content_json=payload,
            metadata=build_artifact_correlation_metadata(
                workflow_id=workflow.workflow_id,
                workflow_version=workflow.version,
                guest_id=metadata_str(job.metadata, "guest_id"),
                user_id=metadata_str(job.metadata, "user_id"),
                scenario_chain_id=metadata_str(job.metadata, "scenario_chain_id"),
                handoff_id=metadata_str(job.metadata, "handoff_id"),
                acquisition_source=metadata_str(job.metadata, "acquisition_source"),
                schema_ref=workflow.output_schema_ref,
                schema_version=self._schema_version(workflow.output_schema_ref),
                artifact_role="workflow_result",
            ),
        )
        if presentation:
            artifact = replace(artifact, metadata={**artifact.metadata, "presentation": presentation})
        if job.consumption_mode is JobConsumptionMode.reserved:
            return artifact
        return self._artifact_service.create(artifact)

    def _select_final_output(
        self,
        state: _WorkflowExecutionState,
    ) -> tuple[dict[str, Any], str]:
        workflow_output = state.context.get("workflow_output")
        if isinstance(workflow_output, Mapping):
            return normalize_mapping(workflow_output), "context.workflow_output"
        if isinstance(state.last_successful_output, Mapping):
            assert state.last_successful_step_id is not None
            return (
                normalize_mapping(state.last_successful_output),
                f"steps.{state.last_successful_step_id}.output",
            )
        raise WorkflowOutputValidationError(
            "Workflow did not produce a final object output for artifact creation."
        )

    def _persist_skipped_action_run(
        self,
        *,
        job: JobRecord,
        workflow: WorkflowDefinition,
        step: WorkflowStepDefinition,
        action_type: str,
        guest_id: Any,
        user_id: Any,
        skip_reason: str,
    ) -> ActionRunRecord:
        now = utc_now()
        return self._action_run_repository.create(
            ActionRunRecord(
                tenant_id=job.tenant_id,
                region=job.region,
                product_id=job.product_id,
                frontend_id=job.frontend_id,
                scenario_session_id=job.scenario_session_id,
                job_id=job.id,
                workflow_id=workflow.workflow_id,
                step_id=step.step_id,
                action_type=action_type,
                action_config_id=step.action_config_id,
                status=ActionRunStatus.skipped,
                started_at=now,
                completed_at=now,
                metadata={
                    "workflow_version": workflow.version,
                    "guest_id": guest_id,
                    "user_id": user_id,
                    "skip_reason": skip_reason,
                },
            )
        )

    def _persist_job_state(
        self,
        job: JobRecord,
        state: _WorkflowExecutionState,
    ) -> JobRecord:
        metadata = {
            **dict(job.metadata),
            "workflow_state": self._workflow_state_metadata(state),
        }
        return self._job_repository.update(replace(job, metadata=metadata))

    def _build_failed_job_record(
        self,
        job: JobRecord,
        state: _WorkflowExecutionState,
        *,
        error_code: str,
        error_message_safe: str,
    ) -> JobRecord:
        metadata = {
            **dict(job.metadata),
            "workflow_state": self._workflow_state_metadata(state),
        }
        return replace(
            job,
            status=JobStatus.failed,
            error_code=error_code,
            error_message_safe=error_message_safe,
            completed_at=utc_now(),
            metadata=metadata,
        )

    def _build_cancellation_recovery_record(
        self,
        job: JobRecord,
        state: _WorkflowExecutionState,
    ) -> JobRecord:
        metadata = {
            **dict(job.metadata),
            "workflow_state": self._workflow_state_metadata(state),
        }
        return replace(
            job,
            status=JobStatus.canceled,
            completed_at=utc_now(),
            metadata=metadata,
        )

    def _workflow_state_metadata(
        self,
        state: _WorkflowExecutionState,
    ) -> dict[str, Any]:
        return {
            "steps": dict(state.step_state),
            "step_order": list(state.step_state),
            "context": normalize_mapping(state.context),
            "last_successful_step_id": state.last_successful_step_id,
            "last_successful_output_artifact_id": state.last_successful_output_artifact_id,
            "final_output_source": state.final_output_source,
            "result_artifact_id": state.result_artifact_id,
        }

    def _validate_workflow_input(
        self,
        workflow: WorkflowDefinition,
        payload: Mapping[str, Any],
        *,
        schema_ref: str,
    ) -> None:
        schema = self._require_schema(schema_ref)
        normalized_schema = normalize_schema_mapping(schema.schema)
        if normalized_schema is None:
            return
        try:
            validate_json_schema(instance=payload, schema=normalized_schema)
        except JsonSchemaValidationError as exc:
            raise WorkflowInputValidationError(
                f"Workflow input validation failed for {schema_ref}."
            ) from exc

    def _validate_workflow_output(
        self,
        workflow: WorkflowDefinition,
        payload: Mapping[str, Any],
        *,
        schema_ref: str,
    ) -> None:
        schema = self._require_schema(schema_ref)
        normalized_schema = publication_schema(schema.schema)
        try:
            validate_json_schema(instance=payload, schema=normalized_schema)
        except JsonSchemaValidationError as exc:
            raise WorkflowOutputValidationError(
                f"Workflow output validation failed for {schema_ref}."
            ) from exc

    def _schema_version(self, schema_ref: str) -> int | None:
        schema = self._config_registry.get_schema(schema_ref)
        return None if schema is None else schema.version

    def _require_workflow(self, workflow_id: str) -> WorkflowDefinition:
        workflow = self._config_registry.get_workflow(workflow_id)
        if workflow is None:
            raise LookupError(f"workflow not found: {workflow_id}")
        return workflow

    def _require_action_config(self, action_config_id: str) -> Any:
        action_config = self._config_registry.get_action_configuration(action_config_id)
        if action_config is None:
            raise LookupError(f"action config not found: {action_config_id}")
        return action_config

    def _require_schema(self, schema_ref: str) -> Any:
        schema = self._config_registry.get_schema(schema_ref)
        if schema is None:
            raise LookupError(f"schema not found: {schema_ref}")
        return schema

    def _require_context(self, value: str | None, field_name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"missing required workflow context: {field_name}")
        return value

    def _error_code_for_exception(self, exc: BaseException) -> str:
        if isinstance(exc, asyncio.CancelledError):
            return "workflow_execution_cancelled"
        if isinstance(exc, ProviderGatewayExecutionError):
            return exc.error_code
        if isinstance(exc, WorkflowExecutionError):
            return exc.code
        return getattr(exc, "code", "workflow_execution_failed")

    def _safe_error_message_for_exception(self, exc: BaseException) -> str:
        if isinstance(exc, asyncio.CancelledError):
            return "Workflow execution cancelled."
        if isinstance(exc, ProviderGatewayExecutionError):
            return exc.message
        if isinstance(exc, PlatformError):
            raw = str(exc).strip() or type(exc).__name__
            return self._redact_sensitive_error_message(raw)
        return "Workflow execution failed."

    def _redact_sensitive_error_message(self, message: str) -> str:
        lowered = message.lower()
        if any(secret_key in lowered for secret_key in _SECRET_KEYS):
            return "[redacted workflow error]"
        return message[:_MAX_SAFE_ERROR_MESSAGE_LENGTH]

    def _register_failure_recovery(
        self,
        job: JobRecord,
        *,
        error_code: str,
        failed_step: _WorkflowFailedStepRecovery | None,
        ledger_error: ProviderCallLedgerError | None = None,
    ) -> None:
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_failed_workflow_row_after_rollback(
                recovery_session_factory,
                job,
                failed_step=failed_step,
                ledger_error=ledger_error,
            ),
            phase=RollbackRecoveryPhase.workflow_rows,
        )
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_failed_workflow_events_after_rollback(
                recovery_session_factory,
                job.id,
                error_code=error_code,
            ),
            phase=RollbackRecoveryPhase.workflow_events,
        )

    def _register_cancellation_recovery(
        self,
        job: JobRecord,
        *,
        failed_step: _WorkflowFailedStepRecovery | None,
        ledger_error: ProviderCallLedgerError | None = None,
    ) -> None:
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_canceled_workflow_row_after_rollback(
                recovery_session_factory,
                job,
                failed_step=failed_step,
                ledger_error=ledger_error,
            ),
            phase=RollbackRecoveryPhase.workflow_rows,
        )
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_canceled_workflow_events_after_rollback(
                recovery_session_factory,
                job.id,
            ),
            phase=RollbackRecoveryPhase.workflow_events,
        )

    def _register_success_recovery(
        self, job: JobRecord, *, final_result: FinalExecutionResult | None = None
    ) -> None:
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_succeeded_workflow_row_after_rollback(
                recovery_session_factory,
                job,
                final_result=final_result,
                config_registry=self._config_registry,
            ),
            phase=RollbackRecoveryPhase.workflow_rows,
            critical=job.consumption_mode is JobConsumptionMode.reserved,
        )
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_succeeded_workflow_events_after_rollback(
                recovery_session_factory,
                job.id,
            ),
            phase=RollbackRecoveryPhase.workflow_events,
        )

    def _register_skipped_action_run_recovery(self, action_run: ActionRunRecord) -> None:
        # Unlike ActionRunner, which registers row recovery unconditionally on both its
        # success and failure paths, skipped steps are persisted directly here and never
        # go through ActionRunner -- without this, a rollback after workflow success
        # drops the skipped row while the recovered job metadata and replayed
        # workflow.step_skipped event still reference its action_run_id.
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_skipped_action_run_row_after_rollback(
                recovery_session_factory,
                action_run,
            ),
            phase=RollbackRecoveryPhase.action_rows,
        )

    def _record_failed_step_attempt(
        self,
        *,
        job: JobRecord,
        step: WorkflowStepDefinition,
        action_type: str,
        step_event_context: ExecutionContext,
        state: _WorkflowExecutionState,
        attempt_index: int,
        exc: BaseException,
        is_cancellation: bool,
    ) -> tuple[JobRecord, bool]:
        ledger_error = None if is_cancellation else extract_ledger_error(exc, session=self._session)
        event_error = (
            None if is_cancellation else extract_provider_event_error(exc, session=self._session)
        )
        effective_exc: BaseException = (
            ledger_error
            if ledger_error is not None
            else event_error
            if event_error is not None
            else exc
        )
        error_code = self._error_code_for_exception(effective_exc)
        last_action_run_id: str | None = None
        cleanup_error: Exception | None = None
        try:
            last_action_run_id = self._latest_action_run_id(job.id, step.step_id)
        except Exception as err:
            cleanup_error = err
        if last_action_run_id is None:
            last_action_run_id = extract_session_step_action_run_id(
                self._session,
                job_id=job.id,
                step_id=step.step_id,
            )

        state.step_state[step.step_id] = self._build_step_state(
            step=step,
            action_type=action_type,
            status=ActionRunStatus.failed.value,
            started_event_emitted=True,
            attempt_count=attempt_index,
            last_action_run_id=last_action_run_id,
            output_artifact_id=None,
            skip_reason=None,
            error_code=error_code,
        )
        will_retry = (
            not is_cancellation
            and attempt_index <= step.retry_count
            and ledger_error is None
            and event_error is None
            and cleanup_error is None
            and not is_session_rollback_only(self._session)
            and not is_session_step_action_succeeded(
                self._session,
                job_id=job.id,
                step_id=step.step_id,
            )
        )
        if not will_retry:
            self._remember_failed_step(
                state,
                step=step,
                action_type=action_type,
                attempt_count=attempt_index,
                error_code=error_code,
                action_run_id=last_action_run_id,
                started_event_emitted=True,
            )
        if cleanup_error is None:
            try:
                job = self._persist_job_state(job, state)
                if not will_retry:
                    self._emit_step_failed(
                        step_event_context,
                        step=step,
                        attempt_count=attempt_index,
                        error_code=error_code,
                        action_run_id=last_action_run_id,
                    )
            except Exception as err:
                cleanup_error = err
                if will_retry:
                    self._remember_failed_step(
                        state,
                        step=step,
                        action_type=action_type,
                        attempt_count=attempt_index,
                        error_code=error_code,
                        action_run_id=last_action_run_id,
                        started_event_emitted=True,
                    )
                    will_retry = False
        if cleanup_error is not None:
            mark_session_rollback_only(self._session, cleanup_error)
        return job, will_retry

    @staticmethod
    def _remember_failed_step(
        state: _WorkflowExecutionState,
        *,
        step: WorkflowStepDefinition,
        action_type: str,
        attempt_count: int,
        error_code: str,
        action_run_id: str | None,
        started_event_emitted: bool,
    ) -> None:
        state.failed_step = _WorkflowFailedStepRecovery(
            step_id=step.step_id,
            action_type=action_type,
            action_config_id=step.action_config_id,
            retry_count=step.retry_count,
            attempt_count=attempt_count,
            error_code=error_code,
            action_run_id=action_run_id,
            started_event_emitted=started_event_emitted,
        )

    def _latest_action_run_id(self, job_id: str, step_id: str) -> str | None:
        return (
            self._session.execute(
                sa.select(action_runs_table.c.id)
                .where(action_runs_table.c.job_id == job_id)
                .where(action_runs_table.c.step_id == step_id)
                .order_by(
                    action_runs_table.c.created_at.desc(),
                    action_runs_table.c.started_at.desc().nullslast(),
                    action_runs_table.c.completed_at.desc().nullslast(),
                )
            )
            .scalars()
            .first()
        )

    def _emit_step_failed(
        self,
        context: ExecutionContext,
        *,
        step: WorkflowStepDefinition,
        attempt_count: int,
        error_code: str,
        action_run_id: str | None,
    ) -> None:
        failure_context = context
        if action_run_id is not None:
            failure_context = enrich_event_context(context, action_run_id=action_run_id)
        self._event_emitter.emit(
            "workflow.step_failed",
            failure_context,
            result_status=ActionRunStatus.failed.value,
            properties={
                "step_id": step.step_id,
                "retry_count": step.retry_count,
                "attempt_count": attempt_count,
                "error_code": error_code,
            },
        )

    @staticmethod
    def _build_step_state(
        *,
        step: WorkflowStepDefinition,
        action_type: str,
        status: str,
        started_event_emitted: bool,
        attempt_count: int,
        last_action_run_id: str | None,
        output_artifact_id: str | None,
        skip_reason: str | None,
        error_code: str | None = None,
        output_mapping_applied: Any | None = None,
    ) -> dict[str, Any]:
        step_state = {
            "status": status,
            "retry_count": step.retry_count,
            "attempt_count": attempt_count,
            "action_type": action_type,
            "action_config_id": step.action_config_id,
            "last_action_run_id": last_action_run_id,
            "output_artifact_id": output_artifact_id,
            "skip_reason": skip_reason,
            "started_event_emitted": started_event_emitted,
        }
        if error_code is not None:
            step_state["error_code"] = error_code
        if output_mapping_applied is not None:
            step_state["output_mapping_applied"] = output_mapping_applied
        return step_state


def _context_from_record(record: JobRecord) -> ExecutionContext:
    return ExecutionContext(
        tenant_id=record.tenant_id,
        region=record.region,
        product_id=record.product_id,
        frontend_id=record.frontend_id,
        scenario_session_id=record.scenario_session_id,
        job_id=record.id,
        workflow_id=record.workflow_id,
        workflow_version=record.workflow_version,
        guest_id=metadata_str(record.metadata, "guest_id"),
        user_id=metadata_str(record.metadata, "user_id"),
        scenario_chain_id=metadata_str(record.metadata, "scenario_chain_id"),
        handoff_id=metadata_str(record.metadata, "handoff_id"),
        acquisition_source=metadata_str(record.metadata, "acquisition_source"),
    )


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


_TERMINAL_JOB_STATUSES = frozenset(
    {
        JobStatus.succeeded,
        JobStatus.failed,
        JobStatus.canceled,
    }
)


def _recover_existing_terminal_job(
    session: Session,
    record: JobRecord,
    existing: JobRecord | None,
    *,
    ledger_error: ProviderCallLedgerError | None,
) -> bool:
    if existing is not None and existing.status in _TERMINAL_JOB_STATUSES:
        if record.consumption_mode is JobConsumptionMode.reserved:
            release_execution(session, record.id)
        _reconcile_terminal_recovery_job(
            session,
            existing,
            fallback_completed_at=record.completed_at,
            ledger_error=ledger_error,
        )
        return True
    return False


def _reconcile_terminal_recovery_job(
    session: Session,
    existing: JobRecord,
    *,
    fallback_completed_at: datetime | None,
    ledger_error: ProviderCallLedgerError | None,
) -> None:
    if existing.status is JobStatus.failed:
        matching_ledger_error = (
            ledger_error
            if ledger_error is not None and existing.error_code == ledger_error.code
            else None
        )
        replay_error_code = existing.error_code or "workflow_execution_failed"
        close_and_reconcile_job_provider_calls(
            session,
            job_id=existing.id,
            completed_at=existing.completed_at or fallback_completed_at,
            ledger_error=matching_ledger_error,
            fallback_error_code=replay_error_code,
            fallback_error_message_safe=(
                WORKER_LEASE_LOST_PROVIDER_MESSAGE
                if replay_error_code == "worker_lease_lost"
                else UNRECORDED_PROVIDER_OUTCOME_MESSAGE
            ),
            emit_terminal_workflow_event=False,
        )
        return
    if existing.status is JobStatus.canceled:
        close_and_reconcile_job_provider_calls(
            session,
            job_id=existing.id,
            completed_at=existing.completed_at or fallback_completed_at,
            ledger_error=ledger_error,
            fallback_error_code="workflow_execution_cancelled",
            emit_terminal_workflow_event=False,
        )
        return
    reconcile_job_provider_history(
        session,
        job_id=existing.id,
        emit_terminal_workflow_event=False,
    )


def _recover_failed_workflow_row_after_rollback(
    recovery_session_factory: Any,
    record: JobRecord,
    *,
    failed_step: _WorkflowFailedStepRecovery | None,
    ledger_error: ProviderCallLedgerError | None = None,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        repository = JobRepository(recovery_session)
        existing = repository.get(record.id, for_update=True)
        if _recover_existing_terminal_job(
            recovery_session, record, existing, ledger_error=ledger_error
        ):
            return
        recovered_record = _rebuild_failed_workflow_record_for_recovery(
            record,
            action_run_repository=ActionRunRepository(recovery_session),
            artifact_repository=ArtifactRepository(recovery_session),
            failed_step=failed_step,
        )
        if existing is None:
            repository.create(recovered_record)
        elif existing.status is JobStatus.running:
            repository.mark_failed(recovered_record)
        else:
            raise RuntimeError(
                f"job {record.id} cannot recover failed workflow from {existing.status.value}"
            )

        matching_ledger_error = (
            ledger_error
            if ledger_error is not None
            and (existing is None or existing.status is JobStatus.running)
            else None
        )
        recovered_error_code = recovered_record.error_code or "workflow_execution_failed"
        close_and_reconcile_job_provider_calls(
            recovery_session,
            job_id=record.id,
            completed_at=recovered_record.completed_at,
            ledger_error=matching_ledger_error,
            fallback_error_code=recovered_error_code,
            fallback_error_message_safe=(
                WORKER_LEASE_LOST_PROVIDER_MESSAGE
                if recovered_error_code == "worker_lease_lost"
                else UNRECORDED_PROVIDER_OUTCOME_MESSAGE
            ),
            emit_terminal_workflow_event=False,
        )

        if record.consumption_mode is JobConsumptionMode.reserved:
            release_execution(recovery_session, record.id)


def _recover_canceled_workflow_row_after_rollback(
    recovery_session_factory: Any,
    record: JobRecord,
    *,
    failed_step: _WorkflowFailedStepRecovery | None,
    ledger_error: ProviderCallLedgerError | None = None,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        repository = JobRepository(recovery_session)
        existing = repository.get(record.id, for_update=True)
        if _recover_existing_terminal_job(
            recovery_session, record, existing, ledger_error=ledger_error
        ):
            return
        if existing is None or existing.status is not JobStatus.running:
            return

        recovered_metadata = {
            **dict(record.metadata),
            "workflow_state": _sanitize_workflow_state_for_recovery(
                record.metadata.get("workflow_state"),
                action_run_repository=ActionRunRepository(recovery_session),
                artifact_repository=ArtifactRepository(recovery_session),
                failed_step=failed_step,
            ),
        }
        recovered_record = replace(
            existing,
            status=JobStatus.canceled,
            completed_at=record.completed_at or existing.completed_at or utc_now(),
            metadata=recovered_metadata,
        )
        stored = repository.mark_canceled(recovered_record)

        close_and_reconcile_job_provider_calls(
            recovery_session,
            job_id=record.id,
            completed_at=stored.completed_at,
            ledger_error=ledger_error,
            fallback_error_code="workflow_execution_cancelled",
            emit_terminal_workflow_event=False,
        )

        if record.consumption_mode is JobConsumptionMode.reserved:
            release_execution(recovery_session, record.id)


def _recover_skipped_action_run_row_after_rollback(
    recovery_session_factory: Any,
    record: ActionRunRecord,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        existing_job = JobRepository(recovery_session).get(record.job_id, for_update=True)
        if existing_job is not None and existing_job.status in _TERMINAL_JOB_STATUSES:
            return
        action_run_repository = ActionRunRepository(recovery_session)
        if action_run_repository.get(record.id, for_update=True) is None:
            action_run_repository.create(record)


def _recover_succeeded_workflow_row_after_rollback(
    recovery_session_factory: Any,
    record: JobRecord,
    *,
    final_result: FinalExecutionResult | None = None,
    config_registry: ConfigRegistry | None = None,
) -> None:
    if record.consumption_mode is JobConsumptionMode.reserved:
        if final_result is None or config_registry is None:
            raise RuntimeError("metered recovery requires the validated final candidate")
        try:
            with transaction_boundary(recovery_session_factory) as recovery_session:
                transition = finalize_success(
                    recovery_session, record.id, final_result, config_registry=config_registry
                )
                enqueue_exhaustion(recovery_session, transition)
                if transition.applied and transition.reservation.state is ReservationState.released:
                    # Expiry can win after execution rollback. Retain only recovered child
                    # links for causal backfill; preserve the winning terminal decision.
                    repository = JobRepository(recovery_session)
                    terminal = repository.get(record.id)
                    assert terminal is not None
                    repository.update(
                        _rebuild_failed_workflow_record_for_recovery(
                            replace(
                                terminal,
                                metadata={
                                    **dict(terminal.metadata),
                                    "workflow_state": record.metadata.get("workflow_state"),
                                },
                            ),
                            action_run_repository=ActionRunRepository(recovery_session),
                            artifact_repository=ArtifactRepository(recovery_session),
                            failed_step=None,
                        )
                    )
                reconcile_job_provider_history(
                    recovery_session,
                    job_id=record.id,
                    emit_terminal_workflow_event=False,
                )
        except Exception:
            # A failed/unknown recovery is resolved from durable state again. Preserve child
            # history and causal backfill even when publication itself cannot be recovered.
            _recover_failed_workflow_row_after_rollback(
                recovery_session_factory,
                replace(
                    record,
                    status=JobStatus.failed,
                    result_artifact_id=None,
                    error_code=FINALIZATION_RECOVERY_ERROR,
                    error_message_safe="Workflow finalization failed.",
                ),
                failed_step=None,
            )
            _recover_failed_workflow_events_after_rollback(
                recovery_session_factory, record.id, error_code=FINALIZATION_RECOVERY_ERROR
            )
            raise
        return
    with transaction_boundary(recovery_session_factory) as recovery_session:
        repository = JobRepository(recovery_session)
        artifact_repository = ArtifactRepository(recovery_session)

        existing = repository.get(record.id, for_update=True)
        if _recover_existing_terminal_job(
            recovery_session, record, existing, ledger_error=None
        ):
            return

        # jobs.result_artifact_id has no DB-level FK constraint, and unlike
        # mark_succeeded(), the create() branch below doesn't validate it on
        # its own. If the artifact's own recovery callback (phase artifact_rows) fails
        # or is skipped, this callback still runs afterward (recovery callbacks keep
        # going after a sibling failure) and would otherwise silently persist a
        # succeeded job with a result_artifact_id that points nowhere.
        _require_recoverable_result_artifact(record, artifact_repository)

        if existing is None:
            repository.create(record)
        elif existing.status is JobStatus.running:
            repository.mark_succeeded(record)
        else:
            raise RuntimeError(
                f"job {record.id} cannot recover succeeded workflow from {existing.status.value}"
            )
        reconcile_job_provider_history(
            recovery_session,
            job_id=record.id,
            emit_terminal_workflow_event=False,
        )


def _require_recoverable_result_artifact(
    record: JobRecord,
    artifact_repository: ArtifactRepository,
) -> None:
    artifact_id = record.result_artifact_id
    if not isinstance(artifact_id, str) or not artifact_id:
        raise RuntimeError(
            f"job {record.id} cannot recover succeeded workflow without a result_artifact_id"
        )
    artifact = artifact_repository.get(artifact_id)
    if artifact is None:
        raise RuntimeError(
            f"job {record.id} cannot recover succeeded workflow: "
            f"result artifact {artifact_id} was not recovered"
        )
    if artifact.job_id != record.id or artifact.scenario_session_id != record.scenario_session_id:
        raise RuntimeError(
            f"job {record.id} cannot recover succeeded workflow: "
            f"result artifact {artifact_id} does not belong to this job"
        )


def _recover_succeeded_workflow_events_after_rollback(
    recovery_session_factory: Any,
    job_id: str,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        _emit_recovered_workflow_events(
            recovery_session,
            job_id=job_id,
            terminal_event_type="workflow.succeeded",
            terminal_error_code=None,
        )


def _recover_failed_workflow_events_after_rollback(
    recovery_session_factory: Any,
    job_id: str,
    *,
    error_code: str,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        _emit_recovered_workflow_events(
            recovery_session,
            job_id=job_id,
            terminal_event_type="workflow.failed",
            terminal_error_code=error_code,
        )


def _recover_canceled_workflow_events_after_rollback(
    recovery_session_factory: Any,
    job_id: str,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        _emit_recovered_workflow_events(
            recovery_session,
            job_id=job_id,
            terminal_event_type="workflow.canceled",
            terminal_error_code=None,
        )


@dataclass(frozen=True)
class _WorkflowFailedStepRecovery:
    step_id: str
    action_type: str
    action_config_id: str
    retry_count: int
    attempt_count: int
    error_code: str
    action_run_id: str | None
    started_event_emitted: bool


def _rebuild_failed_workflow_record_for_recovery(
    record: JobRecord,
    *,
    action_run_repository: ActionRunRepository,
    artifact_repository: ArtifactRepository,
    failed_step: _WorkflowFailedStepRecovery | None,
) -> JobRecord:
    metadata = dict(record.metadata)
    metadata["workflow_state"] = _sanitize_workflow_state_for_recovery(
        metadata.get("workflow_state"),
        action_run_repository=action_run_repository,
        artifact_repository=artifact_repository,
        failed_step=failed_step,
    )
    return replace(
        record,
        result_artifact_id=None,
        metadata=metadata,
    )


def _sanitize_workflow_state_for_recovery(
    workflow_state: Any,
    *,
    action_run_repository: ActionRunRepository,
    artifact_repository: ArtifactRepository,
    failed_step: _WorkflowFailedStepRecovery | None,
) -> dict[str, Any]:
    raw_steps = workflow_state.get("steps") if isinstance(workflow_state, Mapping) else None
    recovered_steps: dict[str, Any] = {}
    if isinstance(raw_steps, Mapping):
        for step_id, raw_step_state in raw_steps.items():
            if not isinstance(raw_step_state, Mapping):
                continue
            recovered_steps[str(step_id)] = _sanitize_workflow_step_state_for_recovery(
                raw_step_state,
                action_run_repository=action_run_repository,
                artifact_repository=artifact_repository,
            )

    if failed_step is not None and failed_step.step_id not in recovered_steps:
        persisted_action_run_id = _existing_action_run_id(
            failed_step.action_run_id,
            action_run_repository,
        )
        recovered_steps[failed_step.step_id] = {
            "status": ActionRunStatus.failed.value,
            "retry_count": failed_step.retry_count,
            "attempt_count": failed_step.attempt_count,
            "action_type": failed_step.action_type,
            "action_config_id": failed_step.action_config_id,
            "last_action_run_id": persisted_action_run_id,
            "output_artifact_id": None,
            "skip_reason": None,
            "error_code": failed_step.error_code,
            "started_event_emitted": failed_step.started_event_emitted,
        }

    persisted_step_order = _extract_persisted_step_order(workflow_state)
    recovered_step_order: list[str] = []
    for step_id in persisted_step_order or list(recovered_steps):
        if step_id in recovered_steps and step_id not in recovered_step_order:
            recovered_step_order.append(step_id)
    for step_id in recovered_steps:
        if step_id not in recovered_step_order:
            recovered_step_order.append(step_id)

    return {
        "steps": recovered_steps,
        "step_order": recovered_step_order,
        "context": (
            normalize_mapping(workflow_state.get("context", {}))
            if isinstance(workflow_state, Mapping)
            and isinstance(workflow_state.get("context"), Mapping)
            else {}
        ),
        "last_successful_step_id": _optional_str(
            workflow_state.get("last_successful_step_id")
            if isinstance(workflow_state, Mapping)
            else None
        ),
        "last_successful_output_artifact_id": _existing_artifact_id(
            (
                workflow_state.get("last_successful_output_artifact_id")
                if isinstance(workflow_state, Mapping)
                else None
            ),
            artifact_repository,
        ),
        "final_output_source": _optional_str(
            workflow_state.get("final_output_source")
            if isinstance(workflow_state, Mapping)
            else None
        ),
        "result_artifact_id": None,
    }


def _sanitize_workflow_step_state_for_recovery(
    raw_step_state: Mapping[str, Any],
    *,
    action_run_repository: ActionRunRepository,
    artifact_repository: ArtifactRepository,
) -> dict[str, Any]:
    recovered_step = {
        "status": _optional_str(raw_step_state.get("status")) or ActionRunStatus.failed.value,
        "retry_count": _optional_int(raw_step_state.get("retry_count")) or 0,
        "attempt_count": _optional_int(raw_step_state.get("attempt_count")) or 0,
        "action_type": _optional_str(raw_step_state.get("action_type")),
        "action_config_id": _optional_str(raw_step_state.get("action_config_id")),
        "last_action_run_id": _existing_action_run_id(
            raw_step_state.get("last_action_run_id"),
            action_run_repository,
        ),
        "output_artifact_id": _existing_artifact_id(
            raw_step_state.get("output_artifact_id"),
            artifact_repository,
        ),
        "skip_reason": _optional_str(raw_step_state.get("skip_reason")),
    }
    error_code = _optional_str(raw_step_state.get("error_code"))
    if error_code is not None:
        recovered_step["error_code"] = error_code
    output_mapping_applied = raw_step_state.get("output_mapping_applied")
    if output_mapping_applied is not None:
        recovered_step["output_mapping_applied"] = output_mapping_applied
    recovered_step["started_event_emitted"] = _step_started_event_emitted(
        raw_step_state,
        recovered_step["status"],
    )
    return recovered_step


@dataclass(frozen=True)
class JobProviderReconciliationResult:
    closed_calls: int
    job: JobRecord | None
    timestamp_sequencer: ReplayTimestampSequencer | None


def close_and_reconcile_job_provider_calls(
    session: Session,
    *,
    job_id: str,
    completed_at: datetime | None,
    ledger_error: ProviderCallLedgerError | None = None,
    fallback_error_code: str = "workflow_execution_failed",
    fallback_error_message_safe: str = UNRECORDED_PROVIDER_OUTCOME_MESSAGE,
    emit_terminal_workflow_event: bool = False,
) -> JobProviderReconciliationResult:
    """Close stranded running provider calls and reconcile rolled-back action/step history.

    Must be called under the job row lock inside the transaction committing job failure,
    cancellation, or already-terminal replay. Acquires the per-job ledger advisory lock,
    closes any still-`running` durable `provider_calls` rows, reconstructs any missing
    `action_runs` and `jobs.metadata.workflow_state` steps from durable provider call
    dimensions (never inventing missing artifacts), and replays missing workflow/step/
    action/provider lifecycle events in causal order within the same transaction.
    """
    closed = close_job_provider_calls(
        session,
        job_id=job_id,
        completed_at=completed_at,
        ledger_error=ledger_error,
        fallback_error_code=fallback_error_code,
        fallback_error_message_safe=fallback_error_message_safe,
    )
    reconciled_job, timestamp_sequencer = reconcile_job_provider_history(
        session,
        job_id=job_id,
        fallback_error_code=fallback_error_code,
        emit_terminal_workflow_event=emit_terminal_workflow_event,
    )
    return JobProviderReconciliationResult(
        closed_calls=closed,
        job=reconciled_job,
        timestamp_sequencer=timestamp_sequencer,
    )


def reconcile_job_provider_history(
    session: Session,
    *,
    job_id: str,
    fallback_error_code: str = "workflow_execution_failed",
    emit_terminal_workflow_event: bool = False,
) -> tuple[JobRecord | None, ReplayTimestampSequencer | None]:
    """Idempotently reconstruct missing action/step ledger rows and replay correlated events."""
    job_repository = JobRepository(session)
    job = job_repository.get(job_id)
    provider_calls = ProviderCallRepository(session).list_for_job(job_id)
    if not provider_calls:
        return job, None
    if job is None:
        replay_job_provider_events(session, job_id=job_id)
        return None, None

    action_groups = _group_provider_calls_by_action_run(provider_calls)
    step_order = _reconstruct_missing_action_runs_from_provider_calls(
        session,
        job=job,
        action_groups=action_groups,
        fallback_error_code=fallback_error_code,
    )
    _bind_reconstructed_atom_lab_action_run(session, job=job)
    job = _reconstruct_workflow_state_from_action_runs(
        session,
        job=job,
        step_order=step_order,
        fallback_error_code=fallback_error_code,
    )

    terminal_event_type: str | None = None
    terminal_error_code: str | None = None
    if emit_terminal_workflow_event:
        terminal_event_type = {
            JobStatus.succeeded: "workflow.succeeded",
            JobStatus.failed: "workflow.failed",
            JobStatus.canceled: "workflow.canceled",
        }.get(job.status)
        if job.status is JobStatus.failed:
            terminal_error_code = job.error_code or fallback_error_code

    timestamp_sequencer = _emit_recovered_workflow_events(
        session,
        job_id=job.id,
        terminal_event_type=terminal_event_type,
        terminal_error_code=terminal_error_code,
        step_order=step_order,
    )
    return job_repository.get(job.id) or job, timestamp_sequencer


def _group_provider_calls_by_action_run(
    provider_calls: list[ProviderCallRecord],
) -> list[tuple[str, str, list[ProviderCallRecord]]]:
    calls_by_action_run: dict[str, list[ProviderCallRecord]] = {}
    for call in provider_calls:
        calls_by_action_run.setdefault(call.action_run_id, []).append(call)
    groups: list[tuple[str, str, list[ProviderCallRecord]]] = []
    for action_run_id, calls in calls_by_action_run.items():
        ordered_calls = sorted(
            calls,
            key=lambda c: (c.physical_call_index, c.created_at, c.id),
        )
        groups.append((action_run_id, ordered_calls[0].step_id, ordered_calls))
    return groups


def _reconstruct_missing_action_runs_from_provider_calls(
    session: Session,
    *,
    job: JobRecord,
    action_groups: list[tuple[str, str, list[ProviderCallRecord]]],
    fallback_error_code: str,
) -> list[str]:
    action_run_repository = ActionRunRepository(session)
    step_order: list[str] = []
    for index, (action_run_id, step_id, action_calls) in enumerate(action_groups):
        later_groups = action_groups[index + 1 :]
        has_later_attempt_same_step = any(
            later_step_id == step_id for _, later_step_id, _ in later_groups
        )
        has_later_step = any(later_step_id != step_id for _, later_step_id, _ in later_groups)
        status, error_code = _reconstructed_action_run_outcome(
            action_calls,
            job=job,
            fallback_error_code=fallback_error_code,
            has_later_attempt_same_step=has_later_attempt_same_step,
            has_later_step=has_later_step,
        )
        first_call = action_calls[0]
        last_call = action_calls[-1]
        existing = action_run_repository.get(action_run_id)
        if existing is None:
            started_at = first_call.started_at or first_call.created_at
            completed_at = (
                last_call.completed_at or job.completed_at or last_call.started_at or started_at
            )
            created = action_run_repository.create(
                ActionRunRecord(
                    id=action_run_id,
                    tenant_id=first_call.tenant_id,
                    region=first_call.region,
                    product_id=first_call.product_id,
                    frontend_id=first_call.frontend_id,
                    scenario_session_id=first_call.scenario_session_id,
                    job_id=first_call.job_id,
                    workflow_id=first_call.workflow_id,
                    step_id=first_call.step_id,
                    action_type=first_call.action_type,
                    action_config_id=first_call.action_config_id,
                    status=status,
                    input_artifact_id=None,
                    output_artifact_id=None,
                    error_code=error_code,
                    created_at=started_at,
                    started_at=started_at,
                    completed_at=completed_at,
                    metadata=_reconstructed_action_run_metadata(
                        first_call,
                        next((call for call in reversed(action_calls)
                              if call.metadata.get("call_purpose") != CONTEXTUAL_REVIEW_PURPOSE),
                             first_call),
                        job,
                    ),
                )
            )
            resolved_step_id = created.step_id
        else:
            if existing.status in {
                ActionRunStatus.created,
                ActionRunStatus.running,
            } and job.status in {JobStatus.failed, JobStatus.canceled}:
                action_run_repository.update(
                    replace(
                        existing,
                        status=status,
                        error_code=error_code,
                        completed_at=(
                            existing.completed_at
                            or last_call.completed_at
                            or job.completed_at
                            or utc_now()
                        ),
                    )
                )
            resolved_step_id = existing.step_id
        if resolved_step_id not in step_order:
            step_order.append(resolved_step_id)
    return step_order


def _reconstructed_action_run_outcome(
    action_calls: list[ProviderCallRecord],
    *,
    job: JobRecord,
    fallback_error_code: str,
    has_later_attempt_same_step: bool,
    has_later_step: bool,
) -> tuple[ActionRunStatus, str | None]:
    last_call = action_calls[-1]
    if last_call.status in {ProviderCallStatus.failed, ProviderCallStatus.timed_out}:
        if job.status is JobStatus.canceled and last_call.error_code in {
            None,
            "workflow_execution_cancelled",
        }:
            return ActionRunStatus.failed, "action_execution_cancelled"
        return (
            ActionRunStatus.failed,
            last_call.error_code or job.error_code or fallback_error_code,
        )
    if has_later_attempt_same_step:
        return ActionRunStatus.failed, "action_execution_failed"
    if has_later_step or job.status is JobStatus.succeeded:
        return ActionRunStatus.succeeded, None
    if job.status is JobStatus.canceled:
        return ActionRunStatus.failed, "action_execution_cancelled"
    return ActionRunStatus.failed, job.error_code or fallback_error_code


def _reconstructed_action_run_metadata(
    first_call: ProviderCallRecord,
    last_call: ProviderCallRecord,
    job: JobRecord,
) -> dict[str, Any]:
    request_metadata = first_call.metadata.get("request_metadata")
    if not isinstance(request_metadata, Mapping):
        request_metadata = {}
    metadata: dict[str, Any] = {
        "workflow_version": first_call.workflow_version,
        "guest_id": metadata_str(request_metadata, "guest_id")
        or metadata_str(job.metadata, "guest_id"),
        "user_id": metadata_str(request_metadata, "user_id")
        or metadata_str(job.metadata, "user_id"),
        "scenario_chain_id": (
            metadata_str(request_metadata, "scenario_chain_id")
            or metadata_str(job.metadata, "scenario_chain_id")
        ),
        "handoff_id": (
            metadata_str(request_metadata, "handoff_id")
            or metadata_str(job.metadata, "handoff_id")
        ),
        "acquisition_source": (
            metadata_str(request_metadata, "acquisition_source")
            or metadata_str(job.metadata, "acquisition_source")
        ),
        "provider_policy_ref": last_call.provider_policy_ref,
        "provider": last_call.provider,
        "model": last_call.model,
        "reconstructed_from_provider_calls": True,
    }
    prompt_ref = metadata_str(first_call.metadata, "prompt_ref")
    if prompt_ref is not None:
        metadata["prompt_ref"] = prompt_ref
    return metadata


def _bind_reconstructed_atom_lab_action_run(
    session: Session,
    *,
    job: JobRecord,
) -> None:
    atom_lab_repository = AtomLabRunRepository(session)
    atom_lab_run = atom_lab_repository.get_by_job_id(job.id)
    if atom_lab_run is None or atom_lab_run.action_run_id is not None:
        return
    step_runs = ActionRunRepository(session).list_for_job_step(job.id, atom_lab_run.step_id)
    if step_runs:
        atom_lab_repository.bind_runtime_ids(atom_lab_run.id, action_run_id=step_runs[-1].id)


def _reconstruct_workflow_state_from_action_runs(
    session: Session,
    *,
    job: JobRecord,
    step_order: list[str],
    fallback_error_code: str,
) -> JobRecord:
    action_run_repository = ActionRunRepository(session)
    existing_workflow_state = job.metadata.get("workflow_state")
    existing_mapping = (
        existing_workflow_state if isinstance(existing_workflow_state, Mapping) else {}
    )
    raw_steps = existing_mapping.get("steps")
    steps: dict[str, dict[str, Any]] = {}
    if isinstance(raw_steps, Mapping):
        for step_id, step_state in raw_steps.items():
            if isinstance(step_id, str) and isinstance(step_state, Mapping):
                steps[step_id] = dict(step_state)

    last_successful_step_id = _optional_str(existing_mapping.get("last_successful_step_id"))
    last_successful_output_artifact_id = _optional_str(
        existing_mapping.get("last_successful_output_artifact_id")
    )
    changed = not isinstance(existing_workflow_state, Mapping)

    for step_id in step_order:
        step_action_runs = action_run_repository.list_for_job_step(job.id, step_id)
        if not step_action_runs:
            continue
        last_action_run = step_action_runs[-1]
        existing_step = steps.get(step_id)
        existing_status = (
            _optional_str(existing_step.get("status")) if existing_step is not None else None
        )
        existing_attempts = (
            (_optional_int(existing_step.get("attempt_count")) or 0)
            if existing_step is not None
            else 0
        )
        needs_reconcile = (
            existing_step is None
            or existing_step.get("last_action_run_id") is None
            or existing_status in {ActionRunStatus.created.value, ActionRunStatus.running.value}
            or (
                len(step_action_runs) > existing_attempts
                and existing_step.get("last_action_run_id") != last_action_run.id
            )
        )
        if not needs_reconcile:
            continue
        step_entry: dict[str, Any] = {
            "status": last_action_run.status.value,
            "retry_count": max(0, len(step_action_runs) - 1),
            "attempt_count": len(step_action_runs),
            "action_type": last_action_run.action_type,
            "action_config_id": last_action_run.action_config_id,
            "last_action_run_id": last_action_run.id,
            "output_artifact_id": last_action_run.output_artifact_id,
            "skip_reason": None,
            "started_event_emitted": True,
        }
        if last_action_run.status is ActionRunStatus.failed:
            step_entry["error_code"] = (
                "workflow_execution_cancelled"
                if job.status is JobStatus.canceled
                else (last_action_run.error_code or job.error_code or fallback_error_code)
            )
        elif last_action_run.status is ActionRunStatus.succeeded:
            last_successful_step_id = step_id
            last_successful_output_artifact_id = last_action_run.output_artifact_id
        steps[step_id] = step_entry
        changed = True

    existing_step_order = _extract_persisted_step_order(existing_mapping)
    merged_step_order = _merge_reconstructed_step_order(
        existing_step_order=existing_step_order,
        reconstructed_step_order=step_order,
        steps=steps,
        job_id=job.id,
        action_run_repository=action_run_repository,
        provider_call_repository=ProviderCallRepository(session),
    )
    if merged_step_order != existing_step_order:
        changed = True

    if not changed:
        return job

    updated_workflow_state = {
        "steps": steps,
        "step_order": merged_step_order,
        "context": (
            normalize_mapping(existing_mapping.get("context", {}))
            if isinstance(existing_mapping.get("context"), Mapping)
            else {}
        ),
        "last_successful_step_id": last_successful_step_id,
        "last_successful_output_artifact_id": last_successful_output_artifact_id,
        "final_output_source": _optional_str(existing_mapping.get("final_output_source")),
        "result_artifact_id": (
            _optional_str(existing_mapping.get("result_artifact_id"))
            if "result_artifact_id" in existing_mapping
            else job.result_artifact_id
        ),
    }
    return JobRepository(session).update(
        replace(
            job,
            metadata={**dict(job.metadata), "workflow_state": updated_workflow_state},
        )
    )


def _merge_reconstructed_step_order(
    *,
    existing_step_order: list[str],
    reconstructed_step_order: Sequence[str],
    steps: Mapping[str, Any],
    job_id: str,
    action_run_repository: ActionRunRepository,
    provider_call_repository: ProviderCallRepository,
) -> list[str]:
    base_order = existing_step_order or (
        _durable_step_order_for_job(
            job_id,
            action_run_repository=action_run_repository,
            provider_call_repository=provider_call_repository,
        )
        if steps
        else []
    )
    merged: list[str] = []
    for candidate in (*base_order, *reconstructed_step_order, *steps):
        if candidate in steps and candidate not in merged:
            merged.append(candidate)
    return merged


def _extract_persisted_step_order(workflow_state: Any) -> list[str]:
    if not isinstance(workflow_state, Mapping):
        return []
    raw_order = workflow_state.get("step_order")
    if not isinstance(raw_order, list):
        return []
    ordered: list[str] = []
    for item in raw_order:
        if isinstance(item, str) and item and item not in ordered:
            ordered.append(item)
    return ordered


def _durable_step_order_for_job(
    job_id: str,
    *,
    action_run_repository: ActionRunRepository,
    provider_call_repository: ProviderCallRepository,
) -> list[str]:
    first_seen: dict[str, tuple[datetime, int, str]] = {}
    for call in provider_call_repository.list_for_job(job_id):
        key = (call.started_at or call.created_at, 0, call.id)
        existing = first_seen.get(call.step_id)
        if existing is None or key < existing:
            first_seen[call.step_id] = key
    for action_run in action_run_repository.list_for_job(job_id):
        key = (action_run.started_at or action_run.created_at, 1, action_run.id)
        existing = first_seen.get(action_run.step_id)
        if existing is None or key < existing:
            first_seen[action_run.step_id] = key
    return [step_id for step_id, _ in sorted(first_seen.items(), key=lambda item: item[1])]


def _ordered_recovered_step_ids(
    raw_steps: Mapping[str, Any],
    *,
    workflow_state: Mapping[str, Any],
    job_id: str,
    action_run_repository: ActionRunRepository,
    provider_call_repository: ProviderCallRepository,
    explicit_step_order: Sequence[str] | None = None,
) -> list[str]:
    valid_steps = {
        step_id: raw_step_state
        for step_id, raw_step_state in raw_steps.items()
        if isinstance(step_id, str) and isinstance(raw_step_state, Mapping)
    }
    ordered: list[str] = []

    def _append_valid(candidates: Sequence[str]) -> None:
        for step_id in candidates:
            if step_id in valid_steps and step_id not in ordered:
                ordered.append(step_id)

    _append_valid(_extract_persisted_step_order(workflow_state))
    if explicit_step_order:
        _append_valid(explicit_step_order)
    if len(ordered) < len(valid_steps):
        _append_valid(
            _durable_step_order_for_job(
                job_id,
                action_run_repository=action_run_repository,
                provider_call_repository=provider_call_repository,
            )
        )
    if len(ordered) < len(valid_steps):
        remaining = [step_id for step_id in valid_steps if step_id not in ordered]
        remaining.sort(
            key=lambda step_id: (
                1
                if _optional_str(valid_steps[step_id].get("status"))
                == ActionRunStatus.failed.value
                else 0
            )
        )
        ordered.extend(remaining)
    return ordered


def _resolve_recovered_terminal_event(
    record: JobRecord,
    *,
    terminal_event_type: str | None,
    terminal_error_code: str | None,
) -> tuple[str | None, str | None]:
    if terminal_event_type is None:
        return None, None
    expected_terminal = {
        JobStatus.succeeded: "workflow.succeeded",
        JobStatus.failed: "workflow.failed",
        JobStatus.canceled: "workflow.canceled",
    }.get(record.status)
    if expected_terminal is not None:
        resolved_error_code = (
            (record.error_code or terminal_error_code)
            if record.status is JobStatus.failed
            else None
        )
        return expected_terminal, resolved_error_code
    if record.consumption_mode is JobConsumptionMode.reserved:
        return None, None
    return terminal_event_type, terminal_error_code


def _emit_recovered_workflow_events(
    recovery_session: Session,
    *,
    job_id: str,
    terminal_event_type: str | None,
    terminal_error_code: str | None,
    step_order: Sequence[str] | None = None,
) -> ReplayTimestampSequencer:
    repository = JobRepository(recovery_session)
    action_run_repository = ActionRunRepository(recovery_session)
    provider_call_repository = ProviderCallRepository(recovery_session)
    artifact_repository = ArtifactRepository(recovery_session)
    event_log_repository = EventLogRepository(recovery_session)
    event_emitter = EventEmitter(event_log_repository)
    timestamp_sequencer = ReplayTimestampSequencer()

    record = repository.get(job_id)
    if record is None:
        return timestamp_sequencer

    terminal_event_type, terminal_error_code = _resolve_recovered_terminal_event(
        record,
        terminal_event_type=terminal_event_type,
        terminal_error_code=terminal_error_code,
    )

    workflow_started_event = event_log_repository.find_event(
        event_type="workflow.started",
        job_id=record.id,
    )
    if workflow_started_event is None:
        preferred_timestamp = record.started_at or record.created_at
        event_emitter.emit(
            "workflow.started",
            _context_from_record(record),
            properties={"workflow_version": record.workflow_version},
            timestamp=timestamp_sequencer.next(preferred_timestamp),
            replay=True,
        )
    else:
        sequence_existing_replay_event(
            event_log_repository,
            timestamp_sequencer,
            workflow_started_event,
        )

    workflow_state = record.metadata.get("workflow_state")
    raw_steps = workflow_state.get("steps") if isinstance(workflow_state, Mapping) else None
    if isinstance(workflow_state, Mapping) and isinstance(raw_steps, Mapping):
        for step_id in _ordered_recovered_step_ids(
            raw_steps,
            workflow_state=workflow_state,
            job_id=record.id,
            action_run_repository=action_run_repository,
            provider_call_repository=provider_call_repository,
            explicit_step_order=step_order,
        ):
            raw_step_state = raw_steps[step_id]
            _emit_recovered_workflow_step_event(
                event_log_repository,
                record,
                step_id=step_id,
                raw_step_state=raw_step_state,
                action_run_repository=action_run_repository,
                provider_call_repository=provider_call_repository,
                artifact_repository=artifact_repository,
                timestamp_sequencer=timestamp_sequencer,
            )

    if terminal_event_type is None:
        return timestamp_sequencer
    terminal_event = event_log_repository.find_event(
        event_type=terminal_event_type,
        job_id=record.id,
    )
    if terminal_event is not None:
        terminal_event = sequence_existing_replay_event(
            event_log_repository,
            timestamp_sequencer,
            terminal_event,
        )
        if record.completed_at is None or record.completed_at < terminal_event.timestamp:
            repository.update(replace(record, completed_at=terminal_event.timestamp))
        return timestamp_sequencer

    terminal_timestamp = timestamp_sequencer.next(
        record.completed_at or record.started_at or record.created_at
    )
    if record.completed_at is None or record.completed_at < terminal_timestamp:
        record = repository.update(replace(record, completed_at=terminal_timestamp))

    terminal_properties: dict[str, Any] = {
        "workflow_version": record.workflow_version,
    }
    if terminal_error_code is not None:
        terminal_properties["error_code"] = terminal_error_code
    event_emitter.emit(
        terminal_event_type,
        _context_from_record(record),
        result_status=record.status.value,
        properties=terminal_properties,
        timestamp=terminal_timestamp,
        replay=True,
    )
    return timestamp_sequencer


def _emit_recovered_workflow_step_event(
    event_log_repository: EventLogRepository,
    record: JobRecord,
    *,
    step_id: str,
    raw_step_state: Mapping[str, Any],
    action_run_repository: ActionRunRepository,
    provider_call_repository: ProviderCallRepository,
    artifact_repository: ArtifactRepository,
    timestamp_sequencer: ReplayTimestampSequencer,
) -> None:
    event_emitter = EventEmitter(event_log_repository)
    retry_count = _optional_int(raw_step_state.get("retry_count")) or 0
    attempt_count = _optional_int(raw_step_state.get("attempt_count")) or 0
    step_context = enrich_event_context(
        _context_from_record(record),
        step_id=step_id,
        action_type=_optional_str(raw_step_state.get("action_type")),
        action_config_id=_optional_str(raw_step_state.get("action_config_id")),
    )
    action_run_id = _optional_str(raw_step_state.get("last_action_run_id"))
    output_artifact_id = _optional_str(raw_step_state.get("output_artifact_id"))
    step_action_runs = action_run_repository.list_for_job_step(record.id, step_id)
    terminal_action_run = _resolved_terminal_action_run(
        step_action_runs,
        action_run_id=action_run_id,
        action_run_repository=action_run_repository,
    )
    initial_action_run = step_action_runs[0] if step_action_runs else terminal_action_run
    step_timestamp = _workflow_step_started_timestamp(record, initial_action_run)
    step_terminal_timestamp = _workflow_step_terminal_timestamp(record, terminal_action_run)
    step_failed_timestamp = _workflow_step_failed_timestamp(record, terminal_action_run)

    status = _optional_str(raw_step_state.get("status"))
    if status == ActionRunStatus.skipped.value:
        skipped_context = step_context
        if action_run_id is not None:
            skipped_context = enrich_event_context(
                skipped_context,
                action_run_id=action_run_id,
            )
        skipped_event = event_log_repository.find_event(
            event_type="workflow.step_skipped",
            job_id=record.id,
            step_id=step_id,
        )
        if skipped_event is None:
            preferred_timestamp = step_terminal_timestamp or step_timestamp
            event_emitter.emit(
                "workflow.step_skipped",
                skipped_context,
                result_status=ActionRunStatus.skipped.value,
                properties={
                    "step_id": step_id,
                    "retry_count": retry_count,
                    "skip_reason": _optional_str(raw_step_state.get("skip_reason")),
                },
                timestamp=timestamp_sequencer.next(preferred_timestamp),
                replay=True,
            )
        else:
            sequence_existing_replay_event(
                event_log_repository,
                timestamp_sequencer,
                skipped_event,
            )
        return

    if _step_started_event_emitted(raw_step_state, status):
        started_event = event_log_repository.find_event(
            event_type="workflow.step_started",
            job_id=record.id,
            step_id=step_id,
        )
        if started_event is None:
            event_emitter.emit(
                "workflow.step_started",
                step_context,
                properties={
                    "step_id": step_id,
                    "retry_count": retry_count,
                },
                timestamp=timestamp_sequencer.next(step_timestamp),
                replay=True,
            )
        else:
            sequence_existing_replay_event(
                event_log_repository,
                timestamp_sequencer,
                started_event,
            )

    for step_action_run in step_action_runs:
        _emit_recovered_action_events(
            event_log_repository,
            action_run_id=step_action_run.id,
            action_run_repository=action_run_repository,
            provider_call_repository=provider_call_repository,
            artifact_repository=artifact_repository,
            timestamp_sequencer=timestamp_sequencer,
        )

    event_context = step_context
    if action_run_id is not None:
        event_context = enrich_event_context(event_context, action_run_id=action_run_id)
    if output_artifact_id is not None and status == ActionRunStatus.succeeded.value:
        event_context = enrich_event_context(event_context, artifact_id=output_artifact_id)

    if status == ActionRunStatus.succeeded.value:
        succeeded_event = event_log_repository.find_event(
            event_type="workflow.step_succeeded",
            job_id=record.id,
            step_id=step_id,
        )
        if succeeded_event is None:
            event_emitter.emit(
                "workflow.step_succeeded",
                event_context,
                result_status=ActionRunStatus.succeeded.value,
                properties={
                    "step_id": step_id,
                    "retry_count": retry_count,
                    "attempt_count": attempt_count,
                    "output_artifact_id": output_artifact_id,
                },
                timestamp=timestamp_sequencer.next(step_terminal_timestamp),
                replay=True,
            )
        else:
            sequence_existing_replay_event(
                event_log_repository,
                timestamp_sequencer,
                succeeded_event,
            )
        return

    if status == ActionRunStatus.failed.value:
        failed_event = event_log_repository.find_event(
            event_type="workflow.step_failed",
            job_id=record.id,
            step_id=step_id,
        )
        if failed_event is None:
            event_emitter.emit(
                "workflow.step_failed",
                event_context,
                result_status=ActionRunStatus.failed.value,
                properties={
                    "step_id": step_id,
                    "retry_count": retry_count,
                    "attempt_count": attempt_count,
                    "error_code": _optional_str(raw_step_state.get("error_code")),
                },
                timestamp=timestamp_sequencer.next(step_failed_timestamp),
                replay=True,
            )
        else:
            sequence_existing_replay_event(
                event_log_repository,
                timestamp_sequencer,
                failed_event,
            )


def _optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_int(value: Any) -> int | None:
    return value if isinstance(value, int) else None


def _workflow_step_started_timestamp(
    record: JobRecord,
    action_run: ActionRunRecord | None,
) -> Any:
    return (
        (action_run.started_at if action_run is not None else None)
        or (action_run.created_at if action_run is not None else None)
        or record.started_at
        or record.created_at
    )


def _workflow_step_terminal_timestamp(
    record: JobRecord,
    action_run: ActionRunRecord | None,
) -> Any:
    return (
        (action_run.completed_at if action_run is not None else None)
        or _workflow_step_started_timestamp(record, action_run)
        or record.completed_at
        or record.created_at
    )


def _workflow_step_failed_timestamp(
    record: JobRecord,
    action_run: ActionRunRecord | None,
) -> Any:
    if action_run is None and record.completed_at is not None:
        return record.completed_at - timedelta(microseconds=1)
    return (
        (action_run.completed_at if action_run is not None else None)
        or record.completed_at
        or _workflow_step_started_timestamp(record, action_run)
        or record.created_at
    )


def _resolved_terminal_action_run(
    action_runs: list[ActionRunRecord],
    *,
    action_run_id: str | None,
    action_run_repository: ActionRunRepository,
) -> ActionRunRecord | None:
    if action_run_id is not None:
        for action_run in action_runs:
            if action_run.id == action_run_id:
                return action_run
        stored = action_run_repository.get(action_run_id)
        if stored is not None:
            return stored
    if action_runs:
        return action_runs[-1]
    return None


def _step_started_event_emitted(
    raw_step_state: Mapping[str, Any],
    status: str | None,
) -> bool:
    value = raw_step_state.get("started_event_emitted")
    if isinstance(value, bool):
        return value
    return status in {
        ActionRunStatus.failed.value,
        ActionRunStatus.succeeded.value,
    }


def _existing_artifact_id(
    artifact_id: Any,
    artifact_repository: ArtifactRepository,
) -> str | None:
    if not isinstance(artifact_id, str) or not artifact_id:
        return None
    artifact = artifact_repository.get(artifact_id)
    return None if artifact is None else artifact.id


def _existing_action_run_id(
    action_run_id: Any,
    action_run_repository: ActionRunRepository,
) -> str | None:
    if not isinstance(action_run_id, str) or not action_run_id:
        return None
    action_run = action_run_repository.get(action_run_id)
    return None if action_run is None else action_run.id


class _WorkflowExecutionState:
    def __init__(
        self,
        *,
        scenario_input: dict[str, Any],
        step_outputs: dict[str, Any],
        context: dict[str, Any],
        step_state: dict[str, dict[str, Any]],
    ) -> None:
        self.scenario_input = scenario_input
        self.step_outputs = step_outputs
        self.context = context
        self.step_state = step_state
        self.last_successful_step_id: str | None = None
        self.last_successful_output: dict[str, Any] | list[Any] | Any = None
        self.last_successful_output_artifact_id: str | None = None
        self.final_output_source: str | None = None
        self.result_artifact_id: str | None = None
        self.failed_step: _WorkflowFailedStepRecovery | None = None


def _normalize_output_payload(
    payload: dict[str, Any] | list[Any] | None,
) -> dict[str, Any] | list[Any] | None:
    if payload is None:
        return None
    if isinstance(payload, Mapping):
        return normalize_mapping(payload)
    return list(payload)
