"""ANY-227 (B02a) required-evidence coverage for the ProposalAI product bundle and workflow.

Every case here goes through the real application composition path
(anytoolai_platform_api.bootstrap.build_runtime, via create_app) and the real worker
(anytoolai_platform_worker.composition.build_worker) against a SQLite-backed runtime -- not a
hand-rolled ConfigLoader or WorkflowRunner call -- so a passing test here is direct evidence that
ProposalAI's bundle, workflow, and A06 wiring work end to end without any Platform Core or
mapping-DSL change.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from anytoolai_platform_core.providers.adapters.fake import FakeProviderAdapter
from anytoolai_platform_core.providers.models import (
    CONTEXTUAL_REVIEW_PURPOSE,
    ProviderResponse,
    ResolvedProviderRequest,
)
from anytoolai_platform_core.storage.db import (
    execution_reservations_table,
    guest_quota_usage_table,
    jobs_table,
    provider_calls_table,
    scenario_sessions_table,
)
from anytoolai_platform_core.storage.transactions import SessionFactory, transaction_boundary
from anytoolai_platform_core.workflows.models import JobStatus
from anytoolai_platform_worker.composition import build_worker

from tests.support.brief_language import assert_issue_evidence

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_ROOT = REPO_ROOT / "configs" / "kernel"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "provider" / "fake_provider_outputs"
GUEST_ID = "guest_proposal_ai_test"
RESULT_CONTRACT = "proposal_ai.field_errors_v1"

# `session_factory`/`platform_api_app_factory`/`request_platform_api` (SQLite-backed) come from
# apps/platform-api/tests/conftest.py -- shared with test_demo_api.py and
# test_client_update_writer_bundle.py (ANY-414 code review finding: this file's own `app` fixture
# and `_request()` helper used to be duplicated verbatim into that file).


@pytest.fixture
def app(platform_api_app_factory):
    return platform_api_app_factory(guest_id=GUEST_ID)


def _start(
    app: Any, request_platform_api, *, input_payload: dict[str, Any], request_id: str = "req_start"
) -> dict[str, Any]:
    response = asyncio.run(
        request_platform_api(
            app,
            "POST",
            "/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start",
            json={
                "frontend_id": "web_mirror",
                "guest_id": GUEST_ID,
                "input": {"result_contract": RESULT_CONTRACT, **input_payload},
            },
            request_id=request_id,
        )
    )
    assert response.status_code == HTTPStatus.OK, response.text
    return response.json()


class _FixedFixtureProviderAdapter(FakeProviderAdapter):
    """Test-only: forces a specific fixture_key regardless of what action_config_id the real
    pipeline would resolve. In production, FakeProviderAdapter._fixture_key_for() only ever falls
    back to action_config_id -- a real workflow run has no way to pick a *second* fixture for the
    same action config. This lets a test pin a worker run to a specific checked-in fixture file
    (e.g. the weak-input variant) so the run's own output can be asserted against it, without any
    change to product or platform runtime code."""

    def __init__(self, fixture_root: Path, *, fixture_key: str, action_config_id: str) -> None:
        super().__init__(fixture_root)
        self._forced_fixture_key = fixture_key
        self._forced_action_config_id = action_config_id

    async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
        # ProposalAI v2 runs two actions (gap detection, then the proposal): only the named one is
        # pinned, the other keeps its natural fixture.
        if request.action_config_id != self._forced_action_config_id:
            return await super().complete(request)
        return await super().complete(replace(request, fixture_key=self._forced_fixture_key))


def _build_worker(app: Any, session_factory: SessionFactory, *, provider_adapters=None):
    # Reuses the app's already-loaded config_registry instead of re-parsing configs/kernel from
    # scratch a second time per test.
    return build_worker(
        session_factory=session_factory,
        config_registry=app.state.runtime.config_registry,
        provider_adapters=provider_adapters or {"fake": FakeProviderAdapter(FIXTURE_ROOT)},
    )


def _provider_call_count(session_factory: SessionFactory, *, job_id: str) -> int:
    with transaction_boundary(session_factory) as session:
        return session.execute(
            sa.select(sa.func.count())
            .select_from(provider_calls_table)
            .where(provider_calls_table.c.job_id == job_id)
        ).scalar_one()


@pytest.mark.parametrize("marker", [{}, {"result_contract": "unknown"}, {"result_contract": None}])
def test_incompatible_client_is_rejected_before_execution_or_quota(
    app, request_platform_api, session_factory: SessionFactory, marker: dict[str, Any],
) -> None:
    response = asyncio.run(request_platform_api(
        app, "POST", "/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start",
        json={"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": {
            "task_text": "№№№", "freelancer_positioning": "привет", **marker,
        }}, request_id="req_old_client",
    ))
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.text
    assert response.json()["error"]["code"] == "scenario_input_invalid"
    with transaction_boundary(session_factory) as session:
        for table in (scenario_sessions_table, jobs_table, execution_reservations_table,
                      guest_quota_usage_table, provider_calls_table):
            assert session.scalar(sa.select(sa.func.count()).select_from(table)) == 0


@pytest.mark.parametrize("completed", [False, True])
def test_legacy_replay_and_results_survive_while_unmarked_queued_work_fails_safely(
    app, session_factory: SessionFactory, completed: bool,
) -> None:
    registry = app.state.runtime.config_registry
    schema = registry.schemas["proposal_ai.generate_input_v1"]
    legacy_schema = replace(schema, version=1, schema={
        **schema.schema,
        "properties": {key: value for key, value in schema.schema["properties"].items() if key != "result_contract"},
        "required": [key for key in schema.schema["required"] if key != "result_contract"],
    })
    app.state.runtime = replace(app.state.runtime, config_registry=replace(
        registry, schemas={**registry.schemas, schema.schema_ref: legacy_schema},
    ))
    payload = {"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": {
        "task_text": "Please build a website for the local bakery business.",
        "freelancer_positioning": "I build websites for small businesses and local shops.",
    }}
    path = "/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start"

    async def request(method: str, url: str, body=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, url, json=body, headers={"Idempotency-Key": "legacy-start"})

    first = asyncio.run(request("POST", path, payload))
    assert first.status_code == HTTPStatus.OK, first.text
    started = first.json()
    if completed:
        worker = _build_worker(app, session_factory)
        processed = asyncio.run(worker.process_next_job())
        worker.dispose()
        assert processed is not None and processed.status is JobStatus.succeeded

    app.state.runtime = replace(app.state.runtime, config_registry=registry)
    replay = asyncio.run(request("POST", path, payload))
    assert replay.status_code == HTTPStatus.OK, replay.text
    assert replay.json()["scenario_session_id"] == started["scenario_session_id"]
    assert replay.json()["job_id"] == started["job_id"]
    if completed:
        result = asyncio.run(request("GET", f"/v1/results/{processed.result_artifact_id}"))
        assert result.status_code == HTTPStatus.OK, result.text
        assert result.json()["output"]["text"]
        copy = asyncio.run(request("POST", f"/v1/scenario-sessions/{started['scenario_session_id']}/next-actions/copy_result",
                                   {"checkpoint_id": "result_ready"}))
        assert copy.status_code == HTTPStatus.OK, copy.text
    else:
        worker = _build_worker(app, session_factory)
        processed = asyncio.run(worker.process_next_job())
        worker.dispose()
        assert processed is not None and processed.status is JobStatus.failed
        assert processed.result_artifact_id is None
    assert _provider_call_count(session_factory, job_id=started["job_id"]) == (2 if completed else 0)
    with transaction_boundary(session_factory) as session:
        for table in (scenario_sessions_table, jobs_table, execution_reservations_table):
            assert session.scalar(sa.select(sa.func.count()).select_from(table)) == 1
        quota = session.execute(sa.select(guest_quota_usage_table)).mappings().one()
        assert quota["reserved_count"] == 0
        assert quota["used_count"] == (1 if completed else 0)


def test_proposal_ai_happy_path_invokes_a06_once_and_produces_canonical_artifact(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
) -> None:
    started = _start(
        app,
        request_platform_api,
        input_payload={
            "task_text": "Build a 5-page marketing site for a local bakery within two weeks.",
            "freelancer_positioning": (
                "Freelance web designer with 4 years building small-business sites."
            ),
        },
    )

    worker = _build_worker(app, session_factory)
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()

    assert processed is not None
    assert processed.id == started["job_id"]
    assert processed.status is JobStatus.succeeded
    assert processed.result_artifact_id is not None
    assert _provider_call_count(session_factory, job_id=started["job_id"]) == 2

    session_response = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/scenario-sessions/{started['scenario_session_id']}",
            request_id="req_session",
        )
    )
    assert session_response.status_code == HTTPStatus.OK
    assert session_response.json()["allowed_next_actions"] == ["copy_result"]

    result_response = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/results/{processed.result_artifact_id}",
            request_id="req_result",
        )
    )
    assert result_response.status_code == HTTPStatus.OK
    result_body = result_response.json()
    assert result_body["workflow_id"] == "proposal_ai.generate_v1"
    assert result_body["schema_ref"] == "proposal_ai.generate_output_v1"
    assert set(result_body["output"]) == {"text", "gaps"}
    assert result_body["output"]["gaps"] == []
    assert isinstance(result_body["output"]["text"], str)
    assert 1 <= len(result_body["output"]["text"]) <= 4000


def test_proposal_ai_resolves_through_the_bare_default_worker_provider_adapters(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
) -> None:
    """Code review finding: every other test here builds its worker through `_build_worker`,
    which always injects an explicit `provider_adapters` override -- masking that
    `build_worker()`'s *bare* default (no override at all) is what a real running
    apps/platform-worker process actually uses. ProposalAI's action config resolves to provider
    `fake` (`default_fake_provider_v1`), and `build_default_provider_adapters()`'s own
    `FakeProviderAdapter()` only ever searches the shared, kernel-level
    `tests/fixtures/provider/fake_provider_outputs/` directory -- exactly where ProposalAI's
    fixtures live (see Design decision 5 in the exec plan for why they stay there rather than
    under `products/proposal_ai/`: making the *default*, zero-override composition resolve a
    product-local fixture is not achievable without either violating
    `test_no_direct_provider_adapter_imports_outside_provider_boundary` or changing Platform
    Core, and ANY-227 forbids the latter outright). This proves the true default composition --
    config_root and zero other overrides, exactly what apps/platform-worker/composition.py's own
    production entrypoint uses -- resolves ProposalAI's fixture with no special-casing at all."""
    _start(
        app,
        request_platform_api,
        input_payload={
            "task_text": "Build a 5-page marketing site for a local bakery within two weeks.",
            "freelancer_positioning": (
                "Freelance web designer with 4 years building small-business sites."
            ),
        },
        request_id="req_start_default_adapters",
    )

    worker = build_worker(session_factory=session_factory, config_root=CONFIG_ROOT)
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()

    assert processed is not None
    assert processed.status is JobStatus.succeeded
    assert processed.result_artifact_id is not None


