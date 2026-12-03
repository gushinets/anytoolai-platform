from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from anytoolai_platform_core.artifacts.correlation import (
    artifact_execution_context_from_record,
)
from anytoolai_platform_core.artifacts.models import ArtifactRecord, ArtifactStatus
from anytoolai_platform_core.artifacts.repository import ArtifactRepository
from anytoolai_platform_core.common.storable_text import storable_text
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.events.replay import (
    ReplayTimestampSequencer,
    sequence_existing_replay_event,
)
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.storage.db import jobs_table
from anytoolai_platform_core.storage.transactions import (
    RollbackRecoveryPhase,
    register_rollback_recovery_callback,
    transaction_boundary,
)
from anytoolai_platform_core.workflows.models import JobStatus


class ArtifactService:
    def __init__(self, repository: ArtifactRepository, event_emitter: EventEmitter) -> None:
        self._repository = repository
        self._session = repository.session
        self._event_emitter = event_emitter

    def create(self, record: ArtifactRecord, *, recover: bool = True) -> ArtifactRecord:
        stored = self._repository.create(record)
        if recover:
            self._register_recovery(stored)
        self._event_emitter.emit(
            "artifact.created",
            artifact_execution_context_from_record(stored),
            result_status=stored.status.value,
            properties={"artifact_type": stored.artifact_type},
        )
        return stored

    def _register_recovery(self, record: ArtifactRecord) -> None:
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_artifact_row_after_rollback(
                recovery_session_factory,
                record,
            ),
            phase=RollbackRecoveryPhase.artifact_rows,
        )
        register_rollback_recovery_callback(
            self._session,
            lambda recovery_session_factory: _recover_artifact_events_after_rollback(
                recovery_session_factory,
                record.id,
            ),
            phase=RollbackRecoveryPhase.artifact_events,
        )

    def create_structured_output_artifact(
        self,
        *,
        tenant_id: str,
        region: str,
        product_id: str,
        frontend_id: str,
        scenario_session_id: str,
        job_id: str | None,
        action_run_id: str | None,
        content_json: dict[str, object],
        metadata: dict[str, object] | None = None,
    ) -> ArtifactRecord:
        return self.create(
            ArtifactRecord(
                tenant_id=tenant_id,
                region=region,
                product_id=product_id,
                frontend_id=frontend_id,
                scenario_session_id=scenario_session_id,
                job_id=job_id,
                action_run_id=action_run_id,
                artifact_type="structured_output",
                status=ArtifactStatus.stored,
                content_json=content_json,
                metadata={} if metadata is None else dict(metadata),
            )
        )

    def create_structured_output_debug_artifact(
        self,
        *,
        tenant_id: str,
        region: str,
        product_id: str,
        frontend_id: str,
        scenario_session_id: str,
        job_id: str | None,
        action_run_id: str | None,
        raw_output_text: str,
        metadata: dict[str, object] | None = None,
    ) -> ArtifactRecord:
        return self.create(
            ArtifactRecord(
                tenant_id=tenant_id,
                region=region,
                product_id=product_id,
                frontend_id=frontend_id,
                scenario_session_id=scenario_session_id,
                job_id=job_id,
                action_run_id=action_run_id,
                artifact_type="structured_output_debug_raw",
                status=ArtifactStatus.failed,
                # the output failed validation, so it may hold what PostgreSQL cannot store
                content_text=storable_text(raw_output_text),
                metadata={} if metadata is None else dict(metadata),
            )
        )


_TERMINAL_JOB_STATUSES = frozenset(
    {
        JobStatus.succeeded,
        JobStatus.failed,
        JobStatus.canceled,
    }
)


def _recover_artifact_row_after_rollback(
    recovery_session_factory: Any,
    record: ArtifactRecord,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        if record.job_id is not None:
            job_status = recovery_session.execute(
                sa.select(jobs_table.c.status)
                .where(jobs_table.c.id == record.job_id)
                .with_for_update()
            ).scalar_one_or_none()
            if job_status in _TERMINAL_JOB_STATUSES:
                return
        repository = ArtifactRepository(recovery_session)

        existing = repository.get(record.id)
        if existing is None:
            repository.create(record)
            return


def _recover_artifact_events_after_rollback(
    recovery_session_factory: Any,
    artifact_id: str,
) -> None:
    with transaction_boundary(recovery_session_factory) as recovery_session:
        repository = ArtifactRepository(recovery_session)
        stored = repository.get(artifact_id)
        if stored is None:
            return
        _emit_recovered_artifact_created_event(
            EventLogRepository(recovery_session),
            stored,
        )


def _emit_recovered_artifact_created_event(
    event_log_repository: EventLogRepository,
    record: ArtifactRecord,
    *,
    timestamp_sequencer: ReplayTimestampSequencer | None = None,
) -> None:
    existing_event = event_log_repository.find_event(
        event_type="artifact.created",
        artifact_id=record.id,
    )
    if existing_event is not None:
        if timestamp_sequencer is not None:
            sequence_existing_replay_event(
                event_log_repository,
                timestamp_sequencer,
                existing_event,
            )
        return
    EventEmitter(event_log_repository).emit(
        "artifact.created",
        artifact_execution_context_from_record(record),
        result_status=record.status.value,
        properties={"artifact_type": record.artifact_type},
        timestamp=(
            record.created_at
            if timestamp_sequencer is None
            else timestamp_sequencer.next(record.created_at)
        ),
        replay=True,
    )
