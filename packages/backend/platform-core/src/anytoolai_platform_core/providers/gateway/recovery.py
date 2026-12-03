from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from anytoolai_platform_core.common.metadata import metadata_str
from anytoolai_platform_core.context.execution_context import ExecutionContext
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.events.replay import (
    ReplayTimestampSequencer,
    sequence_existing_replay_event,
)
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.providers.gateway.errors import (
    ProviderCallEventError,
    ProviderCallLedgerError,
)
from anytoolai_platform_core.providers.models import ProviderCallRecord, ProviderCallStatus
from anytoolai_platform_core.providers.repository import (
    ProviderCallRepository,
    acquire_provider_ledger_job_xact_lock,
)
from anytoolai_platform_core.storage.db import jobs_table
from anytoolai_platform_core.storage.transactions import transaction_boundary
from anytoolai_platform_core.workflows.models import JobStatus

_SESSION_LEDGER_ERROR_KEY = "provider_call_ledger_error"
_SESSION_PROVIDER_EVENT_ERROR_KEY = "provider_call_event_error"
_SESSION_CANCELLATION_KEY = "execution_cancelled_error"
_SESSION_STEP_ACTION_RUN_KEY = "execution_step_action_run"
_STEP_ACTION_RUN_TUPLE_LEN = 4
WORKER_LEASE_LOST_PROVIDER_MESSAGE = "Worker stopped before the provider outcome was recorded."
UNRECORDED_PROVIDER_OUTCOME_MESSAGE = "Provider call outcome could not be durably recorded."


def record_session_ledger_error(
    session: Session | None,
    ledger_error: ProviderCallLedgerError,
) -> None:
    if session is not None:
        session.info[_SESSION_LEDGER_ERROR_KEY] = ledger_error


def clear_session_ledger_error(session: Session | None) -> None:
    if session is not None:
        session.info.pop(_SESSION_LEDGER_ERROR_KEY, None)


def record_session_provider_event_error(
    session: Session | None,
    event_error: ProviderCallEventError,
) -> None:
    if session is not None:
        session.info[_SESSION_PROVIDER_EVENT_ERROR_KEY] = event_error


def clear_session_provider_event_error(session: Session | None) -> None:
    if session is not None:
        session.info.pop(_SESSION_PROVIDER_EVENT_ERROR_KEY, None)


def record_session_cancellation(
    session: Session | None,
    cancelled_error: asyncio.CancelledError | None = None,
) -> None:
    if session is None:
        return
    if not isinstance(session.info.get(_SESSION_CANCELLATION_KEY), asyncio.CancelledError):
        session.info[_SESSION_CANCELLATION_KEY] = (
            cancelled_error if cancelled_error is not None else asyncio.CancelledError()
        )


def clear_session_cancellation(session: Session | None) -> None:
    if session is not None:
        session.info.pop(_SESSION_CANCELLATION_KEY, None)


def record_session_step_action_run(
    session: Session | None,
    *,
    job_id: str,
    step_id: str,
    action_run_id: str,
    succeeded: bool = False,
) -> None:
    if session is not None:
        session.info[_SESSION_STEP_ACTION_RUN_KEY] = (
            job_id,
            step_id,
            action_run_id,
            succeeded,
        )


def clear_session_step_action_run(session: Session | None) -> None:
    if session is not None:
        session.info.pop(_SESSION_STEP_ACTION_RUN_KEY, None)


def extract_session_step_action_run_id(
    session: Session | None,
    *,
    job_id: str,
    step_id: str,
) -> str | None:
    if session is None:
        return None
    stored = session.info.get(_SESSION_STEP_ACTION_RUN_KEY)
    if (
        isinstance(stored, tuple)
        and len(stored) == _STEP_ACTION_RUN_TUPLE_LEN
        and stored[0] == job_id
        and stored[1] == step_id
        and isinstance(stored[2], str)
    ):
        return stored[2]
    return None


def is_session_step_action_succeeded(
    session: Session | None,
    *,
    job_id: str,
    step_id: str,
) -> bool:
    if session is None:
        return False
    stored = session.info.get(_SESSION_STEP_ACTION_RUN_KEY)
    return (
        isinstance(stored, tuple)
        and len(stored) == _STEP_ACTION_RUN_TUPLE_LEN
        and stored[0] == job_id
        and stored[1] == step_id
        and stored[3] is True
    )


def extract_session_cancellation(
    exc: BaseException | None,
    *,
    session: Session | None = None,
) -> asyncio.CancelledError | None:
    if isinstance(exc, asyncio.CancelledError):
        return exc
    if session is not None:
        stored = session.info.get(_SESSION_CANCELLATION_KEY)
        if isinstance(stored, asyncio.CancelledError):
            return stored
    return None