def test_proposal_ai_weak_but_non_empty_input_still_passes_schema_and_completes(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
) -> None:
    """Proves the *schema* accepts a vague-but-non-empty task/positioning pair and the workflow
    runs it to completion via the pipeline's natural fixture resolution (by `action_config_id`,
    which is always the happy fixture here -- see
    test_proposal_ai_weak_input_end_to_end_produces_the_checked_in_weak_fixture_artifact below for
    a run that actually exercises `.weak_input.json`)."""
    started = _start(
        app,
        request_platform_api,
        input_payload={
            "task_text": "Need some help with a website.",
            "freelancer_positioning": "I build websites.",
            "profile_language": "en",
        },
        request_id="req_start_weak",
    )

    worker = _build_worker(app, session_factory)
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()

    assert processed is not None
    assert processed.status is JobStatus.succeeded
    assert _provider_call_count(session_factory, job_id=started["job_id"]) == 2


def test_proposal_ai_weak_input_end_to_end_produces_the_checked_in_weak_fixture_artifact(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
) -> None:
    """Code review finding: the real pipeline can never select the weak-input fixture on its own
    (FakeProviderAdapter only ever resolves fixture_key from action_config_id), so nothing proved
    the checked-in `.weak_input.json` fixture is actually reachable end to end -- it could be
    wrong (as it once was) while every other test still passed. `_FixedFixtureProviderAdapter`
    pins this one worker run to that fixture (test-only, no product/platform runtime change), and
    the result is asserted against the fixture file's own content -- not a hardcoded copy of it."""
    weak_fixture_key = "proposal_ai.compose_persuasive_text_v1.weak_input"
    expected_text = json.loads(
        (FIXTURE_ROOT / f"{weak_fixture_key}.json").read_text(encoding="utf-8")
    )["response_json"]["text"]

    _start(
        app,
        request_platform_api,
        input_payload={
            "task_text": "Need some help with a website.",
            "freelancer_positioning": "I build websites.",
            "profile_language": "en",
        },
        request_id="req_start_weak_pinned",
    )

    worker = _build_worker(
        app,
        session_factory,
        provider_adapters={
            "fake": _FixedFixtureProviderAdapter(
                FIXTURE_ROOT,
                fixture_key=weak_fixture_key,
                action_config_id="proposal_ai.compose_persuasive_text_v1",
            )
        },
    )
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()

    assert processed is not None
    assert processed.status is JobStatus.succeeded
    assert processed.result_artifact_id is not None

    result_response = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/results/{processed.result_artifact_id}",
            request_id="req_result_weak_pinned",
        )
    )
    assert result_response.status_code == HTTPStatus.OK
    assert result_response.json()["output"] == {"text": expected_text, "gaps": []}


