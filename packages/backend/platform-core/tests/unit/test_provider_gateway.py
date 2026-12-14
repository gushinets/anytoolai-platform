from __future__ import annotations

import asyncio
import json
import math
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

import pytest
import sqlalchemy as sa
from anytoolai_platform_core.actions.models import ActionRunRecord
from anytoolai_platform_core.actions.repository import ActionRunRepository
from anytoolai_platform_core.bootstrap.registry import build_config_registry
from anytoolai_platform_core.common.errors import PlatformError
from anytoolai_platform_core.common.metadata import metadata_str
from anytoolai_platform_core.config.registry import ConfigRegistry
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.providers.adapters.fake import FakeProviderAdapter
from anytoolai_platform_core.providers.gateway import (
    ProviderCallEventError,
    ProviderCallLedgerError,
    ProviderGateway,
    ProviderGatewayExecutionError,
    ProviderLedgerErrorCode,
)
from anytoolai_platform_core.providers.gateway.events import (
    event_context_from_resolved_request,
)
from anytoolai_platform_core.providers.gateway.metadata import sanitize_metadata
from anytoolai_platform_core.providers.gateway.recovery import (
    recover_provider_call_events_after_rollback,
)
from anytoolai_platform_core.providers.models import (
    ProviderCallRecord,
    ProviderCallStatus,
    ProviderMessage,
    ProviderModelAddressing,
    ProviderPolicy,
    ProviderRequest,
    ProviderResponse,
    ProviderRetryHardLimits,
    ProviderRetryPolicy,
    ProviderTransportRetryPolicy,
    ProviderUsage,
    ProviderValidationRetryPolicy,
    ReasoningEffort,
    ResolvedProviderRequest,
    StructuredOutputMode,
)
from anytoolai_platform_core.providers.policies import ProviderPolicyResolver
from anytoolai_platform_core.providers.repository import (
    DurableProviderCallLedger,
    ProviderCallLedgerConflictError,
    ProviderCallRepository,
)
from anytoolai_platform_core.scenarios.models import ScenarioSessionRecord
from anytoolai_platform_core.scenarios.repository import ScenarioSessionRepository
from anytoolai_platform_core.storage.db import event_log_table, provider_calls_table
from anytoolai_platform_core.storage.transactions import (
    build_session_factory,
    transaction_boundary,
)
from anytoolai_platform_core.workflows.models import JobRecord, JobStatus
from anytoolai_platform_core.workflows.repository import JobRepository
from providers import wire_adapter

from tests.db_support import provision_database

REPO_ROOT = Path(__file__).resolve().parents[5]
CONFIG_ROOT = REPO_ROOT / "configs" / "kernel"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "provider" / "fake_provider_outputs"
DEFAULT_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
KERNEL_EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "values": {"type": "object"},
        "missing_fields": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["values", "missing_fields"],
    "additionalProperties": False,
}
pytestmark = [pytest.mark.postgresql, pytest.mark.slow]


@pytest.fixture
def runtime_engine() -> Iterator[sa.Engine]:
    with provision_database(
        database_name_prefix="anytoolai_provider_gateway_test",
        skip_reason="PostgreSQL provider gateway coverage",
    ) as (engine, _alembic_config, _database_url):
        yield engine


@pytest.fixture
def session_factory(runtime_engine: sa.Engine) -> sa.orm.sessionmaker[sa.orm.Session]:
    return build_session_factory(runtime_engine)


@pytest.fixture
def config_registry() -> ConfigRegistry:
    return build_config_registry(CONFIG_ROOT)


def make_scenario_session(**overrides: Any) -> ScenarioSessionRecord:
    values = {
        "tenant_id": "tenant_demo",
        "region": "eu-central",
        "product_id": "kernel_demo",
        "frontend_id": "kernel_demo_ce",
        "scenario_id": "kernel_demo.single_action_smoke_v1",
        "scenario_version": 1,
    }
    values.update(overrides)
    return ScenarioSessionRecord(**values)


def make_job(scenario_session_id: str, **overrides: Any) -> JobRecord:
    values = {
        "tenant_id": "tenant_demo",
        "region": "eu-central",
        "product_id": "kernel_demo",
        "frontend_id": "kernel_demo_ce",
        "scenario_session_id": scenario_session_id,
        "workflow_id": "kernel_demo.single_action_extract_v1",
        "workflow_version": 1,
    }
    values.update(overrides)
    return JobRecord(**values)


def make_action_run(
    scenario_session_id: str,
    job_id: str,
    **overrides: Any,
) -> ActionRunRecord:
    values = {
        "tenant_id": "tenant_demo",
        "region": "eu-central",
        "product_id": "kernel_demo",
        "frontend_id": "kernel_demo_ce",
        "scenario_session_id": scenario_session_id,
        "job_id": job_id,
        "workflow_id": "kernel_demo.single_action_extract_v1",
        "step_id": "extract",
        "action_type": "text.extract_structured_fields",
        "action_config_id": "kernel_demo.extract_structured_fields_v1",
    }
    values.update(overrides)
    return ActionRunRecord(**values)


def seed_runtime_chain(
    session: sa.orm.Session,
    *,
    job_status: JobStatus = JobStatus.created,
) -> tuple[ScenarioSessionRecord, JobRecord, ActionRunRecord]:
    scenario_session = ScenarioSessionRepository(session).create(make_scenario_session())
    job = JobRepository(session).create(make_job(scenario_session.id, status=job_status))
    action_run = ActionRunRepository(session).create(
        make_action_run(scenario_session.id, job.id)
    )
    return scenario_session, job, action_run


def seed_committed_running_runtime_chain(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> tuple[ScenarioSessionRecord, JobRecord, ActionRunRecord]:
    with transaction_boundary(session_factory) as setup_session:
        return seed_runtime_chain(setup_session, job_status=JobStatus.running)


def build_request(
    scenario_session: ScenarioSessionRecord,
    job: JobRecord,
    action_run: ActionRunRecord,
    **overrides: Any,
) -> ProviderRequest:
    values = {
        "provider_policy_ref": "default_fake_provider_v1",
        "tenant_id": scenario_session.tenant_id,
        "region": scenario_session.region,
        "product_id": scenario_session.product_id,
        "frontend_id": scenario_session.frontend_id,
        "scenario_session_id": scenario_session.id,
        "job_id": job.id,
        "workflow_id": action_run.workflow_id,
        "workflow_version": job.workflow_version,
        "step_id": action_run.step_id,
        "action_run_id": action_run.id,
        "action_type": action_run.action_type,
        "action_config_id": action_run.action_config_id,
        "prompt": "return structured json",
        "prompt_ref": "kernel_demo.extract_structured_fields.v1",
        "response_schema": None,
        "metadata": {"trace": "trace-123", "api_key": "do-not-persist"},
        "request_id": "req-123",
        "correlation_id": "corr-456",
        "semantic_attempt_index": 1,
        "pydantic_run_id": "pydantic-run-demo",
    }
    values.update(overrides)
    return ProviderRequest(**values)


def build_policy_resolver(*policies: ProviderPolicy) -> ProviderPolicyResolver:
    return ProviderPolicyResolver(
        ConfigRegistry(
            loaded_from=CONFIG_ROOT,
            tenants={},
            regions={},
            provider_policies={
                policy.provider_policy_ref: policy for policy in policies
            },
            action_definitions={},
            action_configurations={},
            workflows={},
            scenarios={},
            products={},
            prompts={},
            schemas={},
            quotas={},
            handoffs={},
        )
    )


def build_resolved_request(**overrides: Any) -> ResolvedProviderRequest:
    values = {
        "provider_policy_ref": "default_fake_provider_v1",
        "provider": "fake",
        "model": "fake-json-v1",
        "temperature": 0.0,
        "timeout_seconds": 30,
        "retry_policy": ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(owner="fake_adapter", max_attempts=1),
            validation=ProviderValidationRetryPolicy(owner="pydanticai", max_attempts=1),
            hard_limits=ProviderRetryHardLimits(
                max_physical_provider_calls_per_action=1
            ),
        ),
        "structured_output_mode": StructuredOutputMode.json_schema,
        "tenant_id": "tenant_demo",
        "region": "eu-central",
        "product_id": "kernel_demo",
        "frontend_id": "kernel_demo_ce",
        "scenario_session_id": "scenario_session_demo",
        "job_id": "job_demo",
        "workflow_id": "workflow_demo",
        "workflow_version": 1,
        "step_id": "extract",
        "action_run_id": "action_run_demo",
        "action_type": "text.extract_structured_fields",
        "action_config_id": "kernel_demo.extract_structured_fields_v1",
        "prompt": "identical prompt",
        "messages": (
            ProviderMessage(role="user", content="identical prompt"),
        ),
    }
    values.update(overrides)
    return ResolvedProviderRequest(**values)


def test_provider_event_context_uses_canonical_metadata_helper() -> None:
    metadata = {
        "guest_id": "guest-demo",
        "user_id": "",
        "scenario_chain_id": 42,
        "handoff_id": "handoff-demo",
        "acquisition_source": "kernel_demo_ce",
    }

    context = event_context_from_resolved_request(
        build_resolved_request(metadata=metadata)
    )

    assert context.guest_id == metadata_str(metadata, "guest_id")
    assert context.user_id == metadata_str(metadata, "user_id")
    assert context.scenario_chain_id == metadata_str(metadata, "scenario_chain_id")
    assert context.handoff_id == metadata_str(metadata, "handoff_id")
    assert context.acquisition_source == metadata_str(metadata, "acquisition_source")


class TransportRetryAdapter:
    def __init__(self) -> None:
        self.call_count = 0
        self.requests: list[ResolvedProviderRequest] = []

    async def complete(self, request: Any) -> ProviderResponse:
        self.call_count += 1
        self.requests.append(request)
        if self.call_count == 1:
            raise RuntimeError("transport exploded with secret_token=abc123")
        return ProviderResponse(
            provider_policy_ref=request.provider_policy_ref,
            provider=request.provider,
            model=request.model,
            output_text='{"ok": true}',
            usage=ProviderUsage(input_tokens=6, output_tokens=2),
        )


class AlwaysFailAdapter:
    async def complete(self, request: Any) -> ProviderResponse:
        raise RuntimeError(f"provider exploded for {request.model} with secret_token=abc123")


class AlwaysSucceedAdapter:
    async def complete(self, request: Any) -> ProviderResponse:
        return ProviderResponse(
            provider_policy_ref=request.provider_policy_ref,
            provider=request.provider,
            model=request.model,
            output_text='{"ok": true}',
            usage=ProviderUsage(input_tokens=6, output_tokens=2),
        )


class UnsafeRawTextAdapter:
    async def complete(self, request: Any) -> ProviderResponse:
        raise RuntimeError(
            "provider raw response echoed prompt="
            f"{request.prompt}; user_text=deadline budget deliverables"
        )


class UnsafeGatewayErrorAdapter:
    async def complete(self, request: Any) -> ProviderResponse:
        raise ProviderGatewayExecutionError(
            provider_policy_ref=request.provider_policy_ref,
            provider=request.provider,
            model=request.model,
            error_code="provider_request_failed",
            error_type="CustomAdapterGatewayError",
            message=(
                "adapter echoed prompt="
                f"{request.prompt}; user_text=deadline budget deliverables"
            ),
            resolved_request=request,
            failure_kind="transport",
        )


class PlatformFailureAdapter:
    async def complete(self, request: Any) -> ProviderResponse:
        del request
        raise PlatformError("provider_unavailable", "safe provider failure")


class CancelledAdapter:
    async def complete(self, request: Any) -> ProviderResponse:
        del request
        raise asyncio.CancelledError()


def _provider_rows(session: sa.orm.Session) -> list[dict[str, Any]]:
    return list(
        session.execute(
            sa.select(provider_calls_table).order_by(
                provider_calls_table.c.physical_call_index,
                provider_calls_table.c.id,
            )
        ).mappings()
    )


def test_sanitize_metadata_redacts_secret_keys_but_preserves_token_usage_fields() -> None:
    sanitized = sanitize_metadata(
        {
            "api_key": "sk-live-abc123",
            "user_api_key": "sk-live-def456",
            "authorization": "Bearer abc123",
            "cookie": "session=abc123",
            "credential": "abc123",
            "password": "hunter2",
            "secret": "abc123",
            "auth_token": "abc123",
            "session_token": "abc123",
            "total_tokens": 42,
            "prompt_tokens": 10,
            "completion_tokens": 32,
            "input_tokens": 10,
            "output_tokens": 32,
            "usage": {"total_tokens": 42, "prompt_tokens": 10, "completion_tokens": 32},
        }
    )

    assert sanitized["api_key"] == "[redacted]"
    assert sanitized["user_api_key"] == "[redacted]"
    assert sanitized["authorization"] == "[redacted]"
    assert sanitized["cookie"] == "[redacted]"
    assert sanitized["credential"] == "[redacted]"
    assert sanitized["password"] == "[redacted]"
    assert sanitized["secret"] == "[redacted]"
    assert sanitized["auth_token"] == "[redacted]"
    assert sanitized["session_token"] == "[redacted]"
    assert sanitized["total_tokens"] == 42
    assert sanitized["prompt_tokens"] == 10
    assert sanitized["completion_tokens"] == 32
    assert sanitized["input_tokens"] == 10
    assert sanitized["output_tokens"] == 32
    assert sanitized["usage"] == {
        "total_tokens": 42,
        "prompt_tokens": 10,
        "completion_tokens": 32,
    }


