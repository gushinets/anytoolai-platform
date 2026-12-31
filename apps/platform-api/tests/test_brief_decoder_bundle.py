"""ANY-232 quick-check-covered evidence for the brief_decoder product bundle.

1. The product loads through anytoolai_platform_api.bootstrap.build_runtime()'s real default
   bundle set, with the exact A01 -> A04 -> A05 -> A10 action-type sequence.
2. Its input and composed-output schemas are non-permissive.
3. A real scenario start + one worker pass runs all four steps against the fake provider and the
   composed {brief, issues, questions, document} artifact equals the deterministic fixtures --
   happy path, weak input, and the empty-issues path (A04 finds nothing, so A05 is skipped instead
   of failing on its `minItems: 1` input) -- with per-step input-payload assertions so a swapped
   mapping, prompt_ref, or step order fails here, not just a wrong final artifact.

`session_factory`/`platform_api_app_factory`/`request_platform_api` (SQLite-backed) come from
apps/platform-api/tests/conftest.py, shared with test_proposal_ai_bundle.py and
test_client_update_writer_bundle.py.
"""

from __future__ import annotations

import asyncio
import json
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
import sqlalchemy as sa
from anytoolai_platform_api.bootstrap import build_runtime
from anytoolai_platform_core.providers.adapters.fake import FakeProviderAdapter
from anytoolai_platform_core.scenarios.checkpoints import RESULT_READY_CHECKPOINT_ID
from anytoolai_platform_core.storage.db import (
    artifacts_table,
    event_log_table,
    jobs_table,
    product_handoffs_table,
    provider_calls_table,
    scenario_sessions_table,
)
from anytoolai_platform_core.storage.transactions import SessionFactory, transaction_boundary
from anytoolai_platform_core.structured_output.schemas import normalize_schema_mapping
from anytoolai_platform_core.workflows.models import JobStatus
from anytoolai_platform_worker.composition import build_worker

from tests.support.brief_language import (
    assert_issue_evidence,
    golden_cases,
    write_provider_fixtures,
)
from tests.support.fake_provider_recording import RecordingProviderAdapter

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_ROOT = REPO_ROOT / "configs" / "kernel"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "provider" / "fake_provider_outputs"
GUEST_ID = "guest_brief_decoder"

SCENARIO_ID = "brief_decoder.decode_v1"
INPUT_SCHEMA_REF = "brief_decoder.decode_input_v1"
OUTPUT_SCHEMA_REF = "brief_decoder.decode_output_v1"
OUTPUT_SCHEMA_VERSION = 2
WORKFLOW_VERSION = 3

EXTRACT = "brief_decoder.extract_brief_v1"
DETECT = "brief_decoder.detect_issues_v1"
QUESTIONS = "brief_decoder.generate_questions_v1"
SUMMARY = "brief_decoder.generate_summary_v1"
STEP_ORDER = (EXTRACT, DETECT, QUESTIONS)
MAX_QUESTIONS = 5  # workflows.yaml passes it to A05 explicitly; decode_output_v1 caps at it

BRIEF_TEXT = json.loads(
    (REPO_ROOT / "tests/fixtures/brief_decoder_eval/happy_path_input.json").read_text(
        encoding="utf-8"
    )
)["brief_text"]
WEAK_BRIEF_TEXT = "Need a website. Make it nice."
# Code review finding (me #5): the no_issues test used to send the ambiguous BRIEF_TEXT above --
# the same text the happy-path A04 fixture already flags with 3 issues -- to a scenario whose
# fixtures claim a clean, complete brief. A dedicated, genuinely unambiguous text is required for
# the no_issues fixtures (extract_brief_v1.no_issues.json et al.) to be a faithful A01/A04
# extraction rather than a self-consistent but ungrounded fabrication: it states every A01 field
# explicitly, closes the ambiguity/scope questions BRIEF_TEXT leaves open, and gives a concrete
# deadline and an already-approved budget.
CLEAN_BRIEF_TEXT = (
    "We are a small bakery. We want a website so customers can browse our menu and place cake "
    "orders online; checkout will go through a third-party payment processor, so we are not "
    "building our own payment system. Deliverables: a menu page, an online order form with "
    "checkout, and a contact page. The website must launch by 2026-11-02, in time for the "
    "holiday season. The budget is a fixed $3,000, already approved. The target audience is "
    "local families and small offices in our town who order celebration cakes for birthdays "
    "and other events. Style: clean and minimal, using our existing logo colors of navy and "
    "cream; no other design direction is needed."
)


def _fixture(key: str) -> dict[str, Any]:
    return json.loads((FIXTURE_ROOT / f"{key}.json").read_text(encoding="utf-8"))["response_json"]


def _brief_fixture(key: str) -> dict[str, Any]:
    brief = _fixture(key)
    brief["values"].pop("analysis_language")
    return brief


def _legacy_output(suffix: str = "", brief_text: str = BRIEF_TEXT) -> dict[str, Any]:
    """Shape of a stored result from before the document was built from structured facts."""
    return {
        "brief_text": brief_text,
        "brief": _brief_fixture(EXTRACT + suffix),
        "issues": _fixture(DETECT + suffix)["issues"],
        "questions": _fixture(QUESTIONS + suffix)["questions"],
        "document": _fixture(SUMMARY + suffix),
    }


_NOT_READY = {
    "en": "The brief is not ready to start work.",
    "ru": "Бриф пока не готов к началу работы.",
    "es": "La solicitud aún no está lista para empezar.",
}
_READY = "The brief is ready to start work."
_NO_QUESTIONS = "No clarifying questions were generated for this brief."