@pytest.mark.parametrize("gaps_fixture_key", [
    "proposal_ai.detect_experience_gaps_v1.with_gaps",
    "proposal_ai.detect_experience_gaps_v1.missing_input",
])
def test_proposal_ai_returns_detected_experience_gaps_next_to_the_text(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
    gaps_fixture_key: str,
) -> None:
    """Both step outputs reach the final artifact after any required language review."""
    expected_gaps = json.loads(
        (FIXTURE_ROOT / f"{gaps_fixture_key}.json").read_text(encoding="utf-8")
    )["response_json"]["issues"]

    source_text = "Integrate our forms with HubSpot CRM. Must have experience with HubSpot CRM."
    started = _start(
        app,
        request_platform_api,
        input_payload={
            "task_text": source_text,
            "freelancer_positioning": "Make.com and n8n automations, Telegram bots.",
            "profile_language": "en",
        },
        request_id="req_start_gaps",
    )

    class GapFixtureAdapter(_FixedFixtureProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            if request.call_purpose != CONTEXTUAL_REVIEW_PURPOSE:
                return await super().complete(request)
            item, = json.loads(request.prompt.split("Evidence JSON:\n", 1)[1])["items"]
            assert item["expected"] == "en" and item["fragment"] == "Add a task description"
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref, provider=request.provider,
                model=request.model, output_text=json.dumps({
                    "decisions": [{"id": item["id"], "role": "expected_language"}],
                }),
            )

    worker = _build_worker(
        app,
        session_factory,
        provider_adapters={
            "fake": GapFixtureAdapter(
                FIXTURE_ROOT,
                fixture_key=gaps_fixture_key,
                action_config_id="proposal_ai.detect_experience_gaps_v1",
            )
        },
    )
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()

    assert processed is not None
    assert processed.status is JobStatus.succeeded
    expected_calls = 3 if gaps_fixture_key.endswith(".missing_input") else 2
    assert _provider_call_count(session_factory, job_id=started["job_id"]) == expected_calls
    result_response = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/results/{processed.result_artifact_id}",
            request_id="req_result_gaps",
        )
    )
    assert result_response.status_code == HTTPStatus.OK
    output = result_response.json()["output"]
    assert output["gaps"] == expected_gaps
    assert_issue_evidence(output["gaps"], source_text)
    if gaps_fixture_key.endswith(".with_gaps"):
        assert output["gaps"][0]["evidence"] == "Must have experience with HubSpot CRM"
    assert isinstance(output["text"], str) and output["text"]


@pytest.mark.parametrize(
    "invalid_input",
    [
        {"task_text": "", "freelancer_positioning": "I build websites."},
        {"task_text": "   ", "freelancer_positioning": "I build websites."},
        {"task_text": "Build a site.", "freelancer_positioning": ""},
        # Code review finding: `task_text`/`freelancer_positioning` are a `required trimmed
        # string` per ANY-227 -- non-blank but padded values must not reach A06 untrimmed either.
        {"task_text": "  Build a site.  ", "freelancer_positioning": "I build websites."},
        {"task_text": "Build a site.", "freelancer_positioning": "I build websites.\n"},
        {"task_text": "Build a site.", "freelancer_positioning": "I build websites.", "language": "km-KH"},
        {"task_text": "Build a site.", "freelancer_positioning": "I build websites.", "language": "kn-IN"},
        {"task_text": "Build a site.", "freelancer_positioning": "I build websites.",
         "profile_language": "km-KH"},
        {"task_text": "Build a site.", "freelancer_positioning": "I build websites.",
         "profile_language": "en\n"},
    ],
)
def test_proposal_ai_rejects_invalid_required_field_values_at_start(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
    invalid_input: dict[str, Any],
) -> None:
    # Code review finding (ANY-601): start_session() now validates the input against the
    # workflow's input schema, so an invalid payload is rejected at /start (422) before any
    # job is queued or quota consumed -- it no longer reaches the worker at all.
    response = asyncio.run(
        request_platform_api(
            app,
            "POST",
            "/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start",
            json={"frontend_id": "web_mirror", "guest_id": GUEST_ID,
                  "input": {"result_contract": RESULT_CONTRACT, **invalid_input}},
            request_id="req_start_invalid",
        )
    )
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.text
    assert response.json()["error"]["code"] == "scenario_input_invalid"

    worker = _build_worker(app, session_factory)
    assert asyncio.run(worker.process_next_job()) is None  # no job was queued
    worker.dispose()
    with transaction_boundary(session_factory) as session:
        count = session.execute(sa.select(sa.func.count()).select_from(provider_calls_table))
        assert count.scalar_one() == 0


