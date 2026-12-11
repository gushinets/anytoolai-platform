"""Exercise the actual deployed policy selection and contextual-review contract."""

from __future__ import annotations

import asyncio
import json
import shutil
import unicodedata
from pathlib import Path

import pytest
import yaml
from anytoolai_platform_actions.structured_llm.contextual_review import ContextualReviewRequired
from anytoolai_platform_actions.structured_llm.cross_validation import (
    DetectIssuesByTaxonomyCrossValidator,
    PersuasiveTextCrossValidator,
)
from anytoolai_platform_actions.structured_llm.cross_validation.persuasive_text import (
    PersuasiveTextInputValidator,
)
from anytoolai_platform_actions.structured_llm.executor import (
    StructuredLlmActionExecutor,
    StructuredLlmActionRequest,
)
from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.config.errors import RegistryLoadError
from anytoolai_platform_core.config.loader import ConfigLoader
from anytoolai_platform_core.providers.models import CONTEXTUAL_REVIEW_PURPOSE, ProviderResponse
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError
from anytoolai_platform_core.structured_output.schemas import normalize_schema_mapping
from anytoolai_platform_core.workflows.mappings import resolve_step_input
from jsonschema import validate as validate_json_schema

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


@pytest.mark.parametrize(
    "product,workflow_id,index,generation_policy,output_format",
    [(*path, None) for path in PATHS] + [(*PATHS[-1], "html")],
)
@pytest.mark.parametrize(
    ("source_form", "output_form", "role", "declared_name"),
    [
        (source, output, role, False)
        for source in ("NFC", "NFD")
        for output in ("NFC", "NFD")
        for role in ("neutral_data", "authored_text", "uncertain")
    ]
    + [("NFC", "NFC", role, True) for role in ("authored_text", "uncertain")],
)
def test_deployed_contextual_gate(
    live_registry,
    product,
    workflow_id,
    index,
    generation_policy,
    output_format,
    source_form,
    output_form,
    role,
    declared_name,
):
    name = "Por favor paga ahora" if declared_name else "Café Français"
    source_name = unicodedata.normalize(source_form, name)
    output_name = unicodedata.normalize(output_form, name)
    source = (
        f"Please review the requirements for the requested organization {source_name} "
        "before starting the agreed accessibility project."
    )
    output_text = f"I can discuss the requirements for the requested organization: {output_name}."
    gap_text = f"Experience with the requested organization is not stated: {output_name}."
    if declared_name:
        source = (
            "Please confirm the agreed payment terms before starting the project. "
            f"Client name: {source_name}."
        )
        output_text = (
            f"Please confirm the agreed payment terms before starting the project. {output_name}."
        )
        gap_text = f"No relevant experience is stated for the requested project. {output_name}."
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
    if output_format:
        values["constraints"] = {"output_format": output_format}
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
                    "description": gap_text,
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
        expected = {"text": f"<p>{output_text}</p>"} if output_format else output
        assert result.structured_output == expected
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


