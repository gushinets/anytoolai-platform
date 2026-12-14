from __future__ import annotations

import asyncio
import math
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest
import yaml
from anytoolai_platform_core.bootstrap.registry import build_config_registry
from anytoolai_platform_core.common.errors import PlatformError
from anytoolai_platform_core.providers.adapters import litellm as adapter_module
from anytoolai_platform_core.providers.adapters.litellm import (
    LiteLLMProviderAdapter,
    build_litellm_router,
    default_litellm_router_config_path,
    load_litellm_router_config,
)
from anytoolai_platform_core.providers.models import (
    ProviderMessage,
    ProviderModelAddressing,
    ProviderRetryHardLimits,
    ProviderRetryPolicy,
    ProviderTransportRetryPolicy,
    ProviderValidationRetryPolicy,
    ReasoningEffort,
    ResolvedProviderRequest,
    StructuredOutputMode,
)
from providers import wire_adapter

REPO_ROOT = Path(__file__).resolve().parents[5]
CONFIG_ROOT = REPO_ROOT / "configs" / "kernel"


class RecordingRouter:
    def __init__(self, response: object, model_list: list[dict[str, object]] | None = None) -> None:
        self.response = response
        self.model_list = model_list or []
        self.calls: list[dict[str, object]] = []

    async def acompletion(
        self, model: str, messages: list[dict[str, object]], **kwargs: object
    ) -> object:
        self.calls.append({"model": model, "messages": messages, **kwargs})
        return self.response