def test_unaccepted_legacy_request_can_negotiate_required_contract_under_same_key(app, session_factory):
    path = "/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start"
    legacy = {"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": {
        "task_text": "hello", "freelancer_positioning": "hello", "tone": "firm",
    }}
    compatible = {**legacy, "input": {**legacy["input"], "result_contract": RESULT_CONTRACT}}

    async def negotiate():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            responses = []
            for payload in (legacy, compatible, legacy, compatible):
                responses.append(await client.post(path, json=payload, headers={"Idempotency-Key": "legacy-start"}))
            return responses

    rejected, accepted, conflict, replay = asyncio.run(negotiate())
    assert rejected.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert rejected.json()["error"]["code"] == "scenario_input_invalid"
    assert accepted.status_code == HTTPStatus.OK, accepted.text
    assert conflict.status_code == HTTPStatus.CONFLICT
    assert conflict.json()["error"]["code"] == "idempotency_key_conflict"
    assert replay.status_code == HTTPStatus.OK
    assert replay.json()["job_id"] == accepted.json()["job_id"]
    with transaction_boundary(session_factory) as session:
        for table in (scenario_sessions_table, jobs_table, execution_reservations_table):
            assert session.scalar(sa.select(sa.func.count()).select_from(table)) == 1
        quota = session.execute(sa.select(guest_quota_usage_table)).mappings().one()
        assert (quota["used_count"], quota["reserved_count"]) == (0, 1)