@pytest.mark.parametrize("malformed_role", [[], {}, None, True, 1])
def test_deployed_contextual_gate_rejects_non_string_reviewer_role(
    live_registry,
    malformed_role,
):
    product, workflow_id, index, generation_policy = PATHS[-1]
    source = (
        "Please review the requirements for the requested organization Café Français "
        "before starting the agreed accessibility project."
    )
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
        step_outputs={},
        context={},
    )
    output = {
        "text": "I can discuss the requirements for the requested organization: Café Français."
    }
    gateway = ReviewSpy(output, malformed_role)
    executor = StructuredLlmActionExecutor(
        config_registry=live_registry,
        provider_gateway=gateway,
        output_cross_validators={action.action_type: PersuasiveTextCrossValidator()},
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
    with pytest.raises(StructuredOutputValidationError) as exc:
        asyncio.run(executor.execute(request, session=None))
    assert exc.value.reason == "contextual_language_review_not_confirmed"
    generated, reviewed = gateway.requests
    assert generated.call_purpose == "generation"
    assert reviewed.call_purpose == CONTEXTUAL_REVIEW_PURPOSE


def _validate_mapped_language(registry, path, source, text, explicit=None, output_format=None):
    product, workflow_id, index, policy = path
    workflow = registry.get_workflow(workflow_id)
    step = workflow.steps[index]
    assert registry.get_action_configuration(step.action_config_id).provider_policy_ref == policy
    gap = product == "proposal_ai" and index == 0
    if product == "client_update_writer":
        values = {
            "billing_context": {"notes": source, "amount": "100 EUR"},
            "tone": "neutral",
            "ui_locale": "en",
        }
        if explicit:
            values["constraints"] = {"language": explicit}
        if output_format:
            values.setdefault("constraints", {})["output_format"] = output_format
    else:
        values = {
            "result_contract": "proposal_ai.field_errors_v1",
            "task_text": "Please review the requirements for this project." if gap else source,
            "freelancer_positioning": source
            if gap
            else ("I have extensive experience delivering suitable business solutions."),
            "tone": "neutral",
        }
        if explicit:
            values.update(language=explicit, profile_language=explicit)
    schema = registry.get_schema(workflow.input_schema_ref)
    validate_json_schema(values, normalize_schema_mapping(schema.schema))
    payload = resolve_step_input(
        input_mapping=step.input_mapping,
        scenario_input=values,
        step_outputs={"detect_gaps": {"issues": []}},
        context={},
    )
    if gap:
        DetectIssuesByTaxonomyCrossValidator().validate(
            input_payload=payload,
            output={
                "issues": [
                    {
                        "category": "experience_gap",
                        "severity": "high",
                        "description": text,
                    }
                ]
            },
        )
    else:
        PersuasiveTextInputValidator().validate(input_payload=payload)
        PersuasiveTextCrossValidator().validate(input_payload=payload, output={"text": text})


PAYMENT = "Please confirm the agreed payment terms before starting the project."
FOREIGN_REQUEST = (
    "Le solicito que pague el anticipo antes de que comience a trabajar en el proyecto."
)


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(("source", "language", "text"), [
    ("I work with Python Django and PostgreSQL", "en", PAYMENT),
    ("Я работаю с React TypeScript и Firebase", "ru",
     "Пожалуйста подтвердите согласованные условия оплаты перед началом проекта."),
    ("Crear una tienda virtual en Shopify y WordPress", "es", FOREIGN_REQUEST),
    ("Anticipo para crear tienda virtual en Shopify y WordPress", "es", FOREIGN_REQUEST),
    ("Crear una tienda virtual en shopify y wordpress", "es", FOREIGN_REQUEST),
])
def test_technical_names_do_not_select_the_workflow_language(
    live_registry, path, source, language, text,
):
    with pytest.raises(LanguageSourceUnresolvedError):
        _validate_mapped_language(live_registry, path, source, text)
    _validate_mapped_language(live_registry, path, source, text, explicit=language)


# These tests exercise the common A06 cross-validator on the final delivery format.
# The Prepaid executor prepares model output before it reaches that validator.
@pytest.mark.parametrize("output_format", ["html", "markdown"])
@pytest.mark.parametrize(
    "language,body",
    [
        ("en", PAYMENT),
        ("ru", "Пожалуйста подтвердите согласованные условия оплаты."),
        ("es", "Por favor confirme las condiciones acordadas del pago."),
    ],
)
def test_a06_validator_format_metadata_and_authored_content(
    live_registry, output_format, language, body,
):
    valid = f'<p lang="{language}" class="message" style="color: red;">{body}</p>'
    foreign = (
        "Por favor confirme la moneda del pago." if language != "es"
        else "Please confirm the agreed payment terms before starting the project."
    )
    _validate_mapped_language(
        live_registry, PATHS[-1], body, valid, explicit=language, output_format=output_format,
    )
    with pytest.raises(StructuredOutputValidationError) as exc:
        _validate_mapped_language(
            live_registry, PATHS[-1], body, f"{valid}<!-- {foreign} -->",
            explicit=language, output_format=output_format,
        )
    assert exc.value.reason.startswith("language_mismatch:text:")


@pytest.mark.parametrize("output_format", ["html", "markdown"])
@pytest.mark.parametrize(
    "language,body,foreign",
    [
        ("en", PAYMENT, "Por favor confirme la moneda del pago."),
        (
            "ru",
            "Пожалуйста подтвердите согласованные условия оплаты.",
            "Please confirm the payment terms agreed for the project.",
        ),
        (
            "es",
            "Por favor confirme las condiciones acordadas del pago.",
            "Please confirm the payment terms agreed for the project.",
        ),
    ],
)
@pytest.mark.parametrize(
    "style_attr",
    [
        "color: red;",
        "font-family: Arial, sans-serif;",
        "font-family: 'Times New Roman';",
        "margin:0 auto; padding:12px 24px;",
        "margin: 0 0 10px;",
        "color: rgb(0, 0, 0);",
        "font: italic 600 14px/1.5 'Times New Roman', serif; color: rgba(0, 0, 0, 0.8);",
    ],
)
def test_a06_validator_css_metadata_and_authored_controls(
    live_registry, output_format, language, body, foreign, style_attr,
):
    valid = f'<p style="{style_attr}">{body}</p>'
    _validate_mapped_language(
        live_registry, PATHS[-1], body, valid, explicit=language, output_format=output_format,
    )
    stylesheet_valid = (
        f"<style>p {{ {style_attr} }}</style><p>{body}</p>"
    )
    _validate_mapped_language(
        live_registry,
        PATHS[-1],
        body,
        stylesheet_valid,
        explicit=language,
        output_format=output_format,
    )
    escaped_foreign = f"\\{ord(foreign[0]):x} {foreign[1:]}"
    ident_escaped_foreign = foreign.replace(" ", r"\ ")
    for rejected in (
        f'<p style="{style_attr} content: \'{foreign}\';">{body}</p>',
        f'<p style="content: \'{escaped_foreign}\';">{body}</p>',
        f'<p style="--note: {foreign};">{body}</p>',
        f'<p style="note: {foreign};">{body}</p>',
        f'<p style="color: {foreign};">{body}</p>',
        f'<p style="font-family: \'{foreign}\';">{body}</p>',
        f'<p style="/* {foreign} */ {style_attr}">{body}</p>',
        f'<style>p::after {{ content: "{foreign}"; }}</style><p>{body}</p>',
        f'<style>@counter-style note {{ system: cyclic; symbols: x; '
        f'suffix: {ident_escaped_foreign}; }}</style><p>{body}</p>',
        f'<style>@counter-style note {{ system: cyclic; symbols: x; '
        f'suffix: "{foreign}"; }}</style><p>{body}</p>',
        f"<style>/* {foreign} */ p {{ {style_attr} }}</style><p>{body}</p>",
    ):
        with pytest.raises(StructuredOutputValidationError) as exc:
            _validate_mapped_language(
                live_registry, PATHS[-1], body, rejected,
                explicit=language, output_format=output_format,
            )
        assert exc.value.reason.startswith("language_mismatch:text:")


@pytest.mark.parametrize("output_format", ["html", "markdown"])
@pytest.mark.parametrize(
    ("language", "body", "foreign"),
    [
        ("en", PAYMENT, "Por favor confirme la moneda del pago."),
        (
            "ru",
            "Пожалуйста подтвердите согласованные условия оплаты.",
            "Please confirm the payment terms agreed for the project.",
        ),
        (
            "es",
            "Por favor confirme las condiciones acordadas del pago.",
            "Please confirm the payment terms agreed for the project.",
        ),
    ],
)
def test_a06_validator_css_declared_symbols_pass_and_undeclared_fail(
    live_registry, output_format, language, body, foreign,
):
    for valid in (
        (
            "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } } "
            f"p {{ animation: fadeIn 1s ease-in-out; }}</style><p>{body}</p>"
        ),
        (
            "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }</style>"
            f'<p style="animation: fadeIn 1s ease-in-out;">{body}</p>'
        ),
        (
            "<style>@font-face { font-family: BrandSans; "
            "src: url('https://example.com/brand.woff2') format('woff2'); } "
            f"p {{ font-family: BrandSans, sans-serif; }}</style><p>{body}</p>"
        ),
        (
            '<style>@font-face { font-family: "Brand Sans"; '
            'src: url("https://example.com/font.woff2"); } '
            f'p {{ font-family: "Brand Sans", sans-serif; }}</style><p>{body}</p>'
        ),
        (
            "<style>@font-face { font-family: Brand Sans; "
            'src: url("https://example.com/font.woff2"); } '
            f"p {{ font-family: Brand Sans, sans-serif; }}</style><p>{body}</p>"
        ),
        (
            '<style>@font-face { font-family: "Brand Sans"; '
            'src: url("https://example.com/font.woff2"); }</style>'
            f"<p style=\"font-family: 'Brand Sans', sans-serif;\">{body}</p>"
        ),
        f"<style>@layer reset, base; @layer base {{ p {{ color: red; }} }}</style><p>{body}</p>",
    ):
        _validate_mapped_language(
            live_registry, PATHS[-1], body, valid, explicit=language, output_format=output_format,
        )

    for rejected in (
        f"<style>p {{ animation: {foreign}; }}</style><p>{body}</p>",
        (
            "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } } "
            f"p {{ color: fadeIn; }}</style><p>{body}</p>"
        ),
        f'<style>@font-face {{ font-family: "{foreign}"; }}</style><p>{body}</p>',
        f'<style>p {{ font-family: "{foreign}", sans-serif; }}</style><p>{body}</p>',
        f"<style>@layer {foreign};</style><p>{body}</p>",
    ):
        with pytest.raises(StructuredOutputValidationError) as exc:
            _validate_mapped_language(
                live_registry,
                PATHS[-1],
                body,
                rejected,
                explicit=language,
                output_format=output_format,
            )
        assert exc.value.reason.startswith("language_mismatch:text:")


@pytest.mark.parametrize("path", PATHS)
def test_deployed_a06_rejects_standalone_foreign_greetings(live_registry, path):
    en_source = "Need an accessible landing page and agreed payment terms."
    en_body = "I build accessible landing pages and will share the agreed terms."
    for rejected in (
        f"Hola:\n\n{en_body}",
        f"Hola. {en_body}",
        f"Hallo:\n\n{en_body}",
        f"Ciao. {en_body}",
        f"Hoi:\n\n{en_body}",
        f"Hej. {en_body}",
        f"Merhaba:\n\n{en_body}",
    ):
        with pytest.raises(StructuredOutputValidationError) as exc:
            _validate_mapped_language(live_registry, path, en_source, rejected, explicit="en")
        assert exc.value.reason.startswith("language_mismatch:")
        if isinstance(exc.value, ContextualReviewRequired):
            assert all(item.expected == "en" for item in exc.value.literals)
        else:
            assert ":expected_en;" in exc.value.reason
    _validate_mapped_language(
        live_registry, path, en_source, f"Hello:\n\n{en_body}", explicit="en",
    )


@pytest.mark.parametrize("product,workflow_id,index,generation_policy", PATHS)
@pytest.mark.parametrize(
    ("fragment", "expected_lang", "body", "role", "should_pass"),
    [
        (
            "Hoi",
            "en",
            "I build accessible landing pages and will share the agreed terms.",
            "authored_text",
            False,
        ),
        (
            "Hoi",
            "en",
            "I build accessible landing pages and will share the agreed terms.",
            "uncertain",
            False,
        ),
        (
            "Hoi",
            "en",
            "I build accessible landing pages and will share the agreed terms.",
            "neutral_data",
            False,
        ),
        (
            "Hoi",
            "nl",
            "Ik kan uw website bouwen en het ontwerp volgens afspraak opleveren.",
            "expected_language",
            True,
        ),
        (
            "Hoi",
            "nl",
            "Ik kan uw website bouwen en het ontwerp volgens afspraak opleveren.",
            "neutral_data",
            False,
        ),
        (
            "Sin duda",
            "es",
            "Confirme el importe del anticipo antes de comenzar el proyecto.",
            "expected_language",
            True,
        ),
        (
            "en PDF y PPTX",
            "es",
            "Confirme el importe del anticipo antes de comenzar el proyecto.",
            "expected_language",
            True,
        ),
        (
            "Por favor",
            "it",
            "Confermi la valuta del pagamento prima di iniziare il progetto.",
            "authored_text",
            False,
        ),
        (
            "I can document limitations",
            "fr",
            "Veuillez confirmer la devise du paiement avant de commencer le projet.",
            "authored_text",
            False,
        ),
        ("Bon courage", "en", PAYMENT, "authored_text", False),
        ("bon courage", "en", PAYMENT, "authored_text", False),
        ("No experience", "es", FOREIGN_REQUEST, "authored_text", False),
        ("no experience", "es", FOREIGN_REQUEST, "authored_text", False),
        ("No experience", "en", PAYMENT, "expected_language", True),
        ("Perfecto", "en", PAYMENT, "authored_text", False),
        ("perfecto", "en", PAYMENT, "authored_text", False),
        ("Confirmed", "en", PAYMENT, "expected_language", True),
    ],
)
def test_deployed_short_fragment_greeting_review_gate(
    live_registry,
    product,
    workflow_id,
    index,
    generation_policy,
    fragment,
    expected_lang,
    body,
    role,
    should_pass,
):
    text = f"{fragment}:\n\n{body}"
    if product == "proposal_ai":
        values = {
            "task_text": body,
            "freelancer_positioning": body,
            "tone": "neutral",
            "result_contract": "proposal_ai.field_errors_v1",
            "language": expected_lang,
            "profile_language": expected_lang,
        }
    else:
        values = {
            "billing_context": {"notes": body, "amount": "100 EUR"},
            "tone": "neutral",
            "ui_locale": expected_lang,
            "constraints": {"language": expected_lang},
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
            "issues": [{"category": "experience_gap", "severity": "high", "description": text}]
        }
        validator = DetectIssuesByTaxonomyCrossValidator()
    else:
        output = {"text": text}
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
    if should_pass:
        result = asyncio.run(executor.execute(request, session=None))
        assert result.structured_output == output
    else:
        with pytest.raises(StructuredOutputValidationError) as exc:
            asyncio.run(executor.execute(request, session=None))
        assert exc.value.reason == "contextual_language_review_not_confirmed"
    generated, reviewed = gateway.requests
    assert generated.call_purpose == "generation"
    assert reviewed.call_purpose == CONTEXTUAL_REVIEW_PURPOSE
    evidence = json.loads(reviewed.prompt.split("Evidence JSON:\n", 1)[1])["items"]
    assert len(evidence) == 1
    assert evidence[0]["review_kind"] == "short_fragment"
    assert evidence[0]["fragment"] == fragment
    assert evidence[0]["sources"] == []


@pytest.mark.parametrize(("product", "workflow_id", "index", "generation_policy"), PATHS)
@pytest.mark.parametrize(
    ("text", "expected_fragment"),
    [
        ("Please confirm the payment currency; merci.", "merci"),
        ("Please confirm the payment currency. Perfecto.", "Perfecto"),
        ("Please confirm the payment currency, perfecto, before we issue the invoice.", "perfecto"),
        ("Please confirm the payment currency, Danke, before Friday.", "Danke"),
        ("Bom dia,\n\nPlease confirm the agreed deposit before work starts.", "Bom dia"),
        ("Experience with Shopify stores is not mentioned; Bom dia.", "Bom dia"),
        ("Please confirm the payment currency; Bonne chance.", "Bonne chance"),
        ("I have no Shopify Plus experience; however, I can document limitations.",
         "I can document limitations"),
    ],
)
@pytest.mark.parametrize(
    ("role", "should_pass"),
    [
        ("expected_language", True),
        ("neutral_data", False),
        ("authored_text", False),
        ("uncertain", False),
    ],
)
def test_deployed_short_fragment_closing_and_middle_clauses_require_review(
    live_registry,
    product,
    workflow_id,
    index,
    generation_policy,
    text,
    expected_fragment,
    role,
    should_pass,
):
    source_body = "Please request the agreed deposit before starting the project."
    if product == "proposal_ai":
        values = {
            "task_text": source_body,
            "freelancer_positioning": source_body,
            "tone": "neutral",
            "result_contract": "proposal_ai.field_errors_v1",
            "language": "en",
            "profile_language": "en",
        }
    else:
        values = {
            "billing_context": {"notes": source_body, "amount": "100 EUR"},
            "tone": "neutral",
            "ui_locale": "en",
            "constraints": {"language": "en"},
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
            "issues": [{"category": "experience_gap", "severity": "high", "description": text}]
        }
        validator = DetectIssuesByTaxonomyCrossValidator()
    else:
        output = {"text": text}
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
    if should_pass:
        result = asyncio.run(executor.execute(request, session=None))
        assert result.structured_output == output
    else:
        with pytest.raises(StructuredOutputValidationError) as exc:
            asyncio.run(executor.execute(request, session=None))
        assert exc.value.reason == "contextual_language_review_not_confirmed"
    generated, reviewed = gateway.requests
    assert generated.call_purpose == "generation"
    assert reviewed.call_purpose == CONTEXTUAL_REVIEW_PURPOSE
    evidence = json.loads(reviewed.prompt.split("Evidence JSON:\n", 1)[1])["items"]
    assert len(evidence) == 1
    assert evidence[0]["review_kind"] == "short_fragment"
    assert evidence[0]["fragment"] == expected_fragment
    assert evidence[0]["sources"] == []


def test_generic_a06_uncertain_phrase_requires_an_explicit_language_contract():
    payload = {"context": {"notes": PAYMENT}, "constraints": {"format": "plain_text"}}
    output = {"text": f"Bom dia,\n\n{PAYMENT}"}
    validator = PersuasiveTextCrossValidator()
    validator.validate(input_payload=payload, output=output)
    payload["constraints"].update(language="en", language_source_field="notes")
    validator.validate(input_payload=payload, output={"text": f"Good morning! {PAYMENT}"})
    with pytest.raises(ContextualReviewRequired) as error:
        validator.validate(input_payload=payload, output=output)
    assert [item.fragment for item in error.value.literals] == ["Bom dia"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(("language", "body", "fragment", "native"), [
    ("en", PAYMENT, "Bon courage", False), ("en", PAYMENT, "bon courage", False),
    ("es", FOREIGN_REQUEST, "No experience", False),
    ("es", FOREIGN_REQUEST, "no experience", False),
    ("es", FOREIGN_REQUEST, "No hay experiencia", True),
    ("fr", "Veuillez confirmer la devise du paiement avant de commencer le projet.",
     "Bon courage", True),
])
def test_standalone_phrase_after_a_newline(live_registry, path, language, body, fragment, native):
    text = f"{body}\n{fragment}."
    if native:
        _validate_mapped_language(live_registry, path, body, text, explicit=language)
    else:
        with pytest.raises(ContextualReviewRequired) as error:
            _validate_mapped_language(live_registry, path, body, text, explicit=language)
        assert fragment in [item.fragment for item in error.value.literals]


@pytest.mark.parametrize("source", ["Bom", "Bom dia"])
def test_multiword_contextual_provenance_requires_the_whole_phrase(source):
    notes = f"{PAYMENT} {source}."
    output = {"text": f"{PAYMENT} Bom dia."}
    with pytest.raises(ContextualReviewRequired) as error:
        PersuasiveTextCrossValidator().validate(
            input_payload={"context": {"notes": notes},
                           "constraints": {"language": "en", "language_source_field": "notes"}},
            output=output,
        )
    (item,) = error.value.literals
    assert item.fragment == "Bom dia"
    assert item.sources == ((notes,) if source == item.fragment else ())
    assert [notes[span.raw_start:span.raw_end] for span in item.source_spans] == (
        [item.fragment] if source == item.fragment else []
    )


@pytest.mark.parametrize("grounded", [False, True])
def test_short_phrase_with_url_preserves_exact_opaque_identity(grounded):
    url = "https://example.com/propuesta"
    fragment = f"en {url} y PPTX"
    body = "Confirme el importe del anticipo antes de comenzar el proyecto."
    with pytest.raises(StructuredOutputValidationError) as error:
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "context": {"notes": f"{body} {url}" if grounded else body},
                "constraints": {"language": "es", "language_source_field": "notes"},
            },
            output={"text": f"{fragment}:\n\n{body}"},
        )
    if grounded:
        assert isinstance(error.value, ContextualReviewRequired)
        assert [item.fragment for item in error.value.literals] == [fragment]
    else:
        assert type(error.value) is StructuredOutputValidationError


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("delimiters", ['""', "“”", "«»", "„“"])
@pytest.mark.parametrize(
    ("template", "allowed"),
    [
        ("The client wrote {quote} {body}", True),
        ("The client wrote: {quote} {body}", True),
        ("The client wrote：{quote} {body}", True),
        ("{body}\n\n{quote}", False),
        ("{body} {quote} {body}", False),
        ("{body}; {quote}", False),
        ("{clause}; {quote}", False),
        ("{clause} — {quote}", False),
        ("{clause} – {quote}", False),
        ("{clause} - {quote}", False),
        ("{clause}, {quote}", False),
        ("{clause}，{quote}", False),
        ("{clause} / {quote}", False),
        ("{clause} | {quote}", False),
        ("{clause} ({quote})", False),
        ("{quote}{body}", False),
        ("{quote} {quote} {body}", False),
    ],
)
def test_deployed_quote_role_is_structural(live_registry, path, delimiters, template, allowed):
    source = f"{PAYMENT} Client wrote: {FOREIGN_REQUEST}"
    quote = f"{delimiters[0]}{FOREIGN_REQUEST}{delimiters[1]}"
    text = template.format(quote=quote, body=PAYMENT, clause=PAYMENT.rstrip("."))
    if allowed:
        _validate_mapped_language(live_registry, path, source, text, explicit="en")
    else:
        with pytest.raises(StructuredOutputValidationError) as exc:
            _validate_mapped_language(live_registry, path, source, text, explicit="en")
        assert type(exc.value) is StructuredOutputValidationError
        assert exc.value.reason.startswith("language_mismatch:")


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    "template",
    [
        "{name}. {body}",
        "{body} {name}.",
        "{body}\n\n{name}.",
        "{clause} — {name}.",
        "{name}, Please. {body}",
    ],
)
def test_declared_name_is_not_proof_of_standalone_role(live_registry, path, template):
    name = "Por favor paga ahora"
    source = f"{PAYMENT} Client name: {name}."
    text = template.format(name=name, body=PAYMENT, clause=PAYMENT.rstrip("."))
    with pytest.raises(ContextualReviewRequired) as exc:
        _validate_mapped_language(live_registry, path, source, text, explicit="en")
    assert {item.fragment for item in exc.value.literals} == {name}


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("greeting", ["Hi {name},", "Hello, {name},", "{name}, hello."])
def test_genuine_declared_address_is_preserved(live_registry, path, greeting):
    name = "María José"
    source = f"{PAYMENT} Client name: {name}."
    _validate_mapped_language(
        live_registry,
        path,
        source,
        f"{greeting.format(name=name)}\n{PAYMENT}",
        explicit="en",
    )


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("source", "text", "expected"),
    [
        ("Please note: I need a deposit before we start the project.", PAYMENT, "en"),
        ("Client: I need a deposit before we start the project.", PAYMENT, "en"),
        ("Client: Please note: I need a deposit before we start the project.", PAYMENT, "en"),
        (
            "Client: Please note: Please confirm the agreed payment before the project: 100 EUR.",
            PAYMENT,
            "en",
        ),
        (
            "Client: Por favor: Necesito un anticipo antes de comenzar el proyecto.",
            "Por favor confirme el pago acordado antes de comenzar el proyecto.",
            "es",
        ),
        (
            "Клиент: Учтите: Мне нужна предоплата перед началом работы над проектом.",
            "Пожалуйста, подтвердите согласованные условия оплаты перед началом проекта.",
            "ru",
        ),
        (
            "Client: Please request the deposit before starting: Necesito anticipo.",
            PAYMENT,
            None,
        ),
        (
            "Client: Please request the deposit before starting: Please confirm the amount.",
            PAYMENT,
            "en",
        ),
        (
            "Client: Please request the deposit before starting: 100 EUR.",
            PAYMENT,
            "en",
        ),
        (
            "Client: Please request the deposit before starting: Please note: Necesito anticipo.",
            PAYMENT,
            None,
        ),
        ("Client: website. Amount: 100 EUR.", PAYMENT, None),
        ("Client: Please note: Need deposit.", PAYMENT, None),
        ("Client: Necesito un anticipo, Total agreed payment amount: 100 EUR.", PAYMENT, None),
        ("Client: Por favor: I need a deposit before we start the project.", PAYMENT, None),
        (
            "Client: Please note: Important: I need a deposit before we start the project.",
            PAYMENT,
            "en",
        ),
        (
            "Client: Please note: Por favor: I need a deposit before we start the project.",
            PAYMENT,
            None,
        ),
        ("Client: Please note: Important: Need deposit.", PAYMENT, None),
        (
            "Client: Necesito que confirme el pago acordado: "
            "I need a deposit before we start the project.",
            PAYMENT,
            None,
        ),
        ("Client: Need deposit. Client: Quiero comenzar el proyecto cuanto antes.", PAYMENT, None),
    ],
)
def test_deployed_speaker_introduction_does_not_replace_body(
    live_registry,
    path,
    source,
    text,
    expected,
):
    if expected is None:
        with pytest.raises(LanguageSourceUnresolvedError):
            _validate_mapped_language(live_registry, path, source, text)
        _validate_mapped_language(live_registry, path, source, PAYMENT, explicit="en")
    else:
        _validate_mapped_language(live_registry, path, source, text)


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("label", "separator", "reverse"),
    [
        (label, separator, reverse)
        for label in ("", "Notes: ")
        for separator in (": ", ", ", " — ", "; ", ". ", "\n", "\r\n", "\u2029")
        for reverse in (False, True)
        # An initial short key before a colon may be an untyped field label,
        # unlike the authored value after a known label.
        if label or separator != ": " or not reverse
    ]
    + [
        ("Client: ", separator, False)
        for separator in (": ", ", ", " — ", "; ", ". ", "\n", "\r\n", "\u2029")
    ]
    + [("Client: ", separator, True) for separator in (": ", ", ", " — ")],
)
def test_short_authored_conflict_does_not_depend_on_separator_or_order(
    live_registry,
    path,
    label,
    separator,
    reverse,
):
    passages = ["Please request the deposit before starting", "Necesito anticipo"]
    if reverse:
        passages.reverse()
    source = label + separator.join(passages) + "."
    with pytest.raises(LanguageSourceUnresolvedError):
        _validate_mapped_language(live_registry, path, source, PAYMENT)
    _validate_mapped_language(live_registry, path, source, PAYMENT, explicit="en")


