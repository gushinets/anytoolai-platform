from __future__ import annotations

import asyncio
from dataclasses import replace
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from anytoolai_platform_api.dependencies import get_config_registry, get_session_factory
from anytoolai_platform_api.main import create_app
from anytoolai_platform_api.settings import Settings
from anytoolai_platform_core.config.registry import ConfigRegistry
from fastapi import FastAPI

EXPECTED_QUOTA_LIMIT = 3
CHROME_EXTENSION_ID_LENGTH = 32
FORBIDDEN_RESPONSE_TOKENS = (
    "prompt",
    "system_prompt",
    "provider_policy",
    "provider",
    "model",
    "_file_path",
    "secret",
    "guest_id",
    "user_id",
    "installation_id",
    "usage",
    "paid_usage",
    "used_count",
    "successful_used_count",
    "legacy_used_count",
    "successful_used",
    "reservation_id",
    "reserved",
    "reserved_count",
    "available",
    "available_count",
    "remaining",
    "remaining_count",
    "balance",
    "exhausted",
    "resets_at",
    "read_at",
    "commercial_admission_enabled",
    "usage_metrics",
    "paid_metric_key",
    "metric_key",
    "allowance_id",
    "offer_id",
    "price",
)


def _collect_response_keys(payload: Any) -> set[str]:
    if isinstance(payload, dict):
        keys = {str(key).lower() for key in payload}
        for value in payload.values():
            keys.update(_collect_response_keys(value))
        return keys

    if isinstance(payload, list):
        keys: set[str] = set()
        for item in payload:
            keys.update(_collect_response_keys(item))
        return keys

    return set()