def make_request(**overrides: object) -> ResolvedProviderRequest:
    values: dict[str, object] = {
        "provider_policy_ref": "default_text_generation_v1",
        "provider": "litellm",
        "model": "anytoolai.default_text",
        "temperature": 0.3,
        "timeout_seconds": 60,
        "retry_policy": ProviderRetryPolicy(
            transport=ProviderTransportRetryPolicy(
                owner="litellm",
                max_attempts=2,
                litellm_num_retries_per_attempt=0,
            ),
            validation=ProviderValidationRetryPolicy(owner="pydanticai", max_attempts=2),
            hard_limits=ProviderRetryHardLimits(max_physical_provider_calls_per_action=4),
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
        "step_id": "step_1",
        "action_run_id": "action_run_demo",
        "action_type": "text.extract_structured_fields",
        "action_config_id": "kernel_demo.extract_structured_fields_v1",
        "prompt": "hello world",
        "messages": (
            ProviderMessage(role="system", content="You are structured"),
            ProviderMessage(role="user", content="Return JSON"),
        ),
    }
    values.update(overrides)
    return ResolvedProviderRequest(**values)


def make_router_response(**overrides: object) -> object:
    hidden_params = {
        "custom_llm_provider": "openai",
        "model_id": "router-deployment-1",
        "response_cost": 0.0001,
    }
    hidden_params.update(overrides.pop("_hidden_params", {}))
    usage = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}
    usage.update(overrides.pop("usage", {}))
    values = {
        "choices": [
            {"message": {"content": '{"ok":true}'}},
        ],
        "usage": usage,
        "model": "openai/gpt-4.1-mini",
        "id": "litellm-response-123",
        "status_code": 200,
        "_hidden_params": hidden_params,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(("deployment_id", "effort"), [
    ("first", "medium"),
    ("second", "high"),
    ("unknown", None),
])
def test_litellm_records_effort_from_the_selected_deployment(
    deployment_id: str, effort: str | None
) -> None:
    deployments = [
        {
            "model_name": "anytoolai.default_text",
            "model_info": {"id": identifier},
            "litellm_params": {"reasoning_effort": configured_effort},
        }
        for identifier, configured_effort in (("first", "medium"), ("second", "high"))
    ]
    router = RecordingRouter(
        make_router_response(_hidden_params={"model_id": deployment_id}), deployments
    )
    response = asyncio.run(LiteLLMProviderAdapter(router).complete(make_request()))

    assert response.metadata["litellm"]["deployment_reasoning_effort"] == effort


def test_litellm_adapter_maps_messages_to_router_acompletion() -> None:
    router = RecordingRouter(make_router_response())
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert response.provider == "openai"
    assert response.model == "openai/gpt-4.1-mini"
    assert response.usage.input_tokens == 12
    assert response.usage.output_tokens == 4
    assert response.estimated_cost == pytest.approx(0.0001)
    assert router.calls == [
        {
            "model": "anytoolai.default_text",
            "messages": [
                {"role": "system", "content": "You are structured"},
                {"role": "user", "content": "Return JSON"},
            ],
            "temperature": 0.3,
            "timeout": 60.0,
            "num_retries": 0,
        }
    ]


def test_litellm_adapter_sends_direct_lab_model_and_reasoning_without_alias_substitution() -> None:
    """Catches routing a selected lab model through the static default alias."""
    router = RecordingRouter(make_router_response())
    direct_calls: list[dict[str, object]] = []

    async def direct_completion(**kwargs: object) -> object:
        direct_calls.append(dict(kwargs))
        return make_router_response(model="gpt-6-luna")

    adapter = LiteLLMProviderAdapter(
        router, direct_completion=direct_completion
    )

    asyncio.run(
        adapter.complete(
            make_request(
                model="openai/gpt-6-luna",
                model_addressing=ProviderModelAddressing.direct,
                reasoning_effort=ReasoningEffort.high,
            )
        )
    )

    assert router.calls == []
    assert direct_calls[0].pop("extra_headers")["____stainless_override_cast_to"] is not None
    assert direct_calls == [
        {
            "model": "openai/gpt-6-luna",
            "messages": [
                {"role": "system", "content": "You are structured"},
                {"role": "user", "content": "Return JSON"},
            ],
            "timeout": 60.0,
            "num_retries": 0,
            "reasoning_effort": "high",
            # a model LiteLLM does not list yet would otherwise reject the parameter
            "allowed_openai_params": ["reasoning_effort"],
        }
    ]


@pytest.mark.parametrize(
    ("effort", "sends_temperature"),
    [
        (None, False),
        (ReasoningEffort.none, True),
        (ReasoningEffort.low, False),
        (ReasoningEffort.medium, False),
        (ReasoningEffort.high, False),
        (ReasoningEffort.max, False),
    ],
)
def test_litellm_adapter_omits_temperature_for_a_direct_reasoning_model_unless_effort_is_none(
    effort: ReasoningEffort | None, sends_temperature: bool
) -> None:
    """OpenAI reasoning models take only the default temperature, so an explicit reasoning effort
    drops the policy's temperature from the request, and so does a direct model that names none but
    is the one the router config runs at medium; effort none keeps it."""
    router = RecordingRouter(make_router_response())
    direct_calls: list[dict[str, object]] = []

    async def direct_completion(**kwargs: object) -> object:
        direct_calls.append(dict(kwargs))
        return make_router_response(model="gpt-6-luna")

    adapter = LiteLLMProviderAdapter(
        router, direct_completion=direct_completion
    )
    asyncio.run(
        adapter.complete(
            make_request(
                model="openai/gpt-6-luna",
                model_addressing=ProviderModelAddressing.direct,
                reasoning_effort=effort,
            )
        )
    )

    assert ("temperature" in direct_calls[0]) is sends_temperature


def _deployment(effort: str | None) -> dict[str, object]:
    params: dict[str, object] = {"model": "openai/gpt-6-luna"}
    if effort is not None:
        params["reasoning_effort"] = effort
    return {"model_name": "anytoolai.default_text", "litellm_params": params}


@pytest.mark.parametrize(
    ("effort", "sends_temperature"),
    [("medium", False), ("high", False), ("none", True), (None, True)],
)
def test_litellm_adapter_drops_temperature_when_the_router_deployment_reasons(
    effort: str | None, sends_temperature: bool
) -> None:
    """The routed default alias carries no explicit effort in the request; the router adds its own
    medium. The request that reaches the router must already be without temperature then."""
    router = RecordingRouter(make_router_response(), model_list=[_deployment(effort)])

    asyncio.run(LiteLLMProviderAdapter(router).complete(make_request()))

    assert ("temperature" in router.calls[0]) is sends_temperature


def test_litellm_adapter_uses_the_shipped_router_config_to_drop_temperature_for_the_default_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    config = load_litellm_router_config(default_litellm_router_config_path(CONFIG_ROOT))
    router = RecordingRouter(make_router_response(), model_list=config["model_list"])

    asyncio.run(LiteLLMProviderAdapter(router).complete(make_request()))

    assert "temperature" not in router.calls[0]


def test_litellm_adapter_keeps_the_temperature_for_an_alias_the_router_does_not_describe() -> None:
    router = RecordingRouter(make_router_response(), model_list=[_deployment("medium")])

    asyncio.run(LiteLLMProviderAdapter(router).complete(make_request(model="another.alias")))

    assert router.calls[0]["temperature"] == 0.3


def test_litellm_adapter_keeps_the_policy_temperature_on_the_router_path_without_an_effort() -> None:
    router = RecordingRouter(make_router_response())
    asyncio.run(LiteLLMProviderAdapter(router).complete(make_request()))

    assert router.calls[0]["temperature"] == 0.3


@pytest.mark.parametrize(
    "model",
    [
        "openai/gpt-6-sol",
        "openai/gpt-5.5",
        "openai/gpt-5.6-sol",
        "openai/gpt-6.1-sol",
    ],
)
def test_litellm_adapter_runs_a_direct_model_without_an_effort_at_the_provider_defaults(
    model: str,
) -> None:
    """Any catalog model Atom Lab selects, not a hand-kept list: with no effort named, the model's
    own default effort (medium since GPT-5) is unknown to the adapter, so neither an effort nor a
    temperature is sent and the provider applies its defaults."""
    direct_calls: list[dict[str, object]] = []

    async def direct_completion(**kwargs: object) -> object:
        direct_calls.append(dict(kwargs))
        return make_router_response(model=model.removeprefix("openai/"))

    adapter = LiteLLMProviderAdapter(
        RecordingRouter(make_router_response(), model_list=[_deployment("medium")]),
        direct_completion=direct_completion,
    )
    asyncio.run(
        adapter.complete(make_request(model=model, model_addressing=ProviderModelAddressing.direct))
    )

    assert "temperature" not in direct_calls[0]
    assert "reasoning_effort" not in direct_calls[0]


@pytest.mark.parametrize("model", ["openai/gpt-4o", "openai/gpt-4.1-mini"])
def test_litellm_adapter_forwards_the_temperature_for_a_direct_non_reasoning_model(
    model: str,
) -> None:
    """LiteLLM's registry lists these models without reasoning support, so the run-local
    temperature is honoured instead of falling back to the provider default."""
    direct_calls: list[dict[str, object]] = []

    async def direct_completion(**kwargs: object) -> object:
        direct_calls.append(dict(kwargs))
        return make_router_response(model=model.removeprefix("openai/"))

    adapter = LiteLLMProviderAdapter(
        RecordingRouter(make_router_response()), direct_completion=direct_completion
    )
    asyncio.run(
        adapter.complete(
            make_request(
                model=model, model_addressing=ProviderModelAddressing.direct, temperature=0.2
            )
        )
    )

    assert direct_calls[0]["temperature"] == 0.2
    assert "reasoning_effort" not in direct_calls[0]


def test_litellm_adapter_keeps_the_temperature_for_a_direct_model_at_explicit_none() -> None:
    direct_calls: list[dict[str, object]] = []

    async def direct_completion(**kwargs: object) -> object:
        direct_calls.append(dict(kwargs))
        return make_router_response(model="gpt-5.5")

    adapter = LiteLLMProviderAdapter(
        RecordingRouter(make_router_response()), direct_completion=direct_completion
    )
    asyncio.run(
        adapter.complete(
            make_request(
                model="openai/gpt-5.5",
                model_addressing=ProviderModelAddressing.direct,
                reasoning_effort=ReasoningEffort.none,
            )
        )
    )

    assert direct_calls[0]["temperature"] == 0.3
    assert direct_calls[0]["reasoning_effort"] == "none"


def test_litellm_adapter_does_not_inherit_reasoning_for_direct_model_when_omitted() -> None:
    """Catches the router deployment's static medium effort leaking into a lab run."""
    router = RecordingRouter(make_router_response())
    direct_calls: list[dict[str, object]] = []

    async def direct_completion(**kwargs: object) -> object:
        direct_calls.append(dict(kwargs))
        return make_router_response(model="gpt-6-luna")

    adapter = LiteLLMProviderAdapter(
        router, direct_completion=direct_completion
    )

    asyncio.run(
        adapter.complete(
            make_request(
                model="openai/gpt-6-luna",
                model_addressing=ProviderModelAddressing.direct,
                reasoning_effort=None,
            )
        )
    )

    assert "reasoning_effort" not in direct_calls[0]


def test_litellm_adapter_reports_nan_cost_when_litellm_omits_cost_metadata() -> None:
    router = RecordingRouter(
        make_router_response(_hidden_params={"response_cost": None, "additional_headers": {}})
    )
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert math.isnan(response.estimated_cost)


def test_litellm_adapter_preserves_a_genuinely_zero_cost() -> None:
    router = RecordingRouter(
        make_router_response(
            _hidden_params={"response_cost": 0.0},
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        )
    )
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert response.estimated_cost == 0.0


def test_litellm_adapter_reports_nan_cost_when_billed_tokens_report_a_zero_cost() -> None:
    router = RecordingRouter(make_router_response(_hidden_params={"response_cost": 0.0}))
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert math.isnan(response.estimated_cost)


def test_litellm_adapter_reports_nan_cost_when_the_aggregate_total_is_missing_but_tokens_were_billed() -> (
    None
):
    router = RecordingRouter(
        make_router_response(
            _hidden_params={"response_cost": 0.0},
            usage={"total_tokens": None},
        )
    )
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert response.usage.input_tokens == 12
    assert response.usage.output_tokens == 4
    assert math.isnan(response.estimated_cost)


def test_litellm_adapter_prefers_a_finite_fallback_over_an_infinite_primary_cost() -> None:
    router = RecordingRouter(
        make_router_response(
            _hidden_params={
                "response_cost": math.inf,
                "additional_headers": {"llm_provider-x-litellm-response-cost": "0.0002"},
            }
        )
    )
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert response.estimated_cost == pytest.approx(0.0002)


def test_litellm_adapter_uses_the_fallback_header_when_primary_cost_is_a_non_positive_zero() -> (
    None
):
    router = RecordingRouter(
        make_router_response(
            _hidden_params={
                "response_cost": 0.0,
                "additional_headers": {"llm_provider-x-litellm-response-cost": "0.0002"},
            }
        )
    )
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert response.estimated_cost == pytest.approx(0.0002)


def test_litellm_adapter_falls_back_to_prompt_as_user_message() -> None:
    router = RecordingRouter(make_router_response())
    adapter = LiteLLMProviderAdapter(router)

    asyncio.run(adapter.complete(make_request(messages=())))

    assert router.calls[0]["messages"] == [{"role": "user", "content": "hello world"}]


def test_litellm_adapter_does_not_inject_conflicting_response_format() -> None:
    router = RecordingRouter(make_router_response())
    adapter = LiteLLMProviderAdapter(router)
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }

    asyncio.run(
        adapter.complete(
            make_request(
                response_schema=schema,
            )
        )
    )

    assert "response_format" not in router.calls[0]
    assert router.calls[0]["messages"][0] == {
        "role": "system",
        "content": (
            "Return JSON that matches this schema exactly. "
            'Do not wrap the JSON in markdown fences. Inside JSON strings write line breaks as the escape sequence \\n, never as a literal newline.\nJSON Schema: {"additionalProperties":false,"properties":{"ok":{"type":"boolean"}},"required":["ok"],"type":"object"}'
        ),
    }
    assert router.calls[0]["messages"][1:] == [
        {"role": "system", "content": "You are structured"},
        {"role": "user", "content": "Return JSON"},
    ]