def test_provider_policy_resolution_uses_nested_retry_policy(
    config_registry: ConfigRegistry,
) -> None:
    policy = ProviderPolicyResolver(config_registry).resolve("default_text_generation_v1")

    assert policy.provider == "litellm"
    assert policy.retry_policy.transport.max_attempts == 2
    assert policy.retry_policy.transport.litellm_num_retries_per_attempt == 0
    assert policy.retry_policy.validation.max_attempts == 2


def test_gateway_success_persists_adr_0007_provider_call_ledger(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
    config_registry: ConfigRegistry,
) -> None:
    gateway = ProviderGateway(
        {"fake": FakeProviderAdapter(FIXTURE_ROOT)},
        ProviderPolicyResolver(config_registry),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    response_schema=KERNEL_EXTRACT_SCHEMA,
                ),
                session=session,
            )
        )
        rows = _provider_rows(session)

    assert json.loads(response.output_text)["values"]["deadline"] == "next Friday"
    assert response.structured_output is None
    assert len(rows) == 1
    row = rows[0]
    assert row["provider_policy_ref"] == "default_fake_provider_v1"
    assert row["workflow_version"] == 1
    assert row["gateway_backend"] == "fake"
    assert row["gateway_model"] == "fake-json-v1"
    assert row["semantic_attempt_index"] == 1
    assert row["transport_attempt_index"] == 1
    assert row["physical_call_index"] == 1
    assert row["status"] == ProviderCallStatus.succeeded
    assert row["total_tokens"] == row["input_tokens"] + row["output_tokens"]
    assert row["pydantic_run_id"] == "pydantic-run-demo"
    assert row["litellm_response_id"] is None


def test_gateway_uses_caller_supplied_semantic_attempt_index_and_pydantic_run_id(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
    config_registry: ConfigRegistry,
) -> None:
    gateway = ProviderGateway(
        {"fake": FakeProviderAdapter(FIXTURE_ROOT)},
        ProviderPolicyResolver(config_registry),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    semantic_attempt_index=2,
                    pydantic_run_id="pydantic-run-attempt-2",
                ),
                session=session,
            )
        )
        rows = _provider_rows(session)

    assert json.loads(response.output_text)["values"]["deadline"] == "next Friday"
    assert len(rows) == 1
    assert rows[0]["semantic_attempt_index"] == 2
    assert rows[0]["transport_attempt_index"] == 1
    assert rows[0]["physical_call_index"] == 1
    assert rows[0]["pydantic_run_id"] == "pydantic-run-attempt-2"


def test_gateway_transport_retry_creates_multiple_rows_with_transport_indexes(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    adapter = TransportRetryAdapter()
    policy = ProviderPolicy(
        provider_policy_ref="transport_retry_policy_v1",
        provider="fake",
        model="fake-json-v1",
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(
                owner="fake_adapter",
                max_attempts=2,
                litellm_num_retries_per_attempt=0,
            ),
            validation=ProviderValidationRetryPolicy(owner="pydanticai", max_attempts=1),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=2),
        ),
    )
    gateway = ProviderGateway(
        {"fake": adapter},
        build_policy_resolver(replace(policy, model="static-policy-alias")),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref="transport_retry_policy_v1",
                    response_schema=DEFAULT_SCHEMA,
                    policy_override=policy,
                    model_addressing=ProviderModelAddressing.direct,
                    reasoning_effort=ReasoningEffort.high,
                ),
                session=session,
            )
        )
        rows = _provider_rows(session)

    assert adapter.call_count == 2
    assert [request.model for request in adapter.requests] == ["fake-json-v1"] * 2
    assert all(
        request.model_addressing is ProviderModelAddressing.direct
        and request.reasoning_effort is ReasoningEffort.high
        for request in adapter.requests
    )
    assert response.structured_output is None
    assert [row["semantic_attempt_index"] for row in rows] == [1, 1]
    assert [row["transport_attempt_index"] for row in rows] == [1, 2]
    assert [row["physical_call_index"] for row in rows] == [1, 2]
    assert rows[0]["status"] == ProviderCallStatus.failed
    assert rows[1]["status"] == ProviderCallStatus.succeeded
    assert rows[0]["error_code"] == "provider_request_failed"
    assert rows[0]["error_message_safe"] == "Provider request failed."


@pytest.mark.parametrize(
    ("addressing", "upstream_model"),
    [
        (ProviderModelAddressing.policy_alias, "gpt-6-luna"),
        (ProviderModelAddressing.direct, "gpt-5.4"),
    ],
)
@pytest.mark.parametrize(
    ("details", "expected_counts"),
    [
        ({"cached_tokens": 5, "cache_write_tokens": 2}, {"cached_tokens": 5, "cache_write_tokens": 2}),
        ({"cached_tokens": 0, "cache_write_tokens": 0}, {"cached_tokens": 0, "cache_write_tokens": 0}),
        ({"cached_tokens": 5}, {"cached_tokens": 5}),
        ({"cache_write_tokens": 2}, {"cache_write_tokens": 2}),
        ({}, {}),
        (None, {}),
        ({"cached_tokens": "0", "cache_write_tokens": True, "cache_creation_tokens": 3}, {}),
        ({"cached_tokens": "0", "cache_write_tokens": 0}, {"cache_write_tokens": 0}),
        ({"cached_tokens": 0, "cache_write_tokens": True}, {"cached_tokens": 0}),
        ({"cached_tokens": 5, "cache_creation_tokens": 2}, {"cached_tokens": 5}),
    ],
    ids=[
        "both", "zero", "read-only", "write-only", "empty", "missing",
        "invalid-both", "invalid-read", "invalid-write", "pricing-alias",
    ],
)
def test_gateway_persists_prompt_cache_usage(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
    config_registry: ConfigRegistry,
    monkeypatch: pytest.MonkeyPatch,
    addressing: ProviderModelAddressing,
    upstream_model: str,
    details: dict[str, object] | None,
    expected_counts: dict[str, int],
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    usage: dict[str, object] = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}
    if details is not None:
        usage["prompt_tokens_details"] = details
    bodies: list[dict[str, object]] = []
    resolver = ProviderPolicyResolver(config_registry)
    gateway = ProviderGateway(
        {"litellm": wire_adapter(CONFIG_ROOT, bodies, usage=usage)},
        resolver,
        durable_ledger=DurableProviderCallLedger(session_factory),
    )
    policy_ref = "default_text_generation_v1"
    policy_override = (
        replace(resolver.resolve(policy_ref), model="openai/gpt-5.4")
        if addressing is ProviderModelAddressing.direct
        else None
    )
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    with transaction_boundary(session_factory) as session:
        response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref=policy_ref,
                    policy_override=policy_override,
                    model_addressing=addressing,
                ),
                session=session,
            )
        )

    assert len(bodies) == 1
    assert bodies[0]["model"] == upstream_model
    with transaction_boundary(session_factory) as session:
        rows = ProviderCallRepository(session).list_for_job(job.id)
    assert len(rows) == 1
    row = rows[0]
    assert row.action_run_id == action_run.id
    assert row.status is ProviderCallStatus.succeeded
    assert row.physical_call_index == 1
    assert row.metadata["model_addressing"] == addressing.value
    assert (row.input_tokens, row.output_tokens, row.total_tokens) == (12, 4, 16)
    assert row.estimated_cost == response.estimated_cost
    assert row.estimated_cost > 0
    stored_usage = row.metadata["response_metadata"]["usage"]
    assert stored_usage["total_tokens"] == 16
    for key in ("cached_tokens", "cache_write_tokens"):
        if key in expected_counts:
            assert stored_usage[key] == expected_counts[key]
            assert type(stored_usage[key]) is int
        else:
            assert key not in stored_usage


def test_gateway_enforces_hard_physical_call_limit(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="hard_limit_policy_v1",
        provider="fake",
        model="fake-json-v1",
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(
                owner="fake_adapter",
                max_attempts=3,
                litellm_num_retries_per_attempt=0,
            ),
            validation=ProviderValidationRetryPolicy(owner="pydanticai", max_attempts=1),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=2),
        ),
    )
    gateway = ProviderGateway(
        {"fake": AlwaysFailAdapter()},
        build_policy_resolver(policy),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        with pytest.raises(ProviderGatewayExecutionError) as exc_info:
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="hard_limit_policy_v1",
                    ),
                    session=session,
                )
            )
        rows = _provider_rows(session)

    assert exc_info.value.error_code == "provider_physical_call_limit_exceeded"
    assert len(rows) == 2
    assert [row["physical_call_index"] for row in rows] == [1, 2]


def test_gateway_shares_hard_physical_call_limit_across_requests_with_same_action_run_id(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    """Simulates PydanticAI semantic validation retries: each retry calls
    ``gateway.request()`` again for the same ``action_run_id``, but they must
    all draw from one shared budget rather than each getting a fresh
    ``max_physical_provider_calls_per_action``. The gateway ties the budget to
    ``action_run_id`` internally - callers don't pass anything for this.
    """

    policy = ProviderPolicy(
        provider_policy_ref="shared_budget_policy_v1",
        provider="fake",
        model="fake-json-v1",
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(
                owner="fake_adapter",
                max_attempts=1,
                litellm_num_retries_per_attempt=0,
            ),
            validation=ProviderValidationRetryPolicy(owner="pydanticai", max_attempts=2),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=1),
        ),
    )
    gateway = ProviderGateway(
        {"fake": AlwaysSucceedAdapter()},
        build_policy_resolver(policy),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        first_response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref="shared_budget_policy_v1",
                    semantic_attempt_index=1,
                ),
                session=session,
            )
        )
        with pytest.raises(ProviderGatewayExecutionError) as exc_info:
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="shared_budget_policy_v1",
                        semantic_attempt_index=2,
                    ),
                    session=session,
                )
            )
        rows = _provider_rows(session)

    assert first_response.status == ProviderCallStatus.succeeded
    assert exc_info.value.error_code == "provider_physical_call_limit_exceeded"
    assert gateway._call_budgets[action_run.id].physical_call_count == 1
    assert len(rows) == 1
    assert rows[0]["semantic_attempt_index"] == 1
    assert rows[0]["physical_call_index"] == 1


def test_gateway_gives_each_action_run_id_its_own_physical_call_budget(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    """Different actions (different action_run_id) must not share a physical-call
    budget - only repeated requests for the SAME action_run_id (semantic retries
    of one action) should draw from one shared counter.
    """

    policy = ProviderPolicy(
        provider_policy_ref="isolated_budget_policy_v1",
        provider="fake",
        model="fake-json-v1",
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(
                owner="fake_adapter",
                max_attempts=1,
                litellm_num_retries_per_attempt=0,
            ),
            validation=ProviderValidationRetryPolicy(owner="pydanticai", max_attempts=1),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=1),
        ),
    )
    gateway = ProviderGateway(
        {"fake": AlwaysSucceedAdapter()},
        build_policy_resolver(policy),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, first_action_run = seed_runtime_chain(session)
        second_action_run = ActionRunRepository(session).create(
            make_action_run(scenario_session.id, job.id, step_id="extract_2")
        )
        first_response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    first_action_run,
                    provider_policy_ref="isolated_budget_policy_v1",
                ),
                session=session,
            )
        )
        second_response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    second_action_run,
                    provider_policy_ref="isolated_budget_policy_v1",
                ),
                session=session,
            )
        )

    assert first_response.status == ProviderCallStatus.succeeded
    assert second_response.status == ProviderCallStatus.succeeded
    assert gateway._call_budgets[first_action_run.id].physical_call_count == 1
    assert gateway._call_budgets[second_action_run.id].physical_call_count == 1


def test_gateway_uses_safe_platform_error_codes_on_failure(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="platform_failure_policy_v1",
        provider="fake",
        model="fake-json-v1",
    )
    gateway = ProviderGateway(
        {"fake": PlatformFailureAdapter()},
        build_policy_resolver(policy),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        with pytest.raises(ProviderGatewayExecutionError) as exc_info:
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="platform_failure_policy_v1",
                    ),
                    session=session,
                )
            )
        rows = _provider_rows(session)

    assert exc_info.value.error_code == "provider_unavailable"
    assert len(rows) == 1
    assert rows[0]["error_code"] == "provider_unavailable"
    assert rows[0]["failure_kind"] == "transport"


def test_gateway_persists_provider_call_row_when_exception_escapes_transaction_boundary(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="escaped_failure_policy_v1",
        provider="fake",
        model="fake-json-v1",
    )
    gateway = ProviderGateway(
        {"fake": AlwaysFailAdapter()},
        build_policy_resolver(policy),
    )

    with pytest.raises(ProviderGatewayExecutionError) as exc_info:
        with transaction_boundary(session_factory) as session:
            scenario_session, job, action_run = seed_runtime_chain(session)
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="escaped_failure_policy_v1",
                    ),
                    session=session,
                )
            )

    with transaction_boundary(session_factory) as session:
        rows = _provider_rows(session)

    assert exc_info.value.error_code == "provider_request_failed"
    assert len(rows) == 1
    assert rows[0]["status"] == ProviderCallStatus.failed
    assert rows[0]["error_code"] == "provider_request_failed"
    assert rows[0]["failure_kind"] == "transport"