@pytest.mark.parametrize("kind", ["gap", "proposal", "prepaid"])
@pytest.mark.parametrize("corrected", [True, False])
@pytest.mark.parametrize("short_sources", [False, True], ids=["original", "short"])
def test_wrong_language_is_retried_before_result_publication(
    app: Any, request_platform_api, session_factory: SessionFactory, kind: str, corrected: bool,
    short_sources: bool,
) -> None:
    if kind == "prepaid":
        action_id = "client_update_writer.prepaid_request_compose_persuasive_text_v1"
        response = asyncio.run(request_platform_api(
            app, "POST", "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
            json={"frontend_id": "web_mirror", "guest_id": GUEST_ID,
                  "input": {"billing_context": {
                      "notes": "Пожалуйста, пришлите счёт." if short_sources
                               else "asdf ;;;; 12345 !!!",
                      "amount": "10",
                  }, "tone": "neutral", "ui_locale": "en" if short_sources else "ru",
                     **({"constraints": {"language": "ru"}} if short_sources else {})}},
            request_id="req_start_language",
        ))
        assert response.status_code == HTTPStatus.OK, response.text
        started = response.json()
        wrong = {"text": "Please confirm the payment currency."}
        right = {"text": "Уточните валюту платежа."}
    else:
        started = _start(app, request_platform_api, input_payload={
            "task_text": "I need a WordPress website." if short_sources
                         else "The project requires experience with HubSpot CRM "
                              "for a customer integration.",
            "freelancer_positioning": "I am a freelancer." if short_sources
                                       else "I build websites for small businesses.",
            **({"language": "en", "profile_language": "en"} if short_sources else {}),
        })
        if kind == "gap":
            action_id = "proposal_ai.detect_experience_gaps_v1"
            evidence = "WordPress" if short_sources else "experience with HubSpot CRM"
            tool = "WordPress" if short_sources else "HubSpot CRM"
            issue = {"category": "experience_gap", "severity": "high", "evidence": evidence}
            wrong = {"issues": [{**issue, "description": f"Falta experiencia con {tool}."}]}
            right = {"issues": [{**issue, "description": f"No experience with {tool} is stated."}]}
        else:
            action_id = "proposal_ai.compose_persuasive_text_v1"
            wrong = {"text": "Puedo ayudar con el proyecto y preparar una solución."}
            right = {"text": "I can help with your project and build the required integration."}

    class LanguageRetryAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            if request.action_config_id != action_id:
                if kind == "gap" and request.action_type == "text.compose_persuasive_text":
                    assert corrected
                    assert right["issues"][0]["description"] in str(request.messages)
                    assert wrong["issues"][0]["description"] not in str(request.messages)
                return await super().complete(request)
            output = right if corrected and request.semantic_attempt_index == 2 else wrong
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref,
                provider=request.provider, model=request.model, output_text=json.dumps(output),
            )

    registry = app.state.runtime.config_registry
    policy = registry.get_provider_policy("default_fake_provider_v1")
    assert policy is not None
    retry = policy.retry_policy
    registry = replace(registry, provider_policies={
        **registry.provider_policies,
        policy.provider_policy_ref: replace(policy, retry_policy=replace(
            retry,
            validation=replace(retry.validation, max_attempts=2),
            hard_limits=replace(retry.hard_limits, max_physical_provider_calls_per_action=2),
        )),
    })
    worker = build_worker(
        session_factory=session_factory, config_registry=registry,
        provider_adapters={"fake": LanguageRetryAdapter(FIXTURE_ROOT)},
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None
    with transaction_boundary(session_factory) as session:
        attempts = session.execute(
            sa.select(provider_calls_table.c.semantic_attempt_index)
            .where(provider_calls_table.c.job_id == started["job_id"],
                   provider_calls_table.c.action_config_id == action_id)
            .order_by(provider_calls_table.c.semantic_attempt_index)
        ).scalars().all()
    assert attempts == [1, 2]
    if not corrected:
        assert processed.status is JobStatus.failed
        assert processed.error_code == "structured_output_validation_failed"
        assert processed.result_artifact_id is None
        if kind == "gap":
            assert _provider_call_count(session_factory, job_id=started["job_id"]) == 2
        return
    assert processed.status is JobStatus.succeeded
    assert processed.result_artifact_id is not None
    result = asyncio.run(request_platform_api(
        app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id="req_result_language",
    ))
    assert result.status_code == HTTPStatus.OK
    output = result.json()["output"]
    if kind == "gap":
        assert output["gaps"] == right["issues"]
    else:
        assert output["text"] == right["text"]


@pytest.mark.parametrize("kind", ["gap", "gap_empty", "proposal", "prepaid"])
@pytest.mark.parametrize("source_case", [
    "short", "mixed", "noise_padded", "labelled_mixed", "two_labelled_mixed", "header_padded",
    "named_colon_mixed", "nested_label_mixed", "generic_name",
    "upper_mixed", "decomposed_short", "abbreviation_padding", "iso_padding", "identifier_padding",
    "technology_names", "embedded_clause",
])
def test_unresolved_auto_inputs_fail_without_generation_retry(
    app: Any, request_platform_api, session_factory: SessionFactory, kind: str, source_case: str,
) -> None:
    english = "Please request the deposit before starting the work."
    spanish = "Necesito un anticipo para empezar el proyecto."
    sources = {
        "mixed": f"Client: {english} {spanish}",
        "noise_padded": "Crea un sitio web asdf qwerty zxcv asdf",
        "header_padded": "Notes for the client: Crea un sitio web",
        "named_colon_mixed": (
            "Client name: Elena. Please request the agreed advance before work starts: 15000 RUB. "
            "El saldo se paga al entregar los archivos editables."
        ),
        "nested_label_mixed": f"Client name: Elena. Notes: {english.rstrip('. ')}, Message: {spanish}",
        "generic_name": "Name: Diseño",
        "upper_mixed": (
            "Please request the agreed deposit before starting the project, "
            "NECESITO UN ANTICIPO PARA EMPEZAR EL PROYECTO."
        ),
        "decomposed_short": "Disen\u0303a cata\u0301logo ra\u0301pido",
        "abbreviation_padding": "Diseña catálogo rápido pdf ui ux api",
        "iso_padding": "Diseña catálogo rápido ALL TRY RUB",
        "identifier_padding": "Crea un sitio web ID1 ID2 ID3",
        "technology_names": "React Django TypeScript Laravel Rails PostgreSQL",
        "embedded_clause": (
            "Necesito un anticipo para empezar el diseño Payment details will be provided "
            "in a separate invoice y el saldo será después de la entrega"
        ),
        "labelled_mixed": f"Client: {english} Notes: {spanish}",
        "two_labelled_mixed": f"Client name: Elena. Notes: {english} Message: {spanish}",
    }
    source = sources.get(source_case)
    if kind == "prepaid":
        product, scenario = "client_update_writer", "client_update_writer.prepaid_request_v1"
        if source_case == "noise_padded":
            source = "Solicite el anticipo qwerty qwerty qwerty qwerty"
        inputs = {"billing_context": {"notes": source or "Crea sitio en Shopify",
                                      "amount": "100 EUR"},
                  "tone": "neutral", "ui_locale": "en"}
    else:
        product, scenario = "proposal_ai", "proposal_ai.generate_v1"
        inputs = {
            "result_contract": RESULT_CONTRACT,
            "task_text": (source or "Перенесите сайт на Shopify")
                         if kind == "proposal" else "The project requires experience with HubSpot CRM.",
            "freelancer_positioning": source if source and kind != "proposal"
                                      else "I use browser devtools.",
            **({"profile_language": "en"} if kind == "proposal" else {}),
        }
    issue = {"category": "experience_gap", "severity": "high",
             "description": "No experience with HubSpot CRM is stated.", "evidence": "HubSpot CRM"}

    class EmptyOnRetryAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            assert request.action_type == "text.detect_issues_by_taxonomy", "A06 must fail before calling the provider"
            issues = [issue] if kind == "gap" and request.semantic_attempt_index == 1 else []
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref, provider=request.provider,
                model=request.model, output_text=json.dumps({"issues": issues}),
            )

    response = asyncio.run(request_platform_api(
        app, "POST", f"/v1/products/{product}/scenarios/{scenario}/start",
        json={"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": inputs},
        request_id="req_unresolved_auto",
    ))
    assert response.status_code == HTTPStatus.OK, response.text
    registry = app.state.runtime.config_registry
    policy = registry.get_provider_policy("default_fake_provider_v1")
    assert policy is not None
    retry = policy.retry_policy
    registry = replace(registry, provider_policies={
        **registry.provider_policies,
        policy.provider_policy_ref: replace(policy, retry_policy=replace(
            retry, validation=replace(retry.validation, max_attempts=2),
            hard_limits=replace(retry.hard_limits, max_physical_provider_calls_per_action=2),
        )),
    })
    worker = build_worker(
        session_factory=session_factory, config_registry=registry,
        provider_adapters={"fake": EmptyOnRetryAdapter()},
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None and processed.status is JobStatus.failed
    assert processed.error_code == "language_source_unresolved"
    assert processed.result_artifact_id is None
    started = response.json()
    assert _provider_call_count(session_factory, job_id=started["job_id"]) == (0 if kind == "prepaid" else 1)
    session = asyncio.run(request_platform_api(
        app, "GET", f"/v1/scenario-sessions/{started['scenario_session_id']}",
        request_id="req_unresolved_auto_session",
    ))
    assert session.status_code == HTTPStatus.OK
    assert session.json()["input_error"] == "language_source_unresolved"
    assert session.json()["input_error_step_id"] == (
        "detect_gaps" if kind in {"gap", "gap_empty"} else "compose_persuasive_text"
    )
    assert session.json()["result_artifact_id"] is None


def test_proposal_neutral_identifiers_survive_both_worker_steps(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path,
) -> None:
    gap = {"category": "experience_gap", "severity": "high",
           "description": "The requested experience is not stated: UX/UI."}
    text = "I can cover the requested design work: UX/UI."
    for action, output in {
        "proposal_ai.detect_experience_gaps_v1": {"issues": [gap]},
        "proposal_ai.compose_persuasive_text_v1": {"text": text},
    }.items():
        (tmp_path / f"{action}.json").write_text(
            json.dumps({"response_json": output, "input_tokens": 20, "output_tokens": 20,
                        "latency_ms": 1, "estimated_cost": 0}), encoding="utf-8",
        )
    _start(app, request_platform_api, input_payload={
        "task_text": "Please design and implement the requested interface, covering UX/UI.",
        "freelancer_positioning": "I design and implement websites for small businesses.",
    })
    worker = _build_worker(
        app, session_factory, provider_adapters={"fake": FakeProviderAdapter(tmp_path)}
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None and processed.status is JobStatus.succeeded
    result = asyncio.run(request_platform_api(
        app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id="req_neutral",
    ))
    assert result.json()["output"] == {"text": text, "gaps": [gap]}


@pytest.mark.parametrize(
    ("profile", "description", "request_text", "profile_language"),
    [
        (
            "Разрабатываю сайты для малого бизнеса и местных магазинов.",
            "Опишите, пожалуйста, задачу подробнее.",
            "Пожалуйста, опишите задачу клиента подробнее.",
            None,
        ),
        (
            "Python, React, AWS, API",
            "Please describe the client task in more detail.",
            "Please provide more details about the client's task.",
            None,
        ),
        (
            "Я дизайнер.",
            "Опишите, пожалуйста, задачу подробнее.",
            "Пожалуйста, опишите задачу клиента подробнее.",
            "ru",
        ),
    ],
)
@pytest.mark.parametrize("task", [
    "asdf ;;;; 12345 !!!",
    "Hello there!",
    "Client name: Elena. Amount: 100 EUR.",
    "Client name: Elena. Budget: 100 EUR.",
    "Client name: Elena. 100 EUR.",
])
def test_proposal_missing_task_recovery_keeps_categories_and_profile_language(
    app: Any, request_platform_api, session_factory: SessionFactory,
    profile: str, description: str, request_text: str, profile_language: str | None, task: str,
) -> None:
    started = _start(app, request_platform_api, input_payload={
        "task_text": task,
        "freelancer_positioning": profile,
        **({"profile_language": profile_language} if profile_language else {}),
    })
    gap = {"category": "missing_task_description", "severity": "high",
           "description": description}

    class MissingTaskAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            if request.call_purpose == CONTEXTUAL_REVIEW_PURPOSE:
                (item,) = json.loads(request.prompt.split("Evidence JSON:\n", 1)[1])["items"]
                assert (item["expected"], item["fragment"], item["text"]) == (
                    "ru", "Опишите", description,
                )
                output = {"decisions": [{"id": item["id"], "role": "expected_language"}]}
            elif request.action_type == "text.detect_issues_by_taxonomy":
                output = {"issues": [gap]}
            else:
                output = {"text": request_text}
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref,
                provider=request.provider, model=request.model, output_text=json.dumps(output),
            )

    worker = _build_worker(app, session_factory, provider_adapters={"fake": MissingTaskAdapter()})
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None
    assert processed.status is JobStatus.succeeded
    response = asyncio.run(request_platform_api(
        app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id="req_recovery",
    ))
    assert response.status_code == HTTPStatus.OK
    assert response.json()["output"] == {"gaps": [gap], "text": request_text}
    expected_calls = 3 if description.startswith("Опишите,") else 2
    assert _provider_call_count(session_factory, job_id=started["job_id"]) == expected_calls



@pytest.mark.parametrize(("task", "categories"), [
    ("Please build a website for our local business.", ["missing_profile_information"]),
    ("asdf", ["missing_task_description", "missing_profile_information"]),
    ("Hello there!", ["missing_task_description", "missing_profile_information"]),
    ("Client name: Elena. Budget: 100 EUR.", ["missing_task_description", "missing_profile_information"]),
])
@pytest.mark.parametrize("profile", ["website", "Name: Elena. Amount: 100 EUR."])
def test_proposal_missing_profile_recovery_reaches_localized_field_result(
    app: Any, request_platform_api, session_factory: SessionFactory, task, categories, profile,
) -> None:
    started = _start(app, request_platform_api, input_payload={
        "task_text": task, "freelancer_positioning": profile,
    })
    descriptions = {
        "missing_task_description": "Please describe the client task in more detail.",
        "missing_profile_information": "Add information about your skills or experience.",
    }
    gaps = [{"category": category, "severity": "high", "description": descriptions[category]}
            for category in categories]
    request_text = "Please add the missing information about your task or experience."

    class MissingInputAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            output = {"issues": gaps} if request.action_type == "text.detect_issues_by_taxonomy" else {
                "text": request_text,
            }
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref,
                provider=request.provider, model=request.model, output_text=json.dumps(output),
            )

    worker = _build_worker(app, session_factory, provider_adapters={"fake": MissingInputAdapter()})
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None
    assert processed.status is JobStatus.succeeded
    response = asyncio.run(request_platform_api(
        app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id="req_recovery",
    ))
    assert response.status_code == HTTPStatus.OK
    assert response.json()["output"] == {"gaps": gaps, "text": request_text}
    assert _provider_call_count(session_factory, job_id=started["job_id"]) == 2