def test_litellm_adapter_includes_schema_guidance_with_prompt_fallback() -> None:
    router = RecordingRouter(make_router_response())
    adapter = LiteLLMProviderAdapter(router)

    asyncio.run(
        adapter.complete(
            make_request(
                messages=(),
                response_schema={
                    "type": "object",
                    "properties": {"summary": {"type": "string"}},
                    "required": ["summary"],
                    "additionalProperties": False,
                },
            )
        )
    )

    assert router.calls[0]["messages"] == [
        {
            "role": "system",
            "content": (
                "Return JSON that matches this schema exactly. "
                'Do not wrap the JSON in markdown fences. Inside JSON strings write line breaks as the escape sequence \\n, never as a literal newline.\nJSON Schema: {"additionalProperties":false,"properties":{"summary":{"type":"string"}},"required":["summary"],"type":"object"}'
            ),
        },
        {"role": "user", "content": "hello world"},
    ]


def test_litellm_adapter_serializes_nested_frozen_schema_values() -> None:
    router = RecordingRouter(make_router_response())
    adapter = LiteLLMProviderAdapter(router)
    frozen_schema = MappingProxyType(
        {
            "type": "object",
            "properties": MappingProxyType(
                {
                    "outer": MappingProxyType(
                        {
                            "type": "object",
                            "properties": MappingProxyType(
                                {
                                    "value": MappingProxyType({"type": "string"}),
                                    "items": MappingProxyType(
                                        {
                                            "type": "array",
                                            "items": MappingProxyType({"type": "integer"}),
                                        }
                                    ),
                                }
                            ),
                            "required": ("value", "items"),
                            "additionalProperties": False,
                        }
                    )
                }
            ),
            "required": ("outer",),
            "additionalProperties": False,
        }
    )

    asyncio.run(adapter.complete(make_request(response_schema=frozen_schema)))

    assert router.calls[0]["messages"][0] == {
        "role": "system",
        "content": (
            "Return JSON that matches this schema exactly. "
            'Do not wrap the JSON in markdown fences. Inside JSON strings write line breaks as the escape sequence \\n, never as a literal newline.\nJSON Schema: {"additionalProperties":false,"properties":{"outer":{"additionalProperties":false,"properties":{"items":{"items":{"type":"integer"},"type":"array"},"value":{"type":"string"}},"required":["value","items"],"type":"object"}},"required":["outer"],"type":"object"}'
        ),
    }