def extract_ledger_error(
    exc: BaseException | None,
    *,
    session: Session | None = None,
) -> ProviderCallLedgerError | None:
    seen: set[int] = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ProviderCallLedgerError):
            return current
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    if session is not None:
        stored = session.info.get(_SESSION_LEDGER_ERROR_KEY)
        if isinstance(stored, ProviderCallLedgerError):
            return stored
    return None


def extract_provider_event_error(
    exc: BaseException | None,
    *,
    session: Session | None = None,
) -> ProviderCallEventError | None:
    seen: set[int] = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ProviderCallEventError):
            return current
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    if session is not None:
        stored = session.info.get(_SESSION_PROVIDER_EVENT_ERROR_KEY)
        if isinstance(stored, ProviderCallEventError):
            return stored
    return None


def close_ledger_error_provider_call(
    session: Session,
    *,
    job_id: str,
    ledger_error: ProviderCallLedgerError,
    completed_at: datetime | None = None,
) -> int:
    return ProviderCallRepository(session).close_running_for_job(
        job_id,
        failure_kind=ledger_error.closure_failure_kind,
        error_code=ledger_error.code,
        error_message_safe=ledger_error.closure_error_message_safe,
        completed_at=completed_at,
        provider_call_id=ledger_error.provider_call_id,
    )


def replay_job_provider_events(
    session: Session,
    *,
    job_id: str,
) -> None:
    """Idempotently replay missing started/terminal provider events for all calls of `job_id`."""
    provider_call_repository = ProviderCallRepository(session)
    event_log_repository = EventLogRepository(session)
    for call in provider_call_repository.list_for_job(job_id):
        emit_recovered_provider_events(event_log_repository, call)


def close_job_provider_calls(
    session: Session,
    *,
    job_id: str,
    completed_at: datetime | None,
    ledger_error: ProviderCallLedgerError | None = None,
    fallback_error_code: str = "workflow_execution_failed",
    fallback_error_message_safe: str = UNRECORDED_PROVIDER_OUTCOME_MESSAGE,
) -> int:
    """Close stranded running provider calls for `job_id` under the per-job ledger lock.

    Must be called under the job row lock inside the transaction committing job failure,
    cancellation, or already-terminal replay. Acquires the per-job ledger advisory
    transaction lock first so concurrent independent durable starts either commit before
    our close UPDATE or wait until after our commit and reject the now-terminal job.
    Job-level callers should invoke `close_and_reconcile_job_provider_calls()` so any
    rolled-back `action_runs`, `workflow_state`, and lifecycle events are reconstructed
    before provider events are replayed.
    """
    acquire_provider_ledger_job_xact_lock(session, job_id)
    provider_call_repository = ProviderCallRepository(session)
    closed = 0
    if ledger_error is not None:
        closed += close_ledger_error_provider_call(
            session,
            job_id=job_id,
            ledger_error=ledger_error,
            completed_at=completed_at,
        )
    closed += provider_call_repository.close_running_for_job(
        job_id,
        failure_kind="outcome_unknown",
        error_code=fallback_error_code,
        error_message_safe=fallback_error_message_safe,
        completed_at=completed_at,
    )
    return closed


_TERMINAL_JOB_STATUSES = frozenset(
    {
        JobStatus.succeeded,
        JobStatus.failed,
        JobStatus.canceled,
    }
)
_TERMINAL_PROVIDER_CALL_STATUSES = frozenset(
    {
        ProviderCallStatus.succeeded,
        ProviderCallStatus.failed,
        ProviderCallStatus.timed_out,
    }
)