@pytest.mark.parametrize("invalid", ["category", "evidence", "mixed"])
@pytest.mark.parametrize("corrected", ["notice", "ordinary", "empty"])
def test_a04_repairs_invalid_output_before_classifying_unresolved_profile(
    app: Any, request_platform_api, session_factory: SessionFactory, invalid: str, corrected: str,
) -> None:
    started = _start(app, request_platform_api, input_payload={
        "task_text": "The project requires experience with HubSpot CRM for a customer integration.",
        "freelancer_positioning": "website",
    })
    gap = {"category": "experience_gap", "severity": "high",
           "description": "No experience with HubSpot CRM is stated.", "evidence": "HubSpot CRM"}
    notice = {"category": "missing_profile_information", "severity": "high",
              "description": "Add information about your skills or experience."}
    invalid_issue, reason = {
        "category": ({**gap, "category": "bogus"}, "category_not_in_taxonomy:bogus"),
        "evidence": ({**gap, "evidence": "unrelated text"}, "issue_evidence_must_be_contiguous_source_excerpt"),
        "mixed": (notice, "mixed_missing_input_and_ordinary_issues"),
    }[invalid]
    corrected_issues = {"notice": [notice], "ordinary": [gap], "empty": []}[corrected]
    text = "Please add information about your professional experience and skills."

    class RepairAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            if request.action_type == "text.detect_issues_by_taxonomy":
                if request.semantic_attempt_index == 1:
                    # A later invalid entry must be validated even if the first
                    # ordinary gap encounters an unresolved profile.
                    output = {"issues": [gap, invalid_issue]}
                else:
                    assert reason in str(request.messages)
                    output = {"issues": corrected_issues}
            else:
                assert corrected == "notice", "Only a valid missing-only notice may reach A06"
                output = {"text": text}
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref, provider=request.provider,
                model=request.model, output_text=json.dumps(output),
            )

    registry = app.state.runtime.config_registry
    policy = registry.get_provider_policy("default_fake_provider_v1")
    assert policy is not None
    retry = policy.retry_policy
    registry = replace(registry, provider_policies={
        **registry.provider_policies,
        policy.provider_policy_ref: replace(policy, retry_policy=replace(
            retry, validation=replace(retry.validation, max_attempts=2),
            hard_limits=replace(retry.hard_limits, max_physical_provider_calls_per_action=2),
        )),
    })
    worker = build_worker(
        session_factory=session_factory, config_registry=registry,
        provider_adapters={"fake": RepairAdapter()},
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None
    if corrected == "notice":
        assert processed.status is JobStatus.succeeded
        result = asyncio.run(request_platform_api(
            app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id="req_repaired_result",
        ))
        assert result.status_code == HTTPStatus.OK
        assert result.json()["output"] == {"gaps": [notice], "text": text}
        assert _provider_call_count(session_factory, job_id=started["job_id"]) == 3
    else:
        assert processed.status is JobStatus.failed
        assert processed.error_code == "language_source_unresolved"
        assert processed.result_artifact_id is None
        assert _provider_call_count(session_factory, job_id=started["job_id"]) == 2


@pytest.mark.parametrize("kind", ["gap", "proposal", "prepaid"])
@pytest.mark.parametrize(("label", "case"), [
    (label, case)
    for label in ("Name:", "Client name:", "Signature:", "Signed:")
    for case in ("correct_auto", "wrong_auto", "explicit_clause", "explicit_greeting")
] + [("Client name:", "named_colon")])
def test_local_identity_provenance_across_language_workflows(
    app: Any, request_platform_api, session_factory: SessionFactory,
    kind: str, label: str, case: str,
) -> None:
    title = "Diseño de una presentación corporativa para una conferencia"
    source = f"{label} {title}"
    english_gap = "No experience with HubSpot CRM is stated."
    spanish_gap = "No se indica experiencia con la integración de HubSpot CRM."
    english_proposal = "I can review this project and confirm all the requirements before starting."
    spanish_proposal = "Puedo revisar el proyecto y confirmar todos los requisitos antes de empezar."
    english_payment = "Please pay the agreed advance of 15000 RUB before starting the work."
    spanish_payment = "Por favor, abona el anticipo de 15000 RUB antes de comenzar el trabajo."
    russian_payment = "Пожалуйста, внесите предоплату за дизайн презентации в размере 15000 RUB."
    english, spanish, wrong = {
        "gap": (english_gap, spanish_gap, english_gap),
        "proposal": (english_proposal, spanish_proposal, english_proposal),
        "prepaid": (english_payment, spanish_payment, russian_payment),
    }[kind]
    output = spanish if case == "correct_auto" else wrong
    explicit = case.startswith("explicit")
    if explicit:
        opening = title + "." if case == "explicit_clause" else "Hello " + title + ","
        output = opening + "\n\n" + english
    if case == "named_colon":
        source = (
            "Client name: Elena. I have designed and implemented client systems "
            "for small businesses: 5 projects."
            if kind == "gap" else
            "Client name: Elena. Please request the agreed advance before work starts: 15000 RUB."
        )
        output = english

    if kind == "prepaid":
        inputs = {
            "billing_context": {"notes": source, "amount": "15000 RUB"},
            "tone": "warm", "ui_locale": "ru",
            **({"constraints": {"language": "en"}} if explicit else {}),
        }
        response = asyncio.run(request_platform_api(
            app, "POST", "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
            json={"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": inputs},
            request_id="req_identity_provenance",
        ))
        assert response.status_code == HTTPStatus.OK, response.text
        started = response.json()
    else:
        inputs = {
            "task_text": source if kind == "proposal"
                         else "Please create and deliver website forms with HubSpot CRM integration.",
            "freelancer_positioning": source if kind == "gap"
                                      else "I have designed websites for several small local businesses.",
            **({("profile_language" if kind == "gap" else "language"): "en"} if explicit else {}),
        }
        started = _start(app, request_platform_api, input_payload=inputs)

    issue = {"category": "experience_gap", "severity": "high", "description": output}

    class IdentityAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            if request.action_type == "text.detect_issues_by_taxonomy":
                result = {"issues": [issue] if kind == "gap" else []}
            else:
                result = {"text": english_proposal if kind == "gap" else output}
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref, provider=request.provider,
                model=request.model, output_text=json.dumps(result),
            )

    worker = _build_worker(app, session_factory, provider_adapters={"fake": IdentityAdapter()})
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None
    if case in ("correct_auto", "named_colon"):
        assert processed.status is JobStatus.succeeded
        response = asyncio.run(request_platform_api(
            app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id="req_identity_result",
        ))
        assert response.status_code == HTTPStatus.OK
        actual = response.json()["output"]
        if kind == "gap":
            assert actual == {"text": english_proposal, "gaps": [issue]}
        else:
            assert actual["text"] == output
    else:
        assert processed.status is JobStatus.failed
        assert processed.error_code == "structured_output_validation_failed"
        assert processed.result_artifact_id is None
        assert _provider_call_count(session_factory, job_id=started["job_id"]) == (2 if kind == "proposal" else 1)