def test_litellm_adapter_serializes_real_registry_schema_before_dispatch() -> None:
    router = RecordingRouter(make_router_response())
    adapter = LiteLLMProviderAdapter(router)
    registry = build_config_registry(CONFIG_ROOT)
    schema_definition = registry.get_schema("kernel.schemas.extract_output_v1")

    assert schema_definition is not None

    asyncio.run(adapter.complete(make_request(response_schema=schema_definition.schema)))

    assert router.calls[0]["messages"][0] == {
        "role": "system",
        "content": (
            "Return JSON that matches this schema exactly. "
            "Do not wrap the JSON in markdown fences. "
            "Inside JSON strings write line breaks as the escape sequence \\n, never as a "
            "literal newline.\n"
            "JSON Schema: "
            '{"additionalProperties":false,"properties":{"confidence":{"additionalProperties":{"maximum":1,"minimum":0,"type":"number"},"type":"object"},"missing_fields":{"items":{"minLength":1,"type":"string"},"type":"array"},"values":{"additionalProperties":true,"type":"object"}},"required":["values","missing_fields"],"type":"object"}'
        ),
    }


def test_litellm_adapter_fails_loudly_if_schema_guidance_normalization_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = RecordingRouter(make_router_response())
    adapter = LiteLLMProviderAdapter(router)

    monkeypatch.setattr(
        "anytoolai_platform_core.providers.adapters.litellm.normalize_schema_mapping",
        lambda _schema: None,
    )

    with pytest.raises(
        RuntimeError,
        match="LiteLLM schema guidance requires a non-null response schema after normalization",
    ):
        asyncio.run(
            adapter.complete(
                make_request(
                    response_schema={
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"}},
                    }
                )
            )
        )

    assert router.calls == []


