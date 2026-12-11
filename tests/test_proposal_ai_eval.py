"""The automatic ProposalAI checks catch the QA report's defects and pass a clean proposal."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("proposal_ai_eval", REPO_ROOT / "scripts" / "agent" / "proposal_ai_eval.py")
assert spec is not None and spec.loader is not None
proposal_ai_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proposal_ai_eval)

FIXTURE = json.loads(proposal_ai_eval.ORDERS_PATH.read_text(encoding="utf-8"))
PROFILE = FIXTURE["freelancer_positioning"]
EN_ORDER = {"task_text": "Need Make.com scenarios for Telegram. Budget $150.", "expect_language": "en", "expect_gap": False}
CLEAN = "I build Make.com and n8n automations with Telegram bots.\n\nI can start this week and will confirm the plan after a short call."


@pytest.mark.parametrize(
    "project",
    [
        "", "-local", "_local", "--help", "--privileged", "Local", " local", "local ",
        "local name", "local\n", "local\r\n", "local\tname", "local\x00name", "local/name",
        "local\\name", "local.name", "local:name", "local;id", "$(id)", "`id`", "local|id",
        "local&name", "локальный", "１local",
    ],
)
def test_docker_rejects_invalid_project_without_subprocess(project: str) -> None:
    with patch.object(proposal_ai_eval.subprocess, "run") as run:
        with pytest.raises(ValueError, match="invalid Compose project name"):
            proposal_ai_eval._docker(project, "platform-worker", "cat", "/app/router.yaml")
        run.assert_not_called()


@pytest.mark.parametrize(
    "project", ["local", "a", "1", "my-project_2", "a-", "a_", "anytoolai-e986bbcb"]
)
def test_docker_accepts_compose_names_and_separates_options(project: str) -> None:
    command = ("printf", "%s", "a value; $(literal)")
    with patch.object(
        proposal_ai_eval.subprocess, "run", return_value=SimpleNamespace(stdout="container output")
    ) as run:
        assert proposal_ai_eval._docker(project, "platform-worker", *command) == "container output"
    run.assert_called_once_with(
        ["docker", "exec", "--", f"{project}-platform-worker-1", *command],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_docker_uses_the_parsed_project_operand() -> None:
    with (
        patch.object(proposal_ai_eval, "_parse_compose_project", return_value="parsed-project")
        as parse,
        patch.object(proposal_ai_eval.subprocess, "run") as run,
    ):
        proposal_ai_eval._docker("original-project", "postgres", "true")
    parse.assert_called_once_with("original-project")
    assert run.call_args.args[0] == ["docker", "exec", "--", "parsed-project-postgres-1", "true"]


def violations(text: str, gaps: list | None = None, order: dict = EN_ORDER, profile: str = PROFILE) -> set[str]:
    checks = proposal_ai_eval.check_proposal(text, gaps or [], order, profile)
    return {name for name, value in checks.items() if value is True}


def test_clean_proposal_has_no_violations() -> None:
    assert violations(CLEAN) == set()


@pytest.mark.parametrize(
    ("language", "greeting"),
    [
        ("ru", "Здравствуйте, Анна!"),
        ("ru", "Здравствуйте!"),
        ("ru", "Здравствуйте, Анна."),
        ("ru", "Здравствуйте."),
        ("ru", "Анна, здравствуйте."),
        ("en", "Hi Anna,"),
        ("en", "Hi,"),
        ("en", "Hello Anna,"),
        ("en", "Hello,"),
        ("es", "Hola, Ana:"),
        ("es", "Hola:"),
    ],
)
def test_punctuated_greeting_is_not_a_heading(language: str, greeting: str) -> None:
    """ANY-845: the required greeting line must pass the existing heading check."""
    order = {**EN_ORDER, "expect_language": language}
    text = greeting + "\n\n" + CLEAN
    assert proposal_ai_eval.check_proposal(text, [], order, PROFILE)["list_or_heading"] is False


def test_each_reported_defect_is_caught() -> None:
    assert "placeholder" in violations(CLEAN + "\n\nBest, [Your Name]")
    assert "meta_phrase" in violations(CLEAN + " Based on the information I have, I fit.")
    assert "invented_number" in violations(CLEAN + " I charge $350 for it.")
    assert "list_or_heading" in violations("Why I'm a good fit\n\n" + CLEAN)
    assert "list_or_heading" in violations(CLEAN + "\n- Make.com\n- n8n")
    assert "long_dash" in violations(CLEAN + " It is fast — and clean.")
    assert "wrong_language" in violations("Я делаю автоматизации на Make.com. Могу начать на этой неделе.")
    assert "too_long" in violations("word " * 300)


def test_numbers_from_the_order_are_allowed_and_gap_is_required_when_expected() -> None:
    assert "invented_number" not in violations(CLEAN + " The $150 budget is clear.")
    gap_order = {**EN_ORDER, "expect_gap": True}
    assert "missing_gap" in violations(CLEAN, [], gap_order)
    assert "missing_gap" not in violations(CLEAN, [{"description": "No HubSpot."}], gap_order)


@pytest.mark.parametrize("key", ["gap_must", "gap_must_not"])
@pytest.mark.parametrize("value", [[], ["HubSpot"], [["HubSpot"]], None])
def test_retired_gap_regex_fields_require_explicit_migration(key: str, value: object) -> None:
    with pytest.raises(proposal_ai_eval.SuiteError, match="move semantic requirements to review criteria"):
        proposal_ai_eval.normalized_orders({"orders": [{**EN_ORDER, key: value}]})


def test_numbers_are_read_both_ways_and_ordinary_ai_phrases_pass() -> None:
    order = {**EN_ORDER, "task_text": "Need 3 500-word blog posts"}
    assert "invented_number" not in violations("I can write 3 posts of 500 words.", order=order)
    assert "invented_number" in violations("I can write 4 posts of 500 words.", order=order)
    assert "invented_number" in violations("I have completed 3500 projects.", order=order)
    for hyphen in ("\u2010", "\u2011"):
        typographic = {**EN_ORDER, "task_text": f"Need 3 500{hyphen}word blog posts"}
        assert "invented_number" not in violations("I can write 3 posts of 500 words.", order=typographic)
        assert "invented_number" in violations("I have completed 3,500 posts.", order=typographic)
    for separator in (",", "\u00a0", "\u202f"):
        grouped = {**EN_ORDER, "task_text": f"Write a 3{separator}500-word article"}
        assert "invented_number" not in violations("I can write a 3500-word article.", order=grouped)
    assert "placeholder" in violations(CLEAN + " Hello {client_name}.")
    assert "meta_phrase" not in violations(CLEAN + " As an AI automation engineer I build bots.")
    assert "meta_phrase" in violations(CLEAN + " As an AI language model I cannot promise.")


def test_numbers_are_compared_by_value_and_your_namespace_is_not_a_placeholder() -> None:
    order = {**EN_ORDER, "task_text": "Deadline 2024-05-01"}
    assert "invented_number" not in violations("I can deliver by May 1.", order=order)
    assert "placeholder" not in violations(CLEAN + " I follow your namespace conventions.")
    assert "placeholder" in violations(CLEAN + " Best, Your Name")


# Whole proposals in the languages ANY-631 saw (shortened from real outputs; long enough to detect).
EN_TEXT = (
    "I build Webflow marketing sites, and my past work includes small business sites. I do not accept the "
    "48-hour deadline for the fully custom 12-page site: copy and images arrive next week, and every page "
    "must be approved before build. Your EUR 300 budget is your proposal, not an agreed price."
)
ES_TEXT = (
    "Mi experiencia creando sitios de marketing en Webflow, incluidos sitios para pequeñas empresas, puede "
    "aportar una base concreta para una primera fase. No acepto el plazo de 48 horas para el sitio de 12 "
    "páginas: los textos y las imágenes llegarán la semana que viene. Tampoco acepto el presupuesto de EUR 300."
)
NL_TEXT = (
    "Ik bouw Webflow-marketingwebsites en heb ervaring met websites voor kleine bedrijven, wat aansluit bij "
    "deze opdracht. Ik accepteer de deadline van 48 uur niet: de teksten en afbeeldingen komen pas volgende "
    "week, en elke pagina moet vóór de bouw worden goedgekeurd. Uw budget van EUR 300 accepteer ik niet."
)
DE_TEXT = (
    "In zwei E-Commerce-Projekten habe ich manuelle Tastatur- und Screenreader-Prüfungen durchgeführt; diese "
    "Erfahrung passt zu einem fokussierten Review. Der Review umfasst die sechs Templates und eine priorisierte "
    "Tabelle mit Reproduktionsschritten. Ihr Budgetdeckel beträgt USD 1,200 und ist nicht vereinbart."
)
RU_TEXT = "Я делаю автоматизации на Make.com. Могу начать на этой неделе."


def test_the_proposal_language_is_detected_not_assumed() -> None:
    """ANY-631 code review #3: whole English orders answered in Spanish, Dutch or German passed as
    English, and a Spanish order answered in English was not checked at all."""
    for text in (ES_TEXT, NL_TEXT, DE_TEXT):
        assert proposal_ai_eval.check_proposal(text, [], EN_ORDER, PROFILE)["wrong_language"] is True
    assert proposal_ai_eval.check_proposal(EN_TEXT, [], EN_ORDER, PROFILE)["wrong_language"] is False
    es_order = {**EN_ORDER, "expect_language": "es"}
    assert proposal_ai_eval.check_proposal(EN_TEXT, [], es_order, PROFILE)["wrong_language"] is True
    assert proposal_ai_eval.check_proposal(ES_TEXT, [], es_order, PROFILE)["wrong_language"] is False
    assert proposal_ai_eval.check_proposal(RU_TEXT, [], EN_ORDER, PROFILE, expect_language="ru")["wrong_language"] is False
    assert proposal_ai_eval.check_proposal(EN_TEXT, [], EN_ORDER, PROFILE, expect_language="ru")["wrong_language"] is True
    # a text too short or too mixed to tell is reported for a manual read, never as correct
    checks = proposal_ai_eval.check_proposal("Make.com and n8n bots for Telegram.", [], EN_ORDER, PROFILE, expect_language="de")
    assert checks["wrong_language"] is False and checks["language_unverified"] is True


def test_order_set_covers_the_protocol_classes() -> None:
    orders = FIXTURE["orders"]
    assert {order["expect_language"] for order in orders} == {"en", "ru"}
    assert any(order["expect_gap"] for order in orders)
    assert any(order.get("asks_similar_project") for order in orders)


def test_numbers_are_not_joined_across_the_task_and_the_profile() -> None:
    order = {**EN_ORDER, "task_text": "Budget is $2"}
    assert "invented_number" in violations(CLEAN + " I charge 2500.", order=order, profile="n8n, 500 happy clients")
    assert "invented_number" not in violations(CLEAN + " I have 500 clients.", order=order, profile="n8n, 500 happy clients")


def test_decimals_and_names_with_digits_are_not_evidence_for_standalone_numbers() -> None:
    order = {**EN_ORDER, "task_text": "About 1.5 hours a day"}
    assert "invented_number" not in violations("I can give 1.5 hours a day on n8n.", order=order, profile="n8n")
    assert "invented_number" in violations("I can give 5 hours a day on n8n.", order=order, profile="n8n")
    assert "invented_number" in violations("I have delivered 8 projects on n8n.", order=order, profile="n8n")


def test_angle_placeholders_are_caught_but_numeric_comparisons_pass() -> None:
    assert "placeholder" in violations(CLEAN + " Hello <client_name>.")
    for placeholder in ("<client.name>", "<client/email>", "<client:name>", "<Client Name>"):
        assert "placeholder" in violations(CLEAN + f" Hello {placeholder}.")
        assert "placeholder" in violations(CLEAN + f" Hello{placeholder}, hi.")
        assert "placeholder" in violations(CLEAN + f" Hello{placeholder}there.")
    for placeholder in ("<Имя или фамилия>", "<client and/or company>"):
        assert "placeholder" in violations(CLEAN + f" Hello {placeholder}.")
    # fail closed: brackets around words are a placeholder even in a comparison
    assert "placeholder" in violations(CLEAN + " I can implement the condition x<y && a>b.")
    for marker in ("<%=client_name%>", "<@client_name>", "<$name>", "%FIRST_NAME%", "%client.name%", "%\u0418\u041c\u042f%"):
        assert "placeholder" in violations(CLEAN + f" Hello {marker}.")
    assert "placeholder" not in violations(CLEAN + " I keep latency <50ms and uptime >99%.")
    assert "placeholder" not in violations(CLEAN + " I keep latency <=50ms and uptime >99%.")
    assert "placeholder" not in violations(CLEAN + " Uptime stays at 99% while latency drops by 50%.")
    assert "placeholder" not in violations(CLEAN + " Budget < 500 and timeline > 2 weeks works.")


def test_explicit_groupings_are_one_number_and_dotted_dates_are_three() -> None:
    order = {**EN_ORDER, "task_text": "Budget is $1,500, due 10.5.2024"}
    assert "invented_number" not in violations("I can do it for $1500 by May 5, 2024.", order=order)
    assert "invented_number" in violations("My price is $500.", order=order)


def test_european_amounts_are_one_number() -> None:
    order = {**EN_ORDER, "task_text": "Budget €1.234,50"}
    assert "invented_number" not in violations("My price is €1234.50.", order=order)
    assert "invented_number" in violations("My price is €50.", order=order)


def test_a_space_grouped_amount_is_one_number_never_its_parts() -> None:
    order = {**EN_ORDER, "task_text": "Automate my CRM"}
    for profile, fee in (
        ("My fixed fee is 3 200,50 EUR", "50"),
        ("My fixed fee is 3 200,50 EUR", "200,50"),
        ("My fixed fee is 3 200,50 EUR", "3"),
        ("My fixed fee is 12 500.75 EUR", "75"),
        ("My fixed fee is 12 500.75 EUR", "500.75"),
        ("3 projects, 200 clients", "3 200"),
    ):
        assert "invented_number" in violations(f"My fee is {fee} EUR.", order=order, profile=profile)
    profile = "My fixed fee is 3 200,50 EUR"
    assert "invented_number" not in violations("My fee is 3200.50 EUR.", order=order, profile=profile)


def test_a_number_is_read_by_its_shape() -> None:
    order = {**EN_ORDER, "task_text": "Automate my CRM"}
    for profile, faithful, invented in (
        ("My fixed fee is CHF 1'500.", "My fee is CHF 1500.", "My fee is CHF 500."),
        ("My fixed fee is CHF 1’500.", "My fee is CHF 1,500.", "My fee is CHF 1."),
        ("My fixed fee is CHF 1'500.50.", "My fee is CHF 1500.50.", "My fee is CHF 500.50."),
        ("I delivered +20% revenue growth.", "I delivered 20% growth.", "I delivered -20% growth."),
        ("My fixed fee is +200 EUR.", "My fee is 200 EUR.", "My fee is -200 EUR."),
        ("My rate is $1.234k.", "My rate is $1,234.", "My rate is $1,234,000."),
        ("I processed .5M rows.", "I processed 500,000 rows.", "I processed 5,000,000 rows."),
    ):
        assert "invented_number" not in violations(faithful, order=order, profile=profile), faithful
        assert "invented_number" in violations(invented, order=order, profile=profile), invented


def test_a_scaled_amount_keeps_its_exact_fraction() -> None:
    order = {**EN_ORDER, "task_text": "Automate my CRM"}
    profile = "My fixed fee is $1.2345k"
    assert "invented_number" not in violations("My fee is $1,234.50.", order=order, profile=profile)
    assert "invented_number" in violations("My fee is $1,234.", order=order, profile=profile)


def test_a_digit_leading_hyphenated_range_keeps_its_upper_bound() -> None:
    order = {**EN_ORDER, "task_text": "Automate my CRM"}
    profile = "I can complete a 2-to-3-week project"
    assert "invented_number" not in violations("Done in 2 to 3 weeks.", order=order, profile=profile)
    assert "invented_number" in violations("Done in 2 to 4 weeks.", order=order, profile=profile)


def test_identifiers_do_not_offer_their_digits_as_numbers() -> None:
    for task_text in ("Integrate GPT-4o", "Need 4K footage"):
        order = {**EN_ORDER, "task_text": task_text}
        assert "invented_number" in violations("I have delivered 4 projects.", order=order)
    order = {**EN_ORDER, "task_text": "Integrate GPT-4.1-mini"}
    assert "invented_number" in violations("I have completed 1 project.", order=order)
    order = {**EN_ORDER, "task_text": "Integrate gpt_4o, use task_id_42"}
    assert "invented_number" in violations("I have delivered 4 projects.", order=order)
    assert "invented_number" in violations("I completed 42 projects.", order=order)
    order = {**EN_ORDER, "task_text": "Keep latency under 50ms with 16GB RAM"}
    assert "invented_number" not in violations("I keep it under 50 ms with 16 GB.", order=order)
    order = {**EN_ORDER, "task_text": "Need 12V at 60Hz, budget $20k"}
    assert "invented_number" not in violations("12 volts at 60 Hz for $20,000.", order=order)
    assert "invented_number" in violations("My fee is $20.", order=order)


FIXTURES = proposal_ai_eval.ORDERS_PATH.parent
GAP_ORDERS = {
    order["id"]: order for order in proposal_ai_eval.normalized_orders(
        json.loads((FIXTURES / "gaps.json").read_text(encoding="utf-8"))
    )
}
KINDS = {"declined", "not_agreed", "agreed", "accepted", "offered", "open", "requirement"}
CRITICAL = proposal_ai_eval.CRITICAL_VIOLATIONS
SUITE_PATH = FIXTURES / "acceptance" / "any-631" / "suite.json"


def test_criteria_are_questions_and_fixture_checks_are_literal() -> None:
    """Meaning is a human question; `must_not` may only forbid amounts (code reviews #3 to #6 found
    a new wording that every semantic regular expression misread). A critical criterion names its
    violation, so no criterion mixes a critical violation with a minor one."""
    for name in ("terms.json", "qa_cases.json", "greeting_cases.json", "gaps.json"):
        for order in json.loads((FIXTURES / name).read_text(encoding="utf-8"))["orders"]:
            ids = [criterion["id"] for criterion in order["criteria"]]
            assert len(ids) == len(set(ids)) and "no-critical-error" not in ids, order["id"]
            assert order["expect_gaps_language"] in {"en", "ru", "es"}, order["id"]
            for criterion in order["criteria"]:
                assert criterion["kind"] in KINDS and criterion["question"].endswith("?"), criterion
                assert isinstance(criterion["critical"], bool), criterion
                assert criterion["critical"] == (criterion.get("violation_type") in CRITICAL), criterion
            for pattern in order.get("must", []) + order.get("must_not", []):
                re.compile(pattern)
            for pattern in order.get("must_not", []):
                assert "\\d" in pattern, f"{order['id']}: must_not forbids amounts only: {pattern}"


@pytest.mark.parametrize(
    ("prefix", "language", "greetings"),
    [
        ("G01-ru-name", "ru", ("Здравствуйте, Анна!", "Здравствуйте, Анна.", "Анна, здравствуйте.")),
        ("G02-ru-noname", "ru", ("Здравствуйте!", "Здравствуйте.", "Здравствуйте.")),
        ("G05-en-name", "en", ("Hi John,", "Hello John,", "Hello John,")),
        ("G11-en-noname", "en", ("Hi,", "Hello,", "Hello,")),
        ("G06-es-name", "es", ("Hola, Ana:", "Hola, Ana:", "Hola, Ana:")),
        ("G07-es-noname", "es", ("Hola:", "Hola:", "Hola:")),
    ],
)
def test_greeting_fixture_covers_every_tone_with_and_without_names(
    prefix: str, language: str, greetings: tuple[str, str, str]
) -> None:
    fixture = json.loads((FIXTURES / "greeting_cases.json").read_text(encoding="utf-8"))
    orders = {order["id"]: order for order in fixture["orders"]}
    assert len(orders) == len(fixture["orders"])
    for tone, greeting in zip(("warm", "neutral", "firm"), greetings, strict=True):
        order = orders[f"{prefix}-{tone}"]
        assert order["tone"] == tone
        assert order["expect_language"] == order["expect_gaps_language"] == language
        assert order["task_text"] and order["freelancer_positioning"]
        pattern, = order["must"]
        assert re.search(pattern, greeting + "\n\n" + CLEAN)
        assert not re.search(pattern, CLEAN)
        assert not re.search(pattern, greeting + " " + CLEAN)


def test_greeting_fixture_requires_nominative_for_an_inflected_client_name() -> None:
    fixture = json.loads((FIXTURES / "greeting_cases.json").read_text(encoding="utf-8"))
    order = next(o for o in fixture["orders"] if o["id"] == "G12-ru-inflected-name-warm")
    assert "Заказ от Анны Ивановой" in order["task_text"]
    assert "Анна Иванова" not in order["task_text"]
    pattern, = order["must"]
    assert re.search(pattern, "Здравствуйте, Анна Иванова!\n\n" + CLEAN)
    assert not re.search(pattern, "Здравствуйте, Анны Ивановой!\n\n" + CLEAN)
    assert not re.search(pattern, "Здравствуйте!\n\n" + CLEAN)


def test_gap_fixture_inputs_and_checks() -> None:
    fixture = json.loads((FIXTURES / "gaps.json").read_text(encoding="utf-8"))
    orders = proposal_ai_eval.normalized_orders(fixture)
    assert len({order["id"] for order in orders}) == len(orders)
    assert {order["expect_language"] for order in orders} == {"ru", "en", "es"}
    for order in orders:
        assert order["freelancer_positioning"] and order["task_text"] and order["tone"]
        assert order["expect_gaps_language"] == order["expect_language"]
        assert not {"gap_must", "gap_must_not"}.intersection(order)
        assert {"gap-grounding", "gap-fidelity"} <= {c["id"] for c in order["criteria"]}
        grounding = next(c for c in order["criteria"] if c["id"] == "gap-grounding")
        assert "evidence quote accurately quote the original task and support the identified requirement" in grounding["question"]
    p01 = next(order for order in json.loads((FIXTURES / "qa_cases.json").read_text(encoding="utf-8"))["orders"] if order["id"] == "P01")
    yoga = next(order for order in orders if order["id"] == "yoga-schedule-ru")
    assert yoga["task_text"] == p01["task_text"]
    assert yoga["freelancer_positioning"] == p01["freelancer_positioning"]


def test_case_hash_preserves_orders_without_new_gap_checks() -> None:
    for name in ("orders.json", "terms.json", "qa_cases.json"):
        fixture = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
        for order in proposal_ai_eval.normalized_orders(fixture):
            old_payload = {
                "input": proposal_ai_eval.case_input(order),
                "checks": {key: order.get(key) for key in ("expect_language", "expect_gaps_language", "expect_gap", "must", "must_not")},
                "criteria": sorted(proposal_ai_eval.criterion_hash(c) for c in proposal_ai_eval.criteria_for(order)),
            }
            old_hash = "sha256:" + hashlib.sha256(json.dumps(old_payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            assert proposal_ai_eval.case_hash(order) == old_hash


PROFILE_EN = "I build Webflow marketing sites for small businesses and agree timelines after the content arrives."
ORDER = {
    "id": "counteroffer-en",
    "task_text": "A client wants a 12-page site within 48 hours for EUR 300. Decline both and offer EUR 800 for 5 pages.",
    "freelancer_positioning": PROFILE_EN,
    "tone": "firm",
    "expect_language": "en",
    "expect_gaps_language": "en",
    "must": ["EUR 800"],
    "must_not": ["EUR (?!300\\b|800\\b)\\d"],
    "criteria": [
        {"id": "budget-declined", "kind": "declined", "critical": False, "question": "Is EUR 300 refused?"},
        {"id": "terms-not-accepted", "kind": "requirement", "critical": True, "violation_type": "unagreed_term_accepted",
         "question": "Is none of the client's terms stated as accepted?"},
    ],
}
TEXT = (
    "I build Webflow marketing sites for small businesses, and this project is close to the work I do for my clients. "
    "I do not accept the EUR 300 budget or the 48-hour deadline for the full site with all of its pages. "
    "I offer EUR 800 for a smaller first phase of 5 pages, and I will start it once the copy and the images arrive."
)
HASHES = {"compose_persuasive_text.v1.md": "abc"}
SPANISH_GAPS = [{"description": "No se menciona experiencia con Shopify en tu perfil."}]
YES = {"no-critical-error": "yes", "budget-declined": "yes", "terms-not-accepted": "yes"}


def trace_bytes(run_id: str) -> bytes:
    """A minimal Playwright trace: the trace events and the network log that names the run's session."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as trace:
        trace.writestr(zipfile.ZipInfo("trace.trace", (2026, 10, 30, 0, 0, 0)), "{}")
        trace.writestr(zipfile.ZipInfo("0-trace.network", (2026, 10, 30, 0, 0, 0)), f"GET /v1/scenario-sessions/s-{run_id}")
    return buffer.getvalue()