def test_gateway_request_cancellation_persists_failed_provider_call(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="cancel_policy_v1",
        provider="fake",
        model="fake-json-v1",
    )
    with pytest.raises(asyncio.CancelledError):
        with transaction_boundary(session_factory) as session:
            gateway = ProviderGateway(
                {"fake": CancelledAdapter()},
                build_policy_resolver(policy),
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            scenario_session, job, action_run = seed_runtime_chain(session)
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="cancel_policy_v1",
                    ),
                    session=session,
                )
            )

    with transaction_boundary(session_factory) as session:
        rows = _provider_rows(session)
        events = list(
            session.execute(
                sa.select(event_log_table)
                .where(
                    event_log_table.c.event_type.in_(
                        ("provider.request_started", "provider.request_failed")
                    )
                )
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )

    assert len(rows) == 1
    assert rows[0]["error_code"] == "provider_request_cancelled"
    assert rows[0]["status"] == ProviderCallStatus.failed
    assert rows[0]["failure_kind"] == "cancelled"
    assert [event_row["event_type"] for event_row in events] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert events[0]["provider_call_id"] == rows[0]["id"]
    assert events[1]["provider_call_id"] == rows[0]["id"]


def test_gateway_unknown_adapter_exception_uses_generic_safe_message(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="unsafe_raw_text_policy_v1",
        provider="fake",
        model="fake-json-v1",
    )
    gateway = ProviderGateway(
        {"fake": UnsafeRawTextAdapter()},
        build_policy_resolver(policy),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        with pytest.raises(ProviderGatewayExecutionError) as exc_info:
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="unsafe_raw_text_policy_v1",
                        prompt="rewrite this client note verbatim",
                    ),
                    session=session,
                )
            )
        rows = _provider_rows(session)

    assert exc_info.value.error_code == "provider_request_failed"
    assert exc_info.value.message == "Provider request failed."
    assert "rewrite this client note verbatim" not in exc_info.value.message
    assert len(rows) == 1
    assert rows[0]["error_message_safe"] == "Provider request failed."
    assert rows[0]["metadata"]["error"]["type"] == "RuntimeError"
    assert rows[0]["metadata"]["error"]["message_safe"] == "Provider request failed."
    assert "deadline budget deliverables" not in rows[0]["error_message_safe"]


def test_gateway_sanitizes_adapter_raised_provider_gateway_execution_error(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="unsafe_gateway_error_policy_v1",
        provider="fake",
        model="fake-json-v1",
    )
    gateway = ProviderGateway(
        {"fake": UnsafeGatewayErrorAdapter()},
        build_policy_resolver(policy),
    )

    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        with pytest.raises(ProviderGatewayExecutionError) as exc_info:
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="unsafe_gateway_error_policy_v1",
                        prompt="rewrite this client note verbatim",
                    ),
                    session=session,
                )
            )
        rows = _provider_rows(session)

    assert exc_info.value.error_code == "provider_request_failed"
    assert exc_info.value.error_type == "CustomAdapterGatewayError"
    assert exc_info.value.message == "Provider request failed."
    assert "rewrite this client note verbatim" not in exc_info.value.message
    assert len(rows) == 1
    assert rows[0]["error_message_safe"] == "Provider request failed."
    assert rows[0]["metadata"]["error"]["type"] == "CustomAdapterGatewayError"
    assert rows[0]["metadata"]["error"]["message_safe"] == "Provider request failed."


def test_gateway_recovery_preserves_started_event_pydantic_run_id(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="recovered_started_event_policy_v1",
        provider="fake",
        model="fake-json-v1",
    )

    with pytest.raises(ProviderGatewayExecutionError):
        with transaction_boundary(session_factory) as session:
            gateway = ProviderGateway(
                {"fake": AlwaysFailAdapter()},
                build_policy_resolver(policy),
                provider_call_repository=ProviderCallRepository(session),
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            scenario_session, job, action_run = seed_runtime_chain(session)
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="recovered_started_event_policy_v1",
                    ),
                    session=session,
                )
            )

    with transaction_boundary(session_factory) as session:
        started_event = session.execute(
            sa.select(event_log_table).where(
                event_log_table.c.event_type == "provider.request_started"
            )
        ).mappings().one()

    assert started_event["pydantic_run_id"] == "pydantic-run-demo"


def test_gateway_event_recovery_backfills_missing_failed_event_without_duplicates(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="missing_failed_event_policy_v1",
        provider="fake",
        model="fake-json-v1",
    )

    metadata = {
        "guest_id": "guest-recovery",
        "user_id": "user-recovery",
        "scenario_chain_id": "chain-recovery",
        "handoff_id": "handoff-recovery",
        "acquisition_source": "kernel_demo_ce",
    }

    with transaction_boundary(session_factory) as session:
        gateway = ProviderGateway(
            {"fake": AlwaysFailAdapter()},
            build_policy_resolver(policy),
            provider_call_repository=ProviderCallRepository(session),
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        scenario_session, job, action_run = seed_runtime_chain(session)
        with pytest.raises(ProviderGatewayExecutionError):
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="missing_failed_event_policy_v1",
                        metadata=metadata,
                    ),
                    session=session,
                )
            )
        provider_call_id = session.execute(sa.select(provider_calls_table.c.id)).scalar_one()
        session.execute(
            sa.delete(event_log_table).where(
                event_log_table.c.event_type == "provider.request_failed",
                event_log_table.c.provider_call_id == provider_call_id,
            )
        )

    recover_provider_call_events_after_rollback(session_factory, provider_call_id)
    recover_provider_call_events_after_rollback(session_factory, provider_call_id)

    with transaction_boundary(session_factory) as session:
        events = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == provider_call_id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )

    assert [event_row["event_type"] for event_row in events] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    for event_row in events:
        assert event_row["guest_id"] == metadata_str(metadata, "guest_id")
        assert event_row["user_id"] == metadata_str(metadata, "user_id")
        assert event_row["scenario_chain_id"] == metadata_str(
            metadata, "scenario_chain_id"
        )
        assert event_row["handoff_id"] == metadata_str(metadata, "handoff_id")
        assert event_row["acquisition_source"] == metadata_str(
            metadata, "acquisition_source"
        )


def test_gateway_skips_persistence_when_required_dimensions_are_invalid(
    config_registry: ConfigRegistry,
) -> None:
    gateway = ProviderGateway(
        {"fake": FakeProviderAdapter(FIXTURE_ROOT)},
        ProviderPolicyResolver(config_registry),
        provider_call_repository=object(),
    )
    scenario_session = make_scenario_session(tenant_id="")
    job = make_job(scenario_session.id)
    action_run = make_action_run(scenario_session.id, job.id)

    response = asyncio.run(
        gateway.request(build_request(scenario_session, job, action_run, tenant_id=""))
    )

    assert json.loads(response.output_text)["values"]["deadline"] == "next Friday"


def test_fake_provider_selects_fixture_key_before_action_config_and_ignores_prompt() -> None:
    adapter = FakeProviderAdapter(FIXTURE_ROOT)

    response = asyncio.run(
        adapter.complete(
            build_resolved_request(
                prompt="this prompt should not matter",
                action_config_id="kernel_demo.extract_structured_fields_v1",
                fixture_key="fixture_alpha",
                metadata={"fixture_key": "fixture_beta"},
            )
        )
    )

    assert json.loads(response.output_text) == {"fixture": "alpha"}


def test_fake_provider_uses_request_metadata_fixture_key_before_action_config() -> None:
    adapter = FakeProviderAdapter(FIXTURE_ROOT)

    response = asyncio.run(
        adapter.complete(
            build_resolved_request(
                prompt="completely different prompt text",
                action_config_id="kernel_demo.extract_structured_fields_v1",
                metadata={"fixture_key": "fixture_beta"},
            )
        )
    )

    assert json.loads(response.output_text) == {"fixture": "beta"}


def test_fake_provider_falls_back_to_action_config_id_when_no_fixture_key_present() -> None:
    adapter = FakeProviderAdapter(FIXTURE_ROOT)

    response = asyncio.run(
        adapter.complete(
            build_resolved_request(
                prompt="another prompt that must be ignored",
                action_config_id="kernel_demo.extract_structured_fields_v1",
                metadata={},
            )
        )
    )

    assert json.loads(response.output_text)["values"]["deadline"] == "next Friday"


class _CountingFakeAdapter:
    def __init__(self) -> None:
        self.calls: list[ResolvedProviderRequest] = []
        self._delegate = FakeProviderAdapter(FIXTURE_ROOT)

    async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
        self.calls.append(request)
        return await self._delegate.complete(request)


class _FailingPrimaryAdapter:
    def __init__(self) -> None:
        self.calls: list[ResolvedProviderRequest] = []

    async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
        self.calls.append(request)
        raise RuntimeError("upstream unavailable")


class _PersistentRejectEventLogRepository(EventLogRepository):
    def __init__(self, session: sa.orm.Session, rejected_event_type: str) -> None:
        super().__init__(session)
        self._rejected_event_type = rejected_event_type

    def create(
        self,
        record: Any,
        *,
        allow_existing_event_id: bool = False,
    ) -> Any:
        if record.event_type == self._rejected_event_type:
            raise RuntimeError(f"persistent {self._rejected_event_type} rejection")
        return super().create(record, allow_existing_event_id=allow_existing_event_id)


class _FaultingDurableLedger(DurableProviderCallLedger):
    def __init__(
        self,
        session_factory: sa.orm.sessionmaker[sa.orm.Session],
        *,
        fail_create: Exception | None = None,
        fail_finish: Exception | None = None,
    ) -> None:
        super().__init__(session_factory)
        self._fail_create = fail_create
        self._fail_finish = fail_finish

    def create(self, record: ProviderCallRecord) -> ProviderCallRecord:
        if self._fail_create is not None:
            raise self._fail_create
        return super().create(record)

    def finish(self, record: ProviderCallRecord) -> ProviderCallRecord:
        if self._fail_finish is not None:
            raise self._fail_finish
        return super().finish(record)


def _durable_retry_and_fallback_policies() -> ProviderPolicyResolver:
    primary = ProviderPolicy(
        provider_policy_ref="durable_primary_v1",
        provider="primary_fake",
        model="fake-primary",
        timeout_seconds=1,
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(max_attempts=3),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=5),
        ),
        fallback_policy="durable_fallback_v1",
    )
    fallback = ProviderPolicy(
        provider_policy_ref="durable_fallback_v1",
        provider="fallback_fake",
        model="fake-fallback",
        timeout_seconds=1,
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(max_attempts=2),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=5),
        ),
    )
    return build_policy_resolver(primary, fallback)


def test_provider_ledger_error_code_rejects_unknown_value() -> None:
    with pytest.raises(ValueError):
        ProviderLedgerErrorCode("not_a_real_ledger_error_code")


def test_gateway_rejects_configuring_both_repository_and_durable_ledger(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    with pytest.raises(ValueError, match="either provider_call_repository or durable_ledger"):
        ProviderGateway(
            {"fake": FakeProviderAdapter(FIXTURE_ROOT)},
            provider_call_repository=object(),
            durable_ledger=DurableProviderCallLedger(session_factory),
        )


def test_gateway_preserves_four_positional_caller_mode_constructor_arguments(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    # Preserve the merge-base 4-positional signature:
    # ProviderGateway(adapters, policy_resolver, provider_call_repository, event_emitter)
    # with durable_ledger strictly keyword-only.
    primary = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        gateway = ProviderGateway(
            {"primary_fake": primary},
            _durable_retry_and_fallback_policies(),
            ProviderCallRepository(session),
            EventEmitter(EventLogRepository(session)),
        )
        response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref="durable_primary_v1",
                ),
            )
        )
        job_id = job.id

    assert response.status is ProviderCallStatus.succeeded
    assert len(primary.calls) == 1
    with transaction_boundary(session_factory) as session:
        calls = ProviderCallRepository(session).list_for_job(job_id)
        assert len(calls) == 1
        assert calls[0].status is ProviderCallStatus.succeeded
        events = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # Also verify positional None repository + fourth positional event_emitter uses
    # caller-transactional session mode rather than binding event_emitter as durable_ledger.
    primary2 = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        scenario_session2, job2, action_run2 = seed_runtime_chain(session)
        gateway2 = ProviderGateway(
            {"primary_fake": primary2},
            _durable_retry_and_fallback_policies(),
            None,
            EventEmitter(EventLogRepository(session)),
        )
        response2 = asyncio.run(
            gateway2.request(
                build_request(
                    scenario_session2,
                    job2,
                    action_run2,
                    provider_policy_ref="durable_primary_v1",
                ),
                session=session,
            )
        )
        job_id_2 = job2.id

    assert response2.status is ProviderCallStatus.succeeded
    assert len(primary2.calls) == 1
    with transaction_boundary(session_factory) as session:
        calls2 = ProviderCallRepository(session).list_for_job(job_id_2)
        assert len(calls2) == 1
        assert calls2[0].status is ProviderCallStatus.succeeded
        events2 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls2[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events2] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]