def test_litellm_adapter_handles_response_content_lists() -> None:
    router = RecordingRouter(
        make_router_response(
            choices=[
                {
                    "message": {
                        "content": [
                            {"type": "output_text", "text": '{"ok":'},
                            {"type": "output_text", "text": "true}"},
                        ]
                    }
                }
            ]
        )
    )
    adapter = LiteLLMProviderAdapter(router)

    response = asyncio.run(adapter.complete(make_request()))

    assert response.output_text == '{"ok":true}'
    assert response.metadata["usage"]["total_tokens"] == 16
    assert response.metadata["litellm"]["model_id"] == "router-deployment-1"
    assert response.litellm_response_id == "litellm-response-123"
    assert response.http_status == 200


@pytest.mark.parametrize("invalid_count", [None, -1, True, 2.5, "5"])
@pytest.mark.parametrize("invalid_key", ["cached_tokens", "cache_write_tokens"])
def test_litellm_prompt_cache_usage_omits_invalid_counts_independently(
    invalid_key: str, invalid_count: object
) -> None:
    valid_key = "cache_write_tokens" if invalid_key == "cached_tokens" else "cached_tokens"
    router = RecordingRouter(
        make_router_response(
            usage={
                "prompt_tokens_details": {
                    invalid_key: invalid_count,
                    valid_key: 0,
                    "cache_creation_tokens": 3,
                }
            }
        )
    )
    response = asyncio.run(LiteLLMProviderAdapter(router).complete(make_request()))

    assert response.metadata["usage"] == {"total_tokens": 16, valid_key: 0}