def _sections(output: dict[str, Any]) -> dict[str, str]:
    return {section["id"]: section["content"] for section in output["document"]["sections"]}


def _assert_projection(
    output: dict[str, Any],
    presentation: dict[str, Any],
    source: dict[str, Any],
    language: str | None,
    verdict: str,
) -> None:
    assert presentation == {
        "analysis_language": language,
        "ready": not (source["issues"] or source["questions"] or source["brief"]["missing_fields"]),
    }
    for field in ("brief_text", "brief", "issues", "questions"):
        assert output[field] == source[field]

    assert output["document"]["summary"] == verdict
    sections = _sections(output)
    for field, value in source["brief"]["values"].items():
        section = "overview" if field in {"project_goal", "target_audience"} else "key-details"
        for fact in value if isinstance(value, list) else [value]:
            assert fact in sections[section]
    for issue in source["issues"]:
        assert f"- {issue['description']}" in sections["gaps"]
    if source["questions"]:
        assert sections["next-steps"] == "\n".join(
            f"- {question['question']}" for question in source["questions"]
        )


def test_brief_decoder_loads_through_the_real_default_bundle_set() -> None:
    result = build_runtime(config_root=CONFIG_ROOT)

    assert "freelancer_suite" in result.loaded_bundles
    product = result.config_registry.products["brief_decoder"]
    assert set(product.scenarios) == {SCENARIO_ID}

    scenario = result.config_registry.get_scenario(SCENARIO_ID)
    assert scenario is not None
    assert scenario.workflow_id == SCENARIO_ID

    workflow = result.config_registry.get_workflow(SCENARIO_ID)
    assert workflow is not None
    assert workflow.input_schema_ref == INPUT_SCHEMA_REF
    assert workflow.output_schema_ref == OUTPUT_SCHEMA_REF
    assert tuple(
        result.config_registry.get_action_configuration(step.action_config_id).action_type
        for step in workflow.steps
    ) == (
        "text.extract_structured_fields",
        "text.detect_issues_by_taxonomy",
        "text.generate_clarifying_questions",
    )
    assert tuple(step.action_config_id for step in workflow.steps) == STEP_ORDER


