from __future__ import annotations

import asyncio
import json
import math
import multiprocessing
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any, Literal

import anytoolai_platform_core.providers.gateway.recovery as provider_recovery_module
import anytoolai_platform_core.quotas.service as quota_module
import anytoolai_platform_core.workflows.runner as runner_module
import pytest
import sqlalchemy as sa
from anytoolai_platform_api.paid_access import optional_portal_user
from anytoolai_platform_api.portal_session import PortalUserPrincipal
from anytoolai_platform_api.routers.handoffs import _service as handoff_service
from anytoolai_platform_core.actions.models import ActionRunStatus
from anytoolai_platform_core.artifacts.canonical import CanonicalArtifactError
from anytoolai_platform_core.artifacts.models import ArtifactRecord, ArtifactStatus
from anytoolai_platform_core.artifacts.repository import ArtifactRepository
from anytoolai_platform_core.common.time import utc_now
from anytoolai_platform_core.config.registry import ConfigRegistry
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.handoffs.models import AcceptHandoffCommand
from anytoolai_platform_core.providers.adapters.fake import FakeProviderAdapter
from anytoolai_platform_core.providers.gateway import ProviderCallLedgerError, ProviderGateway
from anytoolai_platform_core.providers.models import ProviderCallRecord, ProviderCallStatus
from anytoolai_platform_core.providers.repository import (
    DurableProviderCallLedger,
    ProviderCallRepository,
    _provider_ledger_job_lock_key,
)
from anytoolai_platform_core.quotas.execution_repository import ExecutionReservationRepository
from anytoolai_platform_core.quotas.finalization import finalize_success, release_execution
from anytoolai_platform_core.quotas.models import (
    FinalExecutionResult,
    QuotaPeriod,
    ReservationState,
)
from anytoolai_platform_core.quotas.service import QuotaExhaustedError
from anytoolai_platform_core.results.service import ResultService
from anytoolai_platform_core.scenarios.models import ScenarioSessionStatus
from anytoolai_platform_core.scenarios.repository import ScenarioSessionRepository
from anytoolai_platform_core.scenarios.service import (
    IdempotencyKeyConflictError,
    ScenarioNotFoundError,
    ScenarioSessionService,
)
from anytoolai_platform_core.storage.db import (
    action_runs_table,
    artifacts_table,
    event_log_table,
    execution_reservations_table,
    guest_quota_usage_table,
    jobs_table,
    paid_allowance_usage_table,
    provider_calls_table,
    scenario_sessions_table,
)
from anytoolai_platform_core.storage.transactions import (
    SessionFactory,
    build_session_factory,
    engine_from_session_factory,
    transaction_boundary,
)
from anytoolai_platform_core.workflows.models import JobStatus
from anytoolai_platform_core.workflows.repository import JobRepository
from anytoolai_platform_core.workflows.runner import (
    SequentialWorkflowRunner,
    WorkflowJobService,
    _recover_canceled_workflow_row_after_rollback,
    _recover_failed_workflow_row_after_rollback,
    _recover_succeeded_workflow_row_after_rollback,
)
from anytoolai_platform_worker.composition import build_worker
from anytoolai_platform_worker.handlers.run_workflow import RunWorkflowHandler
from anytoolai_platform_worker.lease import AdvisoryJobLease
from fastapi import FastAPI
from test_execution_admission_postgresql import allowance, rows, start, without_scenario_config
from test_execution_admission_postgresql import runtime as runtime_fixture
from test_handoffs_api import _create, _request, _seed_source
from test_scenario_runtime_api import FIXTURE_ROOT

pytestmark = [pytest.mark.postgresql, pytest.mark.slow]
runtime = runtime_fixture


def worker_for(runtime, **changes):
    factory, _, registry = runtime
    return build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": FakeProviderAdapter(FIXTURE_ROOT)},
        **changes,
    )


def accepted(runtime, paid=True):
    factory, _, registry = runtime
    with transaction_boundary(factory) as session:
        return start(session, registry, allowance() if paid else None)


def candidate(runtime, acceptance):
    factory, _, registry = runtime
    with transaction_boundary(factory) as session:
        repository = JobRepository(session)
        job = WorkflowJobService(
            repository, EventEmitter(EventLogRepository(session))
        ).claim_created(acceptance.job_id)
        scenario = ScenarioSessionRepository(session).get_in_scope(
            acceptance.scenario_session_id, tenant_id="anytoolai", region="ru"
        )
        ScenarioSessionService(
            ScenarioSessionRepository(session), EventEmitter(EventLogRepository(session))
        ).mark_running(scenario)
        workflow = registry.get_workflow(job.workflow_id)
        schema = registry.get_schema(workflow.output_schema_ref)
        artifact = ArtifactRecord(
            tenant_id=job.tenant_id,
            region=job.region,
            product_id=job.product_id,
            frontend_id=job.frontend_id,
            scenario_session_id=job.scenario_session_id,
            job_id=job.id,
            artifact_type="structured_output",
            status=ArtifactStatus.stored,
            content_json=json.loads(
                (FIXTURE_ROOT / "kernel_demo.extract_structured_fields_v1.json").read_text()
            )["response_json"],
            metadata={
                "artifact_role": "workflow_result",
                "workflow_id": job.workflow_id,
                "workflow_version": job.workflow_version,
                "schema_ref": schema.schema_ref,
                "schema_version": schema.version,
            },
        )
        return FinalExecutionResult(
            replace(
                job,
                status=JobStatus.succeeded,
                result_artifact_id=artifact.id,
                completed_at=utc_now(),
            ),
            artifact,
        )


def assert_meter(runtime, acceptance, state, used, reserved):
    factory, _, _ = runtime
    reservation = next(
        r for r in rows(factory, execution_reservations_table) if r["job_id"] == acceptance.job_id
    )
    table = (
        paid_allowance_usage_table
        if reservation["paid_allowance_usage_id"]
        else guest_quota_usage_table
    )
    bucket_id = reservation["paid_allowance_usage_id"] or reservation["guest_quota_usage_id"]
    bucket = next(r for r in rows(factory, table) if r["id"] == bucket_id)
    assert reservation["state"] is state
    assert (bucket["used_count"], bucket["reserved_count"]) == (used, reserved)
    return reservation