@pytest.mark.parametrize("kind", ["gap", "proposal", "prepaid"])
@pytest.mark.parametrize("review_role", ["neutral_data", "authored_text", "uncertain", "partial", "provider_failure"])
def test_contextual_language_review_is_a_metered_publication_gate(
    app, request_platform_api, session_factory, kind, review_role,
):
    from anytoolai_platform_core.storage.db import artifacts_table

    p02 = next(
        case for case in json.loads(
            (REPO_ROOT / "tests/fixtures/proposal_ai_eval/qa_cases.json").read_text(encoding="utf-8")
        )["orders"] if case["id"] == "P02"
    )
    text = "The review will follow the requested standard: WCAG 2.2 AA."
    gap = {
        "category": "experience_gap", "severity": "high",
        "description": "No certification is stated for the requested standard: WCAG 2.2 AA.",
    }
    if review_role == "partial":
        text = text + " Please review the standard: WCAG 2.2 AA."
        gap["description"] += " Check the requested standard: WCAG 2.2 AA."
    if kind == "prepaid":
        response = asyncio.run(request_platform_api(
            app, "POST",
            "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
            json={"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": {
                "billing_context": {"notes": p02["task_text"], "amount": "100 EUR"},
                "tone": "neutral", "ui_locale": "en",
            }}, request_id="req_review_prepaid",
        ))
        assert response.status_code == HTTPStatus.OK, response.text
        started = response.json()
    else:
        started = _start(app, request_platform_api, input_payload={
            "task_text": p02["task_text"], "freelancer_positioning": p02["freelancer_positioning"],
        })

    class ReviewAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            if request.call_purpose == CONTEXTUAL_REVIEW_PURPOSE:
                payload = json.loads(request.prompt.split("Evidence JSON:\n", 1)[1])
                assert [item["fragment"] for item in payload["items"]] == ["WCAG 2.2 AA"] * (2 if review_role == "partial" else 1)
                assert request.physical_call_index == 2
                if review_role == "provider_failure":
                    raise RuntimeError("simulated reviewer transport failure")
                output = {"decisions": [{"id": 0, "role": "neutral_data" if review_role == "partial" else review_role}]}
            elif request.action_type == "text.detect_issues_by_taxonomy":
                output = {"issues": [gap] if kind == "gap" else []}
            else:
                output = {"text": "I can review the requested website and document accessibility issues."
                          if kind == "gap" else text}
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref, provider=request.provider,
                model=request.model, output_text=json.dumps(output),
            )

    worker = _build_worker(app, session_factory, provider_adapters={"fake": ReviewAdapter()})
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None
    accepted = review_role == "neutral_data"
    assert processed.status is (JobStatus.succeeded if accepted else JobStatus.failed)
    assert (processed.result_artifact_id is not None) == accepted
    with transaction_boundary(session_factory) as session:
        calls = session.execute(sa.select(provider_calls_table).where(
            provider_calls_table.c.job_id == started["job_id"],
        )).mappings().all()
        reviews = [row for row in calls if row["metadata"].get("call_purpose") == CONTEXTUAL_REVIEW_PURPOSE]
        assert len(reviews) == 1
        review = reviews[0]
        generating = next(row for row in calls if row["action_run_id"] == review["action_run_id"]
                          and row["physical_call_index"] == 1)
        assert review["semantic_attempt_index"] == generating["semantic_attempt_index"]
        assert review["provider_policy_ref"] == "language_literal_review_fake_v1"
        assert len(calls) == (2 if kind == "prepaid" or (kind == "gap" and not accepted) else 3)
        artifacts = session.execute(sa.select(artifacts_table).where(
            artifacts_table.c.action_run_id == review["action_run_id"],
        )).mappings().all()
        correlated = [row for row in artifacts if row["metadata"].get("provider_call_id")]
        if review_role != "provider_failure":
            assert correlated
        assert all(row["metadata"]["provider_call_id"] == generating["id"] for row in correlated)
        if review_role == "provider_failure":
            assert review["status"].value == "failed"
    if accepted:
        result = asyncio.run(request_platform_api(
            app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id="req_review_result",
        ))
        assert result.status_code == HTTPStatus.OK
        if kind == "gap":
            assert result.json()["output"]["gaps"] == [gap]
        else:
            assert result.json()["output"]["text"] == text