@pytest.mark.parametrize(
    "error_code", [ProviderLedgerErrorCode.start_failed, ProviderLedgerErrorCode.finish_failed]
)
def test_caught_durable_ledger_failure_blocks_retry_and_fallback(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
    error_code: ProviderLedgerErrorCode,
) -> None:
    primary = _CountingFakeAdapter()
    fallback = _CountingFakeAdapter()
    cause = RuntimeError("ledger write failed")
    fail_start = error_code is ProviderLedgerErrorCode.start_failed
    ledger = _FaultingDurableLedger(
        session_factory,
        fail_create=cause if fail_start else None,
        fail_finish=None if fail_start else cause,
    )
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)

    with (
        pytest.raises(ProviderCallLedgerError) as commit_exc_info,
        transaction_boundary(session_factory) as session,
    ):
        gateway = ProviderGateway(
            {"primary_fake": primary, "fallback_fake": fallback},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        with pytest.raises(ProviderCallLedgerError) as exc_info:
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )

    assert exc_info.value.code == error_code.value
    assert exc_info.value.provider_call_id
    assert exc_info.value.__cause__ is cause
    assert commit_exc_info.value is exc_info.value
    assert len(primary.calls) == (0 if fail_start else 1)
    assert len(fallback.calls) == 0
    with transaction_boundary(session_factory) as session:
        rows = list(session.execute(sa.select(provider_calls_table)).mappings())
        if fail_start:
            events = list(
                session.execute(
                    sa.select(event_log_table).where(event_log_table.c.job_id == job.id)
                ).mappings()
            )
            assert rows == []
            assert events == []
        else:
            assert len(rows) == 1
            assert rows[0]["id"] == exc_info.value.provider_call_id
            assert rows[0]["status"] is ProviderCallStatus.running
            assert rows[0]["physical_call_index"] == 1


def test_durable_ledger_start_failure_escaping_transaction_prevents_dispatch(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    primary = _CountingFakeAdapter()
    fallback = _CountingFakeAdapter()
    ledger = _FaultingDurableLedger(
        session_factory, fail_create=RuntimeError("ledger start commit failed")
    )
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    with (
        pytest.raises(ProviderCallLedgerError) as escaped_exc,
        transaction_boundary(session_factory) as session,
    ):
        gateway = ProviderGateway(
            {"primary_fake": primary, "fallback_fake": fallback},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref="durable_primary_v1",
                ),
                session=session,
            )
        )
    assert escaped_exc.value.code == "provider_ledger_start_failed"
    assert len(primary.calls) == 0
    assert len(fallback.calls) == 0
    with transaction_boundary(session_factory) as session:
        rows = list(session.execute(sa.select(provider_calls_table)).mappings())
        events = list(
            session.execute(
                sa.select(event_log_table).where(event_log_table.c.job_id == job.id)
            ).mappings()
        )
    assert rows == []
    assert events == []


def test_durable_ledger_ambiguous_finish_verified_by_fresh_readback_returns_original_response(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    primary = _CountingFakeAdapter()
    fallback = _CountingFakeAdapter()
    session_opens = 0

    class _AmbiguousCommitSessionProxy:
        def __init__(self, inner: sa.orm.Session) -> None:
            self._inner = inner

        @contextmanager
        def begin(self) -> Any:
            with self._inner.begin() as tx:
                yield tx
            raise RuntimeError("connection lost after finish commit")

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    class _AmbiguousFinishSessionFactory:
        kw = session_factory.kw

        def __call__(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal session_opens
            session_opens += 1
            session = session_factory(*args, **kwargs)
            # 1 = durable create, 2 = durable finish (commit succeeds, then raises), 3 = fresh readback
            if session_opens == 2:
                return _AmbiguousCommitSessionProxy(session)
            return session

    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    ledger = DurableProviderCallLedger(_AmbiguousFinishSessionFactory())  # type: ignore[arg-type]
    with transaction_boundary(session_factory) as session:
        gateway = ProviderGateway(
            {"primary_fake": primary, "fallback_fake": fallback},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref="durable_primary_v1",
                ),
                session=session,
            )
        )

    assert response.status is ProviderCallStatus.succeeded
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 0
    assert session_opens == 3
    with transaction_boundary(session_factory) as session:
        row = session.execute(sa.select(provider_calls_table)).mappings().one()
    assert row["status"] is ProviderCallStatus.succeeded
    assert row["total_tokens"] == response.usage.total_tokens


