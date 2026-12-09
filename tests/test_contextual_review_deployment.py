"""Exercise the actual deployed policy selection and contextual-review contract."""

from __future__ import annotations

import asyncio
import json
import shutil
import unicodedata
from pathlib import Path

import pytest
import yaml
from anytoolai_platform_actions.structured_llm.cross_validation import (
    DetectIssuesByTaxonomyCrossValidator,
    PersuasiveTextCrossValidator,
)
from anytoolai_platform_actions.structured_llm.executor import (
    StructuredLlmActionExecutor,
    StructuredLlmActionRequest,
)
from anytoolai_platform_core.config.errors import RegistryLoadError
from anytoolai_platform_core.config.loader import ConfigLoader
from anytoolai_platform_core.providers.models import CONTEXTUAL_REVIEW_PURPOSE, ProviderResponse
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError
from anytoolai_platform_core.workflows.mappings import resolve_step_input

from scripts.agent import validate_configs

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / "configs" / "kernel"
PRODUCTS = ("proposal_ai", "client_update_writer")
PATHS = [
    ("proposal_ai", "proposal_ai.generate_v1", 0, "default_text_generation_v1"),
    ("proposal_ai", "proposal_ai.generate_v1", 1, "default_text_generation_v1"),
    (
        "client_update_writer",
        "client_update_writer.prepaid_request_v1",
        0,
        "sol_text_generation_v1",
    ),
]


@pytest.fixture(scope="module")
def live_registry(tmp_path_factory):
    output = tmp_path_factory.mktemp("contextual-live") / "profile"
    validate_configs.build_deployment_profile(output, PRODUCTS, set())
    bundle_roots = validate_configs.FreelancerSuiteBundle().config_roots()
    return ConfigLoader(
        KERNEL,
        extra_product_roots=[output / "products" / p.name for p in bundle_roots],
    ).load()


class ReviewSpy:
    def __init__(self, output, role):
        self.output = output
        self.role = role
        self.requests = []

    async def request(self, request, *, session):
        self.requests.append(request)
        if request.call_purpose == CONTEXTUAL_REVIEW_PURPOSE:
            items = json.loads(request.prompt.split("Evidence JSON:\n", 1)[1])["items"]
            for item in items:
                raw = item["text"][item["raw_span_start"] : item["raw_span_end"]]
                assert unicodedata.normalize("NFC", raw) == item["fragment"]
                assert (
                    item["evidence_text"][item["span_start"] : item["span_end"]] == item["fragment"]
                )
                for span in item["source_spans"]:
                    source = item["sources"][span["source_index"]]
                    raw = source[span["raw_start"] : span["raw_end"]]
                    assert unicodedata.normalize("NFC", raw) == item["fragment"]
            output = {"decisions": [{"id": item["id"], "role": self.role} for item in items]}
        else:
            output = self.output
        return ProviderResponse(
            provider_policy_ref=request.provider_policy_ref,
            provider="litellm",
            model="stub",
            output_text=json.dumps(output, ensure_ascii=False),
        )


@pytest.mark.parametrize("product,workflow_id,index,generation_policy", PATHS)
@pytest.mark.parametrize("source_form", ["NFC", "NFD"])
@pytest.mark.parametrize("output_form", ["NFC", "NFD"])
@pytest.mark.parametrize("role", ["neutral_data", "authored_text", "uncertain"])
def test_deployed_contextual_gate(
    live_registry,
    product,
    workflow_id,
    index,
    generation_policy,
    source_form,
    output_form,
    role,
):
    source_name = unicodedata.normalize(source_form, "Café Français")
    output_name = unicodedata.normalize(output_form, "Café Français")
    source = (
        f"Please review the requirements for the requested organization {source_name} "
        "before starting the agreed accessibility project."
    )
    output_text = f"I can discuss the requirements for the requested organization: {output_name}."
    profile = "I am an experienced frontend developer for small local organizations."
    if product == "proposal_ai":
        values = {
            "task_text": source,
            "freelancer_positioning": profile,
            "tone": "neutral",
            "result_contract": "proposal_ai.field_errors_v1",
        }
    else:
        values = {
            "billing_context": {"notes": source, "amount": "100 EUR"},
            "tone": "neutral",
            "ui_locale": "en",
        }
    workflow = live_registry.get_workflow(workflow_id)
    assert workflow is not None
    step = workflow.steps[index]
    action = live_registry.get_action_configuration(step.action_config_id)
    assert action is not None and action.provider_policy_ref == generation_policy
    mapped = resolve_step_input(
        input_mapping=step.input_mapping,
        scenario_input=values,
        step_outputs={"detect_gaps": {"issues": []}},
        context={},
    )
    if product == "proposal_ai" and index == 0:
        output = {
            "issues": [
                {
                    "category": "experience_gap",
                    "severity": "high",
                    "description": (
                        f"Experience with the requested organization is not stated: {output_name}."
                    ),
                }
            ]
        }
        validator = DetectIssuesByTaxonomyCrossValidator()
    else:
        output = {"text": output_text}
        validator = PersuasiveTextCrossValidator()
    gateway = ReviewSpy(output, role)
    executor = StructuredLlmActionExecutor(
        config_registry=live_registry,
        provider_gateway=gateway,
        output_cross_validators={action.action_type: validator},
    )
    request = StructuredLlmActionRequest(
        tenant_id="tenant",
        region="default",
        product_id=product,
        frontend_id="web_mirror",
        scenario_session_id="session",
        job_id="job",
        workflow_id=workflow_id,
        workflow_version=workflow.version,
        step_id=step.step_id,
        action_run_id="action",
        action_type=action.action_type,
        action_config_id=step.action_config_id,
        input_payload=mapped,
    )
    if role == "neutral_data":
        result = asyncio.run(executor.execute(request, session=None))
        assert result.structured_output == output
        assert result.provider_call.provider_policy_ref == generation_policy
    else:
        with pytest.raises(StructuredOutputValidationError) as exc:
            asyncio.run(executor.execute(request, session=None))
        assert exc.value.reason == "contextual_language_review_not_confirmed"
    generated, reviewed = gateway.requests
    assert generated.provider_policy_ref == generation_policy
    assert generated.call_purpose == "generation"
    assert reviewed.provider_policy_ref == "language_literal_review_v1"
    assert reviewed.call_purpose == CONTEXTUAL_REVIEW_PURPOSE
    assert generated.action_run_id == reviewed.action_run_id
    assert (
        reviewed.policy_override.retry_policy.hard_limits.max_physical_provider_calls_per_action
        == live_registry.provider_policies[
            generation_policy
        ].retry_policy.hard_limits.max_physical_provider_calls_per_action
        + 1
    )