@pytest.mark.parametrize(
    "invalid_input",
    [
        {},
        {"brief_text": ""},
        {"brief_text": "   "},
        {"brief_text": " leading space"},
        {"brief_text": "trailing space "},
        {"brief_text": "trailing newline\n"},
        {"brief_text": "\nleading newline"},
        {"brief_text": "x" * 8001},
        {"brief_text": BRIEF_TEXT, "tone": "warm"},
    ],
    ids=[
        "missing",
        "empty",
        "whitespace",
        "leading_space",
        "trailing_space",
        "trailing_newline",
        "leading_newline",
        "too_long",
        "extra_field",
    ],
)
def test_input_schema_is_non_permissive(invalid_input: dict[str, Any]) -> None:
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    definition = registry.get_schema(INPUT_SCHEMA_REF)
    assert definition is not None
    schema = normalize_schema_mapping(definition.schema)

    jsonschema.validate({"brief_text": BRIEF_TEXT}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(invalid_input, schema)


@pytest.mark.parametrize(
    "valid_input",
    [
        "x" * 8000,  # exactly at the max-length boundary
        "Line one of the brief.\nLine two of the brief.",  # a legal internal newline
        BRIEF_TEXT,
    ],
    ids=["max_length_boundary", "internal_newline", "typical"],
)
def test_input_schema_accepts_legitimate_edge_cases(valid_input: str) -> None:
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    definition = registry.get_schema(INPUT_SCHEMA_REF)
    assert definition is not None
    schema = normalize_schema_mapping(definition.schema)

    jsonschema.validate({"brief_text": valid_input}, schema)


def test_output_schema_accepts_the_fixtures_and_rejects_open_shapes() -> None:
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    definition = registry.get_schema(OUTPUT_SCHEMA_REF)
    assert definition is not None
    schema = normalize_schema_mapping(definition.schema)

    for suffix in ("", ".weak_input"):
        jsonschema.validate(_legacy_output(suffix), schema)
    legacy_output = _legacy_output(".weak_input", WEAK_BRIEF_TEXT)
    legacy_output["questions"] = _fixture(QUESTIONS + ".legacy_question_category")["questions"]
    jsonschema.validate(legacy_output, schema)

    no_issues_output = {
        "brief_text": CLEAN_BRIEF_TEXT,
        "brief": _brief_fixture(EXTRACT + ".no_issues"),
        "issues": [],
        "questions": [],
        "document": _fixture(SUMMARY + ".no_issues"),
    }
    jsonschema.validate(no_issues_output, schema)

    valid = _legacy_output()

    def mutated(mutate: Any) -> dict[str, Any]:
        candidate = json.loads(json.dumps(valid))
        mutate(candidate)
        return candidate

    def _swap_first_two_sections(candidate: dict[str, Any]) -> None:
        sections = candidate["document"]["sections"]
        sections[0], sections[1] = sections[1], sections[0]

    invalid_outputs = {
        "unknown_top_level_key": mutated(lambda o: o.update(extra=1)),
        "missing_part": mutated(lambda o: o.pop("document")),
        "presentation_in_storage": mutated(lambda o: o.update(analysis_language="de-DE")),
        "unknown_brief_value": mutated(lambda o: o["brief"]["values"].update(invented="x")),
        "wrong_brief_value_type": mutated(lambda o: o["brief"]["values"].update(deliverables="x")),
        "empty_string_brief_value": mutated(lambda o: o["brief"]["values"].update(budget="")),
        "empty_array_brief_value": mutated(lambda o: o["brief"]["values"].update(deliverables=[])),
        "unknown_missing_field": mutated(lambda o: o["brief"]["missing_fields"].append("invented")),
        "category_outside_taxonomy": mutated(lambda o: o["issues"][0].update(category="other")),
        "unknown_question_key": mutated(lambda o: o["questions"][0].update(extra=1)),
        "question_category_outside_taxonomy": mutated(
            lambda o: o["questions"][0].update(category="other")
        ),
        # Code review finding (me #8): stored results are re-validated against this schema only,
        # not A01's/A05's cross-validators, so their invariants must hold here too.
        "field_both_present_and_missing": mutated(
            lambda o: o["brief"]["missing_fields"].append("budget")
        ),
        "duplicate_missing_field": mutated(
            lambda o: o["brief"]["missing_fields"].append("target_audience")
        ),
        "field_absent_from_values_and_missing_fields": mutated(
            lambda o: o["brief"].update(missing_fields=[])
        ),
        "confidence_for_unpopulated_field": mutated(
            lambda o: o["brief"]["confidence"].update(target_audience=0.5)
        ),
        "questions_without_issues": mutated(lambda o: o.update(issues=[])),
        "too_many_questions": mutated(
            lambda o: o.update(questions=[o["questions"][0]] * (MAX_QUESTIONS + 1))
        ),
        "empty_document": mutated(lambda o: o["document"].update(sections=[])),
        # Code review finding (me #1): document.sections must be exactly the product's own four
        # sections, in order, with fixed ids/titles -- not an open-ended array A10 has no
        # cross-validator for.
        "document_section_with_arbitrary_id": mutated(
            lambda o: o["document"]["sections"][0].update(id="random", title="Random")
        ),
        "document_missing_a_section": mutated(lambda o: o["document"]["sections"].pop()),
        "document_sections_reordered": mutated(_swap_first_two_sections),
        # Code review finding (me #5): generate_summary.v1.md requires metadata.kind = "list" on
        # key-details and next-steps unconditionally -- the schema used to leave metadata
        # optional and, when present, open to any of the 5 kind values.
        # Code review finding (me #6): free-form canonical strings were `minLength: 1` only, so a
        # whitespace-only value passed -- A01/A04/A05 and their validators don't reject it either.
        "whitespace_brief_value": mutated(lambda o: o["brief"]["values"].update(budget="   ")),
        "whitespace_deliverable_item": mutated(
            lambda o: o["brief"]["values"].update(deliverables=[" "])
        ),
        "whitespace_issue_description": mutated(lambda o: o["issues"][0].update(description=" ")),
        "whitespace_issue_evidence": mutated(lambda o: o["issues"][0].update(evidence="\n")),
        "whitespace_question": mutated(lambda o: o["questions"][0].update(question="  ")),
        "whitespace_question_rationale": mutated(lambda o: o["questions"][0].update(rationale=" ")),
        "key_details_missing_metadata": mutated(
            lambda o: o["document"]["sections"][1].pop("metadata")
        ),
        "key_details_wrong_kind": mutated(
            lambda o: o["document"]["sections"][1].update(metadata={"kind": "table"})
        ),
        "next_steps_missing_metadata": mutated(
            lambda o: o["document"]["sections"][3].pop("metadata")
        ),
        "next_steps_wrong_kind": mutated(
            lambda o: o["document"]["sections"][3].update(metadata={"kind": "note"})
        ),
    }
    validator = jsonschema.validators.validator_for(schema)(schema)
    for name, candidate in invalid_outputs.items():
        assert not validator.is_valid(candidate), name


@pytest.fixture
def app(platform_api_app_factory):
    return platform_api_app_factory(guest_id=GUEST_ID)


def _start(app: Any, request_platform_api, brief_text: str) -> httpx.Response:
    return asyncio.run(
        request_platform_api(
            app,
            "POST",
            f"/v1/products/brief_decoder/scenarios/{SCENARIO_ID}/start",
            json={
                "frontend_id": "web_mirror",
                "guest_id": GUEST_ID,
                "input": {"brief_text": brief_text},
            },
            request_id="req_brief_decoder_start",
        )
    )


def _run_worker(session_factory: SessionFactory, adapter: FakeProviderAdapter) -> Any:
    worker = build_worker(
        session_factory=session_factory,
        config_root=CONFIG_ROOT,
        provider_adapters={"fake": adapter},
    )
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()
    return processed


def _provider_call_count(session_factory: SessionFactory, *, job_id: str) -> int:
    with transaction_boundary(session_factory) as session:
        return session.execute(
            sa.select(sa.func.count())
            .select_from(provider_calls_table)
            .where(provider_calls_table.c.job_id == job_id)
        ).scalar_one()


def _run_to_result(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
    brief_text: str,
    adapter: FakeProviderAdapter,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    started = _start(app, request_platform_api, brief_text).json()
    processed = _run_worker(session_factory, adapter)
    assert processed is not None
    assert processed.id == started["job_id"]
    assert processed.status is JobStatus.succeeded, (
        processed.error_code,
        processed.error_message_safe,
    )
    assert processed.result_artifact_id is not None

    session_body = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/scenario-sessions/{started['scenario_session_id']}",
            request_id="req_brief_decoder_session",
        )
    ).json()
    assert session_body["status"] == "completed"
    assert session_body["current_checkpoint_id"] == RESULT_READY_CHECKPOINT_ID
    assert session_body["allowed_next_actions"] == ["copy_result"]

    result = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/results/{processed.result_artifact_id}",
            request_id="req_brief_decoder_result",
        )
    )
    assert result.status_code == HTTPStatus.OK
    body = result.json()
    assert body["schema_ref"] == OUTPUT_SCHEMA_REF
    assert body["schema_version"] == OUTPUT_SCHEMA_VERSION
    schema = build_runtime(config_root=CONFIG_ROOT).config_registry.get_schema(OUTPUT_SCHEMA_REF)
    assert schema is not None
    jsonschema.validate(body["output"], normalize_schema_mapping(schema.schema))
    assert_issue_evidence(body["output"]["issues"], brief_text)
    return started, body["output"], body["presentation"]