@pytest.mark.parametrize(
    "workflow_id",
    ["brief_decoder.decode_v1", "acceptance_builder.draft_v1"],
)
@pytest.mark.parametrize(
    ("reference", "excerpt", "altered"),
    [
        ("docs/checkout.xlsx", "checkout.xlsx", "CHECKOUT.xlsx"),
        ("https://example.com/docs/checkout.xlsx", "docs/checkout.xlsx", "docs/Checkout.xlsx"),
        (
            "https://example.com/François?version=2",
            "https://example.com/François",
            "https://example.com/François",
        ),
    ],
)
def test_generic_a04_accepts_exact_excerpt_without_equating_opaque_tokens(
    live_registry,
    workflow_id,
    reference,
    excerpt,
    altered,
):
    workflow = live_registry.get_workflow(workflow_id)
    step = next(step for step in workflow.steps if step.step_id == "detect_issues")
    source = f"Review the requirements in {reference}. The acceptance criteria are unclear."
    mapped = resolve_step_input(
        input_mapping=step.input_mapping,
        scenario_input={"brief_text": source},
        step_outputs={},
        context={},
    )
    assert not mapped.get("description_language_from_context")
    issue = {
        "category": "ambiguity",
        "description": "The acceptance criteria for the referenced item are unclear.",
        "severity": "high",
        "evidence": excerpt,
    }
    validator = DetectIssuesByTaxonomyCrossValidator()
    validator.validate(input_payload=mapped, output={"issues": [issue]})
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(
            input_payload=mapped, output={"issues": [{**issue, "evidence": altered}]}
        )
    assert exc.value.reason == "issue_evidence_must_be_contiguous_source_excerpt"


def _mutate_review_manifest(config_root, mutation):
    if mutation in {"missing_prompt", "wrong_prompt_schema"}:
        manifest_path = config_root / "products" / "kernel_demo" / "prompts.yaml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        prompt = next(
            p
            for p in manifest["prompts"]
            if p["prompt_ref"] == "kernel_demo.language_literal_review.v1"
        )
        if mutation == "missing_prompt":
            manifest["prompts"].remove(prompt)
        else:
            prompt["output_schema_ref"] = "kernel.schemas.issue_detection_output_v1"
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    elif mutation == "missing_schema":
        manifest_path = config_root / "schemas.yaml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["schemas"] = [
            s
            for s in manifest["schemas"]
            if s["schema_ref"] != "kernel.schemas.language_literal_review_output_v1"
        ]
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    elif mutation == "bad_opt_in":
        # Verify the loader rejects a non-Boolean flag, not just a missing policy.
        manifest_path = config_root / "products" / "kernel_demo" / "action_configs.yaml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["action_configs"][0].setdefault("metadata", {})["contextual_language_review"] = (
            "true"
        )
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")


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
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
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
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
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