async def _runtime_config_response(product_id: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.get(
            f"/v1/products/{product_id}/runtime-config",
            headers={"X-Request-ID": "req_runtime_config_test"},
        )


def test_runtime_config_returns_frontend_safe_metadata() -> None:
    response = asyncio.run(_runtime_config_response("kernel_demo"))

    assert response.status_code == HTTPStatus.OK
    data = response.json()

    assert data["product_id"] == "kernel_demo"
    assert data["frontend_ids"] == ["kernel_demo_ce", "web_mirror"]
    assert data["scenario_ids"] == [
        "kernel_demo.single_action_smoke_v1",
        "kernel_demo.multi_step_workflow_smoke_v1",
        "kernel_demo.detect_questions_smoke_v1",
        "kernel_demo.quota_exhausted_smoke_v1",
        "kernel_demo.handoff_smoke_source_v1",
        "kernel_demo.handoff_smoke_target_v1",
        "kernel_demo.single_action_detect_issues_smoke_v1",
        "kernel_demo.single_action_generate_report_smoke_v1",
        "kernel_demo.single_action_compose_reply_smoke_v1",
        "kernel_demo.single_action_generate_clarifying_questions_smoke_v1",
        "kernel_demo.single_action_synthesize_angle_smoke_v1",
        "kernel_demo.single_action_compose_persuasive_text_smoke_v1",
        "kernel_demo.single_action_generate_gap_rewrites_smoke_v1",
        "kernel_demo.single_action_compare_and_classify_smoke_v1",
        "kernel_demo.single_action_score_match_by_rubric_smoke_v1",
        "kernel_demo.single_action_score_multidimensional_axes_smoke_v1",
        "kernel_demo.composite_analyze_and_clarify_smoke_v1",
        "kernel_demo.composite_evaluate_match_smoke_v1",
        "kernel_demo.composite_shape_and_write_smoke_v1",
    ]
    # `code-review` finding: the 14 "_live_" scenarios are config-flagged internal_only
    # (ANY-221's live-canary-only scenarios) -- ScenarioRuntimeService's own /start gate
    # (service.py) rejects them for any normal frontend client with scenario_not_found, so this
    # frontend-safe projection must not advertise them as available either.
    for live_scenario_id in (
        "kernel_demo.single_action_live_smoke_v1",
        "kernel_demo.single_action_detect_issues_live_smoke_v1",
        "kernel_demo.single_action_generate_report_live_smoke_v1",
        "kernel_demo.single_action_compose_reply_live_smoke_v1",
        "kernel_demo.single_action_generate_clarifying_questions_live_smoke_v1",
        "kernel_demo.single_action_synthesize_angle_live_smoke_v1",
        "kernel_demo.single_action_compose_persuasive_text_live_smoke_v1",
        "kernel_demo.single_action_generate_gap_rewrites_live_smoke_v1",
        "kernel_demo.single_action_compare_and_classify_live_smoke_v1",
        "kernel_demo.single_action_score_match_by_rubric_live_smoke_v1",
        "kernel_demo.single_action_score_multidimensional_axes_live_smoke_v1",
        "kernel_demo.composite_analyze_and_clarify_live_smoke_v1",
        "kernel_demo.composite_evaluate_match_live_smoke_v1",
        "kernel_demo.composite_shape_and_write_live_smoke_v1",
    ):
        assert live_scenario_id not in data["scenario_ids"]
    assert data["quota_summary"] == {
        "quota_policy_id": "kernel_demo.guest_quota_v1",
        "unit": "scenario_run",
        "limit_count": EXPECTED_QUOTA_LIMIT,
        "period": "lifetime",
        "dimension": "product",
    }
    assert {
        "capture_email",
        "continue_to_target",
        "copy_result",
        "create_handoff",
        "render_input",
        "render_output",
        "view_paywall",
    }.issubset(data["allowed_ui_capabilities"])

    first_scenario = data["scenarios"][0]
    assert first_scenario["input_renderer_hint"]["renderer"] == "json_schema"
    assert first_scenario["input_renderer_hint"]["schema_ref"].startswith("kernel_demo.")
    assert first_scenario["output_renderer_hint"]["renderer"] == "json_schema"
    assert first_scenario["output_renderer_hint"]["schema_ref"].startswith("kernel_demo.")

    response_keys = _collect_response_keys(data)
    for forbidden_token in FORBIDDEN_RESPONSE_TOKENS:
        assert forbidden_token not in response_keys


async def _read_public_runtime_config(app: FastAPI, product_id: str) -> dict[str, Any]:
    app.dependency_overrides[get_session_factory] = lambda: pytest.fail(
        "public runtime config must not access storage"
    )
    path = f"/v1/products/{product_id}/runtime-config"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        first = await client.get(path)
        second = await client.get(path)

    for response in (first, second):
        assert response.status_code == HTTPStatus.OK
        assert response.headers["content-type"].split(";")[0] == "application/json"
        assert "set-cookie" not in response.headers
    data = first.json()
    assert second.json() == data
    assert data["product_id"] == product_id
    assert not _collect_response_keys(data).intersection(FORBIDDEN_RESPONSE_TOKENS)
    return data


@pytest.mark.parametrize(
    ("product_id", "scenario_ids", "limit_count"),
    [
        pytest.param("brief_decoder", ["brief_decoder.decode_v1"], 3, id="brief_decoder"),
        pytest.param("proposal_ai", ["proposal_ai.generate_v1"], 10, id="proposal_ai"),
        pytest.param(
            "acceptance_builder",
            ["acceptance_builder.draft_v1", "acceptance_builder.check_v1"],
            3,
            id="acceptance_builder",
        ),
        pytest.param(
            "client_update_writer",
            [
                "client_update_writer.update_v1",
                "client_update_writer.prepaid_request_v1",
                "client_update_writer.reply_draft_v1",
            ],
            None,
            id="client_update_writer",
        ),
    ],
)
def test_public_guest_quota_matches_product_policy_regardless_of_commercial_admission(
    product_id: str, scenario_ids: list[str], limit_count: int | None
) -> None:
    app = create_app(database_url="")
    registry: ConfigRegistry = app.state.runtime.config_registry
    product = registry.get_product(product_id)
    assert product is not None

    data = asyncio.run(_read_public_runtime_config(app, product_id))
    assert data["scenario_ids"] == scenario_ids
    assert [scenario["scenario_id"] for scenario in data["scenarios"]] == scenario_ids
    summary = data["quota_summary"]
    if limit_count is None:
        assert product.quota_policy_ref is None
        assert summary is None
    else:
        assert product.quota_policy_ref == f"{product_id}.guest_quota_v1"
        policy = registry.get_quota_policy(product.quota_policy_ref)
        assert policy is not None
        assert summary == {
            "quota_policy_id": product.quota_policy_ref,
            "unit": "scenario_run",
            "limit_count": limit_count,
            "period": "lifetime",
            "dimension": "product",
        }
        assert isinstance(summary["limit_count"], int)
        assert summary == {
            "quota_policy_id": policy.quota_policy_id,
            "unit": policy.unit.value,
            "limit_count": policy.limit_count,
            "period": policy.period.value,
            "dimension": policy.dimension.value,
        }

    toggled_product = replace(
        product, commercial_admission_enabled=not product.commercial_admission_enabled
    )
    toggled_registry = replace(
        registry, products={**registry.products, product_id: toggled_product}
    )
    toggled_app = create_app(database_url="")
    toggled_app.dependency_overrides[get_config_registry] = lambda: toggled_registry
    toggled = asyncio.run(_read_public_runtime_config(toggled_app, product_id))
    assert toggled["quota_summary"] == summary


def test_unknown_runtime_config_product_returns_safe_404() -> None:
    response = asyncio.run(_runtime_config_response("missing_product"))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.headers["x-request-id"] == "req_runtime_config_test"
    assert response.json() == {
        "error": {
            "code": "product_not_found",
            "message": "Product not found",
            "request_id": "req_runtime_config_test",
        }
    }
    assert "missing_product" not in response.text


def test_enabled_products_absent_means_all(monkeypatch) -> None:
    monkeypatch.delenv("ANYTOOLAI_ENABLED_PRODUCT_IDS", raising=False)
    assert Settings.from_env().enabled_product_ids is None


def test_enabled_products_are_trimmed_and_deduplicated(monkeypatch) -> None:
    monkeypatch.setenv("ANYTOOLAI_ENABLED_PRODUCT_IDS", " proposal_ai,proposal_ai ")
    assert Settings.from_env().enabled_product_ids == frozenset({"proposal_ai"})


@pytest.mark.parametrize("raw", ["", "proposal_ai,,brief_decoder", " proposal_ai, "])
def test_enabled_products_reject_empty_csv_members(monkeypatch, raw: str) -> None:
    monkeypatch.setenv("ANYTOOLAI_ENABLED_PRODUCT_IDS", raw)
    with pytest.raises(ValueError, match="empty"):
        Settings.from_env()


def test_unknown_enabled_product_fails_app_startup(monkeypatch) -> None:
    monkeypatch.setenv("ANYTOOLAI_ENABLED_PRODUCT_IDS", "does_not_exist")
    with pytest.raises(ValueError, match="Unknown enabled product ids: does_not_exist"):
        create_app()


def test_live_candidate_blocks_mutations_until_activation(monkeypatch, tmp_path) -> None:
    marker = tmp_path / "active-profile"
    monkeypatch.setenv("ANYTOOLAI_ENABLED_PRODUCT_IDS", "proposal_ai")
    monkeypatch.setenv(
        "ANYTOOLAI_DEPLOYMENT_ACTIVATION_NAME", "freelancer-suite.candidate"
    )
    monkeypatch.setenv("ANYTOOLAI_DEPLOYMENT_ACTIVATION_MARKER", str(marker))
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: pytest.fail(
        "inactive deployment must reject mutation before storage access"
    )

    async def request_all() -> tuple[
        httpx.Response, httpx.Response, httpx.Response, httpx.Response
    ]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            runtime = await client.get("/v1/products/proposal_ai/runtime-config")
            blocked_start = await client.post(
                "/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start",
                json={"frontend_id": "proposal_ai_web", "input": {}},
            )
            blocked_handoff = await client.get("/v1/handoffs/hnd_candidate")
            marker.write_text("freelancer-suite.candidate\n", encoding="utf-8")
            enabled = await client.post(
                "/v1/products/client_update_writer/scenarios/client_update_writer.update_v1/start",
                json={"frontend_id": "client_update_writer_web", "input": {}},
            )
            return runtime, blocked_start, blocked_handoff, enabled

    runtime, blocked_start, blocked_handoff, enabled = asyncio.run(request_all())
    assert runtime.status_code == HTTPStatus.OK
    for blocked in (blocked_start, blocked_handoff):
        assert blocked.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        assert blocked.json()["error"]["code"] == "deployment_not_active"
    assert enabled.status_code == HTTPStatus.NOT_FOUND
    assert enabled.json()["error"]["code"] == "product_not_found"


def test_deployment_activation_env_requires_name_and_marker(monkeypatch) -> None:
    monkeypatch.setenv("ANYTOOLAI_DEPLOYMENT_ACTIVATION_NAME", "candidate")
    monkeypatch.delenv("ANYTOOLAI_DEPLOYMENT_ACTIVATION_MARKER", raising=False)
    with pytest.raises(ValueError, match="must be set together"):
        Settings.from_env()


def test_invalid_atom_lab_limit_does_not_block_public_api_startup(monkeypatch) -> None:
    monkeypatch.setenv("ANYTOOLAI_ATOM_LAB_RUN_BODY_MAX_BYTES", "invalid")
    response = asyncio.run(_runtime_config_response("kernel_demo"))
    assert response.status_code == HTTPStatus.OK


def test_disabled_product_is_rejected_before_runtime_and_storage_access(monkeypatch) -> None:
    monkeypatch.setenv("ANYTOOLAI_ENABLED_PRODUCT_IDS", "proposal_ai")
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: pytest.fail(
        "disabled product must be rejected before storage dependency"
    )

    async def request_all() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return [
                await client.get("/v1/products/client_update_writer/runtime-config"),
                await client.get("/v1/products/client_update_writer/quota?guest_id=guest_1"),
                await client.post(
                    "/v1/products/client_update_writer/scenarios/client_update_writer.update_v1/start",
                    json={"frontend_id": "client_update_writer_web", "input": {}},
                ),
                await client.get("/v1/products/proposal_ai/runtime-config"),
            ]

    runtime, quota, start, enabled = asyncio.run(request_all())
    for response in (runtime, quota, start):
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert response.json()["error"]["code"] == "product_not_found"
        assert response.json()["error"]["message"] == "Product not found"
        assert "client_update_writer" not in response.text
    assert enabled.status_code == HTTPStatus.OK


async def _cors_preflight_response() -> httpx.Response:
    extension_origin = "chrome-extension://" + ("a" * CHROME_EXTENSION_ID_LENGTH)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.options(
            "/v1/products/kernel_demo/runtime-config",
            headers={
                "Origin": extension_origin,
                "Access-Control-Request-Method": "GET",
            },
        )


def test_runtime_config_allows_chrome_extension_cors_origin() -> None:
    response = asyncio.run(_cors_preflight_response())

    assert response.status_code == HTTPStatus.OK
    assert response.headers["access-control-allow-origin"].startswith("chrome-extension://")


def test_openapi_contains_runtime_config_endpoint() -> None:
    schema = create_app(database_url="").openapi()
    path = schema["paths"]["/v1/products/{product_id}/runtime-config"]
    operation = path["get"]
    assert not operation.get("security", schema.get("security"))
    assert "requestBody" not in operation
    (parameter,) = [*path.get("parameters", []), *operation.get("parameters", [])]
    assert parameter["name"] == "product_id"
    assert parameter["in"] == "path"
    assert parameter["required"] is True
    assert parameter["schema"]["type"] == "string"

    success = operation["responses"]["200"]["content"]["application/json"]
    missing = operation["responses"]["404"]["content"]["application/json"]
    assert success["example"]["product_id"] == "kernel_demo"
    assert missing["example"]["error"]["code"] == "product_not_found"
    assert success["schema"]["$ref"] == "#/components/schemas/RuntimeConfigResponse"

    models = schema["components"]["schemas"]
    config = models["RuntimeConfigResponse"]
    assert "quota_summary" in config["required"]
    assert config["properties"]["quota_summary"]["anyOf"] == [
        {"$ref": "#/components/schemas/RuntimeQuotaSummaryResponse"},
        {"type": "null"},
    ]
    quota = models["RuntimeQuotaSummaryResponse"]
    assert set(quota["required"]) == {
        "quota_policy_id",
        "unit",
        "limit_count",
        "period",
        "dimension",
    }
    assert quota["properties"]["limit_count"]["type"] == "integer"
    assert config["additionalProperties"] is False
    assert quota["additionalProperties"] is False