def test_happy_path_projects_the_three_step_result(
    app: Any, request_platform_api, session_factory: SessionFactory
) -> None:
    adapter = RecordingProviderAdapter(FIXTURE_ROOT)
    started, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, BRIEF_TEXT, adapter
    )

    assert tuple(call.action_config_id for call in adapter.calls) == STEP_ORDER
    assert tuple(call.step_id for call in adapter.calls) == (
        "extract",
        "detect_issues",
        "generate_questions",
    )
    _assert_projection(output, presentation, _legacy_output(), "en", _NOT_READY["en"])
    assert output["issues"][2]["evidence"] == "let customers order cakes online."

    # Code review finding (round #1 xhigh #2): the call sequence alone doesn't prove each step
    # received the *right* data -- a mapping swapped between steps could still leave every
    # fixture output valid. Assert the resolved input payload per step instead.
    extract_input, detect_input, questions_input = (adapter.input_payload(i) for i in range(3))
    assert extract_input["source_text"] == BRIEF_TEXT
    assert extract_input["strict"] is True
    assert detect_input["source_text"] == BRIEF_TEXT  # not steps.extract.output -- order-only
    detected_issues = _fixture(DETECT)["issues"]
    assert questions_input["issues"] == detected_issues
    assert questions_input["context"] == BRIEF_TEXT
    assert questions_input["max_questions"] == MAX_QUESTIONS

    # The one next action this product allows is recorded through the generic endpoint.
    response = asyncio.run(
        request_platform_api(
            app,
            "POST",
            f"/v1/scenario-sessions/{started['scenario_session_id']}/next-actions/copy_result",
            json={"checkpoint_id": RESULT_READY_CHECKPOINT_ID},
            request_id="req_brief_decoder_next_action",
        )
    )
    assert response.status_code == HTTPStatus.OK
    with transaction_boundary(session_factory) as session:
        event = (
            session.execute(
                sa.select(event_log_table).where(
                    event_log_table.c.event_type == "client.next_action_clicked"
                )
            )
            .mappings()
            .one()
        )
    assert event["scenario_session_id"] == started["scenario_session_id"]
    assert event["properties"] == {
        "checkpoint_id": RESULT_READY_CHECKPOINT_ID,
        "next_action_id": "copy_result",
    }


@pytest.mark.parametrize(
    "family", ["pending-budget", "unstated-budget", "settled-inputs", "pending-access"],
)
def test_extracted_budget_and_client_conditions_reach_key_details(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path, family: str,
) -> None:
    fixture_path = REPO_ROOT / "tests/fixtures/brief_decoder_eval/extraction_facts.json"
    cases = json.loads(fixture_path.read_text(encoding="utf-8"))["cases"]
    (case,) = (case for case in cases if case["id"] == f"{family}-en")
    source = case["input"]["brief_text"]
    values: dict[str, Any] = {"deliverables": ["Six articles about the clinic for the website."]}
    if family in {"pending-budget", "unstated-budget"}:
        values["constraints"] = [
            "The client will provide the approved outlines.",
            "The client will provide the photos.",
            "Publish only after medical sign-off.",
        ]
        if family == "pending-budget":
            evidence = "The budget awaits approval."
            values["budget"] = evidence
            category = "budget_risk"
            description = "The budget is still awaiting approval."
            question = "When will the budget be approved?"
        else:
            evidence = "We will explain communication and revision arrangements as we go."
            category = "missing_information"
            description = "The communication and revision arrangements are still open."
            question = "How will feedback and revisions be coordinated?"
    else:
        values.update(
            project_goal="Explain the clinic's services.",
            target_audience="First-time clinic patients.",
            deliverables=["Six 600-word articles."],
            deadline="Drafting starts on 3 March 2027. Delivery by 31 March 2027.",
            budget="The fixed fee is EUR 1,800, payable within 14 days of delivery.",
            constraints=[
                "The client has uploaded the approved outlines.",
                "The client has uploaded the photos.",
                "The client has uploaded the style guide.",
                "Deliver the articles in the publishing workspace.",
                "Both the medical director and marketing lead must review every article.",
                "Additional rounds, new topics, and rewrites are excluded.",
            ],
        )
        if family == "settled-inputs":
            values["constraints"].append("The client has granted the freelancer workspace access.")
            evidence = (
                "The response window for consolidated feedback after each draft "
                "is the only decision still open"
            )
            category = "missing_information"
            description = "The consolidated feedback window is still open."
            question = "Within how many days of each draft will consolidated feedback be due?"
        else:
            evidence = "We still need to grant you access to the workspace before drafting starts."
            values["constraints"].extend([
                evidence,
                "Consolidated feedback is due within two business days after each draft.",
            ])
            category = "timeline_risk"
            description = "The client still needs to grant workspace access before drafting starts."
            question = "When will you grant workspace access?"

    brief = {
        "values": values,
        "missing_fields": [
            field for field in _brief_fixture(EXTRACT + ".no_issues")["values"] if field not in values
        ],
        "confidence": dict.fromkeys(values, 0.9),
    }
    issues = [{
        "category": category, "description": description, "evidence": evidence, "severity": "high",
    }]
    questions = [{
        "question": question, "rationale": description, "priority": "high",
        "category": category, "source_issue_index": 0,
    }]
    responses = (
        {
            **brief,
            "values": {**values, "analysis_language": "en"},
            "confidence": {**brief["confidence"], "analysis_language": 1},
        },
        {"issues": issues},
        {"questions": questions},
    )
    for action, response in zip(STEP_ORDER, responses, strict=True):
        (tmp_path / f"{action}.json").write_text(
            json.dumps({"response_json": response}), encoding="utf-8",
        )

    adapter = RecordingProviderAdapter(tmp_path)
    _, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, source, adapter,
    )
    assert adapter.input_payload(0)["source_text"] == source
    assert adapter.input_payload(2)["issues"] == issues
    _assert_projection(
        output,
        presentation,
        {"brief_text": source, "brief": brief, "issues": issues, "questions": questions},
        "en", _NOT_READY["en"],
    )
    sections = _sections(output)
    assert tuple(sections) == ("overview", "key-details", "gaps", "next-steps")
    detail_lines = sections["key-details"].splitlines()
    assert [line for line in detail_lines if line.startswith("Budget:")] == (
        [f"Budget: {values['budget']}"] if "budget" in values else []
    )
    assert detail_lines[detail_lines.index("Constraints:") + 1:] == [
        f"- {condition}" for condition in values["constraints"]
    ]