def test_durable_ledger_conditional_finish_is_idempotent_and_rejects_conflicting_terminal_state(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    ledger = DurableProviderCallLedger(session_factory)
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    call_id = ledger.create(
        ProviderCallRecord(
            tenant_id=scenario_session.tenant_id,
            region=scenario_session.region,
            product_id=scenario_session.product_id,
            frontend_id=scenario_session.frontend_id,
            scenario_session_id=scenario_session.id,
            job_id=job.id,
            action_run_id=action_run.id,
            workflow_id=job.workflow_id,
            workflow_version=job.workflow_version,
            step_id=action_run.step_id,
            action_type=action_run.action_type,
            action_config_id=action_run.action_config_id,
            provider_policy_ref="durable_primary_v1",
            provider="primary_fake",
            model="fake-primary",
            gateway_backend="primary_fake",
            gateway_model="fake-primary",
            semantic_attempt_index=1,
            transport_attempt_index=1,
            physical_call_index=1,
            status=ProviderCallStatus.running,
        )
    ).id

    stored = ledger.get(call_id)
    assert stored is not None
    terminal = replace(
        stored,
        status=ProviderCallStatus.succeeded,
        input_tokens=10,
        output_tokens=5,
        total_tokens=15,
        latency_ms=42,
        completed_at=stored.created_at,
    )
    first = ledger.finish(terminal)
    second = ledger.finish(terminal)
    assert second == first

    # Conflicting terminal state during gateway execution must not overwrite or redispatch.
    primary = _CountingFakeAdapter()
    fallback = _CountingFakeAdapter()

    class _PreClosingAdapter:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            self.calls += 1
            with transaction_boundary(session_factory) as race_session:
                ProviderCallRepository(race_session).close_running_for_job(
                    request.job_id,
                    failure_kind="outcome_unknown",
                    error_code="worker_lease_lost",
                    error_message_safe="Worker stopped before the provider outcome was recorded.",
                )
            return await primary.complete(request)

    racing_adapter = _PreClosingAdapter()
    scenario_session2, job2, action_run2 = seed_committed_running_runtime_chain(session_factory)
    with pytest.raises(ProviderCallLedgerError) as commit_exc_info:
        with transaction_boundary(session_factory) as session:
            gateway = ProviderGateway(
                {"primary_fake": racing_adapter, "fallback_fake": fallback},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(ProviderCallLedgerError) as exc_info:
                asyncio.run(
                    gateway.request(
                        build_request(
                            scenario_session2,
                            job2,
                            action_run2,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )

    assert exc_info.value.code == "provider_ledger_finish_failed"
    assert commit_exc_info.value is exc_info.value
    assert racing_adapter.calls == 1
    assert len(fallback.calls) == 0
    row = ledger.get(exc_info.value.provider_call_id)
    assert row is not None
    assert row.status is ProviderCallStatus.failed
    assert row.failure_kind == "outcome_unknown"
    assert row.error_code == "worker_lease_lost"
    assert math.isnan(row.estimated_cost)


def test_durable_ledger_rollback_skips_row_overwrite_and_replays_events_and_handles_cancel_timeout(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    ledger = DurableProviderCallLedger(session_factory)
    primary = _CountingFakeAdapter()

    # 1) Escaped workflow rollback skips provider_rows overwrite and replays events from DB row.
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    with pytest.raises(RuntimeError, match="workflow boom"):
        with transaction_boundary(session_factory) as session:
            gateway = ProviderGateway(
                {"primary_fake": primary},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )
            call_row = ProviderCallRepository(session).get_latest_for_action_run(action_run.id)
            assert call_row is not None
            committed_call_id = call_row.id
            with transaction_boundary(session_factory) as external_session:
                external_session.execute(
                    sa.update(provider_calls_table)
                    .where(provider_calls_table.c.id == committed_call_id)
                    .values(error_message_safe="external-marker-preserved")
                )
            raise RuntimeError("workflow boom")

    persisted = ledger.get(committed_call_id)
    assert persisted is not None
    assert persisted.status is ProviderCallStatus.succeeded
    assert persisted.error_message_safe == "external-marker-preserved"
    with transaction_boundary(session_factory) as session:
        events = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == committed_call_id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # 2) Cooperative cancellation in durable mode commits cancelled failure and replays events.
    class _CancelAdapter:
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            del request
            raise asyncio.CancelledError()

    scenario_session2, job2, action_run2 = seed_committed_running_runtime_chain(session_factory)
    with pytest.raises(asyncio.CancelledError):
        with transaction_boundary(session_factory) as session:
            gateway2 = ProviderGateway(
                {"primary_fake": _CancelAdapter()},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            asyncio.run(
                gateway2.request(
                    build_request(
                        scenario_session2,
                        job2,
                        action_run2,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )

    with transaction_boundary(session_factory) as session:
        cancel_call = ProviderCallRepository(session).get_latest_for_action_run(action_run2.id)
        assert cancel_call is not None
        assert cancel_call.status is ProviderCallStatus.failed
        assert cancel_call.failure_kind == "cancelled"
        assert cancel_call.error_code == "provider_request_cancelled"
        cancel_events = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == cancel_call.id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in cancel_events] == [
        "provider.request_started",
        "provider.request_failed",
    ]

    # 3) Timeout in durable mode commits timed_out status.
    class _TimeoutAdapter:
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            del request
            raise TimeoutError("timed out")

    single_attempt_policy = ProviderPolicy(
        provider_policy_ref="durable_timeout_v1",
        provider="timeout_fake",
        model="fake-timeout",
        timeout_seconds=1,
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(max_attempts=1),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=1),
        ),
    )
    scenario_session3, job3, action_run3 = seed_committed_running_runtime_chain(session_factory)
    with transaction_boundary(session_factory) as session:
        gateway3 = ProviderGateway(
            {"timeout_fake": _TimeoutAdapter()},
            policy_resolver=build_policy_resolver(single_attempt_policy),
            durable_ledger=ledger,
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        with pytest.raises(ProviderGatewayExecutionError) as timeout_exc:
            asyncio.run(
                gateway3.request(
                    build_request(
                        scenario_session3,
                        job3,
                        action_run3,
                        provider_policy_ref="durable_timeout_v1",
                    ),
                    session=session,
                )
            )
        timeout_call = ProviderCallRepository(session).get_latest_for_action_run(action_run3.id)

    assert timeout_exc.value.error_code == "provider_request_timed_out"
    assert timeout_call is not None
    assert timeout_call.status is ProviderCallStatus.timed_out
    assert timeout_call.failure_kind == "timeout"


def test_durable_start_event_failure_makes_zero_adapter_calls_and_strands_no_running_row(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    ledger = DurableProviderCallLedger(session_factory)

    class _FailFirstStartEventEmitter(EventEmitter):
        def __init__(self, repository: EventLogRepository) -> None:
            super().__init__(repository)
            self.failed_once = False

        def emit(self, event_type: str, *args: Any, **kwargs: Any) -> Any:
            if event_type == "provider.request_started" and not self.failed_once:
                self.failed_once = True
                raise RuntimeError("start event write failed")
            return super().emit(event_type, *args, **kwargs)

    # 1) One-shot start-event failure on primary with fallback: 0 primary adapter calls,
    #    no stranded primary running row, and fallback succeeds cleanly.
    primary = _CountingFakeAdapter()
    fallback = _CountingFakeAdapter()
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    with transaction_boundary(session_factory) as session:
        gateway = ProviderGateway(
            {"primary_fake": primary, "fallback_fake": fallback},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=_FailFirstStartEventEmitter(EventLogRepository(session)),
        )
        response = asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref="durable_primary_v1",
                ),
                session=session,
            )
        )

    assert response.status is ProviderCallStatus.succeeded
    assert len(primary.calls) == 0
    assert len(fallback.calls) == 1
    with transaction_boundary(session_factory) as session:
        calls = ProviderCallRepository(session).list_for_job(job.id)
    assert len(calls) == 1
    assert calls[0].provider == "fallback_fake"
    assert calls[0].status is ProviderCallStatus.succeeded
    assert all(call.status is not ProviderCallStatus.running for call in calls)

    # 2) One-shot start-event failure on single-attempt policy without fallback: 0 adapter calls,
    #    rollback/terminalization leaves 0 rows and 0 running rows.
    single_adapter = _CountingFakeAdapter()
    single_policy = ProviderPolicy(
        provider_policy_ref="durable_single_no_fallback_v1",
        provider="single_fake",
        model="fake-single",
        timeout_seconds=1,
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(max_attempts=1),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=1),
        ),
    )
    scenario_session2, job2, action_run2 = seed_committed_running_runtime_chain(session_factory)
    with pytest.raises(ProviderGatewayExecutionError):
        with transaction_boundary(session_factory) as session:
            gateway2 = ProviderGateway(
                {"single_fake": single_adapter},
                policy_resolver=build_policy_resolver(single_policy),
                durable_ledger=ledger,
                event_emitter=_FailFirstStartEventEmitter(EventLogRepository(session)),
            )
            asyncio.run(
                gateway2.request(
                    build_request(
                        scenario_session2,
                        job2,
                        action_run2,
                        provider_policy_ref="durable_single_no_fallback_v1",
                    ),
                    session=session,
                )
            )

    assert len(single_adapter.calls) == 0
    with transaction_boundary(session_factory) as session:
        rows_for_job2 = ProviderCallRepository(session).list_for_job(job2.id)
        running_rows = list(
            session.execute(
                sa.select(provider_calls_table).where(
                    provider_calls_table.c.status == ProviderCallStatus.running
                )
            ).mappings()
        )
    assert rows_for_job2 == []
    assert running_rows == []


class _FailFirstEventEmitter(EventEmitter):
    def __init__(self, repository: EventLogRepository, target_event_type: str) -> None:
        super().__init__(repository)
        self._target_event_type = target_event_type
        self.failed_once = False

    def emit(self, event_type: str, *args: Any, **kwargs: Any) -> Any:
        if event_type == self._target_event_type and not self.failed_once:
            self.failed_once = True
            raise RuntimeError(f"{event_type} write failed")
        return super().emit(event_type, *args, **kwargs)


def test_durable_terminal_event_failure_bypasses_fallback_preserves_outcome_and_replays_events(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    ledger = DurableProviderCallLedger(session_factory)

    # 1) One-shot provider.request_succeeded failure after durable finish with fallback enabled:
    #    no fallback dispatch, original succeeded outcome unchanged, both events replayed on rollback.
    primary = _CountingFakeAdapter()
    fallback = _CountingFakeAdapter()
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    with pytest.raises(ProviderCallEventError) as exc_info:
        with transaction_boundary(session_factory) as session:
            gateway = ProviderGateway(
                {"primary_fake": primary, "fallback_fake": fallback},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=_FailFirstEventEmitter(
                    EventLogRepository(session),
                    "provider.request_succeeded",
                ),
            )
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )

    assert exc_info.value.code == "provider_event_emit_failed"
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls = ProviderCallRepository(session).list_for_job(job.id)
        events = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == exc_info.value.provider_call_id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert len(calls) == 1
    assert calls[0].id == exc_info.value.provider_call_id
    assert calls[0].provider == "primary_fake"
    assert calls[0].status is ProviderCallStatus.succeeded
    assert calls[0].total_tokens == 168
    assert [row["event_type"] for row in events] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # 2) One-shot provider.request_failed failure after durable failed finish with transport retry
    #    and fallback enabled: no extra dispatch solely for event failure, failed outcome preserved,
    #    and both started + failed events replayed.
    failing_primary = _FailingPrimaryAdapter()
    fallback2 = _CountingFakeAdapter()
    scenario_session2, job2, action_run2 = seed_committed_running_runtime_chain(session_factory)
    with pytest.raises(ProviderCallEventError) as fail_exc_info:
        with transaction_boundary(session_factory) as session:
            gateway2 = ProviderGateway(
                {"primary_fake": failing_primary, "fallback_fake": fallback2},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=_FailFirstEventEmitter(
                    EventLogRepository(session),
                    "provider.request_failed",
                ),
            )
            asyncio.run(
                gateway2.request(
                    build_request(
                        scenario_session2,
                        job2,
                        action_run2,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )

    assert fail_exc_info.value.code == "provider_event_emit_failed"
    assert len(failing_primary.calls) == 1
    assert len(fallback2.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls2 = ProviderCallRepository(session).list_for_job(job2.id)
        events2 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == fail_exc_info.value.provider_call_id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert len(calls2) == 1
    assert calls2[0].id == fail_exc_info.value.provider_call_id
    assert calls2[0].status is ProviderCallStatus.failed
    assert calls2[0].failure_kind == "transport"
    assert [row["event_type"] for row in events2] == [
        "provider.request_started",
        "provider.request_failed",
    ]

    # 3) provider.request_failed emission failure during cooperative cancellation must not mask
    #    asyncio.CancelledError or trigger fallback, and rollback replays both events.
    class _CancelPrimaryAdapter:
        def __init__(self) -> None:
            self.calls: list[ResolvedProviderRequest] = []

        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            self.calls.append(request)
            raise asyncio.CancelledError()

    cancel_primary = _CancelPrimaryAdapter()
    fallback3 = _CountingFakeAdapter()
    scenario_session3, job3, action_run3 = seed_committed_running_runtime_chain(session_factory)
    with pytest.raises(asyncio.CancelledError):
        with transaction_boundary(session_factory) as session:
            gateway3 = ProviderGateway(
                {"primary_fake": cancel_primary, "fallback_fake": fallback3},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=_FailFirstEventEmitter(
                    EventLogRepository(session),
                    "provider.request_failed",
                ),
            )
            asyncio.run(
                gateway3.request(
                    build_request(
                        scenario_session3,
                        job3,
                        action_run3,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )

    assert len(cancel_primary.calls) == 1
    assert len(fallback3.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls3 = ProviderCallRepository(session).list_for_job(job3.id)
        assert len(calls3) == 1
        events3 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls3[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert calls3[0].status is ProviderCallStatus.failed
    assert calls3[0].failure_kind == "cancelled"
    assert calls3[0].error_code == "provider_request_cancelled"
    assert [row["event_type"] for row in events3] == [
        "provider.request_started",
        "provider.request_failed",
    ]


def test_caller_transactional_caught_cancellation_repairs_missing_terminal_event_before_commit(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    class _CancelPrimaryAdapter:
        def __init__(self) -> None:
            self.calls: list[ResolvedProviderRequest] = []

        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            self.calls.append(request)
            raise asyncio.CancelledError()

    primary = _CancelPrimaryAdapter()
    fallback = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        scenario_session, job, action_run = seed_runtime_chain(session)
        gateway = ProviderGateway(
            {"primary_fake": primary, "fallback_fake": fallback},
            policy_resolver=_durable_retry_and_fallback_policies(),
            provider_call_repository=ProviderCallRepository(session),
            event_emitter=_FailFirstEventEmitter(
                EventLogRepository(session),
                "provider.request_failed",
            ),
        )
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(
                gateway.request(
                    build_request(
                        scenario_session,
                        job,
                        action_run,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )
        job_id = job.id

    assert len(primary.calls) == 1
    assert len(fallback.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls = ProviderCallRepository(session).list_for_job(job_id)
        assert len(calls) == 1
        assert calls[0].status is ProviderCallStatus.failed
        assert calls[0].failure_kind == "cancelled"
        assert calls[0].error_code == "provider_request_cancelled"
        events = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert events[1]["properties"]["failure_kind"] == "cancelled"
    assert events[1]["properties"]["error_code"] == "provider_request_cancelled"

    # 2) Persistent terminal-event rejection inside a still-usable caller transaction:
    #    repair also fails, so the session is marked rollback-only and commit fails closed
    #    instead of committing an incomplete row/event pair.
    primary2 = _CancelPrimaryAdapter()
    fallback2 = _CountingFakeAdapter()
    job_id_2 = ""
    with pytest.raises(ProviderCallEventError) as event_commit_exc:
        with transaction_boundary(session_factory) as session:
            scenario_session2, job2, action_run2 = seed_runtime_chain(session)
            job_id_2 = job2.id
            gateway2 = ProviderGateway(
                {"primary_fake": primary2, "fallback_fake": fallback2},
                policy_resolver=_durable_retry_and_fallback_policies(),
                provider_call_repository=ProviderCallRepository(session),
                event_emitter=EventEmitter(
                    _PersistentRejectEventLogRepository(session, "provider.request_failed")
                ),
            )
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(
                    gateway2.request(
                        build_request(
                            scenario_session2,
                            job2,
                            action_run2,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )
    assert event_commit_exc.value.code == "provider_event_emit_failed"
    assert len(primary2.calls) == 1
    assert len(fallback2.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls2 = ProviderCallRepository(session).list_for_job(job_id_2)
        assert len(calls2) == 1
        assert calls2[0].status is ProviderCallStatus.failed
        assert calls2[0].failure_kind == "cancelled"
        assert calls2[0].error_code == "provider_request_cancelled"
        events2 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls2[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events2] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert events2[1]["properties"]["failure_kind"] == "cancelled"
    assert events2[1]["properties"]["error_code"] == "provider_request_cancelled"

    # 2b) Real SQLite statement-level RAISE(ABORT) trigger rejecting provider.request_failed
    #     (outer transaction stays committable in SQLite, nested savepoint rolls back only
    #     the INSERT): injected-repository caller without rollback recovery must still fail
    #     closed at commit and leave zero incomplete call/event rows committed.
    sqlite_engine = sa.create_engine(
        "sqlite:///:memory:",
        future=True,
        execution_options={"schema_translate_map": {"platform": None}},
    )
    try:
        event_log_table.metadata.create_all(sqlite_engine)
        with sqlite_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "CREATE TRIGGER reject_provider_failed "
                    "BEFORE INSERT ON event_log "
                    "WHEN NEW.event_type = 'provider.request_failed' "
                    "BEGIN "
                    "SELECT RAISE(ABORT, 'reject terminal provider event'); "
                    "END;"
                )
            )
        sqlite_factory = build_session_factory(sqlite_engine)
        primary_sqlite = _CancelPrimaryAdapter()
        fallback_sqlite = _CountingFakeAdapter()
        sqlite_job_id = ""
        with pytest.raises(ProviderCallEventError) as sqlite_commit_exc:
            with transaction_boundary(sqlite_factory) as session:
                scenario_s, job_s, action_s = seed_runtime_chain(session)
                sqlite_job_id = job_s.id
                gateway_s = ProviderGateway(
                    {"primary_fake": primary_sqlite, "fallback_fake": fallback_sqlite},
                    policy_resolver=_durable_retry_and_fallback_policies(),
                    provider_call_repository=ProviderCallRepository(session),
                    event_emitter=EventEmitter(EventLogRepository(session)),
                )
                with pytest.raises(asyncio.CancelledError):
                    asyncio.run(
                        gateway_s.request(
                            build_request(
                                scenario_s,
                                job_s,
                                action_s,
                                provider_policy_ref="durable_primary_v1",
                            ),
                        )
                    )
        assert sqlite_commit_exc.value.code == "provider_event_emit_failed"
        assert len(primary_sqlite.calls) == 1
        assert len(fallback_sqlite.calls) == 0
        with transaction_boundary(sqlite_factory) as session:
            assert ProviderCallRepository(session).list_for_job(sqlite_job_id) == []
            sqlite_events = list(
                session.execute(
                    sa.select(event_log_table).where(event_log_table.c.job_id == sqlite_job_id)
                ).mappings()
            )
        assert sqlite_events == []
    finally:
        sqlite_engine.dispose()

    # 3) Recoverable caller-mode row-update failure during cancellation (session stays usable
    #    while the DB row is still `running`): caught cancellation must fail closed at commit
    #    rather than committing a still-`running` row.
    class _FailUpdateProviderCallRepository(ProviderCallRepository):
        def update(self, record: ProviderCallRecord) -> ProviderCallRecord:
            raise RuntimeError("recoverable caller-mode row update failure")

    # 3a) Injected-repository caller without rollback recovery: commit fails closed and rolls
    #     back cleanly with zero rows committed (no `running` row committed).
    primary3 = _CancelPrimaryAdapter()
    fallback3 = _CountingFakeAdapter()
    job_id_3 = ""
    with pytest.raises(ProviderCallLedgerError) as update_commit_exc:
        with transaction_boundary(session_factory) as session:
            scenario_session3, job3, action_run3 = seed_runtime_chain(session)
            job_id_3 = job3.id
            gateway3 = ProviderGateway(
                {"primary_fake": primary3, "fallback_fake": fallback3},
                policy_resolver=_durable_retry_and_fallback_policies(),
                provider_call_repository=_FailUpdateProviderCallRepository(session),
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(
                    gateway3.request(
                        build_request(
                            scenario_session3,
                            job3,
                            action_run3,
                            provider_policy_ref="durable_primary_v1",
                        ),
                    )
                )
    assert update_commit_exc.value.code == "provider_ledger_finish_failed"
    assert len(primary3.calls) == 1
    assert len(fallback3.calls) == 0
    with transaction_boundary(session_factory) as session:
        assert ProviderCallRepository(session).list_for_job(job_id_3) == []
        events3 = list(
            session.execute(
                sa.select(event_log_table).where(event_log_table.c.job_id == job_id_3)
            ).mappings()
        )
    assert events3 == []

    # 3b) Caller with `session=` rollback recovery: commit still fails closed, and rollback
    #     recovery persists the completed `failed`/`cancelled` snapshot + both events (never
    #     the uncommitted `running` row).
    with transaction_boundary(session_factory) as session:
        scenario_session4, job4, action_run4 = seed_runtime_chain(session)
        job_id_4 = job4.id

    primary4 = _CancelPrimaryAdapter()
    fallback4 = _CountingFakeAdapter()
    with pytest.raises(ProviderCallLedgerError) as update_commit_exc4:
        with transaction_boundary(session_factory) as session:
            gateway4 = ProviderGateway(
                {"primary_fake": primary4, "fallback_fake": fallback4},
                policy_resolver=_durable_retry_and_fallback_policies(),
                provider_call_repository=_FailUpdateProviderCallRepository(session),
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(
                    gateway4.request(
                        build_request(
                            scenario_session4,
                            job4,
                            action_run4,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )
    assert update_commit_exc4.value.code == "provider_ledger_finish_failed"
    assert len(primary4.calls) == 1
    assert len(fallback4.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls4 = ProviderCallRepository(session).list_for_job(job_id_4)
        assert len(calls4) == 1
        assert calls4[0].status is ProviderCallStatus.failed
        assert calls4[0].failure_kind == "cancelled"
        assert calls4[0].error_code == "provider_request_cancelled"
        events4 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls4[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events4] == [
        "provider.request_started",
        "provider.request_failed",
    ]
    assert events4[1]["properties"]["failure_kind"] == "cancelled"
    assert events4[1]["properties"]["error_code"] == "provider_request_cancelled"


def test_caller_transactional_completion_update_fault_blocks_fallback_and_fails_closed(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    class _FailFirstUpdateProviderCallRepository(ProviderCallRepository):
        def __init__(self, session: sa.orm.Session) -> None:
            super().__init__(session)
            self.failed_once = False

        def update(self, record: ProviderCallRecord) -> ProviderCallRecord:
            if not self.failed_once:
                self.failed_once = True
                raise RuntimeError("one-shot caller-mode row update failure")
            return super().update(record)

    # 1a) One-shot successful UPDATE rejection with injected caller repository (no `session=`):
    #     no fallback dispatch, caught error fails closed at commit, zero stranded `running` rows.
    primary1 = _CountingFakeAdapter()
    fallback1 = _CountingFakeAdapter()
    job_id_1 = ""
    with pytest.raises(ProviderCallLedgerError) as commit_exc_1:
        with transaction_boundary(session_factory) as session:
            scenario1, job1, action1 = seed_runtime_chain(session)
            job_id_1 = job1.id
            gateway1 = ProviderGateway(
                {"primary_fake": primary1, "fallback_fake": fallback1},
                policy_resolver=_durable_retry_and_fallback_policies(),
                provider_call_repository=_FailFirstUpdateProviderCallRepository(session),
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(ProviderCallLedgerError) as call_exc_1:
                asyncio.run(
                    gateway1.request(
                        build_request(
                            scenario1,
                            job1,
                            action1,
                            provider_policy_ref="durable_primary_v1",
                        )
                    )
                )
            assert call_exc_1.value.code == "provider_ledger_finish_failed"
    assert commit_exc_1.value.code == "provider_ledger_finish_failed"
    assert len(primary1.calls) == 1
    assert len(fallback1.calls) == 0
    with transaction_boundary(session_factory) as session:
        assert ProviderCallRepository(session).list_for_job(job_id_1) == []
        events1 = list(
            session.execute(
                sa.select(event_log_table).where(event_log_table.c.job_id == job_id_1)
            ).mappings()
        )
    assert events1 == []

    # 1b) One-shot successful UPDATE rejection WITH `session=` rollback recovery:
    #     no fallback dispatch, commit fails closed, rollback recovery persists the observed
    #     `succeeded` terminal snapshot (168 tokens) + started/succeeded events (never `running`).
    with transaction_boundary(session_factory) as session:
        scenario2, job2, action2 = seed_runtime_chain(session)
        job_id_2 = job2.id

    primary2 = _CountingFakeAdapter()
    fallback2 = _CountingFakeAdapter()
    with pytest.raises(ProviderCallLedgerError) as commit_exc_2:
        with transaction_boundary(session_factory) as session:
            gateway2 = ProviderGateway(
                {"primary_fake": primary2, "fallback_fake": fallback2},
                policy_resolver=_durable_retry_and_fallback_policies(),
                provider_call_repository=_FailFirstUpdateProviderCallRepository(session),
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(ProviderCallLedgerError) as call_exc_2:
                asyncio.run(
                    gateway2.request(
                        build_request(
                            scenario2,
                            job2,
                            action2,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )
            assert call_exc_2.value.code == "provider_ledger_finish_failed"
    assert commit_exc_2.value.code == "provider_ledger_finish_failed"
    assert len(primary2.calls) == 1
    assert len(fallback2.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls2 = ProviderCallRepository(session).list_for_job(job_id_2)
        assert len(calls2) == 1
        assert calls2[0].provider == "primary_fake"
        assert calls2[0].status is ProviderCallStatus.succeeded
        assert calls2[0].total_tokens == 168
        events2 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls2[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events2] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # 1c) Real SQLite BEFORE UPDATE trigger (`RAISE(ABORT)`) rejecting primary's succeeded UPDATE:
    #     SQLite leaves the outer transaction committable after statement abort; verify no
    #     fallback dispatch and fail-closed commit both without `session=` and with `session=`.
    sqlite_engine = sa.create_engine(
        "sqlite:///:memory:",
        future=True,
        execution_options={"schema_translate_map": {"platform": None}},
    )
    try:
        event_log_table.metadata.create_all(sqlite_engine)
        with sqlite_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "CREATE TRIGGER reject_primary_succeeded_update "
                    "BEFORE UPDATE ON provider_calls "
                    "WHEN NEW.provider = 'primary_fake' AND NEW.status = 'succeeded' "
                    "BEGIN "
                    "SELECT RAISE(ABORT, 'reject primary succeeded update'); "
                    "END;"
                )
            )
        sqlite_factory = build_session_factory(sqlite_engine)

        # Without `session=`: caught ProviderCallLedgerError still rejects commit cleanly.
        primary_s1 = _CountingFakeAdapter()
        fallback_s1 = _CountingFakeAdapter()
        sqlite_job_1 = ""
        with pytest.raises(ProviderCallLedgerError) as sqlite_commit_1:
            with transaction_boundary(sqlite_factory) as session:
                scenario_s1, job_s1, action_s1 = seed_runtime_chain(session)
                sqlite_job_1 = job_s1.id
                gateway_s1 = ProviderGateway(
                    {"primary_fake": primary_s1, "fallback_fake": fallback_s1},
                    policy_resolver=_durable_retry_and_fallback_policies(),
                    provider_call_repository=ProviderCallRepository(session),
                    event_emitter=EventEmitter(EventLogRepository(session)),
                )
                with pytest.raises(ProviderCallLedgerError) as sqlite_call_1:
                    asyncio.run(
                        gateway_s1.request(
                            build_request(
                                scenario_s1,
                                job_s1,
                                action_s1,
                                provider_policy_ref="durable_primary_v1",
                            )
                        )
                    )
                assert sqlite_call_1.value.code == "provider_ledger_finish_failed"
        assert sqlite_commit_1.value.code == "provider_ledger_finish_failed"
        assert len(primary_s1.calls) == 1
        assert len(fallback_s1.calls) == 0
        with transaction_boundary(sqlite_factory) as session:
            assert ProviderCallRepository(session).list_for_job(sqlite_job_1) == []
            sqlite_events_1 = list(
                session.execute(
                    sa.select(event_log_table).where(event_log_table.c.job_id == sqlite_job_1)
                ).mappings()
            )
        assert sqlite_events_1 == []

        # With `session=` rollback recovery: commit fails closed and recovery persists the
        # observed `succeeded` row (168 tokens) + started/succeeded events (never `running`).
        with transaction_boundary(sqlite_factory) as session:
            scenario_s2, job_s2, action_s2 = seed_runtime_chain(session)
            sqlite_job_2 = job_s2.id

        primary_s2 = _CountingFakeAdapter()
        fallback_s2 = _CountingFakeAdapter()
        with pytest.raises(ProviderCallLedgerError) as sqlite_commit_2:
            with transaction_boundary(sqlite_factory) as session:
                gateway_s2 = ProviderGateway(
                    {"primary_fake": primary_s2, "fallback_fake": fallback_s2},
                    policy_resolver=_durable_retry_and_fallback_policies(),
                    provider_call_repository=ProviderCallRepository(session),
                    event_emitter=EventEmitter(EventLogRepository(session)),
                )
                with pytest.raises(ProviderCallLedgerError):
                    asyncio.run(
                        gateway_s2.request(
                            build_request(
                                scenario_s2,
                                job_s2,
                                action_s2,
                                provider_policy_ref="durable_primary_v1",
                            ),
                            session=session,
                        )
                    )
        assert sqlite_commit_2.value.code == "provider_ledger_finish_failed"
        assert len(primary_s2.calls) == 1
        assert len(fallback_s2.calls) == 0
        with transaction_boundary(sqlite_factory) as session:
            sqlite_calls_2 = ProviderCallRepository(session).list_for_job(sqlite_job_2)
            assert len(sqlite_calls_2) == 1
            assert sqlite_calls_2[0].provider == "primary_fake"
            assert sqlite_calls_2[0].status is ProviderCallStatus.succeeded
            assert sqlite_calls_2[0].total_tokens == 168
            sqlite_events_2 = list(
                session.execute(
                    sa.select(event_log_table)
                    .where(event_log_table.c.provider_call_id == sqlite_calls_2[0].id)
                    .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
                ).mappings()
            )
        assert [row["event_type"] for row in sqlite_events_2] == [
            "provider.request_started",
            "provider.request_succeeded",
        ]

        # 1d) SQLite BEFORE INSERT trigger rejecting primary's start-row INSERT after
        #     `provider.request_started` was flushed: zero adapter calls, no fallback,
        #     and caught error fails closed at commit with zero orphaned events.
        with sqlite_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "CREATE TRIGGER reject_primary_start_insert "
                    "BEFORE INSERT ON provider_calls "
                    "WHEN NEW.provider = 'primary_fake' AND NEW.status = 'running' "
                    "BEGIN "
                    "SELECT RAISE(ABORT, 'reject primary start insert'); "
                    "END;"
                )
            )
        primary_s3 = _CountingFakeAdapter()
        fallback_s3 = _CountingFakeAdapter()
        sqlite_job_3 = ""
        with pytest.raises(ProviderCallLedgerError) as sqlite_start_commit:
            with transaction_boundary(sqlite_factory) as session:
                scenario_s3, job_s3, action_s3 = seed_runtime_chain(session)
                sqlite_job_3 = job_s3.id
                gateway_s3 = ProviderGateway(
                    {"primary_fake": primary_s3, "fallback_fake": fallback_s3},
                    policy_resolver=_durable_retry_and_fallback_policies(),
                    provider_call_repository=ProviderCallRepository(session),
                    event_emitter=EventEmitter(EventLogRepository(session)),
                )
                with pytest.raises(ProviderCallLedgerError) as sqlite_start_call:
                    asyncio.run(
                        gateway_s3.request(
                            build_request(
                                scenario_s3,
                                job_s3,
                                action_s3,
                                provider_policy_ref="durable_primary_v1",
                            )
                        )
                    )
                assert sqlite_start_call.value.code == "provider_ledger_start_failed"
        assert sqlite_start_commit.value.code == "provider_ledger_start_failed"
        assert len(primary_s3.calls) == 0
        assert len(fallback_s3.calls) == 0
        with transaction_boundary(sqlite_factory) as session:
            assert ProviderCallRepository(session).list_for_job(sqlite_job_3) == []
            sqlite_events_3 = list(
                session.execute(
                    sa.select(event_log_table).where(event_log_table.c.job_id == sqlite_job_3)
                ).mappings()
            )
        assert sqlite_events_3 == []
    finally:
        sqlite_engine.dispose()

    # 1e) One-shot failed-path UPDATE rejection: no extra transport retry or fallback,
    #     commit fails closed, and rollback recovery retains the observed `failed`/`transport` row.
    with transaction_boundary(session_factory) as session:
        scenario3, job3, action3 = seed_runtime_chain(session)
        job_id_3 = job3.id

    failing_primary = _FailingPrimaryAdapter()
    fallback3 = _CountingFakeAdapter()
    with pytest.raises(ProviderCallLedgerError) as commit_exc_3:
        with transaction_boundary(session_factory) as session:
            gateway3 = ProviderGateway(
                {"primary_fake": failing_primary, "fallback_fake": fallback3},
                policy_resolver=_durable_retry_and_fallback_policies(),
                provider_call_repository=_FailFirstUpdateProviderCallRepository(session),
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(ProviderCallLedgerError) as call_exc_3:
                asyncio.run(
                    gateway3.request(
                        build_request(
                            scenario3,
                            job3,
                            action3,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )
            assert call_exc_3.value.code == "provider_ledger_finish_failed"
    assert commit_exc_3.value.code == "provider_ledger_finish_failed"
    assert len(failing_primary.calls) == 1
    assert len(fallback3.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls3 = ProviderCallRepository(session).list_for_job(job_id_3)
        assert len(calls3) == 1
        assert calls3[0].provider == "primary_fake"
        assert calls3[0].status is ProviderCallStatus.failed
        assert calls3[0].failure_kind == "transport"
        events3 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls3[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events3] == [
        "provider.request_started",
        "provider.request_failed",
    ]

    # 1f) Control: genuine upstream errors without persistence faults still use transport retry
    #     and fallback normally in caller-transactional mode.
    genuine_failing_primary = _FailingPrimaryAdapter()
    genuine_fallback = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        scenario4, job4, action4 = seed_runtime_chain(session)
        job_id_4 = job4.id
        gateway4 = ProviderGateway(
            {"primary_fake": genuine_failing_primary, "fallback_fake": genuine_fallback},
            policy_resolver=_durable_retry_and_fallback_policies(),
            provider_call_repository=ProviderCallRepository(session),
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        response4 = asyncio.run(
            gateway4.request(
                build_request(
                    scenario4,
                    job4,
                    action4,
                    provider_policy_ref="durable_primary_v1",
                ),
                session=session,
            )
        )
    assert response4.status is ProviderCallStatus.succeeded
    assert len(genuine_failing_primary.calls) == 3
    assert len(genuine_fallback.calls) == 1
    with transaction_boundary(session_factory) as session:
        calls4 = ProviderCallRepository(session).list_for_job(job_id_4)
        assert [call.status for call in calls4] == [
            ProviderCallStatus.failed,
            ProviderCallStatus.failed,
            ProviderCallStatus.failed,
            ProviderCallStatus.succeeded,
        ]


def test_caller_transactional_caught_non_cancellation_terminal_event_error_repairs_or_fails_closed(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    # 1) One-shot `provider.request_succeeded` emission fault caught inside transaction_boundary:
    #    no fallback dispatch, missing terminal event is repaired on the caller session, and
    #    normal commit persists the complete succeeded row + started/succeeded event pair.
    primary1 = _CountingFakeAdapter()
    fallback1 = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        scenario1, job1, action1 = seed_runtime_chain(session)
        job_id_1 = job1.id
        gateway1 = ProviderGateway(
            {"primary_fake": primary1, "fallback_fake": fallback1},
            policy_resolver=_durable_retry_and_fallback_policies(),
            provider_call_repository=ProviderCallRepository(session),
            event_emitter=_FailFirstEventEmitter(
                EventLogRepository(session),
                "provider.request_succeeded",
            ),
        )
        with pytest.raises(ProviderCallEventError) as event_exc_1:
            asyncio.run(
                gateway1.request(
                    build_request(
                        scenario1,
                        job1,
                        action1,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )
    assert event_exc_1.value.code == "provider_event_emit_failed"
    assert len(primary1.calls) == 1
    assert len(fallback1.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls1 = ProviderCallRepository(session).list_for_job(job_id_1)
        assert len(calls1) == 1
        assert calls1[0].status is ProviderCallStatus.succeeded
        assert calls1[0].total_tokens == 168
        events1 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls1[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events1] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # 2) One-shot `provider.request_failed` emission fault caught inside transaction_boundary:
    #    no extra transport retry or fallback, missing terminal event is repaired, and normal
    #    commit persists the failed row + started/failed event pair.
    primary2 = _FailingPrimaryAdapter()
    fallback2 = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        scenario2, job2, action2 = seed_runtime_chain(session)
        job_id_2 = job2.id
        gateway2 = ProviderGateway(
            {"primary_fake": primary2, "fallback_fake": fallback2},
            policy_resolver=_durable_retry_and_fallback_policies(),
            provider_call_repository=ProviderCallRepository(session),
            event_emitter=_FailFirstEventEmitter(
                EventLogRepository(session),
                "provider.request_failed",
            ),
        )
        with pytest.raises(ProviderCallEventError) as event_exc_2:
            asyncio.run(
                gateway2.request(
                    build_request(
                        scenario2,
                        job2,
                        action2,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )
    assert event_exc_2.value.code == "provider_event_emit_failed"
    assert len(primary2.calls) == 1
    assert len(fallback2.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls2 = ProviderCallRepository(session).list_for_job(job_id_2)
        assert len(calls2) == 1
        assert calls2[0].status is ProviderCallStatus.failed
        assert calls2[0].failure_kind == "transport"
        events2 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls2[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events2] == [
        "provider.request_started",
        "provider.request_failed",
    ]

    # 3) Persistent `provider.request_succeeded` rejection via injected repository + `session=`:
    #    caught ProviderCallEventError fails closed at commit, and rollback recovery persists
    #    the complete succeeded row + both events.
    with transaction_boundary(session_factory) as session:
        scenario3, job3, action3 = seed_runtime_chain(session)
        job_id_3 = job3.id

    primary3 = _CountingFakeAdapter()
    fallback3 = _CountingFakeAdapter()
    with pytest.raises(ProviderCallEventError) as commit_exc_3:
        with transaction_boundary(session_factory) as session:
            gateway3 = ProviderGateway(
                {"primary_fake": primary3, "fallback_fake": fallback3},
                policy_resolver=_durable_retry_and_fallback_policies(),
                provider_call_repository=ProviderCallRepository(session),
                event_emitter=EventEmitter(
                    _PersistentRejectEventLogRepository(session, "provider.request_succeeded")
                ),
            )
            with pytest.raises(ProviderCallEventError):
                asyncio.run(
                    gateway3.request(
                        build_request(
                            scenario3,
                            job3,
                            action3,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )
    assert commit_exc_3.value.code == "provider_event_emit_failed"
    assert len(primary3.calls) == 1
    assert len(fallback3.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls3 = ProviderCallRepository(session).list_for_job(job_id_3)
        assert len(calls3) == 1
        assert calls3[0].status is ProviderCallStatus.succeeded
        assert calls3[0].total_tokens == 168
        events3 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls3[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events3] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # 4) Real SQLite BEFORE INSERT triggers rejecting both `provider.request_succeeded` and
    #    `provider.request_failed`: caught ProviderCallEventError fails closed at commit and
    #    leaves zero incomplete row/event pairs committed.
    sqlite_engine = sa.create_engine(
        "sqlite:///:memory:",
        future=True,
        execution_options={"schema_translate_map": {"platform": None}},
    )
    try:
        event_log_table.metadata.create_all(sqlite_engine)
        with sqlite_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "CREATE TRIGGER reject_terminal_provider_events "
                    "BEFORE INSERT ON event_log "
                    "WHEN NEW.event_type IN ('provider.request_succeeded', 'provider.request_failed') "
                    "BEGIN "
                    "SELECT RAISE(ABORT, 'reject terminal provider event'); "
                    "END;"
                )
            )
        sqlite_factory = build_session_factory(sqlite_engine)

        # 4a) Succeeded terminal event rejected persistently in SQLite
        primary_s1 = _CountingFakeAdapter()
        fallback_s1 = _CountingFakeAdapter()
        sqlite_job_1 = ""
        with pytest.raises(ProviderCallEventError) as sqlite_exc_1:
            with transaction_boundary(sqlite_factory) as session:
                scenario_s1, job_s1, action_s1 = seed_runtime_chain(session)
                sqlite_job_1 = job_s1.id
                gateway_s1 = ProviderGateway(
                    {"primary_fake": primary_s1, "fallback_fake": fallback_s1},
                    policy_resolver=_durable_retry_and_fallback_policies(),
                    provider_call_repository=ProviderCallRepository(session),
                    event_emitter=EventEmitter(EventLogRepository(session)),
                )
                with pytest.raises(ProviderCallEventError):
                    asyncio.run(
                        gateway_s1.request(
                            build_request(
                                scenario_s1,
                                job_s1,
                                action_s1,
                                provider_policy_ref="durable_primary_v1",
                            )
                        )
                    )
        assert sqlite_exc_1.value.code == "provider_event_emit_failed"
        assert len(primary_s1.calls) == 1
        assert len(fallback_s1.calls) == 0
        with transaction_boundary(sqlite_factory) as session:
            assert ProviderCallRepository(session).list_for_job(sqlite_job_1) == []
            assert (
                list(
                    session.execute(
                        sa.select(event_log_table).where(event_log_table.c.job_id == sqlite_job_1)
                    ).mappings()
                )
                == []
            )

        # 4b) Failed terminal event rejected persistently in SQLite (upstream failure)
        primary_s2 = _FailingPrimaryAdapter()
        fallback_s2 = _CountingFakeAdapter()
        sqlite_job_2 = ""
        with pytest.raises(ProviderCallEventError) as sqlite_exc_2:
            with transaction_boundary(sqlite_factory) as session:
                scenario_s2, job_s2, action_s2 = seed_runtime_chain(session)
                sqlite_job_2 = job_s2.id
                gateway_s2 = ProviderGateway(
                    {"primary_fake": primary_s2, "fallback_fake": fallback_s2},
                    policy_resolver=_durable_retry_and_fallback_policies(),
                    provider_call_repository=ProviderCallRepository(session),
                    event_emitter=EventEmitter(EventLogRepository(session)),
                )
                with pytest.raises(ProviderCallEventError):
                    asyncio.run(
                        gateway_s2.request(
                            build_request(
                                scenario_s2,
                                job_s2,
                                action_s2,
                                provider_policy_ref="durable_primary_v1",
                            )
                        )
                    )
        assert sqlite_exc_2.value.code == "provider_event_emit_failed"
        assert len(primary_s2.calls) == 1
        assert len(fallback_s2.calls) == 0
        with transaction_boundary(sqlite_factory) as session:
            assert ProviderCallRepository(session).list_for_job(sqlite_job_2) == []
            assert (
                list(
                    session.execute(
                        sa.select(event_log_table).where(event_log_table.c.job_id == sqlite_job_2)
                    ).mappings()
                )
                == []
            )
    finally:
        sqlite_engine.dispose()


def test_durable_ledger_rejects_missing_uncommitted_and_non_running_jobs(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    ledger = DurableProviderCallLedger(session_factory)

    # 1) Missing job row is rejected before dispatch or persistence, rolling back start event.
    primary_missing = _CountingFakeAdapter()
    fallback_missing = _CountingFakeAdapter()
    missing_scenario = make_scenario_session()
    missing_job = make_job(missing_scenario.id, status=JobStatus.running)
    missing_action = make_action_run(missing_scenario.id, missing_job.id)
    with pytest.raises(ProviderCallLedgerError) as missing_commit_exc:
        with transaction_boundary(session_factory) as session:
            gateway = ProviderGateway(
                {"primary_fake": primary_missing, "fallback_fake": fallback_missing},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(ProviderCallLedgerError) as missing_exc:
                asyncio.run(
                    gateway.request(
                        build_request(
                            missing_scenario,
                            missing_job,
                            missing_action,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )
    assert missing_exc.value.code == "provider_ledger_start_failed"
    assert isinstance(missing_exc.value.__cause__, ProviderCallLedgerConflictError)
    assert missing_commit_exc.value is missing_exc.value
    assert len(primary_missing.calls) == 0
    assert len(fallback_missing.calls) == 0

    # 2) Uncommitted `running` job in the caller's open transaction is rejected before dispatch.
    primary_uncommitted = _CountingFakeAdapter()
    fallback_uncommitted = _CountingFakeAdapter()
    uncommitted_job_id = ""
    with pytest.raises(ProviderCallLedgerError) as uncommitted_commit_exc:
        with transaction_boundary(session_factory) as session:
            scenario_u, job_u, action_u = seed_runtime_chain(session, job_status=JobStatus.running)
            uncommitted_job_id = job_u.id
            gateway_u = ProviderGateway(
                {"primary_fake": primary_uncommitted, "fallback_fake": fallback_uncommitted},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=EventEmitter(EventLogRepository(session)),
            )
            with pytest.raises(ProviderCallLedgerError) as uncommitted_exc:
                asyncio.run(
                    gateway_u.request(
                        build_request(
                            scenario_u,
                            job_u,
                            action_u,
                            provider_policy_ref="durable_primary_v1",
                        ),
                        session=session,
                    )
                )
    assert uncommitted_exc.value.code == "provider_ledger_start_failed"
    assert isinstance(uncommitted_exc.value.__cause__, ProviderCallLedgerConflictError)
    assert uncommitted_commit_exc.value is uncommitted_exc.value
    assert len(primary_uncommitted.calls) == 0
    assert len(fallback_uncommitted.calls) == 0

    # 3) Committed `created` (non-running) job is rejected before dispatch.
    with transaction_boundary(session_factory) as setup_session:
        scenario_c, job_c, action_c = seed_runtime_chain(
            setup_session,
            job_status=JobStatus.created,
        )
    primary_created = _CountingFakeAdapter()
    fallback_created = _CountingFakeAdapter()
    with (
        pytest.raises(ProviderCallLedgerError) as created_exc,
        transaction_boundary(session_factory) as session,
    ):
        gateway_c = ProviderGateway(
            {"primary_fake": primary_created, "fallback_fake": fallback_created},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        asyncio.run(
            gateway_c.request(
                build_request(
                    scenario_c,
                    job_c,
                    action_c,
                    provider_policy_ref="durable_primary_v1",
                ),
                session=session,
            )
        )
    assert created_exc.value.code == "provider_ledger_start_failed"
    assert isinstance(created_exc.value.__cause__, ProviderCallLedgerConflictError)
    assert len(primary_created.calls) == 0
    assert len(fallback_created.calls) == 0

    with transaction_boundary(session_factory) as session:
        for job_id in (missing_job.id, uncommitted_job_id, job_c.id):
            assert ProviderCallRepository(session).list_for_job(job_id) == []
            assert (
                list(
                    session.execute(
                        sa.select(event_log_table).where(event_log_table.c.job_id == job_id)
                    ).mappings()
                )
                == []
            )


def test_close_running_for_job_sets_unknown_cost_for_outcome_unknown_and_zero_for_not_dispatched(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    def _make_running_call(
        scenario: ScenarioSessionRecord,
        job: JobRecord,
        action: ActionRunRecord,
        *,
        physical_call_index: int,
    ) -> ProviderCallRecord:
        return ProviderCallRecord(
            tenant_id=scenario.tenant_id,
            region=scenario.region,
            product_id=scenario.product_id,
            frontend_id=scenario.frontend_id,
            scenario_session_id=scenario.id,
            job_id=job.id,
            action_run_id=action.id,
            workflow_id=job.workflow_id,
            workflow_version=job.workflow_version,
            step_id=action.step_id,
            action_type=action.action_type,
            action_config_id=action.action_config_id,
            provider_policy_ref="durable_primary_v1",
            provider="primary_fake",
            model="fake-primary",
            gateway_backend="primary_fake",
            gateway_model="fake-primary",
            semantic_attempt_index=1,
            transport_attempt_index=1,
            physical_call_index=physical_call_index,
            status=ProviderCallStatus.running,
        )

    # 1) PostgreSQL: outcome_unknown records NaN (unknown cost); not_dispatched keeps 0.0.
    with transaction_boundary(session_factory) as session:
        scenario, job, action = seed_runtime_chain(session, job_status=JobStatus.running)
        repo = ProviderCallRepository(session)
        dispatched_call = repo.create(
            _make_running_call(scenario, job, action, physical_call_index=1)
        )
        unstarted_call = repo.create(
            _make_running_call(scenario, job, action, physical_call_index=2)
        )
        assert (
            repo.close_running_for_job(
                job.id,
                failure_kind="outcome_unknown",
                error_code="worker_lease_lost",
                error_message_safe="Worker stopped before the provider outcome was recorded.",
                provider_call_id=dispatched_call.id,
            )
            == 1
        )
        assert (
            repo.close_running_for_job(
                job.id,
                failure_kind="not_dispatched",
                error_code="provider_ledger_start_failed",
                error_message_safe="Provider dispatch never began.",
                provider_call_id=unstarted_call.id,
            )
            == 1
        )

    with transaction_boundary(session_factory) as session:
        repo = ProviderCallRepository(session)
        closed_dispatched = repo.get(dispatched_call.id)
        closed_unstarted = repo.get(unstarted_call.id)
    assert closed_dispatched is not None
    assert closed_dispatched.status is ProviderCallStatus.failed
    assert closed_dispatched.failure_kind == "outcome_unknown"
    assert math.isnan(closed_dispatched.estimated_cost)
    assert not math.isfinite(closed_dispatched.estimated_cost)
    assert closed_unstarted is not None
    assert closed_unstarted.status is ProviderCallStatus.failed
    assert closed_unstarted.failure_kind == "not_dispatched"
    assert closed_unstarted.estimated_cost == 0.0

    # 2) SQLite: outcome_unknown stores non-finite +inf (SQLite converts NaN to NULL) and
    #    not_dispatched keeps 0.0 without violating the NOT NULL column constraint.
    sqlite_engine = sa.create_engine(
        "sqlite:///:memory:",
        future=True,
        execution_options={"schema_translate_map": {"platform": None}},
    )
    try:
        provider_calls_table.metadata.create_all(sqlite_engine)
        sqlite_factory = build_session_factory(sqlite_engine)
        with transaction_boundary(sqlite_factory) as session:
            s_scenario, s_job, s_action = seed_runtime_chain(session, job_status=JobStatus.running)
            s_repo = ProviderCallRepository(session)
            s_dispatched = s_repo.create(
                _make_running_call(s_scenario, s_job, s_action, physical_call_index=1)
            )
            s_unstarted = s_repo.create(
                _make_running_call(s_scenario, s_job, s_action, physical_call_index=2)
            )
            assert (
                s_repo.close_running_for_job(
                    s_job.id,
                    failure_kind="outcome_unknown",
                    error_code="worker_lease_lost",
                    error_message_safe="Worker stopped before the provider outcome was recorded.",
                    provider_call_id=s_dispatched.id,
                )
                == 1
            )
            assert (
                s_repo.close_running_for_job(
                    s_job.id,
                    failure_kind="not_dispatched",
                    error_code="provider_ledger_start_failed",
                    error_message_safe="Provider dispatch never began.",
                    provider_call_id=s_unstarted.id,
                )
                == 1
            )

        with transaction_boundary(sqlite_factory) as session:
            s_repo = ProviderCallRepository(session)
            s_closed_dispatched = s_repo.get(s_dispatched.id)
            s_closed_unstarted = s_repo.get(s_unstarted.id)
        assert s_closed_dispatched is not None
        assert math.isinf(s_closed_dispatched.estimated_cost)
        assert not math.isfinite(s_closed_dispatched.estimated_cost)
        assert s_closed_unstarted is not None
        assert s_closed_unstarted.estimated_cost == 0.0
    finally:
        sqlite_engine.dispose()


def test_replayed_provider_events_preserve_gateway_backend_and_model_alias(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    policy = ProviderPolicy(
        provider_policy_ref="alias_replay_policy_v1",
        provider="litellm",
        model="anytoolai.default_text",
        timeout_seconds=10,
        retry_policy=ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(max_attempts=1),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=1),
        ),
    )

    class _ResolvedModelAdapter:
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref,
                provider="openai",
                model="gpt-4o-mini-2024-07-18",
                status=ProviderCallStatus.succeeded,
                output_text='{"ok": true}',
                usage=ProviderUsage(input_tokens=12, output_tokens=8),
                latency_ms=15,
                estimated_cost=0.001,
                http_status=200,
                pydantic_run_id=request.pydantic_run_id,
                litellm_response_id="resp-alias-1",
            )

    ledger = DurableProviderCallLedger(session_factory)
    scenario_session, job, action_run = seed_committed_running_runtime_chain(session_factory)
    committed_call_id = ""
    with (
        pytest.raises(RuntimeError, match="step two crash after step one succeeded"),
        transaction_boundary(session_factory) as session,
    ):
        gateway = ProviderGateway(
            {"litellm": _ResolvedModelAdapter()},
            policy_resolver=build_policy_resolver(policy),
            durable_ledger=ledger,
            event_emitter=EventEmitter(EventLogRepository(session)),
        )
        asyncio.run(
            gateway.request(
                build_request(
                    scenario_session,
                    job,
                    action_run,
                    provider_policy_ref="alias_replay_policy_v1",
                ),
                session=session,
            )
        )
        call_row = ProviderCallRepository(session).get_latest_for_action_run(action_run.id)
        assert call_row is not None
        committed_call_id = call_row.id
        raise RuntimeError("step two crash after step one succeeded")

    persisted = ledger.get(committed_call_id)
    assert persisted is not None
    assert persisted.provider == "openai"
    assert persisted.model == "gpt-4o-mini-2024-07-18"
    assert persisted.gateway_backend == "litellm"
    assert persisted.gateway_model == "anytoolai.default_text"

    with transaction_boundary(session_factory) as session:
        events = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == committed_call_id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]
    assert events[0]["provider"] == "litellm"
    assert events[0]["model"] == "anytoolai.default_text"
    assert events[1]["provider"] == "litellm"
    assert events[1]["model"] == "anytoolai.default_text"


def test_durable_direct_caller_caught_terminal_event_error_repairs_or_fails_closed(
    session_factory: sa.orm.sessionmaker[sa.orm.Session],
) -> None:
    ledger = DurableProviderCallLedger(session_factory)

    # 1) One-shot `provider.request_succeeded` emission fault caught inside transaction_boundary
    #    with explicit `session=`: no fallback dispatch, in-session repair writes the missing
    #    terminal event, and fresh-session read sees both `provider.request_started` and
    #    `provider.request_succeeded` alongside the committed `succeeded` durable row.
    scenario1, job1, action1 = seed_committed_running_runtime_chain(session_factory)
    primary1 = _CountingFakeAdapter()
    fallback1 = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        gateway1 = ProviderGateway(
            {"primary_fake": primary1, "fallback_fake": fallback1},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=_FailFirstEventEmitter(
                EventLogRepository(session),
                "provider.request_succeeded",
            ),
        )
        with pytest.raises(ProviderCallEventError) as event_exc_1:
            asyncio.run(
                gateway1.request(
                    build_request(
                        scenario1,
                        job1,
                        action1,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )
    assert event_exc_1.value.code == "provider_event_emit_failed"
    assert len(primary1.calls) == 1
    assert len(fallback1.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls1 = ProviderCallRepository(session).list_for_job(job1.id)
        assert len(calls1) == 1
        assert calls1[0].status is ProviderCallStatus.succeeded
        assert calls1[0].total_tokens == 168
        events1 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls1[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events1] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # 2) Same one-shot fault when the direct durable caller omits `session=` and only passes
    #    `event_emitter=EventEmitter(EventLogRepository(session))`.
    scenario2, job2, action2 = seed_committed_running_runtime_chain(session_factory)
    primary2 = _CountingFakeAdapter()
    fallback2 = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        gateway2 = ProviderGateway(
            {"primary_fake": primary2, "fallback_fake": fallback2},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=_FailFirstEventEmitter(
                EventLogRepository(session),
                "provider.request_succeeded",
            ),
        )
        with pytest.raises(ProviderCallEventError) as event_exc_2:
            asyncio.run(
                gateway2.request(
                    build_request(
                        scenario2,
                        job2,
                        action2,
                        provider_policy_ref="durable_primary_v1",
                    )
                )
            )
    assert event_exc_2.value.code == "provider_event_emit_failed"
    assert len(primary2.calls) == 1
    assert len(fallback2.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls2 = ProviderCallRepository(session).list_for_job(job2.id)
        assert len(calls2) == 1
        assert calls2[0].status is ProviderCallStatus.succeeded
        events2 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls2[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events2] == [
        "provider.request_started",
        "provider.request_succeeded",
    ]

    # 3) Persistent `provider.request_succeeded` rejection on caller EventLogRepository (both
    #    with `session=` and omitting `session=`): in-session repair also fails, so the caller
    #    session is marked rollback-only, outer commit fails closed with ProviderCallEventError,
    #    and rollback recovery replays both provider events on a clean session.
    for pass_session in (True, False):
        scenario3, job3, action3 = seed_committed_running_runtime_chain(session_factory)
        primary3 = _CountingFakeAdapter()
        fallback3 = _CountingFakeAdapter()
        with (
            pytest.raises(ProviderCallEventError) as commit_exc_3,
            transaction_boundary(session_factory) as session,
        ):
            gateway3 = ProviderGateway(
                {"primary_fake": primary3, "fallback_fake": fallback3},
                policy_resolver=_durable_retry_and_fallback_policies(),
                durable_ledger=ledger,
                event_emitter=EventEmitter(
                    _PersistentRejectEventLogRepository(
                        session,
                        "provider.request_succeeded",
                    )
                ),
            )
            request3 = build_request(
                scenario3,
                job3,
                action3,
                provider_policy_ref="durable_primary_v1",
            )
            with pytest.raises(ProviderCallEventError):
                asyncio.run(
                    gateway3.request(
                        request3,
                        session=session if pass_session else None,
                    )
                )
        assert commit_exc_3.value.code == "provider_event_emit_failed"
        assert len(primary3.calls) == 1
        assert len(fallback3.calls) == 0
        with transaction_boundary(session_factory) as session:
            calls3 = ProviderCallRepository(session).list_for_job(job3.id)
            assert len(calls3) == 1
            assert calls3[0].status is ProviderCallStatus.succeeded
            assert calls3[0].total_tokens == 168
            events3 = list(
                session.execute(
                    sa.select(event_log_table)
                    .where(event_log_table.c.provider_call_id == calls3[0].id)
                    .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
                ).mappings()
            )
        assert [row["event_type"] for row in events3] == [
            "provider.request_started",
            "provider.request_succeeded",
        ]

    # 4) One-shot `provider.request_failed` emission fault on upstream failure caught inside
    #    transaction_boundary: no extra retry/fallback, in-session repair emits the failed event.
    scenario4, job4, action4 = seed_committed_running_runtime_chain(session_factory)
    primary4 = _FailingPrimaryAdapter()
    fallback4 = _CountingFakeAdapter()
    with transaction_boundary(session_factory) as session:
        gateway4 = ProviderGateway(
            {"primary_fake": primary4, "fallback_fake": fallback4},
            policy_resolver=_durable_retry_and_fallback_policies(),
            durable_ledger=ledger,
            event_emitter=_FailFirstEventEmitter(
                EventLogRepository(session),
                "provider.request_failed",
            ),
        )
        with pytest.raises(ProviderCallEventError) as event_exc_4:
            asyncio.run(
                gateway4.request(
                    build_request(
                        scenario4,
                        job4,
                        action4,
                        provider_policy_ref="durable_primary_v1",
                    ),
                    session=session,
                )
            )
    assert event_exc_4.value.code == "provider_event_emit_failed"
    assert len(primary4.calls) == 1
    assert len(fallback4.calls) == 0
    with transaction_boundary(session_factory) as session:
        calls4 = ProviderCallRepository(session).list_for_job(job4.id)
        assert len(calls4) == 1
        assert calls4[0].status is ProviderCallStatus.failed
        assert calls4[0].failure_kind == "transport"
        events4 = list(
            session.execute(
                sa.select(event_log_table)
                .where(event_log_table.c.provider_call_id == calls4[0].id)
                .order_by(event_log_table.c.timestamp, event_log_table.c.event_id)
            ).mappings()
        )
    assert [row["event_type"] for row in events4] == [
        "provider.request_started",
        "provider.request_failed",
    ]