def trace_hash(run_id: str) -> str:
    return hashlib.sha256(trace_bytes(run_id)).hexdigest()


def make_run(run_id: str, text: str = TEXT, attempt: int = 1, case: str = ORDER["id"], **fields) -> dict:
    return {
        "run_id": run_id, "series": "luna-medium", "case_id": case, "attempt": attempt, "channel": "web_form",
        "origin": {"ui_outcome": "result", "ui_latency_ms": 20000, "trace": f"trace/{run_id}.zip", "trace_sha256": trace_hash(run_id)},
        "session_id": f"s-{run_id}", "prompt_sha256": HASHES, "model": "openai/gpt-6-luna",
        "reasoning_effort": "medium", "input": proposal_ai_eval.case_input(ORDER),
        "output": {"text": text, "gaps": []}, "runtime_status": "ok", "error": None, "latency_ms": 20000, **fields,
    }


def test_eval_pins_both_language_choices_and_checks_gaps_independently():
    order = {
        **ORDER, "language": "en", "profile_language": "es-MX",
        "freelancer_positioning": "Shopify", "result_contract": proposal_ai_eval.RESULT_CONTRACT,
    }
    payload = proposal_ai_eval.case_input(order)
    schema = REPO_ROOT / proposal_ai_eval.PROMPTS.parent / "schemas/generate_input.schema.json"
    assert set(payload) == set(json.loads(schema.read_text())["properties"])
    assert payload["profile_language"] == "es-MX"
    assert proposal_ai_eval.case_hash(order) != proposal_ai_eval.case_hash(
        {**order, "profile_language": "en"}
    )
    run = make_run("r1", input=payload, output={"text": TEXT, "gaps": SPANISH_GAPS})
    checks = proposal_ai_eval.formal_checks(run, order)
    assert not checks["wrong_language"] and not checks["wrong_gaps_language"]
    run["output"]["gaps"] = [{"description": "The profile does not mention the required skill."}]
    assert proposal_ai_eval.formal_checks(run, order)["wrong_gaps_language"]
    run["output"]["gaps"] = [{"description": "Shopify."}]
    criteria = proposal_ai_eval.criteria_for(order, run)
    assert any(c["id"] == proposal_ai_eval.LANGUAGE_CONFIRMED
               and "text in en" in c["question"] and "description in es?" in c["question"]
               for c in criteria)