def test_evidence_guard_rejects_changed_quote_case() -> None:
    issues = _fixture(DETECT)["issues"]
    assert_issue_evidence(issues, BRIEF_TEXT)
    issues[2]["evidence"] = "Let customers order cakes online."
    with pytest.raises(AssertionError):
        assert_issue_evidence(issues, BRIEF_TEXT)


def test_weak_input_fixtures_are_reachable_end_to_end(
    app: Any, request_platform_api, session_factory: SessionFactory
) -> None:
    adapter = RecordingProviderAdapter(
        FIXTURE_ROOT, variants={step: ".weak_input" for step in STEP_ORDER}
    )
    _, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, WEAK_BRIEF_TEXT, adapter
    )

    assert tuple(call.action_config_id for call in adapter.calls) == STEP_ORDER
    expected = _legacy_output(".weak_input", WEAK_BRIEF_TEXT)
    _assert_projection(output, presentation, expected, "en", _NOT_READY["en"])
    assert output["brief"]["missing_fields"]  # a vague brief reports gaps instead of failing
    assert adapter.input_payload(2)["context"] == WEAK_BRIEF_TEXT


@pytest.mark.parametrize(
    ("language", "values", "issue_description", "legacy_fact", "verdict"),
    [
        pytest.param(
            "ru",
            {
                "project_goal": "Озвучить курс на русском",
                "deliverables": ["Готовые аудиофайлы"],
                "deadline": (
                    "Заказчик передаёт сценарий 7 октября 2026 в 12:00 UTC+3. "
                    "Если он поступит вовремя, аудио сдаём 13 октября 2026 в 18:00 UTC+3. "
                    "При задержке дату сдачи пересогласуем."
                ),
                "constraints": [
                    "Лицензия на аудио для курса на два года",
                    "Без рекламы и обучения ИИ",
                    "Без переписывания текста после записи и без музыки",
                ],
            },
            "Согласование сценария ещё не завершено.",
            "Заказчик получает текст. Лицензия на текст.",
            _NOT_READY["ru"],
            id="B05",
        ),
        pytest.param(
            "ru",
            {
                "project_goal": "Запустить сайт на Tilda",
                "constraints": ["Домен уже есть", "Без онлайн-оплаты", "Без личного кабинета"],
            },
            "Доступ к Tilda ещё не выдан.",
            "Домена нет.",
            _NOT_READY["ru"],
            id="B01",
        ),
        pytest.param(
            "de-DE",
            {"project_goal": "Eine Website für die Bäckerei erstellen"},
            "Die Anforderungen sind unklar.",
            "Die Website ist bereits fertig.",
            "Das Briefing ist noch nicht bereit für den Arbeitsbeginn.",
            id="German-preview",
        ),
    ],
)
def test_document_and_preview_use_structured_sources_for_new_and_stored_results(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path,
    language: str, values: dict[str, Any], issue_description: str, legacy_fact: str, verdict: str,
) -> None:
    all_fields = _brief_fixture(EXTRACT + ".no_issues")["values"]
    brief = {
        "values": values,
        "missing_fields": [field for field in all_fields if field not in values],
    }
    issue = {
        "category": "missing_information",
        "description": issue_description,
        "severity": "high",
    }
    questions = []
    if language == "ru":
        questions.append({
            **_fixture(QUESTIONS + ".weak_input")["questions"][0],
            "question": "Когда уточните детали?\n  Кто сможет подтвердить?",
        })
    source = "\n".join(
        text
        for value in values.values()
        for text in (value if isinstance(value, list) else [value])
    )
    legacy = {
        **_legacy_output(".weak_input", source),
        "brief": brief,
        "issues": [issue],
        "questions": questions,
    }
    stale_document = legacy["document"]
    stale_document["summary"] = legacy_fact if language == "de-DE" else _READY
    for section in stale_document["sections"]:
        section["content"] = legacy_fact
    extraction = {**brief, "values": {**values, "analysis_language": language}}
    responses = (extraction, {"issues": [issue]}, {"questions": questions})
    for action, response in zip(STEP_ORDER, responses, strict=True):
        (tmp_path / f"{action}.json").write_text(
            json.dumps({"response_json": response}), encoding="utf-8"
        )

    adapter = RecordingProviderAdapter(tmp_path)
    started, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, source, adapter
    )
    assert tuple(call.action_config_id for call in adapter.calls) == STEP_ORDER
    _assert_projection(output, presentation, legacy, language, verdict)
    assert all(legacy_fact not in text for text in _sections(output).values())
    if language == "de-DE":
        assert _sections(output)["next-steps"] == (
            "Für dieses Briefing wurden keine Rückfragen erstellt."
        )

    with transaction_boundary(session_factory) as session:
        artifact_id, content, metadata = session.execute(
            sa.select(
                artifacts_table.c.id, artifacts_table.c.content_json, artifacts_table.c.metadata
            )
            .join(jobs_table, jobs_table.c.result_artifact_id == artifacts_table.c.id)
            .where(jobs_table.c.id == started["job_id"])
        ).one()
        assert (content, metadata["presentation"], metadata["workflow_version"]) == (
            output, presentation, WORKFLOW_VERSION,
        )


    def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
        return asyncio.run(
            request_platform_api(app, method, path, request_id="req_legacy_preview", **kwargs)
        )

    response = call("POST", "/v1/handoffs", json={
        "handoff_definition_id": "brief_decoder_to_acceptance_builder_v1",
        "source_scenario_session_id": started["scenario_session_id"],
        "source_artifact_id": artifact_id,
    })
    assert response.status_code == HTTPStatus.OK
    created = response.json()
    path = f"/v1/handoffs/{created['handoff_token']}"
    expected_preview = {"summary": verdict, "missing_fields": brief["missing_fields"]}
    assert call("GET", path).json()["preview"] == {
        **expected_preview, "presentation": presentation,
    }
    # Restore a v2 artifact and the already-open consent that reused its generated summary.
    with transaction_boundary(session_factory) as session:
        assert session.execute(
            sa.select(product_handoffs_table.c.preview_payload)
            .where(product_handoffs_table.c.id == created["handoff_id"])
        ).scalar_one() == expected_preview
        metadata.pop("presentation")
        session.execute(
            sa.update(jobs_table)
            .where(jobs_table.c.id == started["job_id"])
            .values(workflow_version=2)
        )
        session.execute(
            sa.update(artifacts_table)
            .where(artifacts_table.c.id == artifact_id)
            .values(content_json=legacy, metadata={**metadata, "workflow_version": 2})
        )
        session.execute(
            sa.update(product_handoffs_table)
            .where(product_handoffs_table.c.id == created["handoff_id"])
            .values(preview_payload={**expected_preview, "summary": _READY})
        )

    result = call("GET", f"/v1/results/{artifact_id}")
    assert result.status_code == HTTPStatus.OK
    restored = result.json()["output"]
    restored_presentation = result.json()["presentation"]
    _assert_projection(restored, restored_presentation, legacy, None, _NOT_READY["en"])
    restored_sections = _sections(restored)
    assert all(legacy_fact not in text for text in restored_sections.values())
    if language == "de-DE":
        assert restored_sections["next-steps"] == _NO_QUESTIONS
    assert call("GET", path).json()["preview"] == {
        **expected_preview,
        "summary": restored["document"]["summary"],
        "presentation": restored_presentation,
    }


