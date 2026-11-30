from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from anytoolai_platform_core.common.time import utc_now
from anytoolai_platform_core.providers.models import ProviderCallRecord, ProviderCallStatus
from anytoolai_platform_core.storage.db import provider_calls_table
from anytoolai_platform_core.storage.transactions import transaction_boundary


class ProviderCallLedgerConflictError(RuntimeError):
    """Raised when a durable finish observes a missing or conflicting terminal row."""


def _require_stored_provider_call(
    stored: ProviderCallRecord | None, record_id: str, operation: str
) -> ProviderCallRecord:
    if stored is None:
        raise RuntimeError(
            f"provider call round-trip failed after {operation}: {record_id}"
        )
    return stored


def _estimated_costs_match(stored_cost: float, target_cost: float) -> bool:
    if math.isnan(stored_cost) and math.isnan(target_cost):
        return True
    return math.isclose(
        stored_cost,
        target_cost,
        rel_tol=1e-9,
        abs_tol=1e-12,
    )


def _matches_intended_terminal_outcome(
    stored: ProviderCallRecord,
    target: ProviderCallRecord,
) -> bool:
    if stored.status in (ProviderCallStatus.created, ProviderCallStatus.running):
        return False
    return (
        stored.id == target.id
        and stored.job_id == target.job_id
        and stored.action_run_id == target.action_run_id
        and stored.physical_call_index == target.physical_call_index
        and stored.status == target.status
        and stored.provider == target.provider
        and stored.model == target.model
        and stored.input_tokens == target.input_tokens
        and stored.output_tokens == target.output_tokens
        and stored.total_tokens == target.total_tokens
        and stored.latency_ms == target.latency_ms
        and _estimated_costs_match(stored.estimated_cost, target.estimated_cost)
        and stored.error_code == target.error_code
        and stored.error_message_safe == target.error_message_safe
        and stored.failure_kind == target.failure_kind
        and stored.http_status == target.http_status
        and stored.pydantic_run_id == target.pydantic_run_id
        and stored.litellm_response_id == target.litellm_response_id
        and stored.completed_at is not None
        and stored.metadata == target.metadata
    )


class ProviderCallRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, record: ProviderCallRecord) -> ProviderCallRecord:
        self._session.execute(sa.insert(provider_calls_table).values(asdict(record)))
        self._session.flush()
        stored = self.get(record.id)
        return _require_stored_provider_call(stored, record.id, "create")

    def get(self, provider_call_id: str) -> ProviderCallRecord | None:
        row = (
            self._session.execute(
                sa.select(provider_calls_table).where(provider_calls_table.c.id == provider_call_id)
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else ProviderCallRecord(**dict(row))

    def get_latest_for_action_run(self, action_run_id: str) -> ProviderCallRecord | None:
        row = (
            self._session.execute(
                sa.select(provider_calls_table)
                .where(provider_calls_table.c.action_run_id == action_run_id)
                .order_by(
                    provider_calls_table.c.physical_call_index.desc(),
                    provider_calls_table.c.created_at.desc(),
                    provider_calls_table.c.id.desc(),
                )
            )
            .mappings()
            .first()
        )
        return None if row is None else ProviderCallRecord(**dict(row))

    def list_for_action_run(self, action_run_id: str) -> list[ProviderCallRecord]:
        rows = self._session.execute(
            sa.select(provider_calls_table)
            .where(provider_calls_table.c.action_run_id == action_run_id)
            .order_by(
                provider_calls_table.c.physical_call_index,
                provider_calls_table.c.created_at,
                provider_calls_table.c.id,
            )
        ).mappings()
        return [ProviderCallRecord(**dict(row)) for row in rows]

    def list_for_job(self, job_id: str) -> list[ProviderCallRecord]:
        rows = self._session.execute(
            sa.select(provider_calls_table)
            .where(provider_calls_table.c.job_id == job_id)
            .order_by(
                provider_calls_table.c.started_at.asc().nullslast(),
                provider_calls_table.c.created_at.asc(),
                provider_calls_table.c.id.asc(),
            )
        ).mappings()
        return [ProviderCallRecord(**dict(row)) for row in rows]

    def update(self, record: ProviderCallRecord) -> ProviderCallRecord:
        values = asdict(record)
        values.pop("id")
        result = self._session.execute(
            sa.update(provider_calls_table)
            .where(provider_calls_table.c.id == record.id)
            .values(values)
        )
        if result.rowcount == 0:
            raise LookupError(f"provider call not found: {record.id}")
        self._session.flush()
        stored = self.get(record.id)
        return _require_stored_provider_call(stored, record.id, "update")

    def update_if_running(self, record: ProviderCallRecord) -> ProviderCallRecord | None:
        values = asdict(record)
        values.pop("id")
        result = self._session.execute(
            sa.update(provider_calls_table)
            .where(provider_calls_table.c.id == record.id)
            .where(provider_calls_table.c.status == ProviderCallStatus.running)
            .values(values)
        )
        if result.rowcount == 0:
            return None
        self._session.flush()
        stored = self.get(record.id)
        return _require_stored_provider_call(stored, record.id, "update_if_running")

    def close_running_for_job(
        self,
        job_id: str,
        *,
        failure_kind: str,
        error_code: str,
        error_message_safe: str,
        completed_at: datetime | None = None,
        provider_call_id: str | None = None,
    ) -> int:
        stmt = (
            sa.update(provider_calls_table)
            .where(provider_calls_table.c.job_id == job_id)
            .where(provider_calls_table.c.status == ProviderCallStatus.running)
        )
        if provider_call_id is not None:
            stmt = stmt.where(provider_calls_table.c.id == provider_call_id)
        result = self._session.execute(
            stmt.values(
                status=ProviderCallStatus.failed,
                failure_kind=failure_kind,
                error_code=error_code,
                error_message_safe=error_message_safe,
                completed_at=completed_at or utc_now(),
            )
        )
        self._session.flush()
        return int(result.rowcount or 0)


class DurableProviderCallLedger:
    """Commits provider-call start and terminal transitions on independent connections."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory

    def create(self, record: ProviderCallRecord) -> ProviderCallRecord:
        with transaction_boundary(self._session_factory) as session:
            return ProviderCallRepository(session).create(record)

    def get(self, provider_call_id: str) -> ProviderCallRecord | None:
        with transaction_boundary(self._session_factory) as session:
            return ProviderCallRepository(session).get(provider_call_id)

    def finish(self, record: ProviderCallRecord) -> ProviderCallRecord:
        try:
            with transaction_boundary(self._session_factory) as session:
                repository = ProviderCallRepository(session)
                updated = repository.update_if_running(record)
                if updated is not None:
                    return updated
                existing = repository.get(record.id)
        except Exception:
            verified = self._verify_committed_terminal_outcome(record)
            if verified is not None:
                return verified
            raise

        if existing is not None and _matches_intended_terminal_outcome(existing, record):
            return existing
        raise ProviderCallLedgerConflictError(
            f"provider call {record.id} is not running "
            f"(stored status={None if existing is None else existing.status.value})"
        )

    def _verify_committed_terminal_outcome(
        self,
        target: ProviderCallRecord,
    ) -> ProviderCallRecord | None:
        try:
            stored = self.get(target.id)
        except Exception:
            return None
        if stored is not None and _matches_intended_terminal_outcome(stored, target):
            return stored
        return None