def recover_provider_call_row_after_rollback(
    recovery_session_factory: Any,
    record: ProviderCallRecord,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        job_status = recovery_session.execute(
            sa.select(jobs_table.c.status)
            .where(jobs_table.c.id == record.job_id)
            .with_for_update()
        ).scalar_one_or_none()
        if job_status in _TERMINAL_JOB_STATUSES:
            return
        repository = ProviderCallRepository(recovery_session)
        existing = repository.get(record.id)
        if existing is None:
            repository.create(record)
            return
        if existing.status in _TERMINAL_PROVIDER_CALL_STATUSES:
            return
        repository.update(record)


def recover_provider_call_events_after_rollback(
    recovery_session_factory: Any,
    provider_call_id: str,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        repository = ProviderCallRepository(recovery_session)
        stored = repository.get(provider_call_id)
        if stored is None:
            return
        emit_recovered_provider_events(
            EventLogRepository(recovery_session),
            stored,
        )


def emit_recovered_provider_events(
    event_log_repository: EventLogRepository,
    record: ProviderCallRecord,
    *,
    timestamp_sequencer: ReplayTimestampSequencer | None = None,
) -> None:
    event_emitter = EventEmitter(event_log_repository)
    context = _provider_event_context_from_record(
        record,
        pydantic_run_id=record.pydantic_run_id,
    )
    started_event = event_log_repository.find_event(
        event_type="provider.request_started",
        provider_call_id=record.id,
    )
    if started_event is None:
        preferred_timestamp = record.started_at or record.created_at
        event_emitter.emit(
            "provider.request_started",
            context,
            properties=_provider_event_properties_from_record(record),
            timestamp=(
                preferred_timestamp
                if timestamp_sequencer is None
                else timestamp_sequencer.next(preferred_timestamp)
            ),
            replay=True,
        )
    elif timestamp_sequencer is not None:
        sequence_existing_replay_event(
            event_log_repository,
            timestamp_sequencer,
            started_event,
        )

    if record.status is ProviderCallStatus.succeeded:
        succeeded_event = event_log_repository.find_event(
            event_type="provider.request_succeeded",
            provider_call_id=record.id,
        )
        if succeeded_event is None:
            preferred_timestamp = record.completed_at or record.started_at or record.created_at
            event_emitter.emit(
                "provider.request_succeeded",
                _provider_event_context_from_record(
                    record,
                    pydantic_run_id=record.pydantic_run_id,
                    litellm_response_id=record.litellm_response_id,
                ),
                result_status=record.status.value,
                properties=_provider_event_properties_from_record(
                    record,
                    pydantic_run_id=record.pydantic_run_id,
                    litellm_response_id=record.litellm_response_id,
                    total_tokens=record.total_tokens,
                    http_status=record.http_status,
                ),
                timestamp=(
                    preferred_timestamp
                    if timestamp_sequencer is None
                    else timestamp_sequencer.next(preferred_timestamp)
                ),
                replay=True,
            )
        elif timestamp_sequencer is not None:
            sequence_existing_replay_event(
                event_log_repository,
                timestamp_sequencer,
                succeeded_event,
            )
        return

    if record.status in (ProviderCallStatus.failed, ProviderCallStatus.timed_out):
        failed_event = event_log_repository.find_event(
            event_type="provider.request_failed",
            provider_call_id=record.id,
        )
        if failed_event is None:
            preferred_timestamp = record.completed_at or record.started_at or record.created_at
            event_emitter.emit(
                "provider.request_failed",
                _provider_event_context_from_record(
                    record,
                    pydantic_run_id=record.pydantic_run_id,
                ),
                result_status=record.status.value,
                properties=_provider_event_properties_from_record(
                    record,
                    pydantic_run_id=record.pydantic_run_id,
                    error_code=record.error_code,
                    failure_kind=record.failure_kind,
                ),
                timestamp=(
                    preferred_timestamp
                    if timestamp_sequencer is None
                    else timestamp_sequencer.next(preferred_timestamp)
                ),
                replay=True,
            )
        elif timestamp_sequencer is not None:
            sequence_existing_replay_event(
                event_log_repository,
                timestamp_sequencer,
                failed_event,
            )


def _provider_event_context_from_record(
    record: ProviderCallRecord,
    *,
    pydantic_run_id: str | None = None,
    litellm_response_id: str | None = None,
) -> ExecutionContext:
    request_metadata = record.metadata.get("request_metadata")
    if not isinstance(request_metadata, Mapping):
        request_metadata = {}
    return ExecutionContext(
        tenant_id=record.tenant_id,
        region=record.region,
        product_id=record.product_id,
        frontend_id=record.frontend_id,
        scenario_session_id=record.scenario_session_id,
        job_id=record.job_id,
        workflow_id=record.workflow_id,
        workflow_version=record.workflow_version,
        guest_id=metadata_str(request_metadata, "guest_id"),
        user_id=metadata_str(request_metadata, "user_id"),
        scenario_chain_id=metadata_str(request_metadata, "scenario_chain_id"),
        action_run_id=record.action_run_id,
        action_type=record.action_type,
        action_config_id=record.action_config_id,
        provider_policy_ref=record.provider_policy_ref,
        provider_call_id=record.id,
        provider=record.gateway_backend,
        model=record.gateway_model,
        physical_call_index=record.physical_call_index,
        pydantic_run_id=pydantic_run_id,
        litellm_response_id=litellm_response_id,
        handoff_id=metadata_str(request_metadata, "handoff_id"),
        acquisition_source=metadata_str(request_metadata, "acquisition_source"),
    )


def _provider_event_properties_from_record(
    record: ProviderCallRecord,
    *,
    pydantic_run_id: str | None = None,
    litellm_response_id: str | None = None,
    total_tokens: int | None = None,
    http_status: int | None = None,
    error_code: str | None = None,
    failure_kind: str | None = None,
) -> dict[str, Any]:
    return {
        "provider_call_id": record.id,
        "action_run_id": record.action_run_id,
        "provider_policy_ref": record.provider_policy_ref,
        "physical_call_index": record.physical_call_index,
        "semantic_attempt_index": record.semantic_attempt_index,
        "transport_attempt_index": record.transport_attempt_index,
        "pydantic_run_id": pydantic_run_id,
        "litellm_response_id": litellm_response_id,
        "total_tokens": total_tokens,
        "http_status": http_status,
        "failure_kind": failure_kind,
        "error_code": error_code,
    }