def test_distinct_questions_for_one_issue_keep_result_and_document_order(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path
) -> None:
    coordination = (
        "We still need to decide who resolves conflicting feedback, how to send consolidated "
        "feedback, and which revision rounds and changes are included."
    )
    workspace = "We must grant clinic workspace access before work starts, but it is still pending."
    constraints = [
        "We will provide approved outlines and photos.",
        "The medical director and marketing lead must review every article.",
        "Publish only after medical sign-off.",
        workspace,
    ]
    goal = "We want to explain our services."
    deliverable = "We need six articles about our clinic for the website."
    source = " ".join([goal, deliverable, *constraints, coordination])
    values = {
        "project_goal": goal,
        "deliverables": [deliverable],
        "constraints": constraints,
    }
    brief = {"values": values, "missing_fields": ["deadline", "budget", "target_audience"]}
    issues = [
        {
            "category": "ambiguity",
            "description": "Disagreement resolution, feedback delivery, and revisions are open.",
            "severity": "medium",
            "evidence": coordination,
        },
        {
            "category": "missing_information",
            "description": "The freelancer still needs access to the clinic workspace to start.",
            "severity": "high",
            "evidence": workspace,
        },
    ]
    questions = [
        {
            "category": "missing_information",
            "priority": "high",
            "source_issue_index": 1,
            "question": "Who can grant access to the clinic workspace before work starts?",
            "rationale": "Workspace access is required before work can begin.",
        },
        {
            "category": "ambiguity",
            "priority": "medium",
            "source_issue_index": 0,
            "question": (
                "If the medical director and marketing lead disagree, "
                "who should resolve their feedback?"
            ),
            "rationale": "A decision owner keeps conflicting comments from delaying review.",
        },
        {
            "category": "ambiguity",
            "priority": "medium",
            "source_issue_index": 0,
            "question": "How will you send consolidated feedback on each article?",
            "rationale": "A delivery method helps the freelancer work from the agreed feedback.",
        },
        {
            "category": "ambiguity",
            "priority": "medium",
            "source_issue_index": 0,
            "question": "Which revision rounds and types of changes are included?",
            "rationale": "Agreeing on the included revisions helps bound the work.",
        },
    ]
    extraction = {**brief, "values": {**values, "analysis_language": "en"}}
    responses = (extraction, {"issues": issues}, {"questions": questions})
    for action, response in zip(STEP_ORDER, responses, strict=True):
        (tmp_path / f"{action}.json").write_text(
            json.dumps({"response_json": response}), encoding="utf-8"
        )

    adapter = RecordingProviderAdapter(tmp_path)
    _, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, source, adapter
    )

    assert tuple(call.action_config_id for call in adapter.calls) == STEP_ORDER
    questions_input = adapter.input_payload(2)
    assert questions_input["issues"] == issues
    assert questions_input["context"] == source
    assert questions_input["max_questions"] == MAX_QUESTIONS
    _assert_projection(
        output,
        presentation,
        {"brief_text": source, "brief": brief, "issues": issues, "questions": questions},
        "en",
        _NOT_READY["en"],
    )