@pytest.mark.parametrize("paid", [True, False])
@pytest.mark.parametrize("completed", [True, False])
@pytest.mark.parametrize("removal", ["scenario", "association", "product"])
def test_replay_and_poll_survive_config_removal_without_new_consumption(
    runtime: tuple[SessionFactory, FastAPI, ConfigRegistry],
    paid: bool,
    completed: bool,
    removal: Literal["scenario", "association", "product"],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, app, registry = runtime
    grant = allowance() if paid else None
    with transaction_boundary(factory) as session:
        first = start(session, registry, grant)
    if completed:
        worker = worker_for(runtime)
        try:
            assert asyncio.run(worker.process_job(first.job_id)).status is JobStatus.succeeded
        finally:
            worker.dispose()
    with transaction_boundary(factory) as session:
        original = start(session, registry, grant)
    event_count = len(rows(factory, event_log_table))
    drifted = without_scenario_config(registry, removal)
    with transaction_boundary(factory) as session:
        replay = start(session, drifted, grant)
        with pytest.raises(IdempotencyKeyConflictError):
            start(session, drifted, grant, input_payload={"source_text": "changed input"})
        with pytest.raises(ScenarioNotFoundError):
            start(session, drifted, grant, key="new-request")
        if paid:
            with pytest.raises(ScenarioNotFoundError):
                start(session, drifted, allowance())
    assert replay.is_replay
    assert replay.scenario_session_id == original.scenario_session_id
    assert replay.job_id == original.job_id
    assert replay.result_artifact_id == original.result_artifact_id
    assert replay.status is original.status
    assert replay.current_checkpoint_id == original.current_checkpoint_id
    assert replay.reservation == original.reservation
    assert replay.allowed_next_actions == ()

    # The client polls immediately after replay, even if the returned execution is already done.
    app.state.runtime = replace(app.state.runtime, config_registry=drifted)
    path = f"/v1/scenario-sessions/{first.scenario_session_id}"
    if grant is not None:
        # This Core/replay test supplies the trusted owner for protected reads.
        # Delegation and guest/foreign refusals have separate API coverage.
        monkeypatch.setitem(
            app.dependency_overrides,
            optional_portal_user,
            lambda: PortalUserPrincipal(
                owner=grant.owner,
                valid_until=datetime.now(UTC) + timedelta(minutes=20),
                consumer_id=app.state.settings.portal_consumer_id,
                consumer_policy_revision=1,
            ),
        )
    polled = asyncio.run(_request(app, "GET", path))
    assert polled.status_code == HTTPStatus.OK
    assert polled.json()["job_id"] == first.job_id
    assert polled.json()["result_artifact_id"] == original.result_artifact_id
    assert polled.json()["status"] == original.status.value
    assert polled.json()["allowed_next_actions"] == []
    if completed:
        result = asyncio.run(_request(app, "GET", f"/v1/results/{original.result_artifact_id}"))
        assert result.status_code == HTTPStatus.OK
        action = asyncio.run(_request(
            app, "POST", f"{path}/next-actions/copy_result",
            json={"checkpoint_id": original.current_checkpoint_id},
        ))
        assert action.status_code == HTTPStatus.NOT_FOUND
    assert_meter(
        runtime, first, ReservationState.consumed if completed else ReservationState.reserved,
        int(completed), int(not completed),
    )
    for table in (scenario_sessions_table, jobs_table, execution_reservations_table):
        assert len(rows(factory, table)) == 1
    assert len(rows(factory, event_log_table)) == event_count


@pytest.mark.parametrize("paid", [True, False])
def test_one_available_result_consumes_once_and_terminal_replays_cannot_release(runtime, paid):
    factory, _, registry = runtime
    acceptance = accepted(runtime, paid)
    final = candidate(runtime, acceptance)
    with transaction_boundary(factory) as session:
        first = finalize_success(session, acceptance.job_id, final, config_registry=registry)
        again = finalize_success(session, acceptance.job_id, final, config_registry=registry)
        release = release_execution(session, acceptance.job_id)
        result = ResultService(
            config_registry=registry,
            artifact_repository=ArtifactRepository(session),
            job_repository=JobRepository(session),
        ).get_result(final.artifact.id, tenant_id="anytoolai", region="ru")
    assert first.applied and first.became_exhausted is paid
    assert not again.applied and not again.became_exhausted and not release.applied
    assert result.output == final.artifact.content_json
    assert_meter(runtime, acceptance, ReservationState.consumed, 1, 0)
    events = rows(factory, event_log_table)
    assert sum(e["event_type"] == "workflow.succeeded" for e in events) == 1
    assert sum(e["event_type"] == "scenario.completed" for e in events) == 1
    assert all(
        e["acquisition_source"] == "kernel_demo_ce" for e in events
        if e["event_type"] in {"workflow.succeeded", "scenario.completed"}
    )


@pytest.mark.parametrize(
    "fault", ["artifact", "job", "counter", "scenario", "before_commit", "after_commit"]
)
def test_success_recovery_retains_artifact_identity_and_atomic_debit(runtime, monkeypatch, fault):
    factory, _, _ = runtime
    acceptance = accepted(runtime)
    engine = engine_from_session_factory(factory)
    recorded_artifacts = []
    original_create = ArtifactRepository.create

    def create(self, record):
        if record.metadata.get("artifact_role") == "workflow_result":
            recorded_artifacts.append(record.id)
            if fault == "artifact" and len(recorded_artifacts) == 1:
                raise RuntimeError("injected final artifact insert failure")
        return original_create(self, record)

    monkeypatch.setattr(ArtifactRepository, "create", create)
    original_complete, original_success, original_commit = (
        ScenarioSessionService.mark_completed,
        JobRepository.mark_succeeded,
        engine.dialect.do_commit,
    )
    injected = False

    def fail_once():
        nonlocal injected
        if not injected:
            injected = True
            raise RuntimeError("injected publication boundary failure")

    def complete(self, record, *, context=None):
        if fault == "scenario":
            fail_once()
        return original_complete(self, record, context=context)

    def succeed(self, record):
        if fault == "job":
            fail_once()
        return original_success(self, record)

    def before_execute(conn, cursor, statement, parameters, context, executemany):
        if fault == "counter" and statement.startswith("UPDATE platform.paid_allowance_usage"):
            fail_once()

    def commit(connection):
        # Claim commits before publication; fault only after the final candidate was reached.
        if recorded_artifacts and fault in {"before_commit", "after_commit"} and not injected:
            if fault == "after_commit":
                original_commit(connection)
            fail_once()
        return original_commit(connection)

    monkeypatch.setattr(ScenarioSessionService, "mark_completed", complete)
    monkeypatch.setattr(JobRepository, "mark_succeeded", succeed)
    monkeypatch.setattr(engine.dialect, "do_commit", commit)
    sa.event.listen(engine, "before_cursor_execute", before_execute)
    worker = worker_for(runtime)
    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()
        sa.event.remove(engine, "before_cursor_execute", before_execute)
    assert result.status is JobStatus.succeeded
    assert set(recorded_artifacts) == {result.result_artifact_id}
    assert_meter(runtime, acceptance, ReservationState.consumed, 1, 0)
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.completed
    events = rows(factory, event_log_table)
    for event in (
        "workflow.started", "workflow.succeeded", "scenario.completed", "quota.reserved", "quota.consumed"
    ):
        assert sum(e["event_type"] == event for e in events) == 1
    assert not any(e["event_type"] == "quota.released" for e in events)
    assert rows(factory, action_runs_table) and rows(factory, provider_calls_table)


@pytest.mark.parametrize("path", ["preclaim", "failure", "cancel", "disabled", "poison"])
@pytest.mark.parametrize("paid", [True, False])
def test_terminal_paths_release_without_publishing_success(runtime, monkeypatch, path, paid):
    factory, _, _ = runtime
    acceptance = accepted(runtime, paid)
    worker = worker_for(runtime, enabled_product_ids=frozenset() if path == "disabled" else None)
    try:
        if path == "preclaim":
            result = worker.cancel_job(acceptance.job_id)
        else:
            if path == "poison":
                with transaction_boundary(factory) as session:
                    session.execute(sa.update(jobs_table).values(frontend_id="wrong"))
            if path in {"failure", "cancel"}:

                async def fail(*args, **kwargs):
                    if path == "cancel":
                        raise asyncio.CancelledError()
                    raise RuntimeError("injected runner failure")

                monkeypatch.setattr(SequentialWorkflowRunner, "run_claimed_job", fail)
            if path == "cancel":
                with pytest.raises(asyncio.CancelledError):
                    asyncio.run(worker.process_job(acceptance.job_id))
                result = rows(factory, jobs_table)[0]
                assert result["status"] is JobStatus.canceled
            else:
                result = asyncio.run(worker.process_job(acceptance.job_id))
                assert result.status is JobStatus.failed
        assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
        assert not [
            r
            for r in rows(factory, artifacts_table)
            if r["metadata"].get("artifact_role") == "workflow_result"
        ]
        with transaction_boundary(factory) as session:
            assert not release_execution(session, acceptance.job_id).applied
        quota_events = [
            e["event_type"] for e in rows(factory, event_log_table)
            if e["event_type"] in {"quota.reserved", "quota.consumed", "quota.released"}
        ]
        assert sorted(quota_events) == ["quota.released", "quota.reserved"]
    finally:
        worker.dispose()


def test_expired_scenario_wins_publication_and_cannot_be_restored_by_late_worker(runtime):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    with transaction_boundary(factory) as session:
        session.execute(
            sa.update(scenario_sessions_table).values(status=ScenarioSessionStatus.expired)
        )
    with transaction_boundary(factory) as session:
        transition = finalize_success(session, acceptance.job_id, final, config_registry=registry)
    assert transition.applied and transition.reservation.state is ReservationState.released
    _recover_succeeded_workflow_row_after_rollback(
        factory, final.job, final_result=final, config_registry=registry
    )
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
    assert rows(factory, artifacts_table) == []
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.expired
    with (
        transaction_boundary(factory) as session,
        pytest.raises(ValueError, match="status changes"),
    ):
        JobRepository(session).update(replace(final.job, status=JobStatus.running))


@pytest.mark.parametrize("winner", ["success", "failure", "duplicate"])
def test_competing_terminal_transactions_have_one_decision(runtime, winner):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    locked = threading.Event()
    release = threading.Event()

    def transition(success, wait=False):
        with transaction_boundary(factory) as session:
            job = JobRepository(session).get(acceptance.job_id, for_update=True)
            if wait:
                locked.set()
                assert release.wait(10)
            if success:
                return finalize_success(session, job.id, final, config_registry=registry)
            WorkflowJobService(
                JobRepository(session), EventEmitter(EventLogRepository(session))
            ).mark_failed(replace(job, status=JobStatus.failed), error_code="injected_failure")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(transition, winner != "failure", True)
        assert locked.wait(10)
        second = pool.submit(transition, winner != "success")
        release.set()
        first.result(timeout=10)
        second.result(timeout=10)
    if winner != "failure":
        assert_meter(runtime, acceptance, ReservationState.consumed, 1, 0)
        for recover, status in (
            (_recover_failed_workflow_row_after_rollback, JobStatus.failed),
            (_recover_canceled_workflow_row_after_rollback, JobStatus.canceled),
        ):
            recover(factory, replace(final.job, status=status), failed_step=None)
            assert_meter(runtime, acceptance, ReservationState.consumed, 1, 0)
    else:
        assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
        assert rows(factory, artifacts_table) == []


@pytest.mark.parametrize("invalid", ["schema", "internal_key", "provenance"])
def test_unavailable_final_candidate_never_consumes_or_publishes(runtime, invalid):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    artifact = final.artifact
    if invalid == "schema":
        workflow = registry.get_workflow(final.job.workflow_id)
        schema = registry.get_schema(workflow.output_schema_ref)
        registry = replace(
            registry,
            schemas={
                **registry.schemas,
                schema.schema_ref: replace(
                    schema, schema={"type": "object", "required": ["expected"]}
                ),
            },
        )
    elif invalid == "internal_key":
        artifact = replace(
            artifact, content_json={**artifact.content_json, "gatewayModel": "secret"}
        )
        workflow = registry.get_workflow(final.job.workflow_id)
        schema = registry.get_schema(workflow.output_schema_ref)
        registry = replace(
            registry,
            schemas={
                **registry.schemas,
                schema.schema_ref: replace(
                    schema, schema={**schema.schema, "additionalProperties": True}
                ),
            },
        )
    else:
        artifact = replace(artifact, metadata={**artifact.metadata, "schema_version": 999})
    with pytest.raises(CanonicalArtifactError), transaction_boundary(factory) as session:
        finalize_success(
            session, acceptance.job_id, replace(final, artifact=artifact), config_registry=registry
        )
    assert_meter(runtime, acceptance, ReservationState.reserved, 0, 1)
    assert rows(factory, artifacts_table) == []


def test_failed_success_recovery_does_not_leave_free_final_artifact(runtime, monkeypatch):
    factory, _, _ = runtime
    acceptance = accepted(runtime)

    def unavailable(*args, **kwargs):
        raise RuntimeError("scenario completion storage unavailable")

    monkeypatch.setattr(ScenarioSessionService, "mark_completed", unavailable)
    worker = worker_for(runtime)
    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()
    assert result.status is JobStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
    assert not [
        r
        for r in rows(factory, artifacts_table)
        if r["metadata"].get("artifact_role") == "workflow_result"
    ]
    assert rows(factory, provider_calls_table) and rows(factory, action_runs_table)
    events = rows(factory, event_log_table)
    for event_type in (
        "workflow.started",
        "workflow.step_started",
        "action.started",
        "provider.request_started",
        "provider.request_succeeded",
        "action.succeeded",
        "workflow.step_succeeded",
        "workflow.failed",
    ):
        assert sum(e["event_type"] == event_type for e in events) == 1


@pytest.mark.parametrize("cancel", [False, True])
def test_partial_action_provider_history_survives_release_recovery(runtime, monkeypatch, cancel):
    factory, _, _ = runtime
    acceptance = accepted(runtime)

    def fail_after_actions(*args, **kwargs):
        if cancel:
            raise asyncio.CancelledError()
        raise RuntimeError("injected failure after successful actions")

    monkeypatch.setattr(SequentialWorkflowRunner, "_create_final_artifact", fail_after_actions)
    worker = worker_for(runtime)
    try:
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(worker.process_job(acceptance.job_id))
        else:
            assert asyncio.run(worker.process_job(acceptance.job_id)).status is JobStatus.failed
    finally:
        worker.dispose()
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
    assert rows(factory, action_runs_table) and rows(factory, provider_calls_table)
    assert rows(factory, artifacts_table)
    events = rows(factory, event_log_table)
    assert sum(e["event_type"] == "workflow.started" for e in events) == 1
    assert (
        sum(
            e["event_type"] == ("workflow.canceled" if cancel else "workflow.failed")
            for e in events
        )
        == 1
    )
    assert not any(e["event_type"] == "workflow.succeeded" for e in events)


def test_paid_cycle_change_finishes_and_replays_on_original_bucket(runtime):
    factory, _, registry = runtime
    grant = allowance()
    with transaction_boundary(factory) as session:
        old = start(session, registry, grant)
    final = candidate(runtime, old)
    with transaction_boundary(factory) as session:
        new = start(session, registry, replace(grant, allowance_id="new-cycle"), key="new-request")
        replay = start(session, registry, replace(grant, allowance_id="new-cycle"))
        assert replay.is_replay and replay.job_id == old.job_id
        finalize_success(session, old.job_id, final, config_registry=registry)
    assert_meter(runtime, old, ReservationState.consumed, 1, 0)
    assert_meter(runtime, new, ReservationState.reserved, 0, 1)


def test_guest_legacy_usage_and_original_utc_window_are_preserved(runtime, monkeypatch):
    factory, _, registry = runtime
    product = registry.get_product("kernel_demo")
    policy = registry.get_quota_policy(product.quota_policy_ref)
    registry = replace(
        registry,
        quotas={
            **registry.quotas,
            policy.quota_policy_id: replace(policy, period=QuotaPeriod.calendar_day),
        },
    )
    now = datetime(2026, 11, 3, 23, 59, tzinfo=UTC)
    monkeypatch.setattr(quota_module, "utc_now", lambda: now)
    runtime = factory, None, registry
    with transaction_boundary(factory) as session:
        old = start(session, registry)
        session.execute(
            sa.update(guest_quota_usage_table).values(used_count=1, legacy_used_count=1)
        )
    final = candidate(runtime, old)
    now += timedelta(minutes=2)
    with transaction_boundary(factory) as session:
        new = start(session, registry, key="next-day")
        finalize_success(session, old.job_id, final, config_registry=registry)
    assert_meter(runtime, old, ReservationState.consumed, 2, 0)
    assert_meter(runtime, new, ReservationState.reserved, 0, 1)
    buckets = rows(factory, guest_quota_usage_table)
    assert {b["period_key"] for b in buckets} == {"day:2026-11-03", "day:2026-11-04"}
    assert sum(b["legacy_used_count"] for b in buckets) == 1


def test_live_lease_then_connection_loss_releases_once_and_blocks_late_success(runtime):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    engine = engine_from_session_factory(factory)
    lease = AdvisoryJobLease(engine)
    worker = worker_for(runtime)
    assert lease.acquire(acceptance.job_id)
    try:
        assert worker._reconciler.reconcile_once() == 0
        assert_meter(runtime, acceptance, ReservationState.reserved, 0, 1)
        lease._connections[acceptance.job_id].invalidate()
        assert worker._reconciler.reconcile_once() == 1
        assert worker._reconciler.reconcile_once() == 0
        _recover_succeeded_workflow_row_after_rollback(
            factory, final.job, final_result=final, config_registry=registry
        )
        assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
        assert rows(factory, artifacts_table) == []
    finally:
        lease.release(acceptance.job_id)
        worker.dispose()


def test_sigkill_claimed_worker_then_restart_reconciles_reservation(runtime, tmp_path):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    database_url = engine_from_session_factory(factory).url.render_as_string(hide_password=False)
    ready = tmp_path / "worker-claimed"
    script = f"""
import sys
import time
sys.path[:] = {sys.path!r}
from anytoolai_platform_worker.composition import build_worker
worker = build_worker(database_url={database_url!r})
claimed = worker._workflow_handler._claim({acceptance.job_id!r})
assert claimed is not None
from pathlib import Path
Path({str(ready)!r}).write_text("CLAIMED")
time.sleep(60)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "LITELLM_LOCAL_MODEL_COST_MAP": "True"},
    )
    try:
        deadline = time.monotonic() + 20
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists(), "worker did not report a durable claim"
        worker = worker_for(runtime)
        try:
            assert worker._reconciler.reconcile_once() == 0
            process.kill()
            process.wait(timeout=10)
            assert worker._reconciler.reconcile_once() == 1
            assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
            assert rows(factory, jobs_table)[0]["error_code"] == "worker_lease_lost"
            assert rows(factory, artifacts_table) == []
            assert rows(factory, provider_calls_table) == []
        finally:
            worker.dispose()
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


class _PipeGateProviderAdapter:
    def __init__(self, conn, fixture_root: Path) -> None:
        self._conn = conn
        self._delegate = FakeProviderAdapter(fixture_root)

    async def complete(self, request):
        self._conn.send(
            {
                "job_id": request.job_id,
                "action_run_id": request.action_run_id,
                "step_id": request.step_id,
                "semantic_attempt_index": request.semantic_attempt_index,
                "transport_attempt_index": request.transport_attempt_index,
                "physical_call_index": request.physical_call_index,
            }
        )
        if not self._conn.poll(30.0):
            raise RuntimeError("timed out waiting for parent provider gate")
        command = self._conn.recv()
        if command != "continue":
            raise RuntimeError(f"unexpected provider gate command: {command!r}")
        return await self._delegate.complete(request)


def _run_provider_gated_worker(
    database_url: str,
    job_id: str,
    conn,
    fixture_root_str: str,
) -> None:
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    worker = build_worker(
        database_url=database_url,
        provider_adapters={"fake": _PipeGateProviderAdapter(conn, Path(fixture_root_str))},
    )
    try:
        asyncio.run(worker.process_job(job_id))
    finally:
        worker.dispose()
        conn.close()


class _UnexpectedDispatchAdapter:
    def __init__(self, receipts: list[dict[str, object]]) -> None:
        self._receipts = receipts

    async def complete(self, request):
        self._receipts.append({"unexpected_job_id": request.job_id})
        raise AssertionError(f"unexpected provider dispatch for job {request.job_id}")


def _receipt_dimensions(row: dict[str, object]) -> tuple[object, ...]:
    return (
        row["job_id"],
        row["action_run_id"],
        row["step_id"],
        row["semantic_attempt_index"],
        row["transport_attempt_index"],
        row["physical_call_index"],
    )


def _ordered_events(factory: SessionFactory) -> list[dict]:
    with transaction_boundary(factory) as session:
        return [
            dict(event)
            for event in session.execute(
                sa.select(event_log_table).order_by(
                    event_log_table.c.timestamp,
                    event_log_table.c.event_id,
                )
            ).mappings()
        ]


def _provider_events_for_call(factory: SessionFactory, provider_call_id: str) -> list[dict]:
    with transaction_boundary(factory) as session:
        return [
            dict(event)
            for event in session.execute(
                sa.select(event_log_table)
                .where(
                    event_log_table.c.provider_call_id == provider_call_id,
                    event_log_table.c.event_type.in_(
                        (
                            "provider.request_started",
                            "provider.request_succeeded",
                            "provider.request_failed",
                        )
                    ),
                )
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        ]


def _normalize_provider_call_snapshot(
    rows_by_id: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    normalized: dict[str, dict[str, Any]] = {}
    for call_id, row in rows_by_id.items():
        copy = dict(row)
        cost = copy.get("estimated_cost")
        if isinstance(cost, float) and math.isnan(cost):
            copy["estimated_cost"] = "NaN"
        normalized[call_id] = copy
    return normalized


@pytest.mark.parametrize(
    (
        "product_id",
        "scenario_id",
        "frontend_id",
        "input_payload",
        "kill_on_request",
        "paid",
        "second_step_id",
        "first_step_tokens",
        "expected_jsonb_step_keys",
    ),
    [
        ("kernel_demo", "kernel_demo.single_action_smoke_v1", "kernel_demo_ce", None, 1, True, None, None, ["extract"]),
        (
            "kernel_demo",
            "kernel_demo.multi_step_workflow_smoke_v1",
            "kernel_demo_ce",
            None,
            2,
            False,
            "detect_issues",
            (120, 48, 168),
            ["extract", "detect_issues"],
        ),
        (
            "acceptance_builder",
            "acceptance_builder.check_v1",
            "web_mirror",
            {
                "brief_text": "Deliver automated PDF certificates in brand colors for every course.",
                "deliverable_text": "Implemented certificate template and PDF generation service.",
            },
            2,
            False,
            "compare",
            (220, 90, 310),
            ["compare", "extract"],
        ),
    ],
)
def test_sigkill_worker_during_provider_call_preserves_ledger_and_reconciles(
    runtime,
    product_id: str,
    scenario_id: str,
    frontend_id: str,
    input_payload: dict[str, object] | None,
    kill_on_request: int,
    paid: bool,
    second_step_id: str | None,
    first_step_tokens: tuple[int, int, int] | None,
    expected_jsonb_step_keys: list[str],
):
    factory, _, registry = runtime
    start_changes: dict[str, object] = {
        "product_id": product_id,
        "scenario_id": scenario_id,
        "frontend_id": frontend_id,
    }
    if input_payload is not None:
        start_changes["input_payload"] = input_payload
    with transaction_boundary(factory) as session:
        acceptance = start(
            session,
            registry,
            allowance() if paid else None,
            **start_changes,
        )
    database_url = engine_from_session_factory(factory).url.render_as_string(hide_password=False)
    receipts: list[dict[str, object]] = []
    mp = multiprocessing.get_context("spawn")
    parent_conn, child_conn = mp.Pipe()
    child = mp.Process(
        target=_run_provider_gated_worker,
        args=(database_url, acceptance.job_id, child_conn, str(FIXTURE_ROOT)),
    )
    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": _UnexpectedDispatchAdapter(receipts)},
    )
    child.start()
    child_conn.close()
    try:
        while len(receipts) < kill_on_request:
            deadline = time.monotonic() + 30.0
            while not parent_conn.poll(0.05):
                assert child.is_alive(), f"child worker exited early with code {child.exitcode}"
                assert time.monotonic() < deadline, "timed out waiting for provider receipt"
            receipts.append(parent_conn.recv())
            if len(receipts) < kill_on_request:
                parent_conn.send("continue")

        ledger_rows = [dict(r) for r in rows(factory, provider_calls_table)]
        assert len(ledger_rows) == len(receipts)
        by_dims = {_receipt_dimensions(r): r for r in ledger_rows}
        assert len(by_dims) == len(receipts)
        assert len({r["id"] for r in ledger_rows}) == len(receipts)

        matched_before_kill = [by_dims[_receipt_dimensions(rcpt)] for rcpt in receipts]
        interrupted_before_kill = matched_before_kill[-1]
        assert interrupted_before_kill["status"] is ProviderCallStatus.running
        assert interrupted_before_kill["physical_call_index"] == 1

        completed_before_kill = None
        if kill_on_request == 2:
            completed_before_kill = dict(matched_before_kill[0])
            assert completed_before_kill["status"] is ProviderCallStatus.succeeded
            assert completed_before_kill["step_id"] == "extract"
            assert completed_before_kill["physical_call_index"] == 1
            assert (
                completed_before_kill["input_tokens"],
                completed_before_kill["output_tokens"],
                completed_before_kill["total_tokens"],
            ) == first_step_tokens
            assert interrupted_before_kill["step_id"] == second_step_id
            assert interrupted_before_kill["action_run_id"] != completed_before_kill["action_run_id"]

        assert worker._reconciler.reconcile_once() == 0
        assert_meter(runtime, acceptance, ReservationState.reserved, 0, 1)
        still_running = next(
            r for r in rows(factory, provider_calls_table) if r["id"] == interrupted_before_kill["id"]
        )
        assert still_running["status"] is ProviderCallStatus.running

        child.kill()
        child.join(timeout=10)
        assert child.exitcode is not None

        assert worker._reconciler.reconcile_once() == 1
        after_first_sweep = {r["id"]: dict(r) for r in rows(factory, provider_calls_table)}
        assert len(after_first_sweep) == len(receipts)
        interrupted_after = after_first_sweep[interrupted_before_kill["id"]]
        assert interrupted_after["job_id"] == interrupted_before_kill["job_id"]
        assert interrupted_after["action_run_id"] == interrupted_before_kill["action_run_id"]
        assert interrupted_after["physical_call_index"] == interrupted_before_kill["physical_call_index"]
        assert interrupted_after["status"] is ProviderCallStatus.failed
        assert interrupted_after["failure_kind"] == "outcome_unknown"
        assert interrupted_after["error_code"] == "worker_lease_lost"
        assert math.isnan(interrupted_after["estimated_cost"])
        assert (
            interrupted_after["error_message_safe"]
            == "Worker stopped before the provider outcome was recorded."
        )
        assert interrupted_after["completed_at"] is not None
        assert interrupted_after["metadata"] == interrupted_before_kill["metadata"]

        if completed_before_kill is not None:
            assert after_first_sweep[completed_before_kill["id"]] == completed_before_kill

        job_row = rows(factory, jobs_table)[0]
        assert job_row["status"] is JobStatus.failed
        assert job_row["error_code"] == "worker_lease_lost"
        assert job_row["result_artifact_id"] is None
        scenario_row = rows(factory, scenario_sessions_table)[0]
        assert scenario_row["status"] is ScenarioSessionStatus.failed
        assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
        assert rows(factory, artifacts_table) == []

        action_runs_after_first = {r["id"]: dict(r) for r in rows(factory, action_runs_table)}
        assert len(action_runs_after_first) == len(receipts)
        for call in after_first_sweep.values():
            joined_action = action_runs_after_first[call["action_run_id"]]
            assert joined_action["job_id"] == call["job_id"]
            assert joined_action["scenario_session_id"] == call["scenario_session_id"]
            assert joined_action["step_id"] == call["step_id"]
            assert joined_action["action_type"] == call["action_type"]
            assert joined_action["action_config_id"] == call["action_config_id"]
            assert joined_action["input_artifact_id"] is None
            assert joined_action["output_artifact_id"] is None

        interrupted_action = action_runs_after_first[interrupted_before_kill["action_run_id"]]
        assert interrupted_action["status"] is ActionRunStatus.failed
        assert interrupted_action["error_code"] == "worker_lease_lost"
        assert interrupted_action["completed_at"] is not None

        workflow_state_after_first = job_row["metadata"]["workflow_state"]
        assert list(workflow_state_after_first["steps"]) == expected_jsonb_step_keys
        expected_step_order = (
            [completed_before_kill["step_id"], interrupted_before_kill["step_id"]]
            if completed_before_kill is not None
            else [interrupted_before_kill["step_id"]]
        )
        assert workflow_state_after_first["step_order"] == expected_step_order
        assert workflow_state_after_first["result_artifact_id"] is None
        assert workflow_state_after_first["last_successful_output_artifact_id"] is None
        interrupted_step_state = workflow_state_after_first["steps"][
            interrupted_before_kill["step_id"]
        ]
        assert interrupted_step_state["status"] == ActionRunStatus.failed.value
        assert interrupted_step_state["last_action_run_id"] == interrupted_before_kill[
            "action_run_id"
        ]
        assert interrupted_step_state["output_artifact_id"] is None
        assert interrupted_step_state["error_code"] == "worker_lease_lost"

        if completed_before_kill is not None:
            completed_action = action_runs_after_first[completed_before_kill["action_run_id"]]
            assert completed_action["status"] is ActionRunStatus.succeeded
            assert completed_action["error_code"] is None
            assert completed_action["completed_at"] is not None
            completed_step_state = workflow_state_after_first["steps"][
                completed_before_kill["step_id"]
            ]
            assert completed_step_state["status"] == ActionRunStatus.succeeded.value
            assert completed_step_state["last_action_run_id"] == completed_before_kill[
                "action_run_id"
            ]
            assert completed_step_state["output_artifact_id"] is None
            assert workflow_state_after_first["last_successful_step_id"] == completed_before_kill[
                "step_id"
            ]
        else:
            assert workflow_state_after_first["last_successful_step_id"] is None

        interrupted_events = _provider_events_for_call(factory, interrupted_before_kill["id"])
        assert [e["event_type"] for e in interrupted_events] == [
            "provider.request_started",
            "provider.request_failed",
        ]
        assert interrupted_events[1]["properties"]["failure_kind"] == "outcome_unknown"
        assert interrupted_events[1]["properties"]["error_code"] == "worker_lease_lost"
        if completed_before_kill is not None:
            completed_events = _provider_events_for_call(factory, completed_before_kill["id"])
            assert [e["event_type"] for e in completed_events] == [
                "provider.request_started",
                "provider.request_succeeded",
            ]

        all_events_after_first = _ordered_events(factory)
        action_events = [
            e for e in all_events_after_first if e["event_type"].startswith("action.")
        ]
        assert {e["action_run_id"] for e in action_events} == set(action_runs_after_first)
        provider_events = [
            e for e in all_events_after_first if e["event_type"].startswith("provider.request_")
        ]
        assert {e["provider_call_id"] for e in provider_events} == set(after_first_sweep)
        for ev in provider_events:
            assert ev["action_run_id"] == after_first_sweep[ev["provider_call_id"]]["action_run_id"]

        interrupted_action_events = [
            e for e in action_events if e["action_run_id"] == interrupted_before_kill["action_run_id"]
        ]
        assert [e["event_type"] for e in interrupted_action_events] == [
            "action.started",
            "action.failed",
        ]
        assert interrupted_action_events[1]["properties"]["error_code"] == "worker_lease_lost"

        interrupted_step_events = [
            e
            for e in all_events_after_first
            if e["event_type"].startswith("workflow.step_")
            and e["properties"].get("step_id") == interrupted_before_kill["step_id"]
        ]
        assert [e["event_type"] for e in interrupted_step_events] == [
            "workflow.step_started",
            "workflow.step_failed",
        ]
        assert interrupted_step_events[1]["action_run_id"] == interrupted_before_kill[
            "action_run_id"
        ]
        assert interrupted_step_events[1]["artifact_id"] is None
        assert interrupted_step_events[1]["properties"].get("output_artifact_id") is None
        assert interrupted_step_events[1]["properties"]["error_code"] == "worker_lease_lost"

        lifecycle_events = [
            e
            for e in all_events_after_first
            if e["event_type"].startswith(("workflow.", "action.", "provider."))
        ]
        expected_lifecycle = (
            [
                ("workflow.started", None),
                ("workflow.step_started", completed_before_kill["step_id"]),
                ("action.started", completed_before_kill["action_run_id"]),
                ("provider.request_started", completed_before_kill["action_run_id"]),
                ("provider.request_succeeded", completed_before_kill["action_run_id"]),
                ("action.succeeded", completed_before_kill["action_run_id"]),
                ("workflow.step_succeeded", completed_before_kill["step_id"]),
                ("workflow.step_started", interrupted_before_kill["step_id"]),
                ("action.started", interrupted_before_kill["action_run_id"]),
                ("provider.request_started", interrupted_before_kill["action_run_id"]),
                ("provider.request_failed", interrupted_before_kill["action_run_id"]),
                ("action.failed", interrupted_before_kill["action_run_id"]),
                ("workflow.step_failed", interrupted_before_kill["step_id"]),
                ("workflow.failed", None),
            ]
            if completed_before_kill is not None
            else [
                ("workflow.started", None),
                ("workflow.step_started", interrupted_before_kill["step_id"]),
                ("action.started", interrupted_before_kill["action_run_id"]),
                ("provider.request_started", interrupted_before_kill["action_run_id"]),
                ("provider.request_failed", interrupted_before_kill["action_run_id"]),
                ("action.failed", interrupted_before_kill["action_run_id"]),
                ("workflow.step_failed", interrupted_before_kill["step_id"]),
                ("workflow.failed", None),
            ]
        )
        assert [
            (
                e["event_type"],
                (
                    e["properties"].get("step_id")
                    if e["event_type"].startswith("workflow.step_")
                    else e["action_run_id"]
                ),
            )
            for e in lifecycle_events
        ] == expected_lifecycle
        for earlier, later in zip(lifecycle_events, lifecycle_events[1:], strict=False):
            assert earlier["timestamp"] < later["timestamp"]
        if completed_before_kill is not None:
            completed_action_events = [
                e
                for e in action_events
                if e["action_run_id"] == completed_before_kill["action_run_id"]
            ]
            assert [e["event_type"] for e in completed_action_events] == [
                "action.started",
                "action.succeeded",
            ]
            completed_step_events = [
                e
                for e in all_events_after_first
                if e["event_type"].startswith("workflow.step_")
                and e["properties"].get("step_id") == completed_before_kill["step_id"]
            ]
            assert [e["event_type"] for e in completed_step_events] == [
                "workflow.step_started",
                "workflow.step_succeeded",
            ]
            assert completed_step_events[1]["action_run_id"] == completed_before_kill[
                "action_run_id"
            ]
            assert completed_step_events[1]["artifact_id"] is None
            assert completed_step_events[1]["properties"]["output_artifact_id"] is None

        assert worker._reconciler.reconcile_once() == 0
        after_second_sweep = {r["id"]: dict(r) for r in rows(factory, provider_calls_table)}
        assert _normalize_provider_call_snapshot(
            after_second_sweep
        ) == _normalize_provider_call_snapshot(after_first_sweep)
        assert {r["id"]: dict(r) for r in rows(factory, action_runs_table)} == (
            action_runs_after_first
        )
        assert rows(factory, jobs_table)[0]["metadata"]["workflow_state"] == (
            workflow_state_after_first
        )
        assert _ordered_events(factory) == all_events_after_first
        assert len(_provider_events_for_call(factory, interrupted_before_kill["id"])) == 2
        if completed_before_kill is not None:
            assert len(_provider_events_for_call(factory, completed_before_kill["id"])) == 2

        assert asyncio.run(worker.process_next_job()) is None
        assert len(receipts) == kill_on_request
    finally:
        if child.is_alive():
            child.kill()
        child.join(timeout=10)
        parent_conn.close()
        worker.dispose()


class _RecordingFakeProviderAdapter:
    def __init__(self) -> None:
        self.receipts: list[dict[str, object]] = []
        self._delegate = FakeProviderAdapter(FIXTURE_ROOT)

    async def complete(self, request):
        self.receipts.append(
            {
                "job_id": request.job_id,
                "action_run_id": request.action_run_id,
                "step_id": request.step_id,
                "physical_call_index": request.physical_call_index,
            }
        )
        return await self._delegate.complete(request)


@pytest.mark.parametrize(
    "fault_mode",
    ["ambiguous_start", "failed_finish", "ambiguous_committed_finish"],
)
def test_worker_ledger_faults_classify_ambiguous_start_and_failed_finish_and_release_reservation(
    runtime,
    fault_mode: Literal["ambiguous_start", "failed_finish", "ambiguous_committed_finish"],
):
    factory, _, registry = runtime
    engine = engine_from_session_factory(factory)
    ledger_factory = build_session_factory(engine)
    with transaction_boundary(factory) as session:
        acceptance = start(
            session,
            registry,
            allowance(),
            scenario_id="kernel_demo.single_action_smoke_v1",
        )
    adapter = _RecordingFakeProviderAdapter()

    class _FaultingWorkerLedger(DurableProviderCallLedger):
        def create(self, record: ProviderCallRecord) -> ProviderCallRecord:
            if fault_mode == "ambiguous_start":
                super().create(record)
                raise RuntimeError("transient error after durable start commit")
            return super().create(record)

        def finish(self, record: ProviderCallRecord) -> ProviderCallRecord:
            if fault_mode == "failed_finish":
                raise RuntimeError("transient error before durable finish commit")
            return super().finish(record)

    if fault_mode == "ambiguous_committed_finish":
        opens = 0

        class _AmbiguousCommitSession:
            def __init__(self, inner):
                self._inner = inner

            @contextmanager
            def begin(self):
                with self._inner.begin() as tx:
                    yield tx
                raise RuntimeError("lost ack after finish commit")

            def __getattr__(self, name: str):
                return getattr(self._inner, name)

        class _AmbiguousFinishSessionFactory:
            kw = ledger_factory.kw

            def __call__(self, *args: Any, **kwargs: Any) -> Any:
                nonlocal opens
                opens += 1
                session = ledger_factory(*args, **kwargs)
                if opens == 2:
                    return _AmbiguousCommitSession(session)
                return session

        ledger = DurableProviderCallLedger(_AmbiguousFinishSessionFactory())  # type: ignore[arg-type]
    else:
        ledger = _FaultingWorkerLedger(ledger_factory)

    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": adapter},
        durable_provider_call_ledger=ledger,
    )
    try:
        asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()

    job_row = rows(factory, jobs_table)[0]
    scenario_row = rows(factory, scenario_sessions_table)[0]
    call_row = rows(factory, provider_calls_table)[0]

    if fault_mode == "ambiguous_start":
        assert len(adapter.receipts) == 0
        assert job_row["status"] is JobStatus.failed
        assert job_row["error_code"] == "provider_ledger_start_failed"
        assert scenario_row["status"] is ScenarioSessionStatus.failed
        assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
        assert call_row["status"] is ProviderCallStatus.failed
        assert call_row["failure_kind"] == "not_dispatched"
        assert call_row["error_code"] == "provider_ledger_start_failed"
        assert call_row["estimated_cost"] == 0.0
        assert "never began" in call_row["error_message_safe"]
        assert call_row["completed_at"] is not None
    elif fault_mode == "failed_finish":
        assert len(adapter.receipts) == 1
        assert job_row["status"] is JobStatus.failed
        assert job_row["error_code"] == "provider_ledger_finish_failed"
        assert scenario_row["status"] is ScenarioSessionStatus.failed
        assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
        assert call_row["status"] is ProviderCallStatus.failed
        assert call_row["failure_kind"] == "outcome_unknown"
        assert call_row["error_code"] == "provider_ledger_finish_failed"
        assert math.isnan(call_row["estimated_cost"])
        assert "durably recorded" in call_row["error_message_safe"]
        assert call_row["completed_at"] is not None
    else:
        assert opens == 3
        assert len(adapter.receipts) == 1
        assert job_row["status"] is JobStatus.succeeded
        assert scenario_row["status"] is ScenarioSessionStatus.completed
        assert_meter(runtime, acceptance, ReservationState.consumed, 1, 0)
        assert call_row["status"] is ProviderCallStatus.succeeded
        assert (
            call_row["input_tokens"],
            call_row["output_tokens"],
            call_row["total_tokens"],
        ) == (120, 48, 168)


def test_ambiguous_committed_finish_with_unknown_cost_publishes_and_consumes_reservation(runtime):
    factory, _, registry = runtime
    ledger_factory = build_session_factory(engine_from_session_factory(factory))
    with transaction_boundary(factory) as session:
        acceptance = start(
            session,
            registry,
            allowance(),
            scenario_id="kernel_demo.single_action_smoke_v1",
        )

    class _UnknownCostFakeAdapter(_RecordingFakeProviderAdapter):
        async def complete(self, request):
            response = await super().complete(request)
            return replace(response, estimated_cost=math.nan)

    opens = 0

    class _LostAckSession:
        def __init__(self, inner):
            self._inner = inner

        @contextmanager
        def begin(self):
            with self._inner.begin() as tx:
                yield tx
            raise RuntimeError("lost ack after NaN-cost finish commit")

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

    class _LostAckFinishFactory:
        kw = ledger_factory.kw

        def __call__(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal opens
            opens += 1
            session = ledger_factory(*args, **kwargs)
            return _LostAckSession(session) if opens == 2 else session

    adapter = _UnknownCostFakeAdapter()
    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": adapter},
        durable_provider_call_ledger=DurableProviderCallLedger(_LostAckFinishFactory()),  # type: ignore[arg-type]
    )
    try:
        asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()

    job_row = rows(factory, jobs_table)[0]
    scenario_row = rows(factory, scenario_sessions_table)[0]
    call_row = rows(factory, provider_calls_table)[0]
    assert opens == 3
    assert len(adapter.receipts) == 1
    assert job_row["status"] is JobStatus.succeeded
    assert scenario_row["status"] is ScenarioSessionStatus.completed
    assert_meter(runtime, acceptance, ReservationState.consumed, 1, 0)
    assert call_row["status"] is ProviderCallStatus.succeeded
    assert math.isnan(call_row["estimated_cost"])
    assert (
        call_row["input_tokens"],
        call_row["output_tokens"],
        call_row["total_tokens"],
    ) == (120, 48, 168)


def test_caller_rollback_reverts_publication_counters_scenario_and_events(runtime):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    events_before = rows(factory, event_log_table)
    with (
        pytest.raises(RuntimeError, match="caller rejection"),
        transaction_boundary(factory) as session,
    ):
        finalize_success(session, acceptance.job_id, final, config_registry=registry)
        raise RuntimeError("caller rejection")
    assert_meter(runtime, acceptance, ReservationState.reserved, 0, 1)
    assert rows(factory, artifacts_table) == []
    assert rows(factory, event_log_table) == events_before
    assert rows(factory, jobs_table)[0]["status"] is JobStatus.running
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.running


def test_expiry_committed_while_success_waits_for_scenario_lock_wins(runtime):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    engine = engine_from_session_factory(factory)
    waiting = threading.Event()

    def observe_lock(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT platform.scenario_sessions") and "FOR UPDATE" in statement:
            waiting.set()

    def publish():
        with transaction_boundary(factory) as session:
            return finalize_success(session, acceptance.job_id, final, config_registry=registry)

    sa.event.listen(engine, "before_cursor_execute", observe_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction_boundary(factory) as session:
                session.execute(
                    sa.update(scenario_sessions_table).values(status=ScenarioSessionStatus.expired)
                )
                future = pool.submit(publish)
                assert waiting.wait(10)
                assert not future.done()
            transition = future.result(timeout=10)
    finally:
        sa.event.remove(engine, "before_cursor_execute", observe_lock)
    assert transition.reservation.state is ReservationState.released
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
    assert rows(factory, artifacts_table) == []
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.expired


def test_success_prevents_stale_scenario_terminal_writer_and_stale_job_update(runtime, monkeypatch):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    with transaction_boundary(factory) as session:
        stale_scenario = ScenarioSessionRepository(session).get_in_scope(
            acceptance.scenario_session_id, tenant_id="anytoolai", region="ru"
        )
    with transaction_boundary(factory) as session:
        finalize_success(session, acceptance.job_id, final, config_registry=registry)
    with (
        pytest.raises(RuntimeError, match="already terminal"),
        transaction_boundary(factory) as session,
    ):
        ScenarioSessionRepository(session).update(
            replace(stale_scenario, status=ScenarioSessionStatus.expired),
            tenant_id="anytoolai",
            region="ru",
            product_id="kernel_demo",
            frontend_id="kernel_demo_ce",
        )
    assert_meter(runtime, acceptance, ReservationState.consumed, 1, 0)
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.completed

    # A stale read between update's validation and SQL cannot reset terminal job state.
    original_get = JobRepository.get

    def stale_get(self, job_id, *, for_update=False):
        if job_id == acceptance.job_id:
            return replace(final.job, status=JobStatus.running)
        return original_get(self, job_id, for_update=for_update)

    monkeypatch.setattr(JobRepository, "get", stale_get)
    with (
        pytest.raises(RuntimeError, match="state changed"),
        transaction_boundary(factory) as session,
    ):
        JobRepository(session).update(replace(final.job, status=JobStatus.running))
    assert rows(factory, jobs_table)[0]["status"] is JobStatus.succeeded


@pytest.mark.parametrize("paid", [True, False])
def test_immediate_handoff_uses_same_terminal_metering(runtime, paid):
    factory, app, registry = runtime
    with transaction_boundary(factory) as session:
        source, artifact = _seed_source(session)
    created = _create(app, source, artifact).json()
    grant = allowance() if paid else None
    with transaction_boundary(factory) as session:
        result = handoff_service(session, registry).accept(
            created["handoff_token"],
            AcceptHandoffCommand("anytoolai", "ru"),
            execution_owner=None if grant is None else grant.owner,
            paid_allowance=grant,
        )
    worker = worker_for(runtime)
    try:
        terminal = asyncio.run(worker.process_job(result.preview.target_job_id))
    finally:
        worker.dispose()
    assert terminal.status is JobStatus.succeeded
    reservation = next(
        r
        for r in rows(factory, execution_reservations_table)
        if r["job_id"] == result.preview.target_job_id
    )
    assert reservation["state"] is ReservationState.consumed
    table = paid_allowance_usage_table if paid else guest_quota_usage_table
    assert (rows(factory, table)[0]["used_count"], rows(factory, table)[0]["reserved_count"]) == (
        1,
        0,
    )
    with transaction_boundary(factory) as session:
        replay = handoff_service(session, registry).accept(
            created["handoff_token"],
            AcceptHandoffCommand("anytoolai", "ru"),
            execution_owner=None if grant is None else grant.owner,
        )
    assert replay.is_replay and replay.preview.target_job_id == terminal.id
    assert len(rows(factory, execution_reservations_table)) == 1


def test_reserved_job_without_reservation_fails_closed(runtime, monkeypatch):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    final = candidate(runtime, acceptance)
    monkeypatch.setattr(ExecutionReservationRepository, "get_by_job", lambda self, job_id: None)
    with (
        pytest.raises(RuntimeError, match="lacks its reservation"),
        transaction_boundary(factory) as session,
    ):
        finalize_success(session, acceptance.job_id, final, config_registry=registry)
    assert rows(factory, artifacts_table) == []
    assert rows(factory, paid_allowance_usage_table)[0]["used_count"] == 0


@pytest.mark.parametrize("paid", [True, False])
def test_last_unit_failure_restores_capacity_then_success_exhausts_it(runtime, paid):
    factory, app, registry = runtime
    policy = registry.get_quota_policy("kernel_demo.guest_quota_v1")
    registry = replace(
        registry, quotas={**registry.quotas, policy.quota_policy_id: replace(policy, limit_count=1)}
    )
    runtime = factory, app, registry
    grant = allowance() if paid else None
    with transaction_boundary(factory) as session:
        first = start(session, registry, grant)
    failed = candidate(runtime, first)
    with transaction_boundary(factory) as session:
        WorkflowJobService(
            JobRepository(session), EventEmitter(EventLogRepository(session))
        ).mark_failed(
            replace(failed.job, status=JobStatus.failed, result_artifact_id=None),
            error_code="test_failure",
        )
    assert_meter(runtime, first, ReservationState.released, 0, 0)
    with transaction_boundary(factory) as session:
        second = start(session, registry, grant, key="second")
    final = candidate(runtime, second)
    with transaction_boundary(factory) as session:
        transition = finalize_success(session, second.job_id, final, config_registry=registry)
        assert transition.became_exhausted
    with pytest.raises(QuotaExhaustedError), transaction_boundary(factory) as session:
        start(session, registry, grant, key="third")
    assert_meter(runtime, second, ReservationState.consumed, 1, 0)
    expected_accepted_jobs = 2
    assert len(rows(factory, jobs_table)) == expected_accepted_jobs


def test_expiry_winning_success_recovery_preserves_causal_step_history(runtime, monkeypatch):
    factory, _, _ = runtime
    acceptance = accepted(runtime)
    original = runner_module.finalize_success
    first = True

    def expire_before_recovery(session, job_id, final_result, *, config_registry):
        nonlocal first
        if first:
            first = False
            raise RuntimeError("publication transaction lost")
        with transaction_boundary(factory) as expiry_session:
            expiry_session.execute(
                sa.update(scenario_sessions_table).values(status=ScenarioSessionStatus.expired)
            )
        return original(session, job_id, final_result, config_registry=config_registry)

    monkeypatch.setattr(runner_module, "finalize_success", expire_before_recovery)
    worker = worker_for(runtime)
    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()
    assert result.status is JobStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.expired
    assert not [
        r
        for r in rows(factory, artifacts_table)
        if r["metadata"].get("artifact_role") == "workflow_result"
    ]
    events = rows(factory, event_log_table)
    for event_type in (
        "workflow.started",
        "workflow.step_started",
        "workflow.step_succeeded",
        "action.started",
        "action.succeeded",
        "provider.request_succeeded",
        "workflow.failed",
    ):
        assert sum(e["event_type"] == event_type for e in events) == 1


def test_durable_finish_failure_with_invalidated_workflow_connection_closes_row_as_outcome_unknown(
    runtime, monkeypatch
):
    factory, _, registry = runtime
    acceptance = accepted(runtime)

    dispatch_count = 0
    delegate = FakeProviderAdapter(FIXTURE_ROOT)

    class _CountingAdapter:
        async def complete(self, request):
            nonlocal dispatch_count
            dispatch_count += 1
            return await delegate.complete(request)

    workflow_pid: int | None = None
    original_request = ProviderGateway.request

    async def _capture_workflow_pid(self, request, *, session=None):
        nonlocal workflow_pid
        if session is not None and workflow_pid is None:
            workflow_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        return await original_request(self, request, session=session)

    def _fail_finish_and_break_workflow_connection(self, record):
        del self, record
        assert workflow_pid is not None
        with transaction_boundary(factory) as killer:
            terminated = killer.execute(
                sa.text("SELECT pg_terminate_backend(:pid, 5000)"),
                {"pid": workflow_pid},
            ).scalar_one()
        assert terminated is True
        raise sa.exc.OperationalError(
            "UPDATE platform.provider_calls",
            {},
            RuntimeError("connection lost during durable finish/readback"),
        )

    observed_handler_failures: list[tuple[Exception, ProviderCallLedgerError | None]] = []
    original_persist_handler_failure = RunWorkflowHandler._persist_handler_failure

    def _spy_persist_handler_failure(self, job_id, exc, *, ledger_error=None):
        observed_handler_failures.append((exc, ledger_error))
        return original_persist_handler_failure(self, job_id, exc, ledger_error=ledger_error)

    monkeypatch.setattr(ProviderGateway, "request", _capture_workflow_pid)
    monkeypatch.setattr(
        DurableProviderCallLedger, "finish", _fail_finish_and_break_workflow_connection
    )
    monkeypatch.setattr(
        RunWorkflowHandler, "_persist_handler_failure", _spy_persist_handler_failure
    )

    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": _CountingAdapter()},
    )
    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()

    assert dispatch_count == 1
    assert len(observed_handler_failures) == 1
    handler_exc, preserved_ledger_error = observed_handler_failures[0]
    assert isinstance(handler_exc, sa.exc.SQLAlchemyError)
    assert not isinstance(handler_exc, ProviderCallLedgerError)
    assert preserved_ledger_error is not None
    assert preserved_ledger_error.code == "provider_ledger_finish_failed"

    assert result is not None
    assert result.status is JobStatus.failed
    assert result.error_code == "provider_ledger_finish_failed"
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)

    provider_calls = rows(factory, provider_calls_table)
    assert len(provider_calls) == 1
    call = provider_calls[0]
    assert call["id"] == preserved_ledger_error.provider_call_id
    assert call["status"] is ProviderCallStatus.failed
    assert call["failure_kind"] == "outcome_unknown"
    assert call["error_code"] == "provider_ledger_finish_failed"
    assert call["completed_at"] is not None

    provider_events = _provider_events_for_call(factory, call["id"])
    assert [ev["event_type"] for ev in provider_events] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert provider_events[1]["properties"]["failure_kind"] == "outcome_unknown"

    action_runs = rows(factory, action_runs_table)
    assert len(action_runs) == 1
    action_run_id = action_runs[0]["id"]
    assert action_runs[0]["status"] is ActionRunStatus.failed
    assert action_runs[0]["error_code"] == "provider_ledger_finish_failed"
    assert call["action_run_id"] == action_run_id

    job_rows = rows(factory, jobs_table)
    step_state = job_rows[0]["metadata"]["workflow_state"]["steps"][call["step_id"]]
    assert step_state["last_action_run_id"] == action_run_id

    all_events = _ordered_events(factory)
    action_failed_events = [ev for ev in all_events if ev["event_type"] == "action.failed"]
    assert len(action_failed_events) == 1
    assert action_failed_events[0]["action_run_id"] == action_run_id
    assert action_failed_events[0]["properties"]["error_code"] == "provider_ledger_finish_failed"
    step_failed_events = [ev for ev in all_events if ev["event_type"] == "workflow.step_failed"]
    assert len(step_failed_events) == 1
    assert step_failed_events[0]["action_run_id"] == action_run_id
    assert step_failed_events[0]["properties"]["error_code"] == "provider_ledger_finish_failed"


def _cancel_blocked_worker_job(runtime, job_id: str) -> int:
    factory, _, registry = runtime
    dispatch_count = 0

    async def _run() -> None:
        entered = asyncio.Event()
        never = asyncio.Event()

        class _BlockingAdapter:
            async def complete(self, request):
                nonlocal dispatch_count
                del request
                dispatch_count += 1
                entered.set()
                await never.wait()

        worker = build_worker(
            session_factory=factory,
            config_registry=registry,
            provider_adapters={"fake": _BlockingAdapter()},
        )
        try:
            task = asyncio.create_task(worker.process_job(job_id))
            await asyncio.wait_for(entered.wait(), timeout=5.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            worker.dispose()

    asyncio.run(_run())
    return dispatch_count


def _assert_canceled_job(runtime, acceptance) -> dict[str, Any]:
    factory, _, _ = runtime
    job_rows = rows(factory, jobs_table)
    assert len(job_rows) == 1
    assert job_rows[0]["status"] is JobStatus.canceled
    assert job_rows[0]["error_code"] is None
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
    return job_rows[0]


def _assert_failed_finish_call(factory: SessionFactory, implicated_call_id: str) -> dict[str, Any]:
    provider_calls = rows(factory, provider_calls_table)
    assert len(provider_calls) == 1
    call = provider_calls[0]
    assert call["id"] == implicated_call_id
    assert call["status"] is ProviderCallStatus.failed
    assert call["failure_kind"] == "outcome_unknown"
    assert call["error_code"] == "provider_ledger_finish_failed"
    assert math.isnan(call["estimated_cost"])
    assert call["completed_at"] is not None

    provider_events = _provider_events_for_call(factory, call["id"])
    assert [ev["event_type"] for ev in provider_events] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert provider_events[1]["properties"]["failure_kind"] == "outcome_unknown"
    assert provider_events[1]["properties"]["error_code"] == "provider_ledger_finish_failed"
    return call


def _assert_canceled_action_history(
    factory: SessionFactory, job: dict[str, Any], call: dict[str, Any],
) -> list[dict]:
    action_runs = rows(factory, action_runs_table)
    assert len(action_runs) == 1
    action_run_id = action_runs[0]["id"]
    assert action_runs[0]["error_code"] == "action_execution_cancelled"
    assert call["action_run_id"] == action_run_id
    step_state = job["metadata"]["workflow_state"]["steps"][call["step_id"]]
    assert step_state["last_action_run_id"] == action_run_id

    all_events = _ordered_events(factory)
    step_failed_events = [
        ev for ev in all_events if ev["event_type"] == "workflow.step_failed"
    ]
    assert len(step_failed_events) == 1
    assert step_failed_events[0]["action_run_id"] == action_run_id

    provider_events = _provider_events_for_call(factory, call["id"])
    assert [ev["event_type"] for ev in provider_events] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert provider_events[1]["properties"]["failure_kind"] == "cancelled"
    assert provider_events[1]["properties"]["error_code"] == "provider_request_cancelled"
    return all_events


def test_cancellation_with_durable_finish_failure_preserves_ledger_error_code_on_provider_call(
    runtime, monkeypatch
):
    factory, _, _ = runtime
    acceptance = accepted(runtime)
    implicated_call_id: str | None = None
    sibling_call_id = "pc_cancel_sibling_running"

    def _fail_finish_and_seed_sibling(self, record):
        nonlocal implicated_call_id
        del self
        implicated_call_id = record.id
        with transaction_boundary(factory) as seed_session:
            existing = ProviderCallRepository(seed_session).get(record.id)
            assert existing is not None
            ProviderCallRepository(seed_session).create(
                replace(
                    existing,
                    id=sibling_call_id,
                    physical_call_index=existing.physical_call_index + 1,
                    status=ProviderCallStatus.running,
                    completed_at=None,
                    error_code=None,
                    error_message_safe=None,
                    failure_kind=None,
                )
            )
        raise sa.exc.OperationalError(
            "UPDATE platform.provider_calls",
            {},
            RuntimeError("durable finish failed during cancellation"),
        )

    monkeypatch.setattr(DurableProviderCallLedger, "finish", _fail_finish_and_seed_sibling)
    dispatch_count = _cancel_blocked_worker_job(runtime, acceptance.job_id)

    assert dispatch_count == 1
    assert implicated_call_id is not None
    _assert_canceled_job(runtime, acceptance)

    calls_by_id = {call["id"]: call for call in rows(factory, provider_calls_table)}
    assert set(calls_by_id) == {implicated_call_id, sibling_call_id}
    for call_id, expected_code, expected_msg in (
        (
            implicated_call_id,
            "provider_ledger_finish_failed",
            "Provider attempt outcome could not be durably recorded.",
        ),
        (
            sibling_call_id,
            "workflow_execution_cancelled",
            "Provider call outcome could not be durably recorded.",
        ),
    ):
        call = calls_by_id[call_id]
        assert call["status"] is ProviderCallStatus.failed
        assert call["failure_kind"] == "outcome_unknown"
        assert call["error_code"] == expected_code
        assert call["error_message_safe"] == expected_msg
        assert math.isnan(call["estimated_cost"])
        assert call["completed_at"] is not None
        call_events = _provider_events_for_call(factory, call_id)
        assert [ev["event_type"] for ev in call_events] == [
            "provider.request_started",
            "provider.request_failed",
        ]
        assert call_events[1]["properties"]["error_code"] == expected_code
        assert call_events[1]["properties"]["failure_kind"] == "outcome_unknown"


def test_handler_cancellation_fallback_preserves_ledger_error_when_rollback_recovery_is_bypassed(
    runtime, monkeypatch
):
    factory, _, _ = runtime
    acceptance = accepted(runtime)
    implicated_call_id: str | None = None
    observed_handler_cancellations: list[ProviderCallLedgerError | None] = []
    original_persist_cancellation = RunWorkflowHandler._persist_handler_cancellation

    def _spy_persist_cancellation(self, job_id, *, ledger_error=None):
        observed_handler_cancellations.append(ledger_error)
        return original_persist_cancellation(self, job_id, ledger_error=ledger_error)

    def _fail_finish(self, record):
        nonlocal implicated_call_id
        del self
        implicated_call_id = record.id
        raise sa.exc.OperationalError(
            "UPDATE platform.provider_calls",
            {},
            RuntimeError("durable finish failed during handler cancellation fallback"),
        )

    monkeypatch.setattr(DurableProviderCallLedger, "finish", _fail_finish)
    monkeypatch.setattr(
        runner_module,
        "_recover_canceled_workflow_row_after_rollback",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        RunWorkflowHandler, "_persist_handler_cancellation", _spy_persist_cancellation
    )
    dispatch_count = _cancel_blocked_worker_job(runtime, acceptance.job_id)

    assert dispatch_count == 1
    assert implicated_call_id is not None
    assert len(observed_handler_cancellations) == 1
    assert observed_handler_cancellations[0] is not None
    assert observed_handler_cancellations[0].code == "provider_ledger_finish_failed"
    assert observed_handler_cancellations[0].provider_call_id == implicated_call_id

    _assert_canceled_job(runtime, acceptance)

    call = _assert_failed_finish_call(factory, implicated_call_id)
    assert call["error_message_safe"] == "Provider attempt outcome could not be durably recorded."


def _terminate_worker_and_lease_backends(
    factory: SessionFactory,
    worker: Any,
    *,
    job_id: str,
    workflow_pid: int,
) -> None:
    lease_conn = worker._workflow_handler._lease._connections[job_id]
    lease_pid = lease_conn.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
    with transaction_boundary(factory) as killer:
        for pid in (workflow_pid, lease_pid):
            terminated = killer.execute(
                sa.text("SELECT pg_terminate_backend(:pid, 5000)"),
                {"pid": pid},
            ).scalar_one()
            assert terminated is True


def test_durable_start_after_connection_loss_and_lease_recovery_rejects_without_dispatch(
    runtime, monkeypatch
):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    dispatch_count = 0
    workflow_pid: int | None = None
    reconciled_counts: list[int] = []
    delegate = FakeProviderAdapter(FIXTURE_ROOT)

    class _CountingAdapter:
        async def complete(self, request):
            nonlocal dispatch_count
            dispatch_count += 1
            return await delegate.complete(request)

    original_request = ProviderGateway.request
    original_create = DurableProviderCallLedger.create

    async def _capture_workflow_pid(self, request, *, session=None):
        nonlocal workflow_pid
        if session is not None and workflow_pid is None:
            workflow_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        return await original_request(self, request, session=session)

    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": _CountingAdapter()},
    )
    sweeper = worker_for(runtime)

    def _disconnect_sweep_then_create(self, record):
        assert workflow_pid is not None
        _terminate_worker_and_lease_backends(
            factory, worker, job_id=acceptance.job_id, workflow_pid=workflow_pid
        )
        reconciled_counts.append(sweeper._reconciler.reconcile_once())
        return original_create(self, record)

    monkeypatch.setattr(ProviderGateway, "request", _capture_workflow_pid)
    monkeypatch.setattr(DurableProviderCallLedger, "create", _disconnect_sweep_then_create)

    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()
        sweeper.dispose()

    assert reconciled_counts == [1]
    assert dispatch_count == 0
    assert result is not None
    assert result.status is JobStatus.failed
    assert result.error_code == "worker_lease_lost"
    assert rows(factory, provider_calls_table) == []
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)
    assert not [
        ev for ev in _ordered_events(factory) if ev["event_type"].startswith("provider.")
    ]


def test_uncommitted_durable_start_serializes_with_lease_recovery_without_stranding_running_row(
    runtime, monkeypatch
):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    workflow_pid: int | None = None
    sweeper_pid: int | None = None
    reconciled_counts: list[int] = []
    sweeper_errors: list[BaseException] = []
    sweeper_thread: threading.Thread | None = None
    post_sweep_snapshot: dict[str, Any] = {}
    delegate = FakeProviderAdapter(FIXTURE_ROOT)
    unsigned_lock_key = _provider_ledger_job_lock_key(acceptance.job_id) & 0xFFFFFFFFFFFFFFFF
    expected_classid = (unsigned_lock_key >> 32) & 0xFFFFFFFF
    expected_objid = unsigned_lock_key & 0xFFFFFFFF

    class _SnapshotAfterSweepAdapter:
        async def complete(self, request):
            assert sweeper_thread is not None
            sweeper_thread.join(timeout=5.0)
            assert not sweeper_thread.is_alive()
            # Snapshot DB state while the worker is still inside the adapter (before any
            # finish/rollback/handler code runs), proving the first sweep alone closed the row.
            post_sweep_snapshot["jobs"] = [dict(r) for r in rows(factory, jobs_table)]
            post_sweep_snapshot["calls"] = [dict(r) for r in rows(factory, provider_calls_table)]
            post_sweep_snapshot["action_runs"] = [dict(r) for r in rows(factory, action_runs_table)]
            post_sweep_snapshot["artifacts"] = [dict(r) for r in rows(factory, artifacts_table)]
            post_sweep_snapshot["events"] = _ordered_events(factory)
            post_sweep_snapshot["second_sweep"] = sweeper._reconciler.reconcile_once()
            # Even if the stale worker then receives a response and attempts durable finish,
            # the closed worker_lease_lost row and released reservation must stay intact.
            return await delegate.complete(request)

    original_request = ProviderGateway.request
    original_repo_create = ProviderCallRepository.create
    original_acquire_lock = provider_recovery_module.acquire_provider_ledger_job_xact_lock
    interleaved = False

    async def _capture_workflow_pid(self, request, *, session=None):
        nonlocal workflow_pid
        if session is not None and workflow_pid is None:
            workflow_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        return await original_request(self, request, session=session)

    def _capture_sweeper_pid_and_acquire_lock(session, job_id):
        nonlocal sweeper_pid
        if (
            sweeper_thread is not None
            and threading.current_thread() is sweeper_thread
            and job_id == acceptance.job_id
        ):
            sweeper_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        return original_acquire_lock(session, job_id)

    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": _SnapshotAfterSweepAdapter()},
    )
    sweeper = worker_for(runtime)

    def _pause_uncommitted_insert_until_sweeper_blocks(self, record):
        nonlocal interleaved, sweeper_thread
        stored = original_repo_create(self, record)
        if interleaved or record.job_id != acceptance.job_id:
            return stored
        interleaved = True
        assert workflow_pid is not None
        _terminate_worker_and_lease_backends(
            factory, worker, job_id=acceptance.job_id, workflow_pid=workflow_pid
        )

        def _run_sweep() -> None:
            try:
                reconciled_counts.append(sweeper._reconciler.reconcile_once())
            except BaseException as exc:  # pragma: no cover - defensive capture
                sweeper_errors.append(exc)

        sweeper_thread = threading.Thread(target=_run_sweep, daemon=True)
        sweeper_thread.start()
        deadline = time.monotonic() + 5.0
        waiting_on_advisory = False
        while time.monotonic() < deadline:
            if sweeper_pid is not None:
                with transaction_boundary(factory) as probe:
                    waiting_on_advisory = bool(
                        probe.execute(
                            sa.text(
                                "SELECT EXISTS ("
                                "SELECT 1 FROM pg_locks "
                                "WHERE locktype = 'advisory' "
                                "AND objsubid = 1 "
                                "AND pid = :pid "
                                "AND classid::bigint = :classid "
                                "AND objid::bigint = :objid "
                                "AND NOT granted"
                                ")"
                            ),
                            {
                                "pid": sweeper_pid,
                                "classid": expected_classid,
                                "objid": expected_objid,
                            },
                        ).scalar_one()
                    )
                if waiting_on_advisory:
                    break
            time.sleep(0.02)
        assert sweeper_pid is not None
        assert waiting_on_advisory is True
        assert sweeper_thread.is_alive()
        return stored

    monkeypatch.setattr(ProviderGateway, "request", _capture_workflow_pid)
    monkeypatch.setattr(
        provider_recovery_module,
        "acquire_provider_ledger_job_xact_lock",
        _capture_sweeper_pid_and_acquire_lock,
    )
    monkeypatch.setattr(
        ProviderCallRepository, "create", _pause_uncommitted_insert_until_sweeper_blocks
    )

    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()
        sweeper.dispose()

    assert sweeper_errors == []
    assert reconciled_counts == [1]
    assert post_sweep_snapshot["second_sweep"] == 0

    final_jobs = [dict(r) for r in rows(factory, jobs_table)]
    final_calls = [dict(r) for r in rows(factory, provider_calls_table)]
    final_action_runs = [dict(r) for r in rows(factory, action_runs_table)]
    final_artifacts = [dict(r) for r in rows(factory, artifacts_table)]
    final_events = _ordered_events(factory)

    # Stale worker completion/rollback must preserve the winning lease-recovered history intact.
    assert final_jobs == post_sweep_snapshot["jobs"]
    assert final_action_runs == post_sweep_snapshot["action_runs"]
    assert final_artifacts == post_sweep_snapshot["artifacts"] == []
    assert final_events == post_sweep_snapshot["events"]

    for label_jobs, label_calls, label_action_runs, label_events in (
        (
            post_sweep_snapshot["jobs"],
            post_sweep_snapshot["calls"],
            post_sweep_snapshot["action_runs"],
            post_sweep_snapshot["events"],
        ),
        (
            final_jobs,
            final_calls,
            final_action_runs,
            final_events,
        ),
    ):
        assert len(label_jobs) == 1
        assert label_jobs[0]["status"] is JobStatus.failed
        assert label_jobs[0]["error_code"] == "worker_lease_lost"
        assert len(label_calls) == 1
        call = label_calls[0]
        assert call["status"] is ProviderCallStatus.failed
        assert call["failure_kind"] == "outcome_unknown"
        assert call["error_code"] == "worker_lease_lost"
        assert math.isnan(call["estimated_cost"])
        assert (
            call["error_message_safe"]
            == "Worker stopped before the provider outcome was recorded."
        )
        assert call["completed_at"] is not None

        assert len(label_action_runs) == 1
        action_run = label_action_runs[0]
        assert action_run["id"] == call["action_run_id"]
        assert action_run["status"] is ActionRunStatus.failed
        assert action_run["error_code"] == "worker_lease_lost"
        assert action_run["output_artifact_id"] is None
        assert action_run["metadata"]["reconstructed_from_provider_calls"] is True

        workflow_state = label_jobs[0]["metadata"]["workflow_state"]
        step_state = workflow_state["steps"][call["step_id"]]
        assert step_state["status"] == ActionRunStatus.failed.value
        assert step_state["error_code"] == "worker_lease_lost"
        assert step_state["last_action_run_id"] == action_run["id"]
        assert step_state["output_artifact_id"] is None

        provider_events = [ev for ev in label_events if ev["provider_call_id"] == call["id"]]
        assert [ev["event_type"] for ev in provider_events] == [
            "provider.request_started",
            "provider.request_failed",
        ]
        assert provider_events[1]["properties"]["error_code"] == "worker_lease_lost"
        assert provider_events[1]["properties"]["failure_kind"] == "outcome_unknown"

        action_events = [
            ev
            for ev in label_events
            if ev["event_type"] in {"action.started", "action.failed"}
            and ev["action_run_id"] == action_run["id"]
        ]
        assert [ev["event_type"] for ev in action_events] == [
            "action.started",
            "action.failed",
        ]
        assert action_events[1]["properties"]["error_code"] == "worker_lease_lost"

        step_failed_events = [
            ev for ev in label_events if ev["event_type"] == "workflow.step_failed"
        ]
        assert len(step_failed_events) == 1
        assert step_failed_events[0]["action_run_id"] == action_run["id"]
        assert step_failed_events[0]["properties"]["step_id"] == call["step_id"]
        assert step_failed_events[0]["properties"]["error_code"] == "worker_lease_lost"

        workflow_failed_events = [
            ev for ev in label_events if ev["event_type"] == "workflow.failed"
        ]
        assert len(workflow_failed_events) == 1
        assert workflow_failed_events[0]["properties"]["error_code"] == "worker_lease_lost"

    assert result is not None
    assert result.status is JobStatus.failed
    assert result.error_code == "worker_lease_lost"
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)


def test_cancellation_terminated_workflow_conn_before_terminal_event_preserves_canceled_job(
    runtime, monkeypatch
):
    factory, _, _ = runtime
    acceptance = accepted(runtime)

    workflow_pid: int | None = None
    original_request = ProviderGateway.request
    original_finish = DurableProviderCallLedger.finish
    original_persist_failure = RunWorkflowHandler._persist_handler_failure
    original_persist_cancellation = RunWorkflowHandler._persist_handler_cancellation
    handler_failures: list[Exception] = []
    handler_cancellations: list[ProviderCallLedgerError | None] = []

    async def _capture_workflow_pid(self, request, *, session=None):
        nonlocal workflow_pid
        if session is not None and workflow_pid is None:
            workflow_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        return await original_request(self, request, session=session)

    def _finish_then_terminate_workflow_backend(self, record):
        finished = original_finish(self, record)
        assert workflow_pid is not None
        with transaction_boundary(factory) as killer:
            terminated = killer.execute(
                sa.text("SELECT pg_terminate_backend(:pid, 5000)"),
                {"pid": workflow_pid},
            ).scalar_one()
        assert terminated is True
        return finished

    def _spy_persist_failure(self, job_id, exc, *, ledger_error=None):
        handler_failures.append(exc)
        return original_persist_failure(self, job_id, exc, ledger_error=ledger_error)

    def _spy_persist_cancellation(self, job_id, *, ledger_error=None):
        handler_cancellations.append(ledger_error)
        return original_persist_cancellation(self, job_id, ledger_error=ledger_error)

    monkeypatch.setattr(ProviderGateway, "request", _capture_workflow_pid)
    monkeypatch.setattr(
        DurableProviderCallLedger, "finish", _finish_then_terminate_workflow_backend
    )
    monkeypatch.setattr(RunWorkflowHandler, "_persist_handler_failure", _spy_persist_failure)
    monkeypatch.setattr(
        RunWorkflowHandler, "_persist_handler_cancellation", _spy_persist_cancellation
    )

    dispatch_count = _cancel_blocked_worker_job(runtime, acceptance.job_id)

    assert dispatch_count == 1
    assert handler_failures == []
    assert handler_cancellations == [None]

    job = _assert_canceled_job(runtime, acceptance)
    assert job["completed_at"] is not None

    provider_calls = rows(factory, provider_calls_table)
    assert len(provider_calls) == 1
    call = provider_calls[0]
    assert call["status"] is ProviderCallStatus.failed
    assert call["failure_kind"] == "cancelled"
    assert call["error_code"] == "provider_request_cancelled"
    assert call["completed_at"] is not None

    all_events = _assert_canceled_action_history(factory, job, call)
    assert any(ev["event_type"] == "workflow.canceled" for ev in all_events)
    assert not any(ev["event_type"] == "workflow.failed" for ev in all_events)


def test_cancellation_aborted_workflow_tx_on_terminal_event_preserves_canceled_job(
    runtime, monkeypatch
):
    factory, _, _ = runtime
    acceptance = accepted(runtime)

    original_create = EventLogRepository.create
    aborted_once = False

    def _abort_tx_on_first_provider_failed(
        self, record, *, allow_existing_event_id: bool = False
    ):
        nonlocal aborted_once
        if not aborted_once and record.event_type == "provider.request_failed":
            aborted_once = True
            # Abort the live PostgreSQL transaction (25P02 on subsequent SQL) without
            # killing the connection so rollback recovery runs on the same connection.
            self._session.execute(sa.text("SELECT 1 / 0"))
        return original_create(self, record, allow_existing_event_id=allow_existing_event_id)

    monkeypatch.setattr(EventLogRepository, "create", _abort_tx_on_first_provider_failed)

    dispatch_count = _cancel_blocked_worker_job(runtime, acceptance.job_id)

    assert aborted_once is True
    assert dispatch_count == 1
    job = _assert_canceled_job(runtime, acceptance)

    provider_calls = rows(factory, provider_calls_table)
    assert len(provider_calls) == 1
    call = provider_calls[0]
    assert call["status"] is ProviderCallStatus.failed
    assert call["failure_kind"] == "cancelled"
    assert call["error_code"] == "provider_request_cancelled"

    _assert_canceled_action_history(factory, job, call)


def test_cancellation_durable_finish_failure_and_terminated_workflow_conn_preserves_both(
    runtime, monkeypatch
):
    factory, _, _ = runtime
    acceptance = accepted(runtime)

    workflow_pid: int | None = None
    implicated_call_id: str | None = None
    original_request = ProviderGateway.request
    original_persist_failure = RunWorkflowHandler._persist_handler_failure
    original_persist_cancellation = RunWorkflowHandler._persist_handler_cancellation
    handler_failures: list[Exception] = []
    handler_cancellations: list[ProviderCallLedgerError | None] = []

    async def _capture_workflow_pid(self, request, *, session=None):
        nonlocal workflow_pid
        if session is not None and workflow_pid is None:
            workflow_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        return await original_request(self, request, session=session)

    def _fail_finish_and_terminate_workflow_backend(self, record):
        nonlocal implicated_call_id
        del self
        implicated_call_id = record.id
        assert workflow_pid is not None
        with transaction_boundary(factory) as killer:
            terminated = killer.execute(
                sa.text("SELECT pg_terminate_backend(:pid, 5000)"),
                {"pid": workflow_pid},
            ).scalar_one()
        assert terminated is True
        raise sa.exc.OperationalError(
            "UPDATE platform.provider_calls",
            {},
            RuntimeError("durable finish failed and workflow connection terminated"),
        )

    def _spy_persist_failure(self, job_id, exc, *, ledger_error=None):
        handler_failures.append(exc)
        return original_persist_failure(self, job_id, exc, ledger_error=ledger_error)

    def _spy_persist_cancellation(self, job_id, *, ledger_error=None):
        handler_cancellations.append(ledger_error)
        return original_persist_cancellation(self, job_id, ledger_error=ledger_error)

    monkeypatch.setattr(ProviderGateway, "request", _capture_workflow_pid)
    monkeypatch.setattr(
        DurableProviderCallLedger, "finish", _fail_finish_and_terminate_workflow_backend
    )
    monkeypatch.setattr(RunWorkflowHandler, "_persist_handler_failure", _spy_persist_failure)
    monkeypatch.setattr(
        RunWorkflowHandler, "_persist_handler_cancellation", _spy_persist_cancellation
    )

    dispatch_count = _cancel_blocked_worker_job(runtime, acceptance.job_id)

    assert dispatch_count == 1
    assert implicated_call_id is not None
    assert handler_failures == []
    assert len(handler_cancellations) == 1
    assert handler_cancellations[0] is not None
    assert handler_cancellations[0].code == "provider_ledger_finish_failed"
    assert handler_cancellations[0].provider_call_id == implicated_call_id

    _assert_canceled_job(runtime, acceptance)

    _assert_failed_finish_call(factory, implicated_call_id)


def test_cancellation_terminated_workflow_conn_preserves_committed_terminal_decision(
    runtime, monkeypatch
):
    factory, _, registry = runtime
    acceptance = accepted(runtime)

    workflow_pid: int | None = None
    original_request = ProviderGateway.request
    original_finish = DurableProviderCallLedger.finish

    async def _capture_workflow_pid(self, request, *, session=None):
        nonlocal workflow_pid
        if session is not None and workflow_pid is None:
            workflow_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        return await original_request(self, request, session=session)

    def _finish_terminate_and_commit_external_failure(self, record):
        finished = original_finish(self, record)
        assert workflow_pid is not None
        with transaction_boundary(factory) as killer:
            terminated = killer.execute(
                sa.text("SELECT pg_terminate_backend(:pid, 5000)"),
                {"pid": workflow_pid},
            ).scalar_one()
        assert terminated is True
        # Simulate another terminal owner (e.g. lease recovery) committing `failed`
        # before the cancelled worker's fresh-session handler recovery runs.
        external_worker = build_worker(session_factory=factory, config_registry=registry)
        try:
            external_worker._workflow_handler.terminate_orphaned_job(acceptance.job_id)
        finally:
            external_worker.dispose()
        return finished

    monkeypatch.setattr(ProviderGateway, "request", _capture_workflow_pid)
    monkeypatch.setattr(
        DurableProviderCallLedger, "finish", _finish_terminate_and_commit_external_failure
    )

    dispatch_count = _cancel_blocked_worker_job(runtime, acceptance.job_id)

    assert dispatch_count == 1
    job_rows = rows(factory, jobs_table)
    assert len(job_rows) == 1
    assert job_rows[0]["status"] is JobStatus.failed
    assert job_rows[0]["error_code"] == "worker_lease_lost"
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)

    provider_calls = rows(factory, provider_calls_table)
    assert len(provider_calls) == 1
    call = provider_calls[0]
    assert call["status"] is ProviderCallStatus.failed
    assert call["failure_kind"] == "cancelled"
    assert call["error_code"] == "provider_request_cancelled"

    provider_events = _provider_events_for_call(factory, call["id"])
    assert [ev["event_type"] for ev in provider_events] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert provider_events[1]["properties"]["failure_kind"] == "cancelled"
    assert provider_events[1]["properties"]["error_code"] == "provider_request_cancelled"


@pytest.mark.parametrize("fault_mode", ["terminated_backend", "aborted_tx"])
def test_non_cancellation_terminal_provider_event_db_failure_recovers_action_and_step_correlation(
    runtime,
    monkeypatch,
    fault_mode: Literal["terminated_backend", "aborted_tx"],
):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    dispatch_count = 0
    workflow_pid: int | None = None
    fault_injected = False
    delegate = FakeProviderAdapter(FIXTURE_ROOT)

    class _CountingAdapter:
        async def complete(self, request):
            nonlocal dispatch_count
            dispatch_count += 1
            return await delegate.complete(request)

    if fault_mode == "terminated_backend":
        original_request = ProviderGateway.request
        original_finish = DurableProviderCallLedger.finish

        async def _capture_workflow_pid(self, request, *, session=None):
            nonlocal workflow_pid
            if session is not None and workflow_pid is None:
                workflow_pid = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
            return await original_request(self, request, session=session)

        def _finish_then_terminate_workflow_backend(self, record):
            nonlocal fault_injected
            finished = original_finish(self, record)
            if not fault_injected:
                fault_injected = True
                assert workflow_pid is not None
                with transaction_boundary(factory) as killer:
                    terminated = killer.execute(
                        sa.text("SELECT pg_terminate_backend(:pid, 5000)"),
                        {"pid": workflow_pid},
                    ).scalar_one()
                assert terminated is True
            return finished

        monkeypatch.setattr(ProviderGateway, "request", _capture_workflow_pid)
        monkeypatch.setattr(
            DurableProviderCallLedger,
            "finish",
            _finish_then_terminate_workflow_backend,
        )
    else:
        original_create = EventLogRepository.create

        def _abort_tx_on_first_provider_succeeded(
            self, record, *, allow_existing_event_id: bool = False
        ):
            nonlocal fault_injected
            if not fault_injected and record.event_type == "provider.request_succeeded":
                fault_injected = True
                self._session.execute(sa.text("SELECT 1 / 0"))
            return original_create(
                self,
                record,
                allow_existing_event_id=allow_existing_event_id,
            )

        monkeypatch.setattr(EventLogRepository, "create", _abort_tx_on_first_provider_succeeded)

    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": _CountingAdapter()},
    )
    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()

    assert fault_injected is True
    assert dispatch_count == 1
    assert result is not None
    assert result.status is JobStatus.failed
    assert result.error_code == "provider_event_emit_failed"
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)

    provider_calls = rows(factory, provider_calls_table)
    assert len(provider_calls) == 1
    call = provider_calls[0]
    assert call["status"] is ProviderCallStatus.succeeded
    assert call["total_tokens"] > 0
    assert call["completed_at"] is not None

    provider_events = _provider_events_for_call(factory, call["id"])
    assert [ev["event_type"] for ev in provider_events] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    action_runs = rows(factory, action_runs_table)
    assert len(action_runs) == 1
    action_run_id = action_runs[0]["id"]
    assert action_runs[0]["status"] is ActionRunStatus.failed
    assert action_runs[0]["error_code"] == "provider_event_emit_failed"
    assert call["action_run_id"] == action_run_id

    job_rows = rows(factory, jobs_table)
    assert len(job_rows) == 1
    step_state = job_rows[0]["metadata"]["workflow_state"]["steps"][call["step_id"]]
    assert step_state["last_action_run_id"] == action_run_id

    all_events = _ordered_events(factory)
    action_failed_events = [ev for ev in all_events if ev["event_type"] == "action.failed"]
    assert len(action_failed_events) == 1
    assert action_failed_events[0]["action_run_id"] == action_run_id
    assert action_failed_events[0]["properties"]["error_code"] == "provider_event_emit_failed"
    step_failed_events = [ev for ev in all_events if ev["event_type"] == "workflow.step_failed"]
    assert len(step_failed_events) == 1
    assert step_failed_events[0]["action_run_id"] == action_run_id
    assert step_failed_events[0]["properties"]["error_code"] == "provider_event_emit_failed"
    assert any(ev["event_type"] == "workflow.failed" for ev in all_events)
    assert not any(ev["event_type"] == "workflow.succeeded" for ev in all_events)


def test_action_succeeded_event_db_abort_recovers_succeeded_action_and_correlated_step_failure(
    runtime,
    monkeypatch,
):
    factory, _, registry = runtime
    acceptance = accepted(runtime)
    dispatch_count = 0
    aborted_once = False
    delegate = FakeProviderAdapter(FIXTURE_ROOT)

    class _CountingAdapter:
        async def complete(self, request):
            nonlocal dispatch_count
            dispatch_count += 1
            return await delegate.complete(request)

    original_create = EventLogRepository.create

    def _abort_tx_on_first_action_succeeded(
        self, record, *, allow_existing_event_id: bool = False
    ):
        nonlocal aborted_once
        if not aborted_once and record.event_type == "action.succeeded":
            aborted_once = True
            self._session.execute(sa.text("SELECT 1 / 0"))
        return original_create(self, record, allow_existing_event_id=allow_existing_event_id)

    monkeypatch.setattr(EventLogRepository, "create", _abort_tx_on_first_action_succeeded)

    worker = build_worker(
        session_factory=factory,
        config_registry=registry,
        provider_adapters={"fake": _CountingAdapter()},
    )
    try:
        result = asyncio.run(worker.process_job(acceptance.job_id))
    finally:
        worker.dispose()

    assert aborted_once is True
    assert dispatch_count == 1
    assert result is not None
    assert result.status is JobStatus.failed
    assert rows(factory, scenario_sessions_table)[0]["status"] is ScenarioSessionStatus.failed
    assert_meter(runtime, acceptance, ReservationState.released, 0, 0)

    provider_calls = rows(factory, provider_calls_table)
    assert len(provider_calls) == 1
    call = provider_calls[0]
    assert call["status"] is ProviderCallStatus.succeeded

    action_runs = rows(factory, action_runs_table)
    assert len(action_runs) == 1
    action_run_id = action_runs[0]["id"]
    assert action_runs[0]["status"] is ActionRunStatus.succeeded
    assert action_runs[0]["output_artifact_id"] is not None
    assert call["action_run_id"] == action_run_id

    artifact_rows = rows(factory, artifacts_table)
    assert any(row["id"] == action_runs[0]["output_artifact_id"] for row in artifact_rows)

    job_rows = rows(factory, jobs_table)
    step_state = job_rows[0]["metadata"]["workflow_state"]["steps"][call["step_id"]]
    assert step_state["last_action_run_id"] == action_run_id

    all_events = _ordered_events(factory)
    event_types = [ev["event_type"] for ev in all_events]
    for required_event in (
        "action.started",
        "provider.request_started",
        "provider.request_succeeded",
        "artifact.created",
        "action.succeeded",
        "workflow.step_failed",
        "workflow.failed",
    ):
        assert required_event in event_types
    action_succeeded_events = [ev for ev in all_events if ev["event_type"] == "action.succeeded"]
    assert len(action_succeeded_events) == 1
    assert action_succeeded_events[0]["action_run_id"] == action_run_id
    step_failed_events = [ev for ev in all_events if ev["event_type"] == "workflow.step_failed"]
    assert len(step_failed_events) == 1
    assert step_failed_events[0]["action_run_id"] == action_run_id