def _mutate_review_manifest(config_root, mutation):
    if mutation in {"missing_prompt", "wrong_prompt_schema"}:
        manifest_path = config_root / "products" / "kernel_demo" / "prompts.yaml"
        manifest = yaml.safe_load(manifest_path.read_text())
        prompt = next(
            p
            for p in manifest["prompts"]
            if p["prompt_ref"] == "kernel_demo.language_literal_review.v1"
        )
        if mutation == "missing_prompt":
            manifest["prompts"].remove(prompt)
        else:
            prompt["output_schema_ref"] = "kernel.schemas.issue_detection_output_v1"
        manifest_path.write_text(yaml.safe_dump(manifest))
    elif mutation == "missing_schema":
        manifest_path = config_root / "schemas.yaml"
        manifest = yaml.safe_load(manifest_path.read_text())
        manifest["schemas"] = [
            s
            for s in manifest["schemas"]
            if s["schema_ref"] != "kernel.schemas.language_literal_review_output_v1"
        ]
        manifest_path.write_text(yaml.safe_dump(manifest))
    elif mutation == "bad_opt_in":
        # Verify the loader rejects a non-Boolean flag, not just a missing policy.
        manifest_path = config_root / "products" / "kernel_demo" / "action_configs.yaml"
        manifest = yaml.safe_load(manifest_path.read_text())
        manifest["action_configs"][0].setdefault("metadata", {})["contextual_language_review"] = (
            "true"
        )
        manifest_path.write_text(yaml.safe_dump(manifest))


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_ref",
        "unknown_ref",
        "wrong_provider",
        "fallback",
        "transport_retry",
        "hidden_retry",
        "validation_retry",
        "insufficient_budget",
        "missing_prompt",
        "wrong_prompt_schema",
        "missing_schema",
        "bad_opt_in",
    ],
)
def test_live_profile_fails_before_execution_for_incomplete_review_dependency(
    tmp_path, monkeypatch, mutation
):
    config_root = tmp_path / "configs" / "kernel"
    shutil.copytree(KERNEL, config_root)
    monkeypatch.setattr(validate_configs, "ROOT", tmp_path)
    path = config_root / "provider_policies.yaml"
    payload = yaml.safe_load(path.read_text())
    policies = {policy["provider_policy_ref"]: policy for policy in payload["provider_policies"]}
    generation = policies["sol_text_generation_v1"]
    reviewer = policies["language_literal_review_v1"]
    if mutation == "missing_ref":
        del generation["metadata"]["contextual_review_policy_ref"]
    elif mutation == "unknown_ref":
        generation["metadata"]["contextual_review_policy_ref"] = "not_configured"
    elif mutation == "wrong_provider":
        generation["metadata"]["contextual_review_policy_ref"] = "language_literal_review_fake_v1"
    elif mutation == "fallback":
        reviewer["fallback_policy"] = "default_text_generation_v1"
    elif mutation == "transport_retry":
        reviewer["retry_policy"]["transport"]["max_attempts"] = 2
    elif mutation == "hidden_retry":
        reviewer["retry_policy"]["transport"]["litellm_num_retries_per_attempt"] = 1
    elif mutation == "validation_retry":
        reviewer["retry_policy"]["validation"]["max_attempts"] = 2
    elif mutation == "insufficient_budget":
        reviewer["retry_policy"]["hard_limits"]["max_physical_provider_calls_per_action"] = 4
    else:
        _mutate_review_manifest(config_root, mutation)
    path.write_text(yaml.safe_dump(payload))
    with pytest.raises(RegistryLoadError) as exc:
        validate_configs.build_deployment_profile(tmp_path / "profile", PRODUCTS, set())
    if mutation == "hidden_retry":
        assert any(
            error.ref_type == "litellm_num_retries_per_attempt"
            and error.config_id == "language_literal_review_v1"
            for error in exc.value.errors
        ), str(exc.value)
    expected_reason = {
        "missing_ref": "missing contextual review policy",
        "unknown_ref": "missing contextual review policy",
        "wrong_provider": "incompatible contextual review provider",
        "fallback": "contextual review requires one call",
        "transport_retry": "contextual review requires one call",
        "hidden_retry": "missing contextual review policy",
        "validation_retry": "contextual review requires one call",
        "insufficient_budget": "insufficient contextual review call budget",
        "missing_prompt": "missing or incompatible review prompt",
        "wrong_prompt_schema": "missing or incompatible review prompt",
        "missing_schema": "missing contextual review schema",
        "bad_opt_in": "contextual_language_review must be a boolean",
    }[mutation]
    assert any(
        error.ref_type == "contextual_language_review" and expected_reason in error.message
        for error in exc.value.errors
    ), str(exc.value)
    assert not (tmp_path / "profile").exists()