@pytest.mark.parametrize(
    "brief_text",
    [
        "asdf ::: 12345 !!!",
        "Рецепт борща: свёкла, капуста, говядина. Варить два часа.",
    ],
)
def test_missing_task_marker_publishes_with_original_brief_and_empty_questions(
    app: Any, request_platform_api, session_factory: SessionFactory, brief_text: str
) -> None:
    suffix = ".missing_task"
    adapter = RecordingProviderAdapter(FIXTURE_ROOT, variants=dict.fromkeys(STEP_ORDER, suffix))
    _, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, brief_text, adapter
    )

    assert tuple(call.action_config_id for call in adapter.calls) == STEP_ORDER
    _assert_projection(
        output, presentation, _legacy_output(suffix, brief_text), "en", _NOT_READY["en"]
    )
    assert output["brief_text"] == brief_text
    (issue,) = output["issues"]
    assert issue["category"] == "missing_task_description"
    assert issue["severity"] == "high"
    assert "evidence" not in issue
    assert output["questions"] == []
    assert adapter.input_payload(1)["source_text"] == brief_text
    assert adapter.input_payload(2)["issues"] == output["issues"]
    assert _sections(output)["next-steps"] == _NO_QUESTIONS


def test_question_generation_rejects_issue_only_category_on_valid_brief(
    app: Any, request_platform_api, session_factory: SessionFactory
) -> None:
    suffix = ".weak_input"
    variants = dict.fromkeys(STEP_ORDER, suffix)
    variants[QUESTIONS] = ".legacy_question_category"
    adapter = RecordingProviderAdapter(FIXTURE_ROOT, variants=variants)
    started = _start(app, request_platform_api, WEAK_BRIEF_TEXT)
    assert started.status_code == HTTPStatus.OK
    processed = _run_worker(session_factory, adapter)

    assert processed is not None and processed.status is JobStatus.failed
    assert processed.result_artifact_id is None
    assert tuple(call.action_config_id for call in adapter.calls) == (EXTRACT, DETECT, QUESTIONS)
    assert "missing_task_description" not in adapter.input_payload(2)["taxonomy"]


def test_no_issues_skips_question_generation_and_still_produces_a_consistent_document(
    app: Any, request_platform_api, session_factory: SessionFactory
) -> None:
    adapter = RecordingProviderAdapter(
        FIXTURE_ROOT,
        variants={EXTRACT: ".no_issues", DETECT: ".no_issues"},
    )
    _, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, CLEAN_BRIEF_TEXT, adapter
    )

    assert tuple(call.action_config_id for call in adapter.calls) == (EXTRACT, DETECT)
    assert adapter.input_payload(0)["source_text"] == CLEAN_BRIEF_TEXT
    assert adapter.input_payload(1)["source_text"] == CLEAN_BRIEF_TEXT
    expected = {
        "brief_text": CLEAN_BRIEF_TEXT,
        "brief": _brief_fixture(EXTRACT + ".no_issues"),
        "issues": [],
        "questions": [],
    }
    _assert_projection(output, presentation, expected, "en", _READY)
    assert _sections(output)["next-steps"] == _NO_QUESTIONS


@pytest.mark.parametrize("brief_text", ["", "   ", " padded "], ids=["empty", "blank", "untrimmed"])
def test_invalid_brief_text_is_rejected_at_start_before_any_job_or_provider_call(
    app: Any, request_platform_api, session_factory: SessionFactory, brief_text: str
) -> None:
    # Code review finding (ANY-601): start_session() now validates the input against the
    # workflow's input schema, so an invalid payload is rejected at /start (422) before any
    # job is queued or quota consumed -- it no longer reaches the worker at all.
    response = _start(app, request_platform_api, brief_text)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.text
    assert response.json()["error"]["code"] == "scenario_input_invalid"

    adapter = RecordingProviderAdapter(FIXTURE_ROOT)
    assert _run_worker(session_factory, adapter) is None  # no job was queued
    assert adapter.calls == []
    with transaction_boundary(session_factory) as session:
        count = session.execute(sa.select(sa.func.count()).select_from(provider_calls_table))
        assert count.scalar_one() == 0


