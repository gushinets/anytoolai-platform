"""ProposalAI copy-ready guards through the whole A06 output validation (code review round 18).

Uses the real constraints the ProposalAI workflow passes to A06, so the kernel's plain-text markup
check and the product's forbidden_patterns are exercised together, in their real order.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from anytoolai_platform_actions.structured_llm.contextual_review import (
    ContextualReviewRequired,
    require_affirmative_review,
)
from anytoolai_platform_actions.structured_llm.cross_validation import (
    DetectIssuesByTaxonomyCrossValidator,
    PersuasiveTextCrossValidator,
)
from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError
from anytoolai_platform_core.workflows.mappings import resolve_step_input

WORKFLOWS = (
    Path(__file__).resolve().parents[1]
    / "packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite"
    / "products/proposal_ai/workflows.yaml"
)


def _proposal_constraints() -> dict:
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    mapping = next(step for step in steps if step["step_id"] == "compose_persuasive_text")[
        "input_mapping"
    ]
    constraints = {}
    for key, source in mapping.items():
        if key.startswith("constraints.") and source.startswith("literal:"):
            literal = source.removeprefix("literal:")
            constraints[key.removeprefix("constraints.")] = json.loads(literal)
    return constraints


# The brief states every number the texts below use, as a real run's context would.
BRIEF = {"task_text": "Latency under 50ms, uptime 99%, budget 500, timeline 2 weeks, x 10"}


def _validate(text: str) -> None:
    PersuasiveTextCrossValidator().validate(
        input_payload={"constraints": _proposal_constraints(), "context": BRIEF},
        output={"text": text},
    )


@pytest.mark.parametrize(
    "text",
    [
        "Hello <client_name>, I can help.",
        "Hello<client_name>world, I can help.",
        "Hello <Имя или фамилия>, I can help.",
        "Hello <client and/or company>, I can help.",
        # any template syntax, not only a bracketed name (code review round 19)
        "Hello <%=client_name%>, I can help.",
        "Hello <%first_name%>, I can help.",
        "Hello <@client_name>, I can help.",
        "Hello <$name>, I can help.",
        "Hello <#name>, I can help.",
        "Hello %FIRST_NAME%, I can help.",
        "Hello %client.name%, I can help.",
        "Hello %\u0418\u041c\u042f%, I can help.",
        # fail closed: brackets around words are rejected even in a comparison
        "I can implement the condition x<y && a>b.",
        "I can implement x<y and a> 10.",
    ],
)
def test_a_bracketed_word_never_reaches_a_copy_ready_proposal(text: str) -> None:
    with pytest.raises(StructuredOutputValidationError):
        _validate(text)


@pytest.mark.parametrize(
    "text",
    [
        "I keep latency <50ms and uptime >99% on every integration.",
        "Budget < 500 and timeline > 2 weeks works for me.",
        "I keep latency <=50ms and uptime >99%.",
        "Uptime stays at 99% while latency drops by 50%.",
        "I can start this week and deliver the integration with tests.",
    ],
)
def test_numeric_comparisons_and_plain_prose_pass(text: str) -> None:
    _validate(text)


def _validate_fee(profile: str, text: str) -> None:
    PersuasiveTextCrossValidator().validate(
        input_payload={
            "constraints": _proposal_constraints(),
            "context": {
                "task_text": "Please complete the requested project and confirm the requirements.",
                "freelancer_positioning": profile,
            },
        },
        output={"text": text},
    )


@pytest.mark.parametrize(
    ("profile", "fee"),
    [
        ("My fixed fee is 3 200,50 EUR", "50"),
        ("My fixed fee is 3 200,50 EUR", "200,50"),
        ("My fixed fee is 3 200,50 EUR", "3"),
        ("My fixed fee is 12 500.75 EUR", "75"),
        ("My fixed fee is 12 500.75 EUR", "500.75"),
        ("3 projects, 200 clients", "3 200"),
    ],
)
def test_a_space_grouped_fee_is_one_amount_never_its_parts(profile: str, fee: str) -> None:
    with pytest.raises(StructuredOutputValidationError):
        _validate_fee(profile, f"My fixed fee is {fee} EUR.")


def test_a_space_grouped_fee_may_be_restated() -> None:
    _validate_fee("My fixed fee is 3 200,50 EUR", "My fixed fee is 3200.50 EUR.")


@pytest.mark.parametrize(
    ("profile", "faithful", "invented"),
    [
        ("My fixed fee is CHF 1'500.", "My fixed fee is CHF 1500.", "My fixed fee is CHF 500."),
        ("My fixed fee is CHF 1'500.", "My fixed fee is CHF 1,500.", "My fixed fee is CHF 1."),
        ("My fixed fee is CHF 1’500.", "My fixed fee is CHF 1500.", "My fixed fee is CHF 500."),
        ("My fixed fee is CHF 1'500.50.", "My fixed fee is CHF 1500.50.", "My fixed fee is CHF 500.50."),
        ("I delivered +20% revenue growth.", "I delivered 20% revenue growth.", "I delivered -20% revenue growth."),
        ("My fixed fee is +200 EUR.", "My fixed fee is 200 EUR.", "My fixed fee is -200 EUR."),
        ("I processed .5M rows.", "I processed 500,000 rows.", "I processed 5,000,000 rows."),
    ],
)
def test_a_number_is_read_by_its_shape(profile: str, faithful: str, invented: str) -> None:
    _validate_fee(profile, faithful)
    with pytest.raises(StructuredOutputValidationError):
        _validate_fee(profile, invented)


def test_short_fee_statement_preserves_its_amount_through_language_review() -> None:
    with pytest.raises(ContextualReviewRequired) as review:
        _validate_fee("My rate is $1.234k.", "My rate is $1,234.")
    assert [item.fragment for item in review.value.literals] == ["My rate is $1,234"]
    require_affirmative_review('{"decisions":[{"id":0,"role":"expected_language"}]}',
                               review.value.literals)
    with pytest.raises(StructuredOutputValidationError) as invalid:
        _validate_fee("My rate is $1.234k.", "My rate is $1,234,000.")
    assert invalid.value.reason.startswith("text_has_numbers_absent_from_context:")


def test_a_scaled_fee_keeps_its_exact_fraction() -> None:
    _validate_fee("My fixed fee is $1.2345k", "My fixed fee is $1,234.50.")
    with pytest.raises(StructuredOutputValidationError):
        _validate_fee("My fixed fee is $1.2345k", "My fixed fee is $1,234.")


@pytest.mark.parametrize(
    ("profile", "faithful", "altered"),
    [
        ("I can complete a 2-to-3-week project", "in 2 to 3 weeks", "in 2 to 4 weeks"),
        ("We build 3-to-5-page websites", "websites of 3 to 5 pages", "websites of 3 to 6 pages"),
    ],
)
def test_a_digit_leading_hyphenated_range_keeps_its_upper_bound(
    profile: str, faithful: str, altered: str
) -> None:
    _validate_fee(profile, f"I can deliver {faithful}.")
    with pytest.raises(StructuredOutputValidationError):
        _validate_fee(profile, f"I can deliver {altered}.")


@pytest.mark.parametrize("hyphen", ["-", "‐", "‑"])
def test_a_typographic_hyphen_separates_a_count_from_a_hyphenated_unit(hyphen: str) -> None:
    profile = f"Wrote 3 500{hyphen}word posts last week"
    _validate_fee(profile, "I wrote 3 posts of 500 words each last week.")
    with pytest.raises(StructuredOutputValidationError):
        _validate_fee(profile, "I wrote 3,500 posts last week.")


@pytest.mark.parametrize("case_id", ["P02", "P04"])
def test_qa_english_cases_reject_spanish_output(case_id: str) -> None:
    fixture_root = Path(__file__).resolve().parent / "fixtures/proposal_ai_eval"
    cases = json.loads((fixture_root / "qa_cases.json").read_text(encoding="utf-8"))["orders"]
    frozen = json.loads(
        (fixture_root / "dev_771_language.json").read_text(encoding="utf-8")
    )["orders"]
    case = next(c for c in cases if c["id"] == case_id)
    recorded = next(c for c in frozen if c["id"] == case_id)
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    inputs = {k: case[k] for k in ("task_text", "freelancer_positioning", "tone") if k in case}
    if case_id == "P02":
        gap_input = resolve_step_input(
            input_mapping=steps[0]["input_mapping"],
            scenario_input=inputs,
            step_outputs={},
            context={},
        )
        # Historical description; the surrounding issue object is reconstructed.
        gap = {
            "category": "experience_gap",
            "severity": "high",
            "description": recorded["historical_wrong_gap_description"],
        }
        with pytest.raises(StructuredOutputValidationError) as exc:
            DetectIssuesByTaxonomyCrossValidator().validate(
                input_payload=gap_input, output={"issues": [gap]},
            )
        assert "language_mismatch:issues[0].description:expected_en" in exc.value.reason
    else:
        proposal_input = resolve_step_input(
            input_mapping=steps[1]["input_mapping"],
            scenario_input=inputs,
            step_outputs={"detect_gaps": {"issues": []}},
            context={},
        )
        with pytest.raises(StructuredOutputValidationError) as exc:
            PersuasiveTextCrossValidator().validate(
                input_payload=proposal_input,
                output={"text": recorded["historical_wrong_text"]},
            )
        assert "language_mismatch:text:expected_en" in exc.value.reason


def test_ambiguous_single_word_task_does_not_use_english_fallback() -> None:
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "constraints": _proposal_constraints(),
                "context": {"task_text": "website", "freelancer_positioning": "freelancer"},
            },
            output={"text": "I can help with your project and prepare the deliverables."},
        )
    assert "language_source_unresolved:task_text" in exc.value.reason


def test_mapped_proposal_and_gap_allow_weak_same_language_fragments() -> None:
    text = "I will document limitations, risks, and exclusions."
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    inputs = {
        "task_text": "Please document limitations of the Shopify Plus integration.",
        "freelancer_positioning": "I have no Shopify Plus experience but can document limitations.",
    }
    gap_input = resolve_step_input(
        input_mapping=steps[0]["input_mapping"], scenario_input=inputs,
        step_outputs={}, context={},
    )
    gap = {"category": "experience_gap", "severity": "high", "description": text}
    proposal_input = resolve_step_input(
        input_mapping=steps[1]["input_mapping"], scenario_input=inputs,
        step_outputs={"detect_gaps": {"issues": [gap]}}, context={},
    )
    for validator, payload, output in (
        (DetectIssuesByTaxonomyCrossValidator(), gap_input, {"issues": [gap]}),
        (PersuasiveTextCrossValidator(), proposal_input, {"text": text}),
    ):
        with pytest.raises(ContextualReviewRequired) as exc:
            validator.validate(input_payload=payload, output=output)
        items = exc.value.literals
        assert [item.fragment for item in items] == [
            "I will document limitations", "risks", "and exclusions",
        ]
        decisions = [{"id": index, "role": "expected_language"} for index in range(len(items))]
        require_affirmative_review(json.dumps({"decisions": decisions}), items)



@pytest.mark.parametrize("label", ["Name:", "Client name:"])
@pytest.mark.parametrize("greeting", ["Hello François,", "Hello, François,"])
def test_mapped_proposal_identity_exemption_requires_qualified_role(label: str, greeting: str) -> None:
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    inputs = {
        "task_text": f"{label} François. Please document the integration requirements for the client system.",
        "freelancer_positioning": "I document technical integration requirements.",
    }
    payload = resolve_step_input(
        input_mapping=steps[1]["input_mapping"], scenario_input=inputs,
        step_outputs={"detect_gaps": {"issues": []}}, context={},
    )
    validator = PersuasiveTextCrossValidator()
    named_text = greeting + "\n\nI can document the integration requirements."
    if label == "Name:":
        validator.validate(
            input_payload=payload, output={"text": "I can document the integration requirements."},
        )
        with pytest.raises(StructuredOutputValidationError):
            validator.validate(input_payload=payload, output={"text": named_text})
    else:
        validator.validate(input_payload=payload, output={"text": named_text})
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(
            input_payload=payload,
            output={"text": "Bonjour François,\n\nI can document the integration requirements."},
        )



def test_mapped_proposal_speaker_and_metadata_do_not_change_task_or_profile_language() -> None:
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    inputs = {
        "task_text": "Client: Necesito integrar el sistema con HubSpot para automatizar las consultas de los clientes. Budget: 100 EUR.",
        "freelancer_positioning": "Я разрабатываю сайты для малого бизнеса.",
    }
    gap_input = resolve_step_input(
        input_mapping=steps[0]["input_mapping"], scenario_input=inputs,
        step_outputs={}, context={},
    )
    gap = {
        "category": "experience_gap", "severity": "high",
        "description": "В профиле не указан опыт интеграции с HubSpot.",
    }
    DetectIssuesByTaxonomyCrossValidator().validate(
        input_payload=gap_input, output={"issues": [gap]},
    )
    payload = resolve_step_input(
        input_mapping=steps[1]["input_mapping"], scenario_input=inputs,
        step_outputs={"detect_gaps": {"issues": [gap]}}, context={},
    )
    validator = PersuasiveTextCrossValidator()
    validator.validate(
        input_payload=payload,
        output={"text": "Puedo revisar los requisitos y documentar las limitaciones de la integración."},
    )
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(
            input_payload=payload,
            output={"text": "I can review the requirements and document the integration limitations."},
        )
    assert "language_mismatch:text:expected_es" in exc.value.reason



def test_mapped_gap_does_not_publish_wrong_language_for_short_profile():
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    payload = resolve_step_input(
        input_mapping=steps[0]["input_mapping"],
        scenario_input={"task_text": "The project requires experience with HubSpot CRM.",
                        "freelancer_positioning": "I use browser devtools."},
        step_outputs={}, context={},
    )
    validator = DetectIssuesByTaxonomyCrossValidator()
    for description in ("No HubSpot experience is stated.", "HubSpot deneyimi belirtilmemiştir."):
        with pytest.raises(LanguageSourceUnresolvedError) as exc:
            validator.validate(input_payload=payload, output={"issues": [
                {"category": "experience_gap", "severity": "high", "description": description},
            ]})
        assert "language_source_unresolved:context" in exc.value.reason


@pytest.mark.parametrize(
    ("task", "profile", "language", "profile_language", "proposal", "gap_description",
     "wrong_proposal", "wrong_gap"),
    [
        (
            "I need a website.", "I am a freelancer.", "en", "en",
            "I can discuss the requirements for your website.",
            "Website development experience is not stated.",
            "Puedo ayudarte con el desarrollo de tu sitio web.",
            "Falta experiencia en desarrollo web.",
        ),
        (
            "Мне нужен новый логотип.", "Soy diseñador.", "ru", "es",
            "Давайте обсудим требования к вашему новому логотипу.",
            "No se indica experiencia en diseño de logotipos.",
            "I can discuss the requirements for your new logo.",
            "Logo design experience is not stated.",
        ),
        (
            "Escribe una receta de sopa.", "Я работаю дизайнером.", "es", "ru",
            "Podemos aclarar los requisitos de la receta antes de empezar.",
            "Не указано, есть ли опыт написания кулинарных рецептов.",
            "I can discuss your recipe requirements.",
            "Recipe writing experience is not stated.",
        ),
        (
            "Перенесите сайт на Shopify", "Designing stores for mobile", "ru", "en",
            "Я могу перенести ваш сайт на Shopify и сохранить его структуру.",
            "No Shopify integration experience is stated.",
            "Мога да прехвърля вашия сайт към Shopify и да запазя неговата структура.",
            "Der er ikke angivet erfaring med Shopify.",
        ),
        (
            "Crea sitio en Shopify", "Designing stores for mobile", "es", "en",
            "Puedo crear tu sitio en Shopify y adaptar el diseño a tus necesidades.",
            "No Shopify integration experience is stated.",
            "I can create your website on Shopify and adapt the design to your needs.",
            "Der er ikke angivet erfaring med Shopify.",
        ),
        (
            "Design store for mobile", "Designing stores for mobile", "en", "en",
            "I can design a mobile-friendly store for your project.",
            "Mobile store design experience is not stated.",
            "Jeg kan designe en mobilvenlig butik til dit projekt.",
            "Der er ikke angivet erfaring med mobildesign.",
        ),
    ],
)
def test_mapped_short_task_and_profile_have_independent_languages(
    task: str, profile: str, language: str, profile_language: str,
    proposal: str, gap_description: str,
    wrong_proposal: str, wrong_gap: str,
) -> None:
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    inputs = {"task_text": task, "freelancer_positioning": profile}
    issue = {"category": "experience_gap", "severity": "high"}
    valid_gaps = {"issues": [{**issue, "description": gap_description}]}
    wrong_gaps = {"issues": [{**issue, "description": wrong_gap}]}
    gap_validator = DetectIssuesByTaxonomyCrossValidator()
    validator = PersuasiveTextCrossValidator()
    gap_payload = resolve_step_input(input_mapping=steps[0]["input_mapping"],
                                     scenario_input=inputs, step_outputs={}, context={})
    proposal_payload = resolve_step_input(
        input_mapping=steps[1]["input_mapping"], scenario_input=inputs,
        step_outputs={"detect_gaps": {"issues": []}}, context={},
    )
    for output in (valid_gaps, wrong_gaps, {"issues": []}):
        with pytest.raises(LanguageSourceUnresolvedError) as exc:
            gap_validator.validate(input_payload=gap_payload, output=output)
        assert "language_source_unresolved:context" in exc.value.reason
    for text in (proposal, wrong_proposal):
        with pytest.raises(LanguageSourceUnresolvedError) as exc:
            validator.validate(input_payload=proposal_payload, output={"text": text})
        assert "language_source_unresolved:task_text" in exc.value.reason

    inputs = {**inputs, "language": language, "profile_language": profile_language}
    gap_payload = resolve_step_input(input_mapping=steps[0]["input_mapping"],
                                     scenario_input=inputs, step_outputs={}, context={})
    gap_validator.validate(input_payload=gap_payload, output=valid_gaps)
    with pytest.raises(StructuredOutputValidationError) as exc:
        gap_validator.validate(input_payload=gap_payload, output=wrong_gaps)
    assert "language_mismatch" in exc.value.reason
    proposal_payload = resolve_step_input(
        input_mapping=steps[1]["input_mapping"], scenario_input=inputs,
        step_outputs={"detect_gaps": valid_gaps}, context={},
    )
    validator.validate(input_payload=proposal_payload, output={"text": proposal})
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(input_payload=proposal_payload, output={"text": wrong_proposal})
    assert "language_mismatch" in exc.value.reason


@pytest.mark.parametrize("task,profile", [
    ("Tone: warm", "I am an experienced freelancer with relevant design experience."),
    ("Freelancer positioning: Diseño", "Diseño"),
])
def test_proposal_task_language_does_not_inherit_sibling_field_roles(task, profile):
    steps = yaml.safe_load(WORKFLOWS.read_text(encoding="utf-8"))["workflows"][0]["steps"]
    for tone in ("warm", "firm"):
        payload = resolve_step_input(
            input_mapping=steps[1]["input_mapping"], scenario_input={
                "task_text": task, "freelancer_positioning": profile, "tone": tone,
            }, step_outputs={"detect_gaps": {"issues": []}}, context={},
        )
        assert "language_source_metadata_fields" not in payload["constraints"]
        with pytest.raises(LanguageSourceUnresolvedError):
            PersuasiveTextCrossValidator().validate(
                input_payload=payload, output={"text": "I can discuss your project."},
            )