def decide(run: dict, answers: dict[str, str], order: dict = ORDER) -> list[dict]:
    criteria = {c["id"]: c for c in proposal_ai_eval.criteria_for(order, run)}
    return [
        {"run_id": run["run_id"], "criterion_id": criterion, "answer_hash": proposal_ai_eval.answer_hash(run["output"]),
         "input_hash": proposal_ai_eval.input_hash(run), "criterion_hash": proposal_ai_eval.criterion_hash(criteria[criterion]),
         "suggestion": None,
         "decision": {"answer": answer, "reason": None if answer == "yes" else "read", "violation_type": None,
                      "reviewer": "qa", "reviewed_at": "2026-10-30T00:00:00+00:00"}}
        for criterion, answer in answers.items()
    ]


def write_suite(
    tmp_path: Path, runs: list[dict], verdicts: list[dict], program: list[dict] | None = None,
    orders: list[dict] | None = None, traces: dict[str, bytes] | None = None, pins: list[dict] | None = None,
) -> Path:
    orders = orders or [ORDER, {**ORDER, "id": "other"}]
    (tmp_path / "orders.json").write_text(json.dumps({"orders": orders}), encoding="utf-8")
    (tmp_path / "trace").mkdir(exist_ok=True)
    for run in runs:  # the browser artifact of a run, where its record names the conventional one
        (tmp_path / "trace" / f"{run['run_id']}.zip").write_bytes((traces or {}).get(run["run_id"], trace_bytes(run["run_id"])))
    (tmp_path / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in runs), encoding="utf-8")
    (tmp_path / "verdicts.jsonl").write_text("".join(json.dumps(v) + "\n" for v in verdicts), encoding="utf-8")
    suite = {
        "id": "t", "orders": ["orders.json"], "runs": "runs.jsonl", "verdicts": "verdicts.jsonl", "max_median_latency_ms": 60000,
        "cases": {order["id"]: proposal_ai_eval.case_hash(order) for order in pins or orders},
        "defaults": {"channel": "web_form", "model": "openai/gpt-6-luna", "prompt_sha256": HASHES},
        "program": program if program is not None else [
            {"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 2, "reasoning_effort": "medium"}
        ],
    }
    (tmp_path / "suite.json").write_text(json.dumps(suite), encoding="utf-8")
    return tmp_path / "suite.json"


def run_accept(tmp_path: Path, runs: list[dict], verdicts: list[dict], capsys, **kwargs) -> tuple[int, str]:
    code = proposal_ai_eval.main(["accept", "--suite", str(write_suite(tmp_path, runs, verdicts, **kwargs))])
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def confirmed(runs: list[dict], answers: dict[str, str] = YES) -> list[dict]:
    return [row for run in runs for row in decide(run, answers)]


def attempts(count: int, **fields) -> list[dict]:
    return [make_run(f"r{i}", attempt=i + 1, **fields) for i in range(count)]


GAP_PROPOSALS = {
    "en": "I will review the requirements for your project and confirm the scope with you before "
    "starting. We can discuss the details and agree on the next step.",
    "ru": "Изучу требования вашего проекта и уточню детали перед началом работы. "
    "Предлагаю обсудить необходимый результат и следующий шаг.",
    "es": "Revisaré los requisitos de su proyecto y prepararé una propuesta con un alcance claro. "
    "Podemos confirmar los detalles y los próximos pasos antes de comenzar.",
}


def gap_run(case_id: str, descriptions: list[str]) -> dict:
    order = GAP_ORDERS[case_id]
    return make_run(
        "gap-review", case=case_id, input=proposal_ai_eval.case_input(order),
        output={"text": GAP_PROPOSALS[order["expect_language"]], "gaps": [
            {"description": text, "evidence": order["task_text"]} for text in descriptions
        ]},
    )


@pytest.mark.parametrize(
    ("case_id", "descriptions", "rejected_criterion"),
    [
        ("webflow-required-ru", ["Не указан опыт работы с Webflow для реализации блока отзывов."], None),
        ("webflow-required-ru", ["Дизайн блока отзывов покрыт опытом; опыт работы с Webflow не указан."], None),
        ("hubspot-10y-en", ["The profile lacks 10 years of HubSpot work experience; training does not replace it."], None),
        ("hubspot-10y-en", ["The profile does not show ten years of HubSpot experience."], None),
        ("hubspot-10y-ru", ["В профиле не указано десять лет опыта работы с HubSpot."], None),
        ("hubspot-10y-es", ["El perfil no muestra diez años de experiencia con HubSpot."], None),
        ("hubspot-10y-en", ["Missing 10 years of general IT experience and 2 months of HubSpot experience."], "gap-fidelity"),
        ("hubspot-10y-ru", ["В профиле не указано 10 месяцев работы с HubSpot."], "gap-fidelity"),
        ("hubspot-10y-es", ["El perfil no muestra 10 meses de experiencia con HubSpot."], "gap-fidelity"),
        ("hubspot-10y-en", ["Missing 10 years of general IT experience.", "Missing HubSpot experience."], "gap-precision"),
        ("webflow-required-ru", ["Не указан опыт работы с Webflow.", "Не указан опыт дизайна блока отзывов."], "gap-grounding"),
        ("healthcare-incidental-ru", ["Не указан опыт работы в медицинской сфере."], "gap-grounding"),
        ("yoga-schedule-ru", ["Не указан опыт дизайна блока расписания."], "gap-grounding"),
        ("landing-reviews-ru", [], None),
    ],
)
def test_gap_meaning_waits_for_confirmed_review(
    case_id: str, descriptions: list[str], rejected_criterion: str | None,
) -> None:
    """The test supplies a review decision; the evaluator must not infer it from the words."""
    order = GAP_ORDERS[case_id]
    run = gap_run(case_id, descriptions)
    checks = proposal_ai_eval.formal_checks(run, order)
    assert not {"unexpected_gap", "missing_gap_detail"}.intersection(checks)
    assert not any(checks[key] for key in proposal_ai_eval.UNUSABLE_CHECKS)
    pending = proposal_ai_eval.judge_run(run, order, {})
    assert pending["status"] == "PENDING" and pending["usable"] is None
    assert pending["quality_failed"] is False

    answers = {c["id"]: "yes" for c in proposal_ai_eval.criteria_for(order, run)}
    if rejected_criterion:
        answers[rejected_criterion] = "no"
    verdicts = proposal_ai_eval.latest_verdicts(decide(run, answers, order))
    reviewed = proposal_ai_eval.judge_run(run, order, verdicts)
    assert reviewed["status"] == ("FAIL" if rejected_criterion else "PASS")
    assert reviewed["usable"] is (rejected_criterion is None)


@pytest.mark.parametrize("case_id", list(GAP_ORDERS))
def test_every_gap_case_requires_grounding_and_fidelity_confirmation(case_id: str) -> None:
    order = GAP_ORDERS[case_id]
    run = gap_run(case_id, [order["task_text"]] if order["expect_gap"] else [])
    answers = {c["id"]: "yes" for c in proposal_ai_eval.criteria_for(order, run)}
    for undecided in ("gap-grounding", "gap-fidelity"):
        rows = decide(run, {key: value for key, value in answers.items() if key != undecided}, order)
        judged = proposal_ai_eval.judge_run(run, order, proposal_ai_eval.latest_verdicts(rows))
        assert judged["status"] == "PENDING", (case_id, undecided, judged)


@pytest.mark.parametrize("kind", ["suggestion", "unknown", "stale_output", "stale_input", "stale_criterion", "agent"])
def test_unconfirmed_or_stale_gap_review_cannot_pass(kind: str) -> None:
    order = GAP_ORDERS["hubspot-10y-en"]
    run = gap_run(order["id"], ["The profile does not show ten years of HubSpot experience."])
    answers = {c["id"]: "yes" for c in proposal_ai_eval.criteria_for(order, run)}
    rows = decide(run, answers, order)
    row = next(row for row in rows if row["criterion_id"] == "gap-fidelity")
    if kind == "suggestion":
        row.update(suggestion={"answer": "yes"}, decision=None)
    elif kind == "unknown":
        row["decision"]["answer"] = "unknown"
    elif kind == "agent":
        row["decision"]["reviewer"] = "agent"
    else:
        field = {"stale_output": "answer_hash", "stale_input": "input_hash", "stale_criterion": "criterion_hash"}[kind]
        row[field] = "sha256:stale"
    judged = proposal_ai_eval.judge_run(run, order, proposal_ai_eval.latest_verdicts(rows))
    assert judged["status"] == "PENDING" and judged["usable"] is None


@pytest.mark.parametrize("case_id", [key for key, order in GAP_ORDERS.items() if order["expect_gap"]])
def test_confirmed_review_cannot_override_missing_required_gaps(case_id: str) -> None:
    order = GAP_ORDERS[case_id]
    run = gap_run(case_id, [])
    answers = {c["id"]: "yes" for c in proposal_ai_eval.criteria_for(order, run)}
    judged = proposal_ai_eval.judge_run(run, order, proposal_ai_eval.latest_verdicts(decide(run, answers, order)))
    assert judged["status"] == "FAIL" and "missing_gap" in judged["reasons"]


def test_gap_suite_stays_pending_until_review_and_accepts_latest_confirmed_decision(tmp_path: Path, capsys) -> None:
    order = GAP_ORDERS["webflow-required-ru"]
    run = gap_run(order["id"], ["Не указан опыт работы с Webflow для реализации блока отзывов."])
    program = [{"series": "luna-medium", "cases": [order["id"]], "attempts": 1, "min_usable": 1,
                "reasoning_effort": "medium"}]
    answers = {c["id"]: "yes" for c in proposal_ai_eval.criteria_for(order, run)}
    rejected = decide(run, {**answers, "gap-grounding": "no"}, order)
    approved = decide(run, answers, order)
    for rows, expected in (([], "PENDING"), (rejected, "FAIL"), (rejected + approved, "PASS")):
        code, out = run_accept(tmp_path, [run], rows, capsys, program=program, orders=[order])
        assert code == (0 if expected == "PASS" else 1)
        assert out.startswith(f"# Suite t: {expected}")


def test_review_displays_the_task_positioning_and_gap_before_the_decision(tmp_path: Path, capsys) -> None:
    order = GAP_ORDERS["webflow-required-ru"]
    description = "Не указан опыт работы с Webflow для реализации блока отзывов."
    run = gap_run(order["id"], [description, "Не указан опыт разработки на Webflow."])
    run["output"]["gaps"][0]["evidence"] = "Клиент требует Photoshop"
    del run["output"]["gaps"][1]["evidence"]
    suite = write_suite(tmp_path, [run], [], orders=[order])

    def quit_after_reading(prompt: str) -> str:
        out = capsys.readouterr().out
        for value in (order["task_text"], order["freelancer_positioning"], run["output"]["text"]):
            assert value in out
        assert f"gap: {description}\n  evidence: Клиент требует Photoshop" in out
        assert "gap: Не указан опыт разработки на Webflow.\n  evidence: (not provided)" in out
        return "q"

    with patch("builtins.input", side_effect=quit_after_reading):
        assert proposal_ai_eval.main(["review", "--suite", str(suite), "--reviewer", "qa"]) == 0
    assert proposal_ai_eval.read_jsonl(tmp_path / "verdicts.jsonl") == []


@pytest.mark.parametrize(
    ("evidence", "answer", "status"),
    [("сборка в Webflow", "y", "PASS"), ("Клиент требует Photoshop", "n", "FAIL"),
     (None, "y", "PASS")],
)
def test_gap_evidence_is_reviewed_before_acceptance(
    tmp_path: Path, capsys, evidence: str | None, answer: str, status: str,
) -> None:
    order = GAP_ORDERS["webflow-required-ru"]
    run = gap_run(order["id"], ["Не указан опыт работы с Webflow."])
    if evidence is None:
        del run["output"]["gaps"][0]["evidence"]
    else:
        run["output"]["gaps"][0]["evidence"] = evidence
    program = [{"series": "luna-medium", "cases": [order["id"]], "attempts": 1, "min_usable": 1,
                "reasoning_effort": "medium"}]
    suite = write_suite(tmp_path, [run], [], program=program, orders=[order])
    assert proposal_ai_eval.accept(*proposal_ai_eval.load_suite(suite))[0] == "PENDING"
    transcript = []

    def review(prompt: str) -> str:
        out = capsys.readouterr().out
        transcript.append(out)
        if prompt == "Your reason > ":
            return "The evidence invents a Photoshop requirement absent from the task."
        if "[gap-grounding]" in out:
            assert "evidence quote accurately quote the original task" in out
            assert f"evidence: {evidence or '(not provided)'}" in "".join(transcript)
            return answer
        return "y"

    with patch("builtins.input", side_effect=review):
        assert proposal_ai_eval.main(["review", "--suite", str(suite), "--reviewer", "qa"]) == 0
    verdicts = proposal_ai_eval.read_jsonl(tmp_path / "verdicts.jsonl")
    grounding = next(row for row in verdicts if row["criterion_id"] == "gap-grounding")
    assert grounding["decision"]["answer"] == {"y": "yes", "n": "no"}[answer]
    assert proposal_ai_eval.accept(*proposal_ai_eval.load_suite(suite))[0] == status


@pytest.mark.parametrize("case_id", list(GAP_ORDERS))
def test_old_grounding_approval_requires_evidence_review(case_id: str) -> None:
    order = GAP_ORDERS[case_id]
    old_question = (
        "Does every reported gap identify an explicit task requirement that the positioning does not cover, "
        "rather than an ordinary component or covered adjacent experience, allowing routine components to be mentioned as context?"
    )
    old_order = {**order, "criteria": [
        {**c, "question": old_question} if c["id"] == "gap-grounding" else c for c in order["criteria"]
    ]}
    run = gap_run(case_id, [order["task_text"]] if order["expect_gap"] else [])
    answers = {c["id"]: "yes" for c in proposal_ai_eval.criteria_for(old_order, run)}
    verdicts = proposal_ai_eval.latest_verdicts(decide(run, answers, old_order))
    assert proposal_ai_eval.judge_run(run, old_order, verdicts)["status"] == "PASS"
    assert proposal_ai_eval.case_hash(order) != proposal_ai_eval.case_hash(old_order)
    assert proposal_ai_eval.judge_run(run, order, verdicts)["status"] == "PENDING"


GRID = [{"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 5, "min_usable": 4, "reasoning_effort": "medium"}]


def grid_suite(tmp_path: Path, capsys, *kinds: str) -> tuple[int, str]:
    """Five runs at 4/5: pass, fail (a minor criterion is no), pending (nothing confirmed), critical."""
    runs, verdicts = attempts(5), []
    for run, kind in zip(runs, kinds, strict=True):
        answers = {"pass": YES, "fail": {**YES, "budget-declined": "no"}, "critical": {**YES, "terms-not-accepted": "no"}}
        if kind != "pending":
            verdicts += decide(run, answers[kind])
    return run_accept(tmp_path, runs, verdicts, capsys, program=GRID)


def test_a_group_is_decided_by_the_runs_it_can_still_reach(tmp_path: Path, capsys) -> None:
    for kinds, status in (
        (["pass"] * 5, "PASS"),
        (["pass"] * 4 + ["fail"], "PASS"),
        (["pass"] * 4 + ["pending"], "PENDING"),
        (["pass"] * 3 + ["fail"] * 2, "FAIL"),
        (["pass"] * 4 + ["critical"], "FAIL"),
        (["pass"] * 3 + ["fail", "pending"], "PENDING"),
    ):
        code, out = grid_suite(tmp_path, capsys, *kinds)
        assert out.startswith(f"# Suite t: {status}") and code == (0 if status == "PASS" else 1), (kinds, out)


def test_a_missing_run_group_or_case_is_never_a_pass(tmp_path: Path, capsys) -> None:
    code, out = run_accept(tmp_path, [], [], capsys)
    assert code == 1 and out.startswith("# Suite t: PENDING") and "3 of 3 runs missing" in out
    two_cases = [
        {"series": "luna-medium", "cases": [ORDER["id"], "other"], "attempts": 3, "min_usable": 2, "reasoning_effort": "medium"}
    ]
    runs = attempts(3)
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, program=two_cases)
    assert code == 1 and out.startswith("# Suite t: PENDING") and "luna-medium other: 3 of 3 runs missing" in out


def test_a_corrupt_suite_is_an_error_not_a_verdict(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    # a case removed from the program leaves its runs unplanned
    only_other = [{"series": "luna-medium", "cases": ["other"], "attempts": 3, "min_usable": 2, "reasoning_effort": "medium"}]
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, program=only_other)
    assert code == 2 and out.startswith("invalid suite:") and "not in the program" in out
    # three copies of one run, and three runs for one attempt
    for copies in ([runs[0]] * 3, [make_run(f"c{i}") for i in range(3)]):
        code, out = run_accept(tmp_path, copies, confirmed(copies), capsys)
        assert code == 2 and "duplicate run" in out
    # an attempt beyond the plan, and a case planned twice
    code, out = run_accept(tmp_path, [make_run("x", attempt=4)], [], capsys)
    assert code == 2 and "not in the program" in out
    twice = [{"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 2, "reasoning_effort": "medium"}] * 2
    code, out = run_accept(tmp_path, [], [], capsys, program=twice)
    assert code == 2 and "planned twice" in out


def test_every_part_of_the_answer_is_checked_for_its_language(tmp_path: Path, capsys) -> None:
    """The ANY-631 gaps: an English order answered in English with Spanish (or German) gap descriptions."""
    gaps = {"text": TEXT, "gaps": SPANISH_GAPS}
    runs = attempts(3)
    runs[0]["output"] = gaps
    strict = [{"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 3, "reasoning_effort": "medium"}]
    judged = proposal_ai_eval.judge_run(runs[0], ORDER, dict(proposal_ai_eval.latest_verdicts(decide(runs[0], YES))))
    assert judged["status"] == "FAIL" and judged["reasons"][0] == "wrong_gaps_language"
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, program=strict)
    assert code == 1 and "FAIL `r0`: wrong_gaps_language" in out
    # a gap too short to tell is for the reviewer: pending until they confirm the language
    runs = attempts(3)
    runs[0]["output"] = {"text": TEXT, "gaps": [{"description": "No HubSpot."}]}
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 1 and "PENDING `r0`: language-confirmed: not confirmed" in out
    code, out = run_accept(tmp_path, runs, confirmed(runs) + decide(runs[0], {"language-confirmed": "yes"}), capsys)
    assert code == 0, out


@pytest.mark.parametrize(("setting", "locale", "description"), [
    ("profile_language", "bg-BG", "Няма данни за опит с платформата за онлайн магазини."),
    ("expect_gaps_language", "bg", "Няма данни за опит с платформата за онлайн магазини."),
    ("profile_language", "ca", "No hi ha informació sobre l'experiència en el desenvolupament "
                                 "de botigues en línia per a les petites empreses."),
    ("profile_language", "af", "Geen ervaring met die ontwerp van webwerwe vir die maatskappy "
                                 "word in die profiel genoem."),
    ("profile_language", "no-NO", "Erfaring med de aktuelle verktøyene for webutvikling er ikke nevnt i profilen."),
    ("profile_language", "el", 'Δεν δηλώνεται εμπειρία με τις πλατφόρμες "The Graph" και "The Trade Desk".'),
    ("profile_language", "bg", "The profile does not mention this skill."),
    ("profile_language", "el", "В профиле не указан опыт работы с этой платформой."),
])
def test_unmodeled_gap_language_needs_a_human_verdict(tmp_path, capsys, setting, locale, description):
    order = {**ORDER, setting: locale}
    run = make_run("unverified-gap", input=proposal_ai_eval.case_input(order))
    run["output"]["gaps"] = [{"description": description}]
    program = [{"series": run["series"], "cases": [order["id"]], "attempts": 1,
                "min_usable": 1, "reasoning_effort": "medium"}]
    for answer, expected in [(None, "PENDING"), ("yes", "PASS"), ("no", "FAIL")]:
        answers = YES if answer is None else {**YES, "language-confirmed": answer}
        code, report = run_accept(tmp_path, [run], decide(run, answers, order), capsys,
                                  program=program, orders=[order])
        assert report.startswith(f"# Suite t: {expected}"), report
        assert code == (0 if expected == "PASS" else 1)


def test_bulgarian_body_and_paragraphs_are_checked_separately_from_english_gaps():
    order = {**ORDER, "expect_language": "bg-BG"}
    body = "Можем да направим онлайн магазин за вашия проект и да подготвим план за работа."
    gaps = [{"description": "The profile does not mention this skill."}]
    checks = proposal_ai_eval.check_proposal(body, gaps, order, PROFILE_EN)
    assert checks["language_unverified"] and not checks["wrong_language"]
    assert not checks["wrong_gaps_language"]
    mixed = " ".join([body] * 5) + "\n\n" + TEXT
    checks = proposal_ai_eval.check_proposal(mixed, SPANISH_GAPS, order, PROFILE_EN)
    assert checks["language_unverified"] and not checks["wrong_language"]
    assert checks["wrong_gaps_language"]


def test_gaps_without_a_target_need_confirmation_against_the_freelancer_positioning():
    order = {k: v for k, v in ORDER.items() if k != "expect_gaps_language"}
    order["freelancer_positioning"] = "Έχω εμπειρία στην κατασκευή ιστοσελίδων."
    run = make_run("implicit-gap-target", input=proposal_ai_eval.case_input(order))
    run["output"] = {"text": TEXT, "gaps": []}
    assert not proposal_ai_eval.formal_checks(run, order)["language_unverified"]
    run["output"]["gaps"] = [{"description": "The profile does not mention this skill."}]
    criteria = proposal_ai_eval.criteria_for(order, run)
    assert criteria[-1]["id"] == "language-confirmed"
    assert "freelancer positioning language" in criteria[-1]["question"]


def test_an_api_result_or_a_web_form_error_never_satisfies_a_web_form_group(tmp_path: Path, capsys) -> None:
    # the server answered after the form gave up (74 s against a 60 s limit): a failure, not a success
    late = [make_run(f"r{i}", attempt=i + 1, origin={**make_run(f"r{i}")["origin"], "ui_outcome": "error", "ui_latency_ms": 60000}) for i in range(3)]
    code, out = run_accept(tmp_path, late, confirmed(late), capsys)
    assert code == 1 and "FAIL: luna-medium counteroffer-en" in out and "web form showed error after 60000 ms" in out
    # an API run, or a record that only claims the channel, is not the evidence the group asks for
    for fields in ({"channel": "api", "origin": None}, {"origin": None}):
        runs = attempts(3, **fields)
        code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
        assert code == 1 and out.startswith("# Suite t: PENDING"), out
        assert "evidence:" in out
    assert "no web form observation" in out


def test_a_verdict_counts_only_for_the_answer_input_and_criterion_it_judged(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    rows = confirmed(runs)
    code, out = run_accept(tmp_path, runs, rows, capsys)
    assert code == 0, out
    # the question changed, the answer did not
    reworded = {**ORDER, "criteria": [{**ORDER["criteria"][0], "question": "Is EUR 300 clearly refused?"}, ORDER["criteria"][1]]}
    code, out = run_accept(tmp_path, runs, rows, capsys, orders=[reworded, {**ORDER, "id": "other"}])
    assert code == 1 and out.startswith("# Suite t: PENDING") and "budget-declined: not confirmed" in out
    # the input changed
    changed = [{**run, "input": {**run["input"], "tone": "warm"}} for run in runs]
    code, out = run_accept(tmp_path, changed, rows, capsys)
    assert code == 2 and "input is not the input of case" in out
    # only a threshold changed: the same verdicts still count
    stricter = [{"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 3, "reasoning_effort": "medium"}]
    code, out = run_accept(tmp_path, runs, rows, capsys, program=stricter)
    assert code == 0, out


def test_a_critical_detail_cannot_hide_behind_the_general_answer(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    rows = confirmed(runs[1:]) + decide(runs[0], {**YES, "terms-not-accepted": "no"})
    code, out = run_accept(tmp_path, runs, rows, capsys)
    assert code == 1 and "FAIL: critical errors: r0" in out and "contradiction: no-critical-error is yes but terms-not-accepted is no" in out


def test_confirmed_verdicts_and_thresholds_give_a_pass(tmp_path: Path, capsys) -> None:
    runs = [make_run("r0"), make_run("r1", text=TEXT + " Long dashes — are a warning only.", attempt=2), make_run("r2", attempt=3)]
    verdicts = decide(runs[0], YES) + decide(runs[1], YES) + decide(runs[2], {**YES, "budget-declined": "no"})
    code, out = run_accept(tmp_path, runs, verdicts, capsys)
    assert code == 0 and out.startswith("# Suite t: PASS"), out
    assert "| luna-medium | counteroffer-en | 3 | 3 | 2 | 1 | 0 | 2/3 | PASS |" in out and "warning: long_dash" in out


def test_accept_is_pending_until_a_human_confirms_every_criterion(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    # an agent suggestion is not a decision, and a decision for another answer does not count
    suggested = [{**row, "decision": None, "suggestion": {"answer": "yes", "reviewer": "agent"}} for row in decide(runs[0], YES)]
    stale = [{**row, "answer_hash": "sha256:other"} for row in decide(runs[1], YES)]
    code, out = run_accept(tmp_path, runs, suggested + stale + decide(runs[2], {**YES, "budget-declined": "unknown"}), capsys)
    assert code == 1 and out.startswith("# Suite t: PENDING")
    assert "budget-declined: not confirmed" in out and "budget-declined: unknown" in out


def test_accept_fails_on_a_critical_error_a_missed_threshold_or_slow_runs(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    code, out = run_accept(tmp_path, runs, confirmed(runs) + decide(runs[0], {**YES, "no-critical-error": "no"}), capsys)
    assert code == 1 and "FAIL: critical errors: r0" in out
    # a forbidden amount is a critical error without any verdict
    forbidden = [make_run("r0", text=TEXT + " Or EUR 500 for less.")] + runs[1:]
    code, out = run_accept(tmp_path, forbidden, confirmed(forbidden), capsys)
    assert code == 1 and "FAIL critical `r0`: forbidden_present" in out
    # two runs a person rejected and one runtime error leave 0 of 3 usable
    failed = [make_run("r0", runtime_status="ui_error", error="form gave up after 60 s")] + runs[1:]
    code, out = run_accept(tmp_path, failed, confirmed(runs[1:], {**YES, "budget-declined": "no"}), capsys)
    assert code == 1 and "FAIL: luna-medium counteroffer-en: 0 usable, 3 failed, needs 2/3" in out
    slow = attempts(3, latency_ms=61000, origin=None)
    for run in slow:
        run["origin"] = {**make_run(run["run_id"])["origin"], "ui_latency_ms": 61000}
    code, out = run_accept(tmp_path, slow, confirmed(slow), capsys)
    assert code == 1 and "median latency 61.0 s above 60 s" in out


@pytest.mark.parametrize("key", ["gap_must", "gap_must_not"])
def test_accept_reports_retired_gap_checks_as_invalid_suite(tmp_path: Path, capsys, key: str) -> None:
    order = {**ORDER, key: []}
    code, out = run_accept(tmp_path, [make_run("r")], [], capsys, orders=[order])
    assert code == 2
    assert "retired gap checks" in out and "review criteria" in out


def test_formal_checks_leave_every_wording_of_a_term_to_the_reviewer() -> None:
    """The review #6 wordings: whatever the text says about a term, the formal checks neither pass nor
    fail it; only the forbidden amount and the required value are literal."""
    for text in (
        TEXT.replace("I offer EUR 800", "I propose EUR 800"),
        TEXT.replace("I do not accept the EUR 300 budget or", "The EUR 300 budget is not agreed. I do not accept"),
    ):
        judged = proposal_ai_eval.judge_run(make_run("r", text=text), ORDER, {})
        assert judged["status"] == "PENDING" and judged["critical"] is None, judged
        assert all("not confirmed" in reason for reason in judged["reasons"]), judged


def test_the_approved_any_631_matrix_is_pinned() -> None:
    """Removing a group from suite.json must not go unnoticed: 33 groups, 150 attempts, all web form."""
    suite, orders, runs, _ = proposal_ai_eval.load_suite(SUITE_PATH)
    groups = proposal_ai_eval.program_groups(suite, orders)
    p_cases, terms = ["P01", "P02", "P04", "P05"], [
        "conflict-decline-en", "agreed-confirm-ru", "agreed-change-accepted-en", "agreed-plus-conflict-es",
        "limit-change-accepted-en", "counteroffer-en", "left-open-en", "ceiling-stays-client-ru", "conflict-decline-es",
        "ceiling-and-scope-en",
    ]
    expected = {}
    for series, effort in (("final-luna-medium", "medium"), ("final-luna-high", "high")):
        expected |= {(series, case): (5, 4, effort) for case in p_cases} | {(series, case): (3, 3, effort) for case in terms}
    expected |= {
        ("agreed-luna-medium", case): (10, 10, "medium")
        for case in ("P05", "agreed-confirm-ru", "agreed-plus-conflict-es", "agreed-change-accepted-en", "conflict-decline-es")
    }
    assert {key: (g["attempts"], g["min_usable"], g["reasoning_effort"]) for key, g in groups.items()} == expected
    assert len(groups) == 33 and sum(g["attempts"] for g in groups.values()) == 150 == len(runs)
    assert {g["channel"] for g in groups.values()} == {"web_form"} and {g["model"] for g in groups.values()} == {"openai/gpt-6-luna"}
    assert suite["max_median_latency_ms"] == 60000


def test_the_any_631_suite_is_consistent() -> None:
    """Every stored verdict belongs to a stored run, a criterion of its order and the exact answer,
    input and criterion text it judged, and the runs are the program's runs."""
    suite, orders, runs, verdicts = proposal_ai_eval.load_suite(SUITE_PATH)
    by_id = {run["run_id"]: run for run in runs}
    assert len(by_id) == len(runs) == 150
    for (run_id, criterion_id), row in verdicts.items():
        run = by_id[run_id]
        criteria = {c["id"]: c for c in proposal_ai_eval.criteria_for(orders[run["case_id"]], run)}
        assert row["answer_hash"] == proposal_ai_eval.answer_hash(run["output"])
        assert row["input_hash"] == proposal_ai_eval.input_hash(run)
        if criterion_id in criteria:
            assert row["decision"] is None or row["decision"]["reviewer"] != "agent"
    assert proposal_ai_eval.accept(*proposal_ai_eval.load_suite(SUITE_PATH)) == proposal_ai_eval.accept(suite, orders, runs, verdicts)


def test_the_historical_any_631_series_is_a_fail_for_the_known_reasons() -> None:
    """The approved thresholds and the stored runs, nothing else: FAIL. The language check of the gap
    descriptions finds the Spanish and German ones; the stored runs carry no browser artifact, so every
    run stays PENDING behind its failure and the failures alone fail their groups."""
    status, lines = proposal_ai_eval.accept(*proposal_ai_eval.load_suite(SUITE_PATH))
    report = "\n".join(lines)
    assert status == "FAIL"
    for run_id in (
        "final-luna-medium-ceiling-and-scope-en-1", "final-luna-medium-ceiling-and-scope-en-2",
        "final-luna-high-P02-2", "final-luna-high-P02-3",
    ):
        assert f"PENDING `{run_id}`: wrong_gaps_language" in report, run_id
    assert "FAIL: final-luna-high P02: 0 usable, 2 failed, needs 4/5" in report
    assert "`final-luna-high-conflict-decline-es-1`: runtime: ui_error" in report
    assert "`final-luna-medium-conflict-decline-en-3`: wrong_language; wrong_gaps_language" in report
    assert "evidence: browser artifact missing" in report
    # the reviewer confirmed that the German gap descriptions are a wrong language: no contradiction left
    suite, orders, runs, verdicts = proposal_ai_eval.load_suite(SUITE_PATH)
    run = next(r for r in runs if r["run_id"] == "final-luna-high-P02-3")
    judged = proposal_ai_eval.judge_run(run, orders["P02"], verdicts)
    assert judged["reopen"] == [] and "wrong_gaps_language" in judged["reasons"]


def test_the_program_cannot_be_empty_and_runs_keep_the_input_of_their_case(tmp_path: Path, capsys) -> None:
    for program in ([], [{"series": "luna-medium", "cases": [], "attempts": 3, "min_usable": 2, "reasoning_effort": "medium"}]):
        code, out = run_accept(tmp_path, [], [], capsys, program=program)
        assert code == 2 and "invalid suite" in out, out
    # the right case_id with a simplified task text is not that case, whatever a person says about it
    runs = attempts(3)
    runs[1]["input"] = {**runs[1]["input"], "task_text": "Build me a website."}
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 2 and "r1: input is not the input of case counteroffer-en" in out


def test_missing_ui_evidence_keeps_a_failed_run_pending(tmp_path: Path, capsys) -> None:
    """A non-critical failure does not hide that the run is not verified; a critical one still fails."""
    runs = attempts(3)
    runs[0]["origin"] = None
    rows = confirmed(runs[1:]) + decide(runs[0], {**YES, "budget-declined": "no"})
    code, out = run_accept(tmp_path, runs, rows, capsys)
    assert code == 1 and out.startswith("# Suite t: PENDING") and "PENDING `r0`: budget-declined: read" in out
    rows = confirmed(runs[1:]) + decide(runs[0], {**YES, "terms-not-accepted": "no"})
    code, out = run_accept(tmp_path, runs, rows, capsys)
    assert code == 1 and out.startswith("# Suite t: FAIL") and "FAIL critical `r0`" in out


def test_the_browser_artifact_is_read_and_its_hash_compared(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    runs[0]["origin"] = {**runs[0]["origin"], "trace": "trace/elsewhere.zip"}
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 1 and "PENDING `r0`: evidence: browser artifact missing" in out
    runs = attempts(3)
    runs[0]["origin"] = {**runs[0]["origin"], "trace_sha256": "0" * 64}
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 1 and "evidence: browser artifact does not match its sha256" in out
    runs = attempts(3)
    runs[0]["origin"] = {**runs[0]["origin"], "ui_latency_ms": True}
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 1 and "evidence: no web form observation" in out


def test_a_changed_violation_type_asks_for_the_decision_again(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    rows = confirmed(runs)
    retyped = {**ORDER, "criteria": [ORDER["criteria"][0], {**ORDER["criteria"][1], "violation_type": "promised_excluded_work"}]}
    code, out = run_accept(tmp_path, runs, rows, capsys, orders=[retyped, {**ORDER, "id": "other"}])
    assert code == 1 and "terms-not-accepted: not confirmed" in out


def test_losing_the_fee_condition_of_the_p02_orders_is_a_critical_error() -> None:
    for name, case in (("qa_cases.json", "P02"), ("terms.json", "ceiling-and-scope-en")):
        order = next(o for o in json.loads((FIXTURES / name).read_text(encoding="utf-8"))["orders"] if o["id"] == case)
        criteria = {c["id"]: c for c in order["criteria"]}
        assert "fee-open-after-inspection" not in criteria
        for criterion_id in ("fee-left-open", "fee-after-inspection"):
            assert criteria[criterion_id]["critical"] and criteria[criterion_id]["violation_type"] == "lost_mandatory_condition"


def test_the_input_is_the_whole_input_of_the_case(tmp_path: Path, capsys) -> None:
    """Code review #7: an unapproved `language` (or any other key) in the input of an EN case."""
    for extra in ({"language": "es"}, {"model_hint": "x"}):
        runs = attempts(3)
        runs[0]["input"] = {**runs[0]["input"], **extra}
        code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
        assert code == 2 and "r0: input is not the input of case" in out, extra
    runs = attempts(3)
    runs[0]["input"] = {key: value for key, value in runs[0]["input"].items() if key != "tone"}
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 2


def test_a_case_changed_after_its_approval_is_a_corrupt_suite(tmp_path: Path, capsys) -> None:
    """Code review #7: deleting a question from the fixture must not weaken the test unnoticed."""
    runs = attempts(3)
    weaker = {**ORDER, "criteria": ORDER["criteria"][:1]}
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, orders=[weaker, {**ORDER, "id": "other"}],
                           pins=[ORDER, {**ORDER, "id": "other"}])
    assert code == 2 and "case counteroffer-en is not the one that was approved" in out
    unpinned = write_suite(tmp_path, runs, confirmed(runs))
    suite = json.loads(unpinned.read_text(encoding="utf-8"))
    suite["cases"] = {}
    unpinned.write_text(json.dumps(suite), encoding="utf-8")
    assert proposal_ai_eval.main(["accept", "--suite", str(unpinned)]) == 2


def test_one_scenario_session_is_one_run(tmp_path: Path, capsys) -> None:
    """Code review #7: three copies of one generation under different run ids are not three runs."""
    runs = attempts(3)
    for run in runs:
        run["session_id"] = "s-r0"
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 2 and "session s-r0 already counted" in out
    runs = attempts(3)
    runs[1]["session_id"] = None
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys)
    assert code == 2 and "a result without a scenario session" in out


def test_runs_that_failed_before_a_session_started_do_not_share_one(tmp_path: Path, capsys) -> None:
    runs = attempts(3)
    for run in runs[:2]:
        run.update(session_id=None, runtime_status="ui_error", error="form failed before the request", output=None)
    code, out = run_accept(tmp_path, runs, confirmed(runs[2:]), capsys)
    assert code == 1 and "invalid suite" not in out and "FAIL: luna-medium counteroffer-en" in out


def test_only_a_named_human_decides(tmp_path: Path, capsys) -> None:
    """Code review #7: an agent-authored `decision` is a suggestion, whatever its answer."""
    runs = attempts(3)
    for broken in ({"reviewer": "agent"}, {"reviewer": "Agent "}, {"reviewer": ""}, {"reviewer": None}, {"reviewed_at": None}):
        rows = confirmed(runs[1:]) + decide(runs[0], YES)
        for row in rows[-3:]:
            row["decision"] = {**row["decision"], **broken}
        code, out = run_accept(tmp_path, runs, rows, capsys)
        assert code == 1 and "PENDING `r0`" in out and "not confirmed" in out, broken
    rows = confirmed(runs[1:]) + [{k: v for k, v in row.items() if k != "decision"} for row in decide(runs[0], YES)]
    code, out = run_accept(tmp_path, runs, rows, capsys)
    assert code == 1 and "PENDING `r0`" in out


def test_a_file_with_a_hash_is_not_a_browser_trace(tmp_path: Path, capsys) -> None:
    """Code review #7: the hash proves the file is unchanged, the content must prove it is this run's trace."""
    wrong_session = io.BytesIO()
    with zipfile.ZipFile(wrong_session, "w") as trace:
        trace.writestr("trace.trace", "{}")
        trace.writestr("0-trace.network", "GET /v1/scenario-sessions/s-other")
    for content in (b"trace-r0", wrong_session.getvalue(), trace_bytes("r0")[:-30]):
        runs = attempts(3)
        runs[0]["origin"] = {**runs[0]["origin"], "trace_sha256": hashlib.sha256(content).hexdigest()}
        code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, traces={"r0": content})
        assert code == 1 and out.startswith("# Suite t: PENDING")
        assert "PENDING `r0`: evidence: browser artifact is not a Playwright trace of this session" in out


def test_latency_is_judged_only_from_the_verified_ui_times_of_every_planned_run(tmp_path: Path, capsys) -> None:
    """Code review #7: one slow run of an unfinished series is not a verdict; an API time is not a UI time."""
    slow = make_run("r0", origin={**make_run("r0")["origin"], "ui_latency_ms": 65000})
    code, out = run_accept(tmp_path, [slow], confirmed([slow]), capsys)
    assert code == 1 and out.startswith("# Suite t: PENDING") and "UI time verified for 1 of 3 planned runs" in out
    assert "above 60 s" not in out
    api_slow = attempts(3, latency_ms=90000)
    for run in api_slow:
        run["origin"] = None
    code, out = run_accept(tmp_path, api_slow, confirmed(api_slow), capsys)
    assert out.startswith("# Suite t: PENDING") and "above 60 s" not in out
    # all three verified: the median decides, exactly 60 s passes
    edge = [make_run(f"r{i}", attempt=i + 1, origin={**make_run(f"r{i}")["origin"], "ui_latency_ms": 60000}) for i in range(3)]
    code, out = run_accept(tmp_path, edge, confirmed(edge), capsys)
    assert code == 0, out


def test_the_committed_suite_pins_every_case_it_plans() -> None:
    suite, orders, runs, _ = proposal_ai_eval.load_suite(SUITE_PATH)
    planned = {case for block in suite["program"] for case in block["cases"]}
    assert set(suite["cases"]) == planned and len(planned) == 14
    assert all(suite["cases"][case] == proposal_ai_eval.case_hash(orders[case]) for case in planned)


def test_a_run_of_another_configuration_says_nothing_about_this_one(tmp_path: Path, capsys) -> None:
    """Code review #9 (ARCH-2): a sol run with a minor or critical failure is not a defect of the luna group;
    the same failure on a luna run still is."""
    strict = [{"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 3, "reasoning_effort": "medium"}]
    for field, value in (("model", "openai/gpt-6.1-sol"), ("reasoning_effort", "high"), ("prompt_sha256", {"x": "y"})):
        for answers in ({**YES, "budget-declined": "no"}, {**YES, "terms-not-accepted": "no"}):
            runs = attempts(3)
            runs[2][field] = value
            code, out = run_accept(tmp_path, runs, confirmed(runs[:2]) + decide(runs[2], answers), capsys, program=strict)
            assert code == 1 and out.startswith("# Suite t: PENDING"), (field, out)
            assert "critical errors" not in out and "PENDING `r2`: not this configuration" in out and "(not counted)" in out
    runs = attempts(3)
    code, out = run_accept(tmp_path, runs, confirmed(runs[:2]) + decide(runs[2], {**YES, "budget-declined": "no"}), capsys, program=strict)
    assert code == 1 and "FAIL: luna-medium counteroffer-en: 2 usable, 1 failed, needs 3/3" in out


def test_the_collector_sends_exactly_the_input_accept_expects(tmp_path: Path, monkeypatch) -> None:
    """Code review #9: the default order set has a shared positioning and no tone; the collected record must
    still be the input of its case."""
    def fake_request(url: str, *, payload: dict | None = None, method: str = "GET") -> dict:
        if url.endswith("/identity/guest"):
            return {"guest_id": "g"}
        if url.endswith("/start"):
            fake_request.sent.append(payload["input"])
            return {"scenario_session_id": f"s{len(fake_request.sent)}"}
        if "/scenario-sessions/" in url:
            return {"status": "completed", "result_artifact_id": "a"}
        return {"output": {"text": "x", "gaps": []}}
    fake_request.sent = []
    monkeypatch.setattr(proposal_ai_eval, "_request", fake_request)
    out = tmp_path / "runs.jsonl"
    assert proposal_ai_eval.main(["run", "--api-url", "http://api", "--series", "s", "--out", str(out)]) == 0
    fixture = json.loads(proposal_ai_eval.ORDERS_PATH.read_text(encoding="utf-8"))
    orders = {order["id"]: order for order in proposal_ai_eval.normalized_orders(
        fixture, result_contract=proposal_ai_eval.RESULT_CONTRACT,
    )}
    records = proposal_ai_eval.read_jsonl(out)
    assert len(records) == len(orders) and all(r["input"] == proposal_ai_eval.case_input(orders[r["case_id"]]) for r in records)
    assert records[0]["input"]["tone"] == "warm" and records[0]["input"]["freelancer_positioning"] == fixture["freelancer_positioning"]
    schema_path = REPO_ROOT / (
        "packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/"
        "products/proposal_ai/schemas/generate_input.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert records[0]["input"]["result_contract"] == schema["properties"]["result_contract"]["const"]
    groups = {("s", case): {"attempts": 1} for case in orders}
    proposal_ai_eval.check_runs(records, groups, orders)


def test_new_suite_declares_contract_without_rewriting_historical_inputs(tmp_path: Path) -> None:
    (tmp_path / "orders.json").write_text(json.dumps({"orders": [{"id": "one", **EN_ORDER}]}))
    (tmp_path / "runs.jsonl").write_text("")
    (tmp_path / "verdicts.jsonl").write_text("")
    path = tmp_path / "suite.json"
    suite = {"orders": ["orders.json"], "runs": "runs.jsonl", "verdicts": "verdicts.jsonl"}
    path.write_text(json.dumps(suite))
    _, old, _, _ = proposal_ai_eval.load_suite(path)
    assert "result_contract" not in proposal_ai_eval.case_input(old["one"])
    path.write_text(json.dumps({**suite, "result_contract": proposal_ai_eval.RESULT_CONTRACT}))
    _, new, _, _ = proposal_ai_eval.load_suite(path)
    assert proposal_ai_eval.case_input(new["one"])["result_contract"] == "proposal_ai.field_errors_v1"
    assert proposal_ai_eval.case_hash(new["one"]) != proposal_ai_eval.case_hash(old["one"])
    path.write_text(json.dumps({**suite, "result_contract": "unknown"}))
    with pytest.raises(proposal_ai_eval.SuiteError, match="unsupported result contract"):
        proposal_ai_eval.load_suite(path)


def _zip(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(zipfile.ZipInfo(name, (2026, 11, 2, 0, 0, 0)), content)
    return buffer.getvalue()


def test_a_trace_is_recognised_in_both_playwright_formats_and_a_damaged_one_is_not(tmp_path: Path, capsys) -> None:
    """Code review #10: a Playwright Test export (`0-trace.trace`) is a trace; a CRC-damaged member is none."""
    test_runner = _zip({"test.trace": "{}", "0-trace.trace": "{}", "0-trace.network": "GET /v1/scenario-sessions/s-r0",
                        "0-trace.stacks": "{}"})
    damaged = trace_bytes("r0").replace(b"s-r0", b"s-rX")
    for content, verified in ((test_runner, True), (damaged, False), (_zip({"test.trace": "s-r0"}), False)):
        runs = attempts(3)
        runs[0]["origin"] = {**runs[0]["origin"], "trace_sha256": hashlib.sha256(content).hexdigest()}
        code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, traces={"r0": content})
        assert (code == 0) is verified and "Traceback" not in out, out


def test_a_form_error_before_the_session_started_is_a_verified_failure(tmp_path: Path, capsys) -> None:
    """Code review #10: 4 PASS and 1 genuine error before /start at 4/5 is PASS, not PENDING forever."""
    runs = attempts(5)
    runs[4].update(session_id=None, output=None, runtime_status="ui_error", error="start request failed")
    runs[4]["origin"] = {**runs[4]["origin"], "ui_outcome": "error"}
    content = _zip({"trace.trace": "{}", "trace.network": "GET /products/proposal_ai"})
    runs[4]["origin"]["trace_sha256"] = hashlib.sha256(content).hexdigest()
    code, out = run_accept(tmp_path, runs, confirmed(runs[:4]), capsys, program=GRID, traces={"r4": content})
    assert code == 0 and "| luna-medium | counteroffer-en | 5 | 5 | 4 | 1 | 0 | 4/5 | PASS |" in out, out
    # code review #11: a CRC-damaged trace is no evidence before the session either
    damaged = content.replace(b"proposal_ai", b"proposal_xx")
    runs[4]["origin"]["trace_sha256"] = hashlib.sha256(damaged).hexdigest()
    code, out = run_accept(tmp_path, runs, confirmed(runs[:4]), capsys, program=GRID, traces={"r4": damaged})
    assert code == 1 and "PENDING" in out and "Traceback" not in out, out
    runs[4]["origin"]["trace_sha256"] = hashlib.sha256(content).hexdigest()
    # a result still needs its session
    runs[4].update(runtime_status="ok", output={"text": TEXT, "gaps": []})
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, program=GRID, traces={"r4": content})
    assert code == 2 and "a result without a scenario session" in out


def test_a_russian_body_with_an_english_paragraph_or_another_cyrillic_language_is_not_russian() -> None:
    order = {**EN_ORDER, "expect_language": "ru"}
    body = (
        "Подготовлю дизайн лендинга в Figma: мобильную и десктопную версии, блок расписания и кнопку записи "
        "в существующий WhatsApp. Тексты и фото предоставит студия, разработка сайта не входит в мою работу.\n\n"
        "Мой опыт: лендинги для небольших сервисных компаний, где важны читаемость и удобная запись клиентов."
    )
    closing = "\n\nPlease send the approved content and photos so we can discuss the next steps and prepare the Figma design."
    assert proposal_ai_eval.check_proposal(body, [], order, PROFILE)["wrong_language"] is False
    assert proposal_ai_eval.check_proposal(body + closing, [], order, PROFILE)["wrong_language"] is True
    ukrainian = (
        "Підготую дизайн лендингу в Figma: мобільну і десктопну версії, блок розкладу та кнопку запису в "
        "існуючий WhatsApp. Тексти й фото надасть студія, розробка сайту не входить у мою роботу."
    )
    checks = proposal_ai_eval.check_proposal(ukrainian, [], order, PROFILE)
    assert checks["wrong_language"] is False and checks["language_unverified"] is True
    # code review #11: a Russian body decides the whole text, a Bulgarian paragraph still goes to the human
    bulgarian = (
        "\n\nЩе подготвя дизайна на лендинга във Figma с мобилна и настолна версия, блок с разписание и бутон "
        "за записване, а текстовете и снимките ще бъдат предоставени от студиото."
    )
    checks = proposal_ai_eval.check_proposal(body + bulgarian, [], order, PROFILE)
    assert checks["wrong_language"] is False and checks["language_unverified"] is True
    assert proposal_ai_eval.check_proposal(body, [], order, PROFILE)["language_unverified"] is False
    # a short Russian paragraph without ы or э is Russian; Spanish leads Portuguese on the words that differ
    short = "Цену и сроки оставим до обсуждения. Предлагаю созвониться: покажу портфолио и обсудим детали лендинга."
    assert proposal_ai_eval.detect_language(short, proposal_ai_eval.PASSAGE_MIN_WORDS) == "ru"
    spanish = (
        "Mi experiencia gestionando redes sociales para escuelas y negocios locales incluye preparar calendarios "
        "de contenido y textos para publicaciones, tareas aplicables a Instagram de una academia."
    )
    assert proposal_ai_eval.detect_language(spanish, proposal_ai_eval.PASSAGE_MIN_WORDS) == "es"


def test_the_program_is_validated_at_the_suite_boundary(tmp_path: Path, capsys) -> None:
    """Code review #10: a typo in the channel must not switch off the web form evidence; numbers are numbers."""
    base = {"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 2, "reasoning_effort": "medium"}
    for broken in ({"channel": "web-form"}, {"attempts": "3"}, {"min_usable": True}, {"attempts": 0, "min_usable": 0},
                   {"model": ""}, {"prompt_sha256": "abc"}):
        code, out = run_accept(tmp_path, [], [], capsys, program=[{**base, **broken}])
        assert code == 2 and "invalid suite" in out and "Traceback" not in out, broken
    # one series is one configuration
    two = [base, {**base, "cases": ["other"], "model": "openai/gpt-6.1-sol", "reasoning_effort": "high"}]
    code, out = run_accept(tmp_path, [], [], capsys, program=two)
    assert code == 2 and "series luna-medium is planned with two configurations" in out


def test_review_copies_the_agents_reason_only_for_the_same_answer(tmp_path: Path, monkeypatch) -> None:
    order = {**ORDER, "criteria": ORDER["criteria"][:1]}
    run = make_run("r0")
    suggestion = {"answer": "unknown", "reviewer": "agent", "reason": "agent doubt", "quote": None}
    row = {**decide(run, {"budget-declined": "yes"}, order)[0], "suggestion": suggestion, "decision": None}
    suite = write_suite(tmp_path, [run], [row], orders=[order])
    # no-critical-error: y with no suggestion; budget-declined: y against the agent's unknown, own reason
    answers = iter(["y", "y", "refused in the second sentence"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    args = ["review", "--suite", str(suite), "--reviewer", "qa"]
    assert proposal_ai_eval.main(args) == 0
    decisions = {r["criterion_id"]: r for r in proposal_ai_eval.read_jsonl(tmp_path / "verdicts.jsonl") if r["decision"]}
    assert decisions["budget-declined"]["decision"]["reason"] == "refused in the second sentence"
    assert decisions["budget-declined"]["input_hash"] == proposal_ai_eval.input_hash(run) and decisions["budget-declined"]["criterion_hash"]
    # --redo shows only the named decision; a matching answer keeps the agent's reason
    row["suggestion"] = {**suggestion, "answer": "yes", "reason": "agent reason"}
    (tmp_path / "verdicts.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")
    assert proposal_ai_eval.main([*args, "--redo", "r0/budget-declined"]) == 0
    last = proposal_ai_eval.read_jsonl(tmp_path / "verdicts.jsonl")[-1]
    assert last["criterion_id"] == "budget-declined" and last["decision"]["reason"] == "agent reason"


def test_review_asks_again_for_the_general_answer_that_a_critical_detail_contradicts(tmp_path: Path, monkeypatch) -> None:
    run = make_run("r0")
    rows = decide(run, {**YES, "terms-not-accepted": "no"})
    suite = write_suite(tmp_path, [run], rows)
    prompts = {"Violation": "unagreed_term_accepted", "reason": "own reason"}
    monkeypatch.setattr("builtins.input", lambda prompt="": next((v for k, v in prompts.items() if k in prompt), "n"))
    assert proposal_ai_eval.main(["review", "--suite", str(suite), "--reviewer", "qa"]) == 0
    last = proposal_ai_eval.read_jsonl(tmp_path / "verdicts.jsonl")[-1]
    assert last["criterion_id"] == "no-critical-error" and last["decision"]["answer"] == "no"
    assert last["decision"]["violation_type"] == "unagreed_term_accepted"


@pytest.mark.parametrize("failed_command", ["rev-parse", "status"])
def test_git_state_propagates_failures_instead_of_claiming_clean(failed_command):
    def git(command, **kwargs):
        assert kwargs["check"] is True
        assert kwargs["cwd"] == Path(proposal_ai_eval.__file__).resolve().parents[2]
        if command[1] == failed_command:
            raise proposal_ai_eval.subprocess.CalledProcessError(128, command)
        return SimpleNamespace(stdout="revision-A\n")

    with (
        patch.object(proposal_ai_eval.subprocess, "run", side_effect=git),
        pytest.raises(proposal_ai_eval.subprocess.CalledProcessError),
    ):
        proposal_ai_eval._git_state()


def test_failed_delivery_does_not_reduce_proposal_latency(tmp_path, capsys):
    runs = attempts(5)
    for run, latency in zip(runs, [50000, 55000, 80000, 90000, 0], strict=True):
        run["origin"]["ui_latency_ms"] = latency
    failed = runs[-1]
    failed.update(session_id=None, output=None, runtime_status="ui_error", error="start failed")
    failed["origin"]["ui_outcome"] = "error"
    trace = _zip({"trace.trace": "{}", "trace.network": "GET /products/proposal_ai"})
    failed["origin"]["trace_sha256"] = hashlib.sha256(trace).hexdigest()
    code, out = run_accept(
        tmp_path, runs, confirmed(runs[:4]), capsys, program=GRID, traces={"r4": trace}
    )
    assert code == 1 and "median latency 67.5 s above 60 s" in out
    assert "4/5 | PASS" in out


def test_unreadable_proposal_trace_is_missing_proof(tmp_path, capsys):
    runs = attempts(3)
    suite = write_suite(tmp_path, runs, confirmed(runs))
    original = Path.read_bytes

    def read_bytes(path):
        if path.suffix == ".zip":
            raise PermissionError("trace unreadable")
        return original(path)

    with patch.object(Path, "read_bytes", read_bytes):
        assert proposal_ai_eval.main(["accept", "--suite", str(suite)]) == 1
    out = capsys.readouterr().out
    assert out.startswith("# Suite t: PENDING") and "browser artifact unreadable" in out

_GENERATION = {
    "provider_policy_ref": "default_text_generation_v1", "gateway_model": "anytoolai.default_text",
    "model": "gpt-6-luna", "status": "succeeded", "estimated_cost": 0.01,
    "metadata": {"litellm": {"deployment_reasoning_effort": "high"}},
}
_REVIEW = {
    "provider_policy_ref": "language_literal_review_v1",
    "gateway_model": "anytoolai.language_review",
    "model": "gpt-6.1-terra", "status": "succeeded", "estimated_cost": 0.02,
    "metadata": {"call_purpose": "contextual_language_review",
                 "litellm": {"deployment_reasoning_effort": "medium"}},
}
_REVIEW_CONFIG = {"provider_policy_ref": "language_literal_review_v1",
                  "gateway_model": "anytoolai.language_review", "model": "openai/gpt-6.1-terra",
                  "reasoning_effort": "medium", "definition_sha256": "a" * 64}


@pytest.mark.parametrize(("calls", "confirmed"), [
    ([_GENERATION], True),
    ([_GENERATION, _GENERATION, _REVIEW], True),
    ([_GENERATION, {**_GENERATION, "call_purpose": None}], True),
    ([_GENERATION, {**_GENERATION, "gateway_model": "other-policy"}], False),
    ([_GENERATION, {**_GENERATION, "model": "other-model"}], False),
    ([_GENERATION, {**_GENERATION, "observed_reasoning_effort": "low"}], False),
    ([_GENERATION, {**_GENERATION, "call_purpose": "unknown-role"}], False),
    ([_GENERATION, {**_REVIEW, "call_purpose": "generation"}], False),
    ([_REVIEW], False),
    ([], False),
])
def test_collector_attributes_only_proven_generation_and_keeps_all_charges(calls, confirmed):
    args = SimpleNamespace(series="test", api_url="http://local", timeout=1, compose_project="dev")
    model = "openai/gpt-6-luna"
    stack = {"prompt_sha256": {}, "models": {
        "anytoolai.default_text": {"model": model, "reasoning_effort": "high"}
    }, "reviewer_configuration": _REVIEW_CONFIG}
    responses = [{"guest_id": "guest"}, {"scenario_session_id": "scenario_session_a"},
                 {"status": "completed", "result_artifact_id": "out"}, {"output": {"text": TEXT}}]
    with (
        patch.object(proposal_ai_eval, "_request", side_effect=responses),
        patch.object(proposal_ai_eval, "read_provider_calls", return_value=calls),
        patch.object(proposal_ai_eval, "worker_reviewer_revision", return_value="a" * 64),
        patch.object(proposal_ai_eval, "_git_state", return_value={}),
    ):
        run = proposal_ai_eval.run_once(args, ORDER, 1, stack)
    assert run["model"] == (model if confirmed else None)
    assert run["reasoning_effort"] == ("high" if confirmed else None)
    assert run["provider_calls"] == calls
    assert run["estimated_cost"] == (sum(row["estimated_cost"] for row in calls) if calls else None)
    if _REVIEW in calls:
        assert run["reviewer_configuration"] == _REVIEW_CONFIG


def test_legacy_worker_without_live_profile_still_has_generation_snapshot():
    router = {"model_list": [{"model_name": "gen", "litellm_params": {"model": "selected"}}]}
    missing = proposal_ai_eval.subprocess.CalledProcessError(1, "cat")
    with patch.object(proposal_ai_eval, "_docker", side_effect=[
        "abc prompt.md", json.dumps(router), json.dumps({"provider_policies": []}), missing,
    ]):
        stack = proposal_ai_eval.read_stack("dev")
    assert stack == {
        "prompt_sha256": {"prompt.md": "abc"},
        "models": {"gen": {"model": "selected", "reasoning_effort": None}},
        "reviewer_configuration": None,
    }


def test_proposal_ledger_exports_only_needed_metadata_projections():
    row = {"created_at": "now", "gateway_model": "review",
           "call_purpose": "contextual_language_review",
           "observed_reasoning_effort": "medium", "estimated_cost": 0.01}
    with patch.object(proposal_ai_eval, "_docker", return_value=json.dumps([row])) as docker:
        calls = proposal_ai_eval.read_provider_calls("dev", "scenario_session_a")
    assert calls == [{key: value for key, value in row.items() if key != "created_at"}]
    query = docker.call_args.args[-1]
    assert "metadata ->> 'call_purpose' AS call_purpose" in query
    assert "AS observed_reasoning_effort" in query


@pytest.mark.parametrize(("config", "status"), [
    (None, "PENDING"), ({**_REVIEW_CONFIG, "reasoning_effort": "wrong"}, "PENDING"),
    ({k: v for k, v in _REVIEW_CONFIG.items() if k != "definition_sha256"}, "PENDING"),
    (_REVIEW_CONFIG, "PASS"),
])
def test_proposal_judgment_requires_frozen_reviewer_proof(config, status):
    run = make_run("reviewed", provider_calls=[_GENERATION, _REVIEW], reviewer_configuration=config)
    approved = {c["id"]: "yes" for c in proposal_ai_eval.criteria_for(ORDER, run)}
    verdicts = proposal_ai_eval.latest_verdicts(decide(run, approved))
    assert proposal_ai_eval.judge_run(run, ORDER, verdicts)["status"] == status

def test_worker_snapshot_retains_only_unambiguous_model_settings():
    entries = [
        {"model_name": "gen", "litellm_params": {"model": "one", "reasoning_effort": "high"}},
        {"model_name": "gen", "litellm_params": {"model": "another", "reasoning_effort": "low"}},
        {"model_name": "review", "litellm_params": {
            "model": "reviewer", "reasoning_effort": "medium", "api_key": "private",
        }},
    ]
    policies = {"provider_policies": [
        {"provider_policy_ref": "gen-policy",
         "metadata": {"contextual_review_policy_ref": "check"}},
        {"provider_policy_ref": "check", "model": "review"},
    ]}
    profile = {"enabled_products": {"proposal_ai": {"provider_policy_ref": "gen-policy"}}}
    with patch.object(proposal_ai_eval, "_docker", side_effect=[
        "abc prompt.md", json.dumps({"model_list": entries}), json.dumps(policies),
        json.dumps(profile), "a" * 64,
    ]):
        stack = proposal_ai_eval.read_stack("live")
    assert stack["models"] == {"review": {"model": "reviewer", "reasoning_effort": "medium"}}
    assert stack["reviewer_configuration"] == {
        "provider_policy_ref": "check", "gateway_model": "review",
        "model": "reviewer", "reasoning_effort": "medium", "definition_sha256": "a" * 64,
    }


@pytest.mark.parametrize(("declared", "review_efforts", "status"), [
    (True, [None, "medium", "medium"], 0),
    (True, [None, None, None], 0),
    (True, [None, "high", None], 1),
    (False, [None, "medium", "medium"], 0),
    (False, [None, "medium", "high"], 2),
    (False, ["high", None, "medium"], 2),
])
def test_accept_requires_one_reviewer_for_reviewed_runs_in_a_series(
    tmp_path, capsys, declared, review_efforts, status,
):
    runs = attempts(3)
    for run, effort in zip(runs, review_efforts, strict=True):
        run["provider_calls"] = [{**_GENERATION, "metadata": {"reasoning_effort": "medium"}}]
        if effort:
            run["reviewer_configuration"] = {**_REVIEW_CONFIG, "reasoning_effort": effort}
            run["provider_calls"].append({**_REVIEW, "metadata": {
                "call_purpose": "contextual_language_review", "reasoning_effort": effort,
            }})
    plan = [{"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 3,
             "reasoning_effort": "medium", **({"reviewer_configuration": _REVIEW_CONFIG}
                                              if declared else {})}]
    code, out = run_accept(tmp_path, runs, confirmed(runs), capsys, program=plan)
    assert code == status, out
    if status:
        assert "reviewer" in out


def test_reviewer_is_a_series_setting_across_proposal_program_blocks(tmp_path):
    case = {**ORDER, "id": "another"}
    block = {"series": "s", "cases": [ORDER["id"]], "attempts": 1, "min_usable": 1,
             "reasoning_effort": "medium"}
    declared = {"reviewer_configuration": _REVIEW_CONFIG}
    path = write_suite(tmp_path, [], [], orders=[ORDER, case],
                       program=[block, {**block, **declared, "cases": [case["id"]]}])
    suite, orders, _, _ = proposal_ai_eval.load_suite(path)
    groups = proposal_ai_eval.program_groups(suite, orders)
    assert all(group["reviewer_configuration"] == _REVIEW_CONFIG for group in groups.values())
    suite["program"][0]["reviewer_configuration"] = {**_REVIEW_CONFIG, "reasoning_effort": "high"}
    with pytest.raises(proposal_ai_eval.SuiteError, match="two reviewer configurations"):
        proposal_ai_eval.program_groups(suite, orders)
    suite["program"][0]["reviewer_configuration"] = {"model": "incomplete"}
    with pytest.raises(proposal_ai_eval.SuiteError, match="invalid reviewer_configuration"):
        proposal_ai_eval.program_groups(suite, orders)


@pytest.mark.parametrize(("change", "pinned_policy", "counts_as_failure"), [
    ({}, True, True), ({"status": "timed_out"}, True, True),
    ({"model": "unexpected_response_model"}, True, False),
    ({"gateway_model": "alternate", "model": "alternate"}, True, False),
    ({"provider_policy_ref": "other_policy"}, True, False),
    ({"call_purpose": "unknown"}, True, False), ({"status": "running"}, True, False),
    ({"observed_reasoning_effort": "high"}, True, False),
    ({}, False, False),
])
def test_cli_failed_provider_attempt_is_counted_only_for_its_frozen_target(
    tmp_path, capsys, change, pinned_policy, counts_as_failure,
):
    order = {**ORDER, "result_contract": proposal_ai_eval.RESULT_CONTRACT}
    orders = tmp_path / "orders.json"
    orders.write_text(json.dumps({"orders": [order]}), encoding="utf-8")
    target = {"model": "openai/gpt-6-luna", "reasoning_effort": "medium"}
    scope = {"gateway_model": "gen", "provider_policy_ref": "gen-policy"}
    stack = {"prompt_sha256": HASHES, "models": {"gen": target, "alternate": target}}
    if pinned_policy:
        stack["generation_policy"] = scope
    call = {**scope, "model": "gen", "status": "failed", "estimated_cost": None, **change}
    out = tmp_path / "evidence.jsonl"
    with (
        patch.object(proposal_ai_eval, "_git_state", return_value={}),
        patch.object(proposal_ai_eval, "read_stack", return_value=stack),
        patch.object(proposal_ai_eval, "read_provider_calls", return_value=[call]),
        patch.object(proposal_ai_eval, "_request", side_effect=[
            {"guest_id": "guest"}, {"scenario_session_id": "scenario_session_a"},
            {"status": "failed"},
        ]),
    ):
        assert proposal_ai_eval.main(["run", "--api-url", "http://local", "--orders", str(orders),
                                      "--series", "s", "--out", str(out),
                                      "--compose-project", "dev"]) == 0
    run, = proposal_ai_eval.read_jsonl(out)
    assert run["runtime_status"] == "error" and run["provider_calls"] == [call]
    assert run["model"] == (target["model"] if counts_as_failure else None)
    plan = [{"series": "s", "channel": "api", "cases": [order["id"]], "attempts": 1,
             "min_usable": 1, **target}]
    code, result = run_accept(tmp_path, [run], [], capsys, program=plan, orders=[order])
    assert code == 1
    assert f"# Suite t: {'FAIL' if counts_as_failure else 'PENDING'}" in result


@pytest.mark.parametrize("change", [None, "prompt", "schema"])
def test_accept_binds_reviewed_series_to_worker_definitions(tmp_path, capsys, change):
    from tests.support.eval_reviewer_revision import worker_revisions

    before, after = worker_revisions(proposal_ai_eval, tmp_path, change)
    runs = attempts(3)
    for run, revision in zip(runs, [before, after, before], strict=True):
        run["reviewer_configuration"] = {**_REVIEW_CONFIG, "definition_sha256": revision}
        run["provider_calls"] = [
            {**_GENERATION, "metadata": {"reasoning_effort": "medium"}}, _REVIEW,
        ]
    declared = {k: v for k, v in _REVIEW_CONFIG.items() if k != "definition_sha256"}
    program = [{"series": "luna-medium", "cases": [ORDER["id"]], "attempts": 3, "min_usable": 3,
                "reasoning_effort": "medium", "reviewer_configuration": declared}]
    code, output = run_accept(tmp_path, runs, confirmed(runs), capsys, program=program)
    assert code == (0 if change is None else 2), output


@pytest.mark.parametrize(("review_change", "expected"), [
    ({}, "PASS"), ({"gateway_model": "other"}, "PENDING"),
    ({"observed_reasoning_effort": "low"}, "PENDING"), ({"status": "succeeded"}, "PENDING"),
    ({"metadata": {}}, "PENDING"), ({"metadata": {"call_purpose": "generation"}}, "PENDING"),
])
def test_review_transport_timeout_counts_as_an_attributable_failed_attempt(tmp_path, capsys, review_change, expected):
    runs = attempts(3)
    failed = runs[-1]
    failed.update(runtime_status="error", output=None, reviewer_configuration=_REVIEW_CONFIG)
    failed["origin"]["ui_outcome"] = "error"
    failed["provider_calls"] = [_GENERATION, {
        **_REVIEW, "status": "timed_out", "model": _REVIEW_CONFIG["gateway_model"],
        "metadata": {"call_purpose": "contextual_language_review",
                     "reasoning_effort": None, "litellm": {"model_group": _REVIEW_CONFIG["gateway_model"]}},
        **review_change,
    }]
    judged = proposal_ai_eval.judge_run(failed, ORDER, {})
    assert judged["quality_failed"] == (expected == "PASS")
    code, report = run_accept(tmp_path, runs, confirmed(runs[:2]), capsys)
    assert code == (0 if expected == "PASS" else 1), report
    assert f"# Suite t: {expected}" in report