def test_handoff_to_acceptance_builder_feeds_the_original_brief_to_the_draft(
    app: Any, request_platform_api, session_factory: SessionFactory
) -> None:
    """ANY-26: create -> safe preview -> accept queues acceptance_builder.draft_v1 immediately, and
    the target's extraction receives the caller's original brief (not the readiness summary)."""
    started = _start(app, request_platform_api, BRIEF_TEXT).json()
    processed = _run_worker(session_factory, RecordingProviderAdapter(FIXTURE_ROOT))
    assert processed is not None and processed.status is JobStatus.succeeded

    def call(method: str, path: str, **kwargs: Any) -> httpx.Response:
        return asyncio.run(
            request_platform_api(app, method, path, request_id="req_handoff", **kwargs)
        )

    created = call(
        "POST",
        "/v1/handoffs",
        json={
            "handoff_definition_id": "brief_decoder_to_acceptance_builder_v1",
            "source_scenario_session_id": started["scenario_session_id"],
            "source_artifact_id": processed.result_artifact_id,
        },
    )
    assert created.status_code == HTTPStatus.OK, created.text
    token = created.json()["handoff_token"]

    preview = call("GET", f"/v1/handoffs/{token}").json()["preview"]
    assert preview == {
        "summary": _NOT_READY["en"],
        "missing_fields": _fixture(EXTRACT)["missing_fields"],
        "presentation": {"analysis_language": "en", "ready": False},
    }

    accepted = call("POST", f"/v1/handoffs/{token}/accept", json={})
    assert accepted.status_code == HTTPStatus.OK, accepted.text
    with transaction_boundary(session_factory) as session:
        target = session.execute(
            sa.select(scenario_sessions_table.c.scenario_id).where(
                scenario_sessions_table.c.id == accepted.json()["target_scenario_session_id"]
            )
        ).scalar_one()
        job = session.execute(
            sa.select(jobs_table.c.workflow_id, jobs_table.c.status).where(
                jobs_table.c.id == accepted.json()["target_job_id"]
            )
        ).one()
    assert target == "acceptance_builder.draft_v1"
    assert tuple(job) == ("acceptance_builder.draft_v1", JobStatus.created)

    target_adapter = RecordingProviderAdapter(FIXTURE_ROOT)
    target_job = _run_worker(session_factory, target_adapter)
    assert target_job is not None and target_job.id == accepted.json()["target_job_id"]
    assert target_job.status is JobStatus.succeeded, target_job.error_message_safe
    assert target_adapter.input_payload(0)["source_text"] == BRIEF_TEXT


_HISTORICAL_RECIPE_ID = "ANY761-BD-RU-borscht"


@pytest.mark.parametrize(
    "case",
    [case for case in golden_cases("brief_decoder") if case["id"] != _HISTORICAL_RECIPE_ID],
    ids=lambda case: case["id"],
)
def test_multilingual_canonical_output_and_original_language_source(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path,
    case: dict[str, Any],
) -> None:
    expected = write_provider_fixtures(tmp_path, case)
    language = case["expected_language"]
    adapter = RecordingProviderAdapter(tmp_path)
    source = case["input"]["brief_text"]
    _, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, source, adapter
    )
    _assert_projection(output, presentation, expected, language, _NOT_READY[language])
    assert adapter.input_payload(0)["source_text"] == source
    assert adapter.input_payload(1)["source_text"] == source
    assert adapter.input_payload(2)["context"] == source


def test_historical_recipe_replay_rejects_added_quote_wrappers(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path,
) -> None:
    case = next(
        case for case in golden_cases("brief_decoder") if case["id"] == _HISTORICAL_RECIPE_ID
    )
    expected = write_provider_fixtures(tmp_path, case)
    source = case["input"]["brief_text"]
    adapter = RecordingProviderAdapter(tmp_path)
    evidence = expected["issues"][1]["evidence"]
    assert evidence == "«Варить два часа.»"
    assert evidence not in source
    assert evidence[1:-1] in source

    started = _start(app, request_platform_api, source)
    assert started.status_code == HTTPStatus.OK
    processed = _run_worker(session_factory, adapter)
    assert processed is not None
    assert processed.id == started.json()["job_id"]
    assert processed.status is JobStatus.failed
    assert processed.error_code == "structured_output_validation_failed"
    assert processed.result_artifact_id is None
    assert tuple(call.action_config_id for call in adapter.calls) == (EXTRACT, DETECT)
    assert adapter.input_payload(0)["source_text"] == source
    assert adapter.input_payload(1)["source_text"] == source
    with transaction_boundary(session_factory) as session:
        debug = session.execute(
            sa.select(artifacts_table).where(
                artifacts_table.c.job_id == processed.id,
                artifacts_table.c.artifact_type == "structured_output_debug_raw",
            )
        ).mappings().one()
    assert debug["metadata"]["reason"] == "issue_evidence_must_be_contiguous_source_excerpt"


def test_authored_verbatim_evidence_and_silence(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path,
) -> None:
    fixture = REPO_ROOT / "tests/fixtures/brief_decoder_eval/any609_verbatim_evidence.json"
    expected = json.loads(fixture.read_text(encoding="utf-8"))
    extraction = {
        **expected["brief"],
        "values": {**expected["brief"]["values"], "analysis_language": "ru"},
    }
    responses = (extraction, {"issues": expected["issues"]}, {"questions": expected["questions"]})
    for action, response in zip(STEP_ORDER, responses, strict=True):
        (tmp_path / f"{action}.json").write_text(
            json.dumps({"response_json": response}, ensure_ascii=False), encoding="utf-8"
        )
    source = expected["brief_text"]
    adapter = RecordingProviderAdapter(tmp_path)
    _, output, presentation = _run_to_result(
        app, request_platform_api, session_factory, source, adapter
    )
    _assert_projection(output, presentation, expected, "ru", _NOT_READY["ru"])
    brief = output["brief"]
    assert set(brief["missing_fields"]) == {"deadline", "budget"}
    assert {"deadline", "budget"}.isdisjoint(brief["values"])
    assert {"deadline", "budget"}.isdisjoint(brief["confidence"])
    assert "Уточнить у заказчика: срок, бюджет." in _sections(output)["gaps"].splitlines()
    timeline, budget = output["issues"]
    assert timeline["category"] == "timeline_risk"
    assert timeline["evidence"] == "Дата запуска пока не согласована."
    assert budget["category"] == "budget_risk"
    assert "evidence" not in budget
    assert adapter.input_payload(1)["source_text"] == source