def test_load_litellm_router_config_resolves_env_sentinels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "secret-value")
    config_path = tmp_path / "litellm_router.yaml"
    config_path.write_text(
        "\n".join(
            [
                "model_list:",
                "  - model_name: anytoolai.default_text",
                "    litellm_params:",
                "      model: openai/gpt-4.1-mini",
                "      api_key: env/OPENAI_API_KEY",
                "router_settings:",
                "  routing_strategy: simple-shuffle",
            ]
        ),
        encoding="utf-8",
    )

    config = load_litellm_router_config(config_path)

    assert config["model_list"][0]["litellm_params"]["api_key"] == "secret-value"
    assert config["router_settings"]["routing_strategy"] == "simple-shuffle"


def test_load_litellm_router_config_rejects_missing_env_sentinel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config_path = tmp_path / "litellm_router.yaml"
    config_path.write_text(
        "\n".join(
            [
                "model_list:",
                "  - model_name: anytoolai.default_text",
                "    litellm_params:",
                "      model: openai/gpt-4.1-mini",
                "      api_key: env/OPENAI_API_KEY",
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(PlatformError) as exc_info:
        load_litellm_router_config(config_path)

    assert exc_info.value.code == "provider_router_env_missing"


def test_build_litellm_router_uses_repo_default_config_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_path = (
        Path(__file__).resolve().parents[5] / "configs" / "kernel" / "litellm_router.yaml"
    )

    monkeypatch.setenv("OPENAI_API_KEY", "secret-value")

    assert default_litellm_router_config_path() == expected_path

    router = build_litellm_router()

    assert router is not None


def _wire_adapter(
    monkeypatch: pytest.MonkeyPatch, bodies: list[dict[str, object]], **options: int
) -> LiteLLMProviderAdapter:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    return wire_adapter(CONFIG_ROOT, bodies, **options)


@pytest.mark.parametrize("header_config", [
    {}, {"extra_headers": None}, {"extra_headers": {}},
    {"extra_headers": {"x-trace": "cache-usage-test"}},
])
def test_router_preserves_optional_extra_headers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, header_config: dict[str, object]
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    config = load_litellm_router_config(default_litellm_router_config_path(CONFIG_ROOT))
    config["model_list"][0]["litellm_params"].update(header_config)
    (tmp_path / "litellm_router.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")

    router = build_litellm_router(tmp_path)

    headers = router.model_list[0]["litellm_params"]["extra_headers"]
    assert {
        key: value for key, value in headers.items() if key != "____stainless_override_cast_to"
    } == (header_config.get("extra_headers") or {})


@pytest.mark.parametrize("addressing", list(ProviderModelAddressing))
@pytest.mark.parametrize("details", [
    {"cached_tokens": 5, "cache_creation_tokens": 2},
    {"cached_tokens": 5, "cache_write_tokens": 2},
    {"cached_tokens": 5, "cache_write_tokens": 2, "cache_creation_tokens": 3},
    {"cached_tokens": 0, "cache_creation_tokens": 0},
    {"cached_tokens": "0", "cache_write_tokens": True, "cache_creation_tokens": 3},
    {"cached_tokens": 0.0, "cache_write_tokens": 2.0, "cache_creation_tokens": 3},
    {"cached_tokens": None, "cache_write_tokens": None},
    {},
])
def test_litellm_wire_cache_metadata_does_not_change_pricing(
    monkeypatch: pytest.MonkeyPatch,
    addressing: ProviderModelAddressing,
    details: dict[str, object],
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    bodies: list[dict[str, object]] = []
    usage = {
        "prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16,
        "prompt_tokens_details": details,
    }
    model = (
        "anytoolai.default_text"
        if addressing is ProviderModelAddressing.policy_alias else "openai/gpt-5.4"
    )
    request = make_request(model=model, model_addressing=addressing)
    with monkeypatch.context() as standard_sdk:
        standard_sdk.setattr(
            adapter_module, "_OpenAICompletionWithRawUsage", adapter_module.ChatCompletion
        )
        baseline = asyncio.run(wire_adapter(CONFIG_ROOT, bodies, usage=usage).complete(request))
    response = asyncio.run(wire_adapter(CONFIG_ROOT, bodies, usage=usage).complete(request))

    assert len(bodies) == 2
    assert baseline.estimated_cost > 0
    assert response.estimated_cost == baseline.estimated_cost
    assert response.usage == baseline.usage
    assert response.output_text == baseline.output_text


@pytest.mark.parametrize("addressing", list(ProviderModelAddressing))
@pytest.mark.parametrize("key", ["cached_tokens", "cache_write_tokens"])
def test_litellm_wire_preserves_sdk_rejection_of_fractional_cache_counts(
    monkeypatch: pytest.MonkeyPatch, addressing: ProviderModelAddressing, key: str
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    bodies: list[dict[str, object]] = []
    model = (
        "anytoolai.default_text"
        if addressing is ProviderModelAddressing.policy_alias else "openai/gpt-5.4"
    )
    for response_type in (
        adapter_module.ChatCompletion, adapter_module._OpenAICompletionWithRawUsage
    ):
        with monkeypatch.context() as parser:
            parser.setattr(adapter_module, "_OpenAICompletionWithRawUsage", response_type)
            adapter = wire_adapter(CONFIG_ROOT, bodies, usage={
                "prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16,
                "prompt_tokens_details": {key: 2.5},
            })
            with pytest.raises(adapter_module.litellm.InternalServerError, match="fractional part"):
                asyncio.run(adapter.complete(make_request(model=model, model_addressing=addressing)))
    assert len(bodies) == 2


@pytest.mark.parametrize("addressing", list(ProviderModelAddressing))
@pytest.mark.parametrize("invalid_key", ["cached_tokens", "cache_write_tokens"])
@pytest.mark.parametrize("invalid_count", [None, -1, True, False, 0.0, "0"])
def test_litellm_wire_omits_invalid_prompt_cache_counts(
    monkeypatch: pytest.MonkeyPatch,
    addressing: ProviderModelAddressing,
    invalid_key: str,
    invalid_count: object,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    valid_key = "cache_write_tokens" if invalid_key == "cached_tokens" else "cached_tokens"
    bodies: list[dict[str, object]] = []
    adapter = wire_adapter(
        CONFIG_ROOT,
        bodies,
        usage={
            "prompt_tokens": 12,
            "completion_tokens": 4,
            "total_tokens": 16,
            "prompt_tokens_details": {
                invalid_key: invalid_count, valid_key: 0, "cache_creation_tokens": 3,
            },
        },
    )
    model = (
        "anytoolai.default_text"
        if addressing is ProviderModelAddressing.policy_alias
        else "openai/gpt-5.4"
    )
    response = asyncio.run(adapter.complete(make_request(model=model, model_addressing=addressing)))

    assert len(bodies) == 1
    assert response.metadata["usage"] == {"total_tokens": 16, valid_key: 0}
    assert type(response.metadata["usage"][valid_key]) is int
    assert (response.usage.input_tokens, response.usage.output_tokens) == (12, 4)


@pytest.mark.parametrize("model", ["openai/gpt-6-luna", "openai/gpt-6.1-sol"])
@pytest.mark.parametrize("effort", [ReasoningEffort.medium, ReasoningEffort.high])
def test_litellm_wire_sends_the_effort_and_no_temperature_for_gpt6_models(
    monkeypatch: pytest.MonkeyPatch, model: str, effort: ReasoningEffort
) -> None:
    bodies: list[dict[str, object]] = []
    adapter = _wire_adapter(monkeypatch, bodies)

    response = asyncio.run(
        adapter.complete(
            make_request(
                model=model,
                model_addressing=ProviderModelAddressing.direct,
                reasoning_effort=effort,
            )
        )
    )

    assert len(bodies) == 1
    assert bodies[0]["model"] == model.removeprefix("openai/")
    assert bodies[0]["reasoning_effort"] == effort.value
    assert "temperature" not in bodies[0]
    assert response.output_text == '{"ok":true}'
    assert response.estimated_cost > 0


@pytest.mark.parametrize("model", ["openai/gpt-5.4", "openai/gpt-5.4-mini"])
def test_litellm_wire_keeps_gpt54_behaviour(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    bodies: list[dict[str, object]] = []
    adapter = _wire_adapter(monkeypatch, bodies)
    direct = {"model": model, "model_addressing": ProviderModelAddressing.direct}

    asyncio.run(adapter.complete(make_request(**direct)))
    asyncio.run(adapter.complete(make_request(**direct, reasoning_effort=ReasoningEffort.none)))

    default_body, none_body = bodies
    assert "reasoning_effort" not in default_body
    assert "temperature" not in default_body
    assert none_body["reasoning_effort"] == "none"
    assert none_body["temperature"] == 0.3


def test_litellm_wire_routes_the_default_alias_to_luna_at_medium(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[dict[str, object]] = []

    response = asyncio.run(_wire_adapter(monkeypatch, bodies).complete(make_request()))

    assert len(bodies) == 1
    assert bodies[0]["model"] == "gpt-6-luna"
    assert bodies[0]["reasoning_effort"] == "medium"
    assert response.metadata["litellm"]["deployment_reasoning_effort"] == "medium"
    assert "temperature" not in bodies[0]


@pytest.mark.parametrize(
    "addressing", [ProviderModelAddressing.policy_alias, ProviderModelAddressing.direct]
)
def test_litellm_wire_makes_one_http_attempt_per_adapter_call_on_a_server_error(
    monkeypatch: pytest.MonkeyPatch, addressing: ProviderModelAddressing
) -> None:
    """LiteLLM's own retries stay off (`num_retries=0`): ProviderGateway owns transport retries
    and must see, and ledger, every physical attempt."""
    bodies: list[dict[str, object]] = []
    adapter = _wire_adapter(monkeypatch, bodies, status_code=500)
    model = (
        "anytoolai.default_text"
        if addressing is ProviderModelAddressing.policy_alias
        else "openai/gpt-5.4"
    )

    with pytest.raises(Exception, match="provider error"):
        asyncio.run(adapter.complete(make_request(model=model, model_addressing=addressing)))

    assert len(bodies) == 1
