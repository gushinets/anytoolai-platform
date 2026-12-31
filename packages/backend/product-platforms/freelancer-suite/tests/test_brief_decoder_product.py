"""ANY-232 full-check-covered deeper evidence for the brief_decoder product: config-graph shape,
renderer-contract agreement, fixture/schema agreement, mapping-path safety, and the "product code
contains no PydanticAI/LiteLLM/provider SDK/model-string usage" acceptance criterion.

Reads raw YAML/JSON instead of ConfigLoader -- ATAI007 forbids product-platforms code, tests
included, from importing anytoolai_platform_core (same reason as
test_client_update_writer_product.py). Config-load through the real composition boundary and the
end-to-end runs live in
apps/platform-api/tests/test_brief_decoder_bundle.py (quick-check).
"""

from __future__ import annotations

import importlib.util
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from anytoolai_freelancer_suite.bundle import FreelancerSuiteBundle
from anytoolai_platform_sdk.contracts import HandoffDefinition

from tests.support.brief_language import (
    BRIEF_DETAIL_FIELDS,
    CANONICAL,
    EMPTY_BRIEF_DETAILS,
    DocumentLanguage,
    assert_brief_overview,
    assert_issue_evidence,
    assert_summary_matches_sources,
    assert_summary_readiness,
    labeled_brief_value,
)

REPO_ROOT = Path(__file__).resolve().parents[5]
KERNEL_DIR = REPO_ROOT / "configs" / "kernel"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "provider" / "fake_provider_outputs"
(PRODUCT_DIR,) = (
    root for root in FreelancerSuiteBundle().config_roots() if root.name == "brief_decoder"
)

WORKFLOW_ID = "brief_decoder.decode_v1"
WORKFLOW_VERSION = 3
STEP_ACTION_TYPES = (
    "text.extract_structured_fields",
    "text.detect_issues_by_taxonomy",
    "text.generate_clarifying_questions",
)
# fixture stem -> kernel schema its response_json must satisfy (the atom's own output schema)
FIXTURE_KERNEL_SCHEMAS = {
    "brief_decoder.extract_brief_v1": "kernel.schemas.extract_output_v1",
    "brief_decoder.detect_issues_v1": "kernel.schemas.issue_detection_output_v1",
    "brief_decoder.generate_questions_v1": "kernel.schemas.generate_questions_output_v1",
    "brief_decoder.generate_summary_v1": "kernel.schemas.generate_document_output_v1",
}


def _load_test_support_module() -> Any:
    # Dynamic-load by explicit path, same pattern test_client_update_writer_product.py and
    # test_proposal_ai_product.py already use for this shared module (round #2 code review,
    # finding #2: this file used to duplicate _load_validate_architecture_module()/
    # FORBIDDEN_TOKENS/_load_yaml() verbatim instead of loading _test_support.py like its
    # siblings already do).
    path = Path(__file__).resolve().parent / "_test_support.py"
    spec = importlib.util.spec_from_file_location("freelancer_suite_test_support", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_test_support = _load_test_support_module()
FORBIDDEN_TOKENS = _test_support.FORBIDDEN_PROVIDER_TERMS


def _forbidden_token_pattern(token: str) -> re.Pattern[str]:
    if re.fullmatch(r"[A-Za-z_]+", token):
        return re.compile(rf"\b{re.escape(token)}\b", re.IGNORECASE)
    return re.compile(re.escape(token), re.IGNORECASE)


def _load_yaml(relative_path: str) -> dict[str, Any]:
    return _test_support.load_yaml(PRODUCT_DIR, relative_path)


def _load_schema(schema_ref: str) -> dict[str, Any]:
    if schema_ref.startswith("kernel."):
        manifest_dir = KERNEL_DIR
        manifest = yaml.safe_load((manifest_dir / "schemas.yaml").read_text(encoding="utf-8"))
    else:
        manifest_dir = PRODUCT_DIR
        manifest = _load_yaml("schemas.yaml")
    (entry,) = (item for item in manifest["schemas"] if item["schema_ref"] == schema_ref)
    return json.loads((manifest_dir / entry["file_path"]).read_text(encoding="utf-8"))


def _workflow() -> dict[str, Any]:
    (workflow,) = _load_yaml("workflows.yaml")["workflows"]
    return workflow


def _steps() -> dict[str, dict[str, Any]]:
    return {step["step_id"]: step for step in _workflow()["steps"]}


def _literal(value: str) -> Any:
    assert value.startswith("literal:"), value
    return json.loads(value[len("literal:") :])


def _registered_extraction_prompt() -> str:
    action_config_id = _steps()["extract"]["action_config_id"]
    (action_config,) = (
        entry
        for entry in _load_yaml("action_configs.yaml")["action_configs"]
        if entry["action_config_id"] == action_config_id
    )
    (prompt,) = (
        entry
        for entry in _load_yaml("prompts.yaml")["prompts"]
        if entry["prompt_ref"] == action_config["prompt_ref"]
    )
    template = (PRODUCT_DIR / prompt["template_path"]).read_text(encoding="utf-8")
    return " ".join(template.split())


def _fixture_response(stem: str) -> dict[str, Any]:
    path = FIXTURE_ROOT / f"{stem}.json"
    response = json.loads(path.read_text(encoding="utf-8"))["response_json"]
    if stem.startswith("brief_decoder.extract_brief_v1"):
        response["values"].pop("analysis_language")
    return response


def _override_fixture_responses(monkeypatch, responses):
    original = _fixture_response
    monkeypatch.setitem(
        globals(), "_fixture_response",
        lambda name: responses[name] if name in responses else original(name),
    )


def test_product_directory_contains_no_python_or_forbidden_provider_references() -> None:
    all_files = [path for path in PRODUCT_DIR.rglob("*") if path.is_file()]
    assert all_files

    python_files = [path for path in all_files if path.suffix == ".py"]
    assert python_files == [], f"product config must be YAML/JSON/Markdown only: {python_files}"

    for path in all_files:
        content = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_TOKENS:
            assert _forbidden_token_pattern(token).search(content) is None, (path, token)


def test_workflow_uses_only_generic_atom_action_types_with_backend_resolved_policies() -> None:
    action_configs = {
        entry["action_config_id"]: entry
        for entry in _load_yaml("action_configs.yaml")["action_configs"]
    }
    steps = _workflow()["steps"]

    assert tuple(action_configs[step["action_config_id"]]["action_type"] for step in steps) == (
        STEP_ACTION_TYPES
    )
    # A policy ref is the only provider knob a product config may carry -- never a model string.
    assert {entry["provider_policy_ref"] for entry in action_configs.values()} == {
        "default_fake_provider_v1"
    }
    for entry in action_configs.values():
        assert set(entry) == {
            "action_config_id",
            "action_type",
            "prompt_ref",
            "provider_policy_ref",
        }


def test_product_has_exactly_one_scenario_and_one_workflow() -> None:
    """Brief Decoder is a one-run product (atom-ready-product-inventory.md): no second run, so no
    "explicit user-selected string" input exists to be indexed out of an array."""
    assert _load_yaml("product.yaml")["scenarios"] == [WORKFLOW_ID]
    (scenario,) = _load_yaml("scenarios.yaml")["scenarios"]
    assert scenario["scenario_id"] == scenario["workflow_id"] == WORKFLOW_ID
    assert _workflow()["workflow_id"] == WORKFLOW_ID
    assert scenario["allowed_next_actions"] == ["copy_result"]


def test_no_mapping_path_uses_brackets_or_numeric_segments() -> None:
    """Bracket indexing is rejected by config validation, but a numeric dotted segment
    (`...issues.0.description`) passes it and only fails at runtime -- pin both here."""
    paths: list[str] = []
    for step in _workflow()["steps"]:
        for mapping in (step.get("input_mapping", {}), step.get("output_mapping", {})):
            for target, source in mapping.items():
                paths.append(target)
                if not source.startswith("literal:"):
                    paths.append(source.removeprefix("?"))
        if "when" in step:
            paths.append(step["when"])

    assert paths
    for path in paths:
        assert "[" not in path and "]" not in path, path
        assert not any(segment.isdigit() for segment in path.split(".")), path


def test_every_step_writes_its_own_key_of_the_composed_workflow_output() -> None:
    output_keys = {
        target.removeprefix("context.workflow_output.")
        for step in _workflow()["steps"]
        for target in step.get("output_mapping", {})
        if target.startswith("context.workflow_output.")
    }
    all_targets = [t for step in _workflow()["steps"] for t in step.get("output_mapping", {})]
    schema = _load_schema("brief_decoder.decode_output_v1")

    assert all(t.startswith("context.workflow_output.") for t in all_targets)  # never whole
    assert output_keys == set(schema["required"]) - {"document"}
    assert set(schema["properties"]) == set(schema["required"])


def test_a05_is_guarded_and_overwrites_seeded_questions() -> None:
    """A04's `issues` may be empty but A05's input requires at least one."""
    steps = _steps()
    assert steps["generate_questions"]["when"] == "steps.detect_issues.output.issues"
    seeded_questions = steps["detect_issues"]["output_mapping"]["context.workflow_output.questions"]
    assert _literal(seeded_questions) == []
    assert (
        steps["generate_questions"]["output_mapping"]["context.workflow_output.questions"]
        == "steps.generate_questions.output.questions"
    )


# A01 field-spec `type` -> the JSON-schema shape decode_output_v1 must declare for that field in
# `brief.values`. Code review finding (round #1, finding #8): a names-only comparison would miss
# e.g. `target_audience` silently changing from `string` to `array_of_strings` in the literal.
_A01_TYPE_TO_JSON_SCHEMA_TYPE = {
    "nonblank_string": {"type": "string", "minLength": 1, "pattern": r"\S"},
    "nonempty_text_list": {
        "type": "array",
        "minItems": 1,
        "items": {"type": "string", "minLength": 1, "pattern": r"\S"},
    },
}


def test_config_owned_literals_agree_with_the_output_schema() -> None:
    """The A01 field list and A04 taxonomy live in workflows.yaml but bound the output schema's
    closed shapes; editing one -- including a field's *type*, not just its name -- without the
    other must fail here."""
    steps = _steps()
    fields = _literal(steps["extract"]["input_mapping"]["fields"])
    taxonomy = _literal(steps["detect_issues"]["input_mapping"]["taxonomy"])
    question_taxonomy = _literal(steps["generate_questions"]["input_mapping"]["taxonomy"])
    assert set(taxonomy) == {*question_taxonomy, "missing_task_description"}
    assert "missing_task_description" not in question_taxonomy
    schema = _load_schema("brief_decoder.decode_output_v1")["properties"]
    value_properties = schema["brief"]["properties"]["values"]["properties"]

    language, = (field for field in fields if field["name"] == "analysis_language")
    assert language["type"] == "language_tag" and language["required"] is True
    fields = [field for field in fields if field["name"] != "analysis_language"]
    assert all(field["required"] is False for field in fields)
    field_names = [field["name"] for field in fields]
    assert set(value_properties) == set(field_names)
    assert set(schema["brief"]["properties"]["missing_fields"]["items"]["enum"]) == set(field_names)
    assert set(schema["brief"]["properties"]["confidence"]["properties"]) == set(field_names)
    assert set(schema["issues"]["items"]["properties"]["category"]["enum"]) == set(taxonomy)
    # The read schema also accepts the previous A05 taxonomy for stored version 2 results.
    assert set(schema["questions"]["items"]["properties"]["category"]["enum"]) == set(taxonomy)
    assert _literal(steps["extract"]["input_mapping"]["strict"]) is True
    # Code review finding (me #7): the canonical schema's question cap must equal what A05 is
    # actually asked for -- it was 10 while every valid run is capped at 5, so a 6-10 question
    # artifact validated although no run of this workflow can produce one.
    max_questions = _literal(steps["generate_questions"]["input_mapping"]["max_questions"])
    assert schema["questions"]["maxItems"] == max_questions

    for field in fields:
        expected_shape = _A01_TYPE_TO_JSON_SCHEMA_TYPE[field["type"]]
        declared_property = value_properties[field["name"]]
        assert declared_property == expected_shape, field["name"]


@pytest.mark.parametrize(
    ("field_name", "clause"),
    [
        ("target_audience", "Explicitly identified end users or readers"),
        (
            "deliverables",
            "pages and platform variants mentioned in budget, deadline or dependency clauses",
        ),
        ("constraints", "Include every required behavior of each output wherever stated"),
    ],
)
def test_extract_field_description_defines_project_facts(field_name: str, clause: str) -> None:
    fields = _literal(_steps()["extract"]["input_mapping"]["fields"])
    (field,) = (field for field in fields if field["name"] == field_name)
    assert clause in " ".join(field["description"].split())


def test_extract_prompt_requires_an_explicit_audience() -> None:
    prompt = _registered_extraction_prompt()
    assert "Do not infer end users from the commissioning client" in prompt
    assert (
        "Include the client only if the brief explicitly identifies them as a user or reader"
        in prompt
    )
    assert (
        "omit `target_audience` from both `values` and `confidence` "
        "and list it once in `missing_fields`"
        in prompt
    )


def test_extract_prompt_captures_outputs_in_pricing_and_schedule_clauses() -> None:
    prompt = _registered_extraction_prompt()
    assert (
        "List every distinct named output even in a budget, deadline or dependency clause" in prompt
    )
    assert "Give each named page and platform output a separate entry" in prompt
    assert "Keep the price and its qualifiers in `budget`" in prompt


def test_extract_prompt_keeps_required_behavior_tied_to_its_output() -> None:
    prompt = _registered_extraction_prompt()
    assert "Keep required behavior in `constraints` and name the affected output" in prompt
    assert "Preserve both sides of any conflicting requirements" in prompt
    assert "Compare both lists with the entire brief" in prompt


@pytest.mark.parametrize("state", ["present_and_missing", "absent_from_both", "confidence_only"])
def test_a01_field_invariants_hold_for_every_configured_field(state: str) -> None:
    """The canonical schema must reject what A01's cross-validator rejects (a field both present
    and missing, in neither, or carrying confidence without a value), for *every* field in the
    workflow's own A01 field list -- derived from it, so a new field can't silently skip them."""
    fields = [
        field["name"]
        for field in _literal(_steps()["extract"]["input_mapping"]["fields"])
        if field["name"] != "analysis_language"
    ]
    schema = _load_schema("brief_decoder.decode_output_v1")
    validator = jsonschema.validators.validator_for(schema)(schema)
    complete = _fixture_response("brief_decoder.extract_brief_v1.no_issues")
    document = _fixture_response("brief_decoder.generate_summary_v1.no_issues")

    def output(brief: dict[str, Any]) -> dict[str, Any]:
        return {
            "brief_text": "x",
            "brief": brief,
            "issues": [],
            "questions": [],
            "document": document,
        }

    assert validator.is_valid(output(complete))  # control: every field present, none missing
    for name in fields:
        brief = json.loads(json.dumps(complete))
        if state == "present_and_missing":
            brief["missing_fields"] = [name]
        elif state == "absent_from_both":
            del brief["values"][name]
            brief["confidence"].pop(name, None)
        else:
            del brief["values"][name]
            brief["missing_fields"] = [name]
        assert not validator.is_valid(output(brief)), (state, name)


# Human-readable stem each A01 field must be reported under in the `gaps` section. Keyed by every
# field so the check below can't silently skip a new one.
_GAPS_KEYWORD = {
    "project_goal": "goal",
    "deliverables": "deliverables",
    "deadline": "deadline",
    "budget": "budget",
    "target_audience": "audience",
    "constraints": "constraint",
}
_GAPS_KEYWORDS_BY_LANGUAGE: dict[DocumentLanguage, dict[str, str]] = {
    "en": _GAPS_KEYWORD,
    "ru": {
        "project_goal": "цель проекта",
        "deliverables": "результат",
        "deadline": "срок",
        "budget": "бюджет",
        "target_audience": "аудитор",
        "constraints": "ограничен",
    },
    "es": {
        "project_goal": "objetivo del proyecto",
        "deliverables": "entregable",
        "deadline": "plazo",
        "budget": "presupuesto",
        "target_audience": "público objetivo",
        "constraints": "restricc",
    },
}
_INTERNAL_FIELD_KEY = re.compile(
    r"\b(?:"
    + "|".join(re.escape(key) for key in (*_GAPS_KEYWORD, "missing_fields"))
    + r")\b",
    re.IGNORECASE,
)
_LITERAL_SPAN = re.compile(
    r"(?<!`)(?P<code>`+)[^\r\n]*?(?<!`)(?P=code)(?!`)"
    r"|(?<!\w)(?P<quote>[\"'])[^\r\n]*?(?P=quote)"
)
_FIELD_LABEL_WORD = r"(?:fields?|поле|поля|полей|campos?)"
# Sentence/line boundaries and masked facts delimit independent assertions.
_ASSERTION = re.compile(r"(?:[^.!?\r\n\0]|[.!?](?!\s|\Z))+")
_FIELD_SEPARATOR = r"[^\w.!?\r\n\0]*"
_TECHNICAL_FIELD_MARKER = re.compile(
    rf"\b(?:{_FIELD_LABEL_WORD}|(?:schema|internal)\b{_FIELD_SEPARATOR}keys?)\b",
    re.IGNORECASE,
)
_KEY_LABELS = re.compile(r"missing fields?\s*:|fields? by name|пропущено поле", re.IGNORECASE)
_FACT_START = re.compile(r"(?:^|\n)[ \t]*(?:(?:[-+*•]|\d+[.)])[ \t]+)?\Z|[.!?][ \t]+\Z")
_FACT_END = re.compile(r"^[ \t]*(?:\Z|[.!?](?:\s|\Z)|\r?\n)")
_TECHNICAL_GAP_SENTENCES = (
    "The {key} field is not present.",
    "Поле {key} не указано.",
    "No se ha indicado el campo {key}.",
)
_CLIENT_FACTS_WITH_COLLIDING_IDENTIFIERS = (
    "Rename target_audience to intended_audience.",
    "Переименовать target_audience в intended_audience.",
    "Renombrar target_audience a intended_audience.",
    "The target_audience database field is missing; restore it.",
    "В базе данных отсутствует поле target_audience; восстановить его.",
    "Falta el campo target_audience en la base de datos; hay que restaurarlo.",
)


def _without_copied_source_facts(text: str, source_facts: tuple[str, ...]) -> str:
    """Exclude complete verbatim source assertions, never identifiers taken out of their context."""
    remaining = list(text)
    for source in source_facts:
        fact = source.strip()
        if not fact:
            continue
        for copied in re.finditer(re.escape(fact), text):
            before, after = text[: copied.start()], text[copied.end() :]
            source_ends_assertion = fact[-1] in ".!?" and (not after or after[0].isspace())
            if _FACT_START.search(before) and (_FACT_END.match(after) or source_ends_assertion):
                # Keep a barrier so adjacent narration cannot inherit words from the copied fact.
                remaining[copied.start() : copied.end()] = ["\0"] * len(fact)
    return "".join(remaining)


def _field_key_leaks(
    text: str, *, source_facts: tuple[str, ...] = (), language: DocumentLanguage = "en"
) -> list[str]:
    """Flag unverified technical assertions; co-occurrence requires review, not semantic proof."""
    # shortcut: only complete verbatim assertions establish provenance; review paraphrases live.
    assert language in _GAPS_KEYWORDS_BY_LANGUAGE, f"unsupported document language: {language}"
    untrusted = _without_copied_source_facts(text, source_facts)
    literal_keys = {
        (literal.start() + key.start(), literal.start() + key.end())
        for literal in _LITERAL_SPAN.finditer(untrusted)
        for key in _INTERNAL_FIELD_KEY.finditer(literal.group())
    }
    # No linker vocabulary: every key in an unverified technical assertion needs review.
    technical_keys = {
        (assertion.start() + key.start(), assertion.start() + key.end())
        for assertion in _ASSERTION.finditer(untrusted)
        if _TECHNICAL_FIELD_MARKER.search(assertion.group())
        for key in _INTERNAL_FIELD_KEY.finditer(assertion.group())
    }
    leaks = _KEY_LABELS.findall(untrusted)
    for match in _INTERNAL_FIELD_KEY.finditer(untrusted):
        if (
            language != "en"
            or "_" in match.group()
            or match.span() in literal_keys
            or match.span() in technical_keys
        ):
            leaks.append(match.group())
    return leaks


@pytest.mark.parametrize(
    "leaky",
    [
        "Missing field: target_audience",
        "Missing fields by name: deliverables",
        "Пропущено поле: target_audience",
        "Missing: project_goal, deliverables, deadline, budget, target_audience, constraints",
        "missing_fields",
        "Missing fields: deliverables",
        "Target_Audience is unspecified",
        "PROJECT_GOAL is missing",
        "MISSING_FIELDS is empty",
    ],
)
def test_field_key_leak_guard_catches_the_qa_strings(leaky: str) -> None:
    assert _field_key_leaks(leaky)


@pytest.mark.parametrize(
    "text",
    [
        "Project goal, deliverables, deadline, budget, target audience "
        "and constraints are missing.",
        "Клиенту нужно уточнить цель проекта, результаты, срок, бюджет, аудиторию и ограничения.",
        "El cliente debe confirmar el objetivo, los entregables, el plazo, el presupuesto, "
        "el público objetivo y las restricciones.",
        "Fix the `reset_password` handler and preserve the `api_v2` route.",
        "The budget's size is unclear.",
    ],
)
def test_field_key_leak_guard_accepts_plain_words(text: str) -> None:
    assert not _field_key_leaks(text)


@pytest.mark.parametrize("identifier", [*_GAPS_KEYWORD, "missing_fields", "PROJECT_GOAL"])
@pytest.mark.parametrize("delimiter", ["", "`", "``", '"', "'"])
def test_field_key_leak_guard_preserves_source_identifiers(
    identifier: str, delimiter: str
) -> None:
    source = f"Preserve the {delimiter}{identifier}{delimiter} database column."
    assert not _field_key_leaks(source, source_facts=(source,))
    assert _field_key_leaks(f"Missing field: {identifier}", source_facts=(source,))
    assert _field_key_leaks(f"The {identifier} field is missing.", source_facts=(source,))


@pytest.mark.parametrize("key", [*_GAPS_KEYWORD, "missing_fields"])
@pytest.mark.parametrize("template", _TECHNICAL_GAP_SENTENCES)
@pytest.mark.parametrize("delimiter", ["", "`", "``", '"', "'"])
def test_all_internal_keys_are_rejected_in_technical_contexts(
    key: str, template: str, delimiter: str
) -> None:
    gap = template.format(key=f"{delimiter}{key}{delimiter}")
    source = f"Rename the {delimiter}{key}{delimiter} database field."
    assert _field_key_leaks(gap)
    assert _field_key_leaks(gap, source_facts=(source,))
    assert len(_field_key_leaks(f"{source} {gap}", source_facts=(source,))) == 1


@pytest.mark.parametrize("source", _CLIENT_FACTS_WITH_COLLIDING_IDENTIFIERS)
def test_complete_client_facts_are_allowed_even_when_they_describe_a_missing_field(
    source: str,
) -> None:
    assert _field_key_leaks(source)
    assert not _field_key_leaks(source, source_facts=(source,))
    assert _field_key_leaks("The target_audience field is missing.", source_facts=(source,))


@pytest.mark.parametrize("key", [key for key in _GAPS_KEYWORD if "_" not in key])
def test_single_word_keys_remain_valid_unformatted_prose(key: str) -> None:
    assert not _field_key_leaks(f"Confirm the {key} with the client.")


@pytest.mark.parametrize("key", [*_GAPS_KEYWORD, "missing_fields"])
def test_source_values_cannot_authorize_new_missing_field_claims(key: str) -> None:
    assert _field_key_leaks(f'The "{key}" field is missing.', source_facts=(key,))


@pytest.mark.parametrize("delimiter", ["`", '"'])
def test_copied_fact_cannot_span_separate_source_values(delimiter: str) -> None:
    assert _field_key_leaks(
        f"{delimiter}budget{delimiter}", source_facts=(f"{delimiter}budget", delimiter)
    )


def test_source_values_cannot_combine_into_a_new_client_fact() -> None:
    assert _field_key_leaks(
        "Rename target_audience to intended_audience.",
        source_facts=("Rename target_audience", "to intended_audience."),
    )


@pytest.mark.parametrize(
    "text",
    [
        "Rename target_audience",
        "  Rename target_audience  ",
        "Rename target_audience.",
        "Project facts. Rename target_audience. Confirm the budget.",
        "The limit is 100. Rename target_audience.",
        "Project facts\nRename target_audience\nConfirm the budget.",
    ],
)
def test_complete_source_facts_use_standalone_statement_boundaries(text: str) -> None:
    assert not _field_key_leaks(text, source_facts=("Rename target_audience",))


@pytest.mark.parametrize(
    "text",
    [
        "Do not Rename target_audience.",
        "Missing: Rename target_audience.",
        "Not requested; Rename target_audience.",
        "Rename target_audience is not requested.",
        "Rename target_audience.id",
        "RENAME target_audience.",
    ],
)
def test_changed_context_is_not_a_copied_source_fact(text: str) -> None:
    assert _field_key_leaks(text, source_facts=("Rename target_audience",))


def test_multiple_facts_and_repeated_copies_do_not_authorize_gap_narration() -> None:
    first = "Rename target_audience."
    second = "Restore the `budget` database column."
    text = f"{first} {second}\n{first} The `budget` field is missing."
    assert _field_key_leaks(text, source_facts=(first, second)) == ["budget"]


@pytest.mark.parametrize(
    "leak",
    ["target_audience", '"target_audience"', "`TARGET_AUDIENCE`", "``target_audience``"],
)
def test_copied_fact_does_not_authorize_another_assertion(leak: str) -> None:
    source = "Preserve the `target_audience` database column."
    assert len(_field_key_leaks(f"{source} {leak} is missing.", source_facts=(source,))) == 1


@pytest.mark.parametrize("literal", ["` budget `", "``\tbudget\t``", '"budget"', "'budget'"])
def test_copied_source_fact_preserves_its_internal_whitespace(literal: str) -> None:
    source = f"Preserve {literal}."
    assert not _field_key_leaks(source, source_facts=(source,))
    assert _field_key_leaks(source, source_facts=("Preserve budget.",))


@pytest.mark.parametrize(
    "literal",
    [
        "`target_audience.id`",
        "`data['budget']`",
        "`data.budget`",
        '"Missing field: budget"',
        "``target_audience = `legacy` ``",
    ],
)
def test_complete_source_facts_preserve_expressions_and_quoted_messages(literal: str) -> None:
    source = f"Preserve {literal}."
    assert _field_key_leaks(source)
    assert not _field_key_leaks(source, source_facts=(source,))
    assert _field_key_leaks(f"{source} target_audience is missing.", source_facts=(source,))


def test_uncopied_source_fact_cannot_change_field_context() -> None:
    text = "field `source_id` budget"
    assert _field_key_leaks(text) == ["budget"]
    assert _field_key_leaks(text, source_facts=("Keep `source_id`.",)) == ["budget"]
    assert not _field_key_leaks(text, source_facts=(text,))


@pytest.mark.parametrize(
    ("source_identifier", "leaked_key"),
    [("target_audience_cache", "target_audience"), ("target_audience", "project_goal")],
)
def test_source_identifier_exemption_only_covers_the_same_whole_key(
    source_identifier: str, leaked_key: str
) -> None:
    assert _field_key_leaks(leaked_key, source_facts=(f"Preserve `{source_identifier}`.",))


def _registered_prompt(prompt_ref: str) -> str:
    (entry,) = (
        item
        for item in _load_yaml("prompts.yaml")["prompts"]
        if item["prompt_ref"] == prompt_ref
    )
    return " ".join((PRODUCT_DIR / entry["template_path"]).read_text(encoding="utf-8").split())


def test_extract_contract_keeps_budget_status_and_client_dependencies() -> None:
    fields = _literal(_steps()["extract"]["input_mapping"]["fields"])
    by_name = {field["name"]: field for field in fields}
    budget = by_name["budget"]
    constraints = by_name["constraints"]
    assert budget["type"] == "nonblank_string" and budget["required"] is False
    assert constraints["type"] == "nonempty_text_list" and constraints["required"] is False
    assert "approval or confirmation status, even without an amount" in budget["description"]
    assert "client-supplied or promised materials" in constraints["description"]
    assert "granted, pending, or required access" in constraints["description"]
    assert "as approved only when the brief explicitly approves it" in constraints["description"]

    prompt = _registered_prompt("brief_decoder.extract_brief.v1")
    for rule in (
        "approval or confirmation status without an amount",
        "exclude `budget` from `missing_fields`",
        "one entry per named client input and per distinct access condition",
        "Check approval separately for each item",
        "When the scope of approval is unclear, record the supply action and leave approval unstated",
        "apply an explicitly shared approval to every item in that group",
        "future promises as future and already supplied materials as supplied",
        "name the grantor and recipient when the source identifies them, including through pronouns",
        "granted access as granted and pending or conditional access as open",
        "Attach a stated delivery destination to the delivery obligation",
        "destination or feedback channel alone does not establish access",
    ):
        assert rule in prompt, rule


def test_questions_prompt_respects_answers_and_exclusions_in_brief() -> None:
    prompt = _registered_prompt("brief_decoder.generate_questions.v1")
    assert "Skip questions the brief already answers" in prompt
    assert "Honor explicit requirements and exclusions" in prompt


@pytest.mark.parametrize(
    ("prompt_ref", "rule"),
    [
        ("brief_decoder.detect_issues.v1", "A feasibility concern alone is not a contradiction."),
        ("brief_decoder.detect_issues.v1", "Preserve the stated amounts, dates, status and scope."),
        ("brief_decoder.generate_questions.v1", "Do not infer flexibility from a feasibility concern."),
        ("brief_decoder.generate_questions.v1", "Ask only for a genuinely missing fact or skip the issue."),
        ("brief_decoder.generate_questions.v1", "Filter candidates before ranking"),
    ],
)
def test_feasibility_prompts_preserve_stated_constraints(prompt_ref: str, rule: str) -> None:
    assert rule in _registered_prompt(prompt_ref)


@pytest.mark.parametrize(
    ("prompt_ref", "rule"),
    [
        ("brief_decoder.detect_issues.v1", "each date against its own milestone in `source_text`"),
        ("brief_decoder.detect_issues.v1", "Preferred or desired dates are targets"),
        ("brief_decoder.detect_issues.v1", "Keep each conditional deadline with its prerequisite"),
        ("brief_decoder.detect_issues.v1", "A past preference remains a preference."),
        (
            "brief_decoder.generate_questions.v1",
            "question and rationale against the same milestone in `context`",
        ),
        ("brief_decoder.generate_questions.v1", "Never ask to restate a known date status."),
        ("brief_decoder.generate_questions.v1", "Skip an issue based solely on a false ambiguity."),
        (
            "brief_decoder.generate_questions.v1",
            "If the date has demonstrably passed and the issue concerns current timing, "
            "ask only for the updated target",
        ),
    ],
)
def test_date_prompts_preserve_milestone_status(prompt_ref: str, rule: str) -> None:
    assert rule in _registered_prompt(prompt_ref)


def test_summary_prompt_names_gaps_in_words_not_field_keys() -> None:
    """ANY-615: requesting missing fields by name made the model copy raw keys to the reader."""
    prompt = (PRODUCT_DIR / "prompts" / "generate_summary.v1.md").read_text(encoding="utf-8")
    assert "by name" not in prompt
    for key in _GAPS_KEYWORD:
        readable = key.replace("_", " ")
        assert f'`{key}` as "{readable}"' in prompt, key
    assert "internal field keys" in prompt
    assert "language the document is written in" in prompt
    assert "section titles, section content and `summary`" in prompt
    assert "Preserve literal identifiers and code formatting" in prompt
    assert "even when an identifier matches an internal field key" in prompt
    assert "no snake_case identifiers" not in prompt
    assert "no code formatting" not in prompt


def test_summary_prompt_copies_lists_verbatim() -> None:
    """ANY-617: copy lists verbatim so actor, rights and dates retain their original meaning."""
    prompt = " ".join(
        (PRODUCT_DIR / "prompts" / "generate_summary.v1.md").read_text(encoding="utf-8").split()
    )
    for phrase in (
        'start each item on a new line with one "- " marker',
        "Preserve embedded line breaks and continuation lines exactly",
        "Do not merge, split, shorten, reword, reorder, summarize or drop items.",
        "keeps who performs each action",
        "what a right or license covers",
        "a time stays a time and never becomes a date range",
        "Copy verbatim fields unchanged even when their language differs "
        "from the analysis language.",
        "Check the analysis language only for prose you authored.",
        "every `constraints` item verbatim. List all of them, including exclusions",
        "every `data.issues` `description` verbatim",
        "every `data.questions` `question` verbatim",
    ):
        assert phrase in prompt, phrase
    assert "Translate authored explanations" not in prompt
    assert "an item written in another language is translated" not in prompt
    assert "in plain sentences" not in prompt
    assert "The questions and their rationales must also use that language" not in prompt


def test_standalone_summary_prompt_requires_a_localized_readiness_verdict() -> None:
    prompt = (PRODUCT_DIR / "prompts" / "generate_summary.v1.md").read_text(encoding="utf-8")
    instructions = " ".join(prompt.split())
    assert "Write the readiness verdict" in instructions
    assert "stating whether the brief is ready to start work now" in instructions
    assert (
        "The brief is ready only when `data.issues`, "
        "`data.brief.missing_fields`, and `data.questions` are all empty."
    ) in instructions
    assert "Then explain the verdict in your own words" in instructions
    assert "Return only the selected analysis language tag in `summary`" not in instructions


# Words a section may use that carry no project fact. Deliberately per-section: `overview` is
# only allowed to state present facts (generate_summary.v1.md: "do not mention absent ones
# here"), so it gets no words for talking about the brief or missing details -- allowing them
# there once masked an "the brief gives no further detail" violation. `key-details` may label
# fields and say that none were found.
_NON_FACT_WORDS = {
    # ANY-617: overview may label the verbatim target audience in the document language.
    "overview": {
        "lets",
        "that",
        "wants",
        "clien",
        "targe",
        "audie",
        "целев",
        "аудит",
        "públi",
        "objet",
    },
    "key-details": {
        "deliv",
        "deadl",
        "budge",
        "const",
        "rathe",
        "than",
        "brief",
        "found",
        "were",
        # ANY-617: localized group labels (ru, es).
        "резул",
        "срок",
        "бюдже",
        "огран",
        "entre",
        "plazo",
        "presu",
        "restr",
    },
}
# A10 suffix -> (A01 suffix, expected document language).
_SUMMARY_FIXTURES: dict[str, tuple[str, DocumentLanguage]] = {
    "": ("", "en"),
    ".weak_input": (".weak_input", "en"),
    ".no_issues": (".no_issues", "en"),
    ".ru": (".ru", "ru"),
    ".es": (".es", "es"),
}


_MIN_WORD_LEN = 4  # shorter words are articles/prepositions, not facts


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[^\W_]+", text.casefold()) if len(w) >= _MIN_WORD_LEN}


@pytest.mark.parametrize(
    ("summary_suffix", "extract_suffix", "language"),
    [(suffix, *case) for suffix, case in _SUMMARY_FIXTURES.items()],
)
def test_summary_fixtures_obey_the_a10_prompt(
    summary_suffix: str, extract_suffix: str, language: DocumentLanguage
) -> None:
    """generate_summary.v1.md: built from `data` only (never invent facts) and `gaps` names every
    `data.brief.missing_fields` entry. The fixtures are the deterministic evidence for those
    rules, so they are checked against the A01 fixture that feeds the same run (code review:
    the overview named a "bakery" and "new website" that no A01 value carried, and the weak
    fixture never reported `constraints` missing). ANY-615 forbids internal missing-field
    notation in titles, content and summary while preserving identifiers from client facts."""
    gap_keywords = _GAPS_KEYWORDS_BY_LANGUAGE[language]
    assert set(gap_keywords) == {
        field["name"]
        for field in _literal(_steps()["extract"]["input_mapping"]["fields"])
        if field["name"] != "analysis_language"
    }
    brief = _fixture_response("brief_decoder.extract_brief_v1" + extract_suffix)
    document = _fixture_response("brief_decoder.generate_summary_v1" + summary_suffix)
    sections = {s["id"]: s["content"] for s in document["sections"]}

    # Keep complete values separate: joining them could invent a statement the client never made.
    source_facts = tuple(
        item
        for value in brief["values"].values()
        for item in ([value] if isinstance(value, str) else value)
    )
    # Labels are part of the copied assertion only in the section that owns the field.
    section_facts = {
        where: tuple(
            labeled_brief_value(field, brief["values"][field], language)
            for field in fields if field in brief["values"]
        )
        for where, fields in (
            ("overview.content", ("target_audience",)),
            ("key-details.content", ("deadline", "budget")),
        )
    }
    issues, questions = _summary_issue_and_question_sources(summary_suffix)
    section_facts["gaps.content"] = tuple(f"- {issue['description']}" for issue in issues)
    section_facts["next-steps.content"] = tuple(f"- {q['question']}" for q in questions)
    texts = [
        (f"{section['id']}.{field}", section[field])
        for section in document["sections"]
        for field in ("title", "content")
    ]
    for where, text in [*texts, ("summary", document["summary"])]:
        facts = source_facts + section_facts.get(where, ())
        leaks = _field_key_leaks(text, source_facts=facts, language=language)
        assert not leaks, f"{where}: field key leaks {leaks}"

    values = brief["values"]
    for section_id, allowed in _NON_FACT_WORDS.items():
        if section_id == "overview" and {"project_goal", "target_audience"}.isdisjoint(values):
            assert_brief_overview(sections[section_id], values, language)
            continue
        if section_id == "key-details" and values.keys().isdisjoint(BRIEF_DETAIL_FIELDS):
            assert sections[section_id] == EMPTY_BRIEF_DETAILS[language], section_id
            continue
        ungrounded = (
            _stems(sections[section_id])
            - _stems("\n".join(source_facts))
            - allowed
        )
        assert not ungrounded, (section_id, sorted(ungrounded))
    for name in brief["missing_fields"]:
        assert gap_keywords[name] in sections["gaps"].casefold(), name

    schema = _load_schema("brief_decoder.decode_output_v1")
    document_schema = {"$defs": schema["$defs"], **schema["properties"]["document"]}
    jsonschema.validators.validator_for(schema)(document_schema).validate(document)


@pytest.mark.parametrize("language", ["en", "ru", "es"])
def test_product_guard_accepts_only_canonical_empty_sections(monkeypatch, language):
    case = CANONICAL[f"ANY761-BD-{language.upper()}-weak"]
    document = deepcopy(case["document"])
    assert_summary_matches_sources(
        document, case["brief"], case["issues"], case["questions"], language
    )
    suffix = ".weak_input"
    _override_fixture_responses(monkeypatch, {
        "brief_decoder.extract_brief_v1" + suffix: case["brief"],
        "brief_decoder.detect_issues_v1" + suffix: {"issues": case["issues"]},
        "brief_decoder.generate_questions_v1" + suffix: {"questions": case["questions"]},
        "brief_decoder.generate_summary_v1" + suffix: document,
    })
    test_summary_fixtures_obey_the_a10_prompt(suffix, suffix, language)
    for section in document["sections"][:2]:
        fallback = section["content"]
        section["content"] = f"{fallback} {fallback}"
        with pytest.raises(AssertionError, match=section["id"]):
            test_summary_fixtures_obey_the_a10_prompt(suffix, suffix, language)
        section["content"] = fallback


@pytest.mark.parametrize("suffix", _SUMMARY_FIXTURES)
@pytest.mark.parametrize("section_index", range(4))
@pytest.mark.parametrize("title", ["Переведённый заголовок", "Título traducido"])
def test_summary_fixture_rejects_changed_fixed_titles(
    monkeypatch: pytest.MonkeyPatch, suffix: str, section_index: int, title: str
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1" + suffix
    document = original(stem)
    document["sections"][section_index]["title"] = title
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(jsonschema.ValidationError, match="was expected"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, *_SUMMARY_FIXTURES[suffix])


@pytest.mark.parametrize(
    ("language", "goal", "audience", "audience_line", "wrong_label"),
    [
        ("ru", "Создать сайт.", "Местные семьи", "Целевая аудитория: Местные семьи", "Срок"),
        (
            "es",
            "Crear un sitio.",
            "Familias locales",
            "Público objetivo: Familias locales",
            "Plazo",
        ),
    ],
)
def test_localized_overview_with_audience(
    language: DocumentLanguage, goal: str, audience: str, audience_line: str, wrong_label: str
) -> None:
    values = {"project_goal": goal, "target_audience": audience}
    assert_brief_overview(f"{goal}\n{audience_line}", values, language)
    with pytest.raises(AssertionError):
        assert_brief_overview(f"{goal}\n{wrong_label}: {audience}", values, language)


def _summary_issue_and_question_sources(
    summary_suffix: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    issues = _fixture_response("brief_decoder.detect_issues_v1" + summary_suffix)["issues"]
    questions = (
        []
        if not issues
        else _fixture_response("brief_decoder.generate_questions_v1" + summary_suffix)["questions"]
    )
    return issues, questions


@pytest.mark.parametrize("summary_suffix", _SUMMARY_FIXTURES)
def test_summary_fixtures_copy_lists_verbatim(summary_suffix: str) -> None:
    """ANY-617: deliverables, every constraint, issue descriptions and questions appear
    verbatim, one marker per item, in source order; only `summary` is free text."""
    extract_suffix, language = _SUMMARY_FIXTURES[summary_suffix]
    brief = _fixture_response("brief_decoder.extract_brief_v1" + extract_suffix)
    issues, questions = _summary_issue_and_question_sources(summary_suffix)
    document = _fixture_response("brief_decoder.generate_summary_v1" + summary_suffix)

    assert_summary_matches_sources(document, brief, issues, questions, language)


@pytest.mark.parametrize("suffix", [".ru", ".es"])
def test_localized_bakery_absence_issues_have_no_evidence(suffix: str) -> None:
    issues = _fixture_response("brief_decoder.detect_issues_v1" + suffix)["issues"]
    # These two specific findings concern absent timing and audience, not the bakery goal.
    assert [issue["category"] for issue in issues] == ["timeline_risk", "ambiguity"]
    assert all("evidence" not in issue for issue in issues)


@pytest.fixture
def mixed_language_summary() -> dict[str, Any]:
    path = REPO_ROOT / "tests/fixtures/brief_decoder_eval/russian_analysis_english_sources.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_russian_analysis_preserves_english_sources(mixed_language_summary: dict[str, Any]) -> None:
    case = mixed_language_summary
    jsonschema.validate(case, _load_schema("brief_decoder.decode_output_v1"))
    assert_summary_matches_sources(
        case["document"], case["brief"], case["issues"], case["questions"], "ru"
    )


def test_missing_audio_rights_has_no_evidence(mixed_language_summary: dict[str, Any]) -> None:
    (issue,) = mixed_language_summary["issues"]
    assert issue["description"] == "The audio rights are not specified."
    assert "evidence" not in issue


def test_unrelated_exact_quote_fails_audio_rights_guard(
    mixed_language_summary: dict[str, Any]
) -> None:
    mixed_language_summary["issues"][0]["evidence"] = "Нужна одна аудиозапись."
    assert_issue_evidence(mixed_language_summary["issues"], mixed_language_summary["brief_text"])
    with pytest.raises(AssertionError):
        test_missing_audio_rights_has_no_evidence(mixed_language_summary)


@pytest.mark.parametrize(
    ("section_id", "source", "translation"),
    [
        ("overview", "Record an audio guide.", "Записать аудиогид."),
        ("key-details", "One audio recording.", "Одна аудиозапись."),
        ("gaps", "The audio rights are not specified.", "Права на аудио не указаны."),
        ("next-steps", "Who holds the audio rights?", "Кому принадлежат права на аудио?"),
    ],
)
def test_russian_analysis_rejects_translated_source(
    mixed_language_summary: dict[str, Any], section_id: str, source: str, translation: str
) -> None:
    case = mixed_language_summary
    section = next(s for s in case["document"]["sections"] if s["id"] == section_id)
    assert source in section["content"]
    section["content"] = section["content"].replace(source, translation)
    with pytest.raises(AssertionError):
        assert_summary_matches_sources(
            case["document"], case["brief"], case["issues"], case["questions"], "ru"
        )


@pytest.mark.parametrize(
    "continuation", [" Exact closing words: No fees.", "\n- Exact closing words: No fees."]
)
def test_multiline_item_rejects_folded_or_rebulleted_text(mixed_language_summary, continuation):
    case = mixed_language_summary
    details = case["document"]["sections"][1]
    original = "\n  Exact closing words: No fees."
    assert original in details["content"]
    details["content"] = details["content"].replace(original, continuation)
    with pytest.raises(AssertionError, match="key-details"):
        assert_summary_matches_sources(
            case["document"], case["brief"], case["issues"], case["questions"], "ru"
        )


@pytest.mark.parametrize(
    ("language", "positive", "negative"),
    [
        (
            "en",
            "The brief is ready to start work. Book the kickoff.",
            "The brief is not ready to start work. Confirm the launch date.",
        ),
        (
            "en",
            "The request is ready to start work.",
            "The request is not ready to start work. Confirm who approves it.",
        ),
        ("ru", "Запрос готов к работе.", "Запрос пока не готов к работе."),
        (
            "es",
            "La solicitud está lista para empezar.",
            "La solicitud todavía no está lista para empezar. Falta confirmar el plazo.",
        ),
        (
            "ru",
            "Бриф готов к работе. Можно назначить встречу.",
            "Бриф пока не готов к работе. Уточните срок.",
        ),
        (
            "es",
            "El encargo está listo para empezar. Se puede programar la reunión.",
            "El encargo no está listo para empezar. Falta confirmar el plazo.",
        ),
    ],
)
@pytest.mark.parametrize(
    ("issues", "missing_fields", "questions", "expected_ready"),
    [
        pytest.param([], [], [], True, id="complete"),
        pytest.param([{"description": "Unclear scope"}], [], [], False, id="issue-only"),
        pytest.param([], ["budget"], [], False, id="missing-budget-without-questions"),
        pytest.param([], [], [{"question": "When?"}], False, id="question-only"),
    ],
)
def test_summary_readiness_depends_on_each_input(
    language: DocumentLanguage,
    positive: str,
    negative: str,
    issues: list[dict[str, Any]],
    missing_fields: list[str],
    questions: list[dict[str, Any]],
    expected_ready: bool,
) -> None:
    correct, incorrect = (positive, negative) if expected_ready else (negative, positive)
    assert_summary_readiness(
        correct, language, issues=issues, missing_fields=missing_fields, questions=questions
    )
    with pytest.raises(AssertionError, match="readiness"):
        assert_summary_readiness(
            incorrect, language, issues=issues, missing_fields=missing_fields, questions=questions
        )


@pytest.mark.parametrize(
    ("language", "ready", "opening", "opposite", "other_object"),
    [
        (
            "en",
            False,
            "The brief is not ready to start work.",
            "It is ready to start work now.",
            "The artwork is ready to start work now.",
        ),
        (
            "en",
            True,
            "The request is ready to start work.",
            "The request is not ready to start work today.",
            "The printer is not ready to start work today.",
        ),
        (
            "ru",
            False,
            "Бриф не готов к работе.",
            "Бриф готов к работе уже сегодня.",
            "Макет готов к работе уже сегодня.",
        ),
        (
            "ru",
            True,
            "Запрос готов к работе.",
            "Запрос пока не готов к работе сегодня.",
            "Принтер пока не готов к работе сегодня.",
        ),
        (
            "es",
            False,
            "La solicitud no está lista para empezar.",
            "La solicitud está lista para empezar ahora.",
            "La maqueta está lista para empezar ahora.",
        ),
        (
            "es",
            True,
            "El encargo está listo para empezar.",
            "El encargo no está listo para empezar hoy.",
            "El equipo no está listo para empezar hoy.",
        ),
    ],
)
def test_readiness_with_time_qualifier_keeps_its_subject(
    language: DocumentLanguage, ready: bool, opening: str, opposite: str, other_object: str
) -> None:
    missing = [] if ready else ["budget"]
    signals = {"issues": [], "missing_fields": missing, "questions": []}
    prefixes = {
        "en": ("In fact ", "After all, "),
        "ru": ("На самом деле ", "В конце концов, "),
        "es": ("De hecho ", "Después de todo, "),
    }
    for prefix in ("", *prefixes[language]):
        assert_summary_readiness(
            f"{opening} {prefix}{other_object}", language, **signals
        )
        with pytest.raises(AssertionError, match="Conflicting readiness"):
            assert_summary_readiness(
                f"{opening} {prefix}{opposite}", language, **signals
            )


@pytest.mark.parametrize(
    ("language", "subject", "other", "condition", "positive", "negative"),
    [
        ("en", "the brief", "the artwork", "if funding changes",
         "is still ready to start work", "is still not ready to start work"),
        ("en", "the request", "the printer", "once the client signs",
         "still is ready to start", "still isn’t ready to start"),
        ("en", "the brief", "the artwork", "if funding changes",
         "is still ready to start", "is not still ready to start"),
        ("ru", "бриф", "макет", "если бюджет изменится",
         "всё ещё готов к работе", "всё ещё не готов к работе"),
        ("ru", "запрос", "принтер", "когда клиент подпишет договор",
         "по-прежнему готов к работе", "по-прежнему не готов к работе"),
        ("ru", "бриф", "макет", "если бюджет изменится",
         "до сих пор готов к работе", "все еще не готов к работе"),
        ("es", "el encargo", "el equipo", "si cambia el presupuesto",
         "todavía está listo para empezar", "todavía no está listo para empezar"),
        ("es", "la solicitud", "la maqueta", "cuando firme el cliente",
         "está aún lista para empezar", "no está aún lista para empezar"),
        ("es", "la solicitud", "la maqueta", "si cambia el presupuesto",
         "sigue estando lista para empezar", "sigue sin estar lista para empezar"),
    ],
    ids=["en-still", "en-before-copula", "en-after-negation",
         "ru-eshchyo", "ru-po-prezhnemu", "ru-do-sikh-por",
         "es-todavia", "es-aun", "es-seguir"],
)
@pytest.mark.parametrize("ready", [False, True], ids=["not-ready", "ready"])
def test_continuing_readiness_preserves_polarity_and_scope(
    language, subject, other, condition, positive, negative, ready
):
    matching, opposite = (positive, negative) if ready else (negative, positive)
    opening = f"{subject} {matching}."
    contrary = f"{subject} {opposite}"
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    assert_summary_readiness(f"{opening} {subject} {matching}.", language, **signals)
    assert_summary_readiness(f"{opening} {other} {opposite}.", language, **signals)
    assert_summary_readiness(f"{opening} {condition}, {contrary}.", language, **signals)
    assert_summary_readiness(f"{opening} {contrary} {condition}.", language, **signals)
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_readiness(f"{opening} {contrary}.", language, **signals)


@pytest.mark.parametrize(
    ("language", "opening", "explanation"),
    [
        ("en", "The brief is not ready to start.", "Confirm whether the brief is ready to start."),
        ("ru", "Бриф не готов к работе.", "Вернитесь, когда бриф готов к работе."),
        (
            "es", "El encargo no está listo para empezar.",
            "Confirme si el encargo está listo para empezar.",
        ),
    ],
)
def test_conditional_readiness_in_explanation_is_not_a_verdict(language, opening, explanation):
    assert_summary_readiness(
        f"{opening} {explanation}", language, issues=[], missing_fields=["budget"], questions=[]
    )


@pytest.mark.parametrize(
    ("language", "opening", "condition", "claim", "intro", "contrast"),
    [
        ("en", "The brief is not ready to start.", "Once the budget is confirmed",
         "the brief is ready to start work", "In fact", "but"),
        ("en", "The brief is not ready to start.", "If the budget is approved",
         "the brief is ready to start work", "In fact", "but"),
        ("en", "The brief is not ready to start.", "When all questions are answered",
         "the brief is ready to start work", "In fact", "but"),
        ("ru", "Бриф не готов к работе.", "Если бюджет утвердят",
         "бриф готов к работе", "На самом деле", "но"),
        ("es", "El encargo no está listo para empezar.", "Cuando se confirme el presupuesto",
         "el encargo está listo para empezar", "De hecho", "pero"),
    ],
)
def test_conditional_consequence_and_independent_readiness(
    language, opening, condition, claim, intro, contrast
):
    signals = {
        "issues": [{"description": "Budget unapproved"}], "missing_fields": [], "questions": []
    }
    hypothetical = f"{opening} {condition}, {claim}"
    assert_summary_readiness(hypothetical + ".", language, **signals)
    for separator in (" ", ", "):
        trailing = f"{opening} {claim}{separator}{condition.lower()}"
        assert_summary_readiness(trailing + ".", language, **signals)
        for independent in (f". {claim}", f", {intro} {claim}"):
            with pytest.raises(AssertionError, match="Conflicting readiness"):
                assert_summary_readiness(trailing + independent + ".", language, **signals)
    for summary in (
        f"{opening} {intro}, {claim}.",
        f"{hypothetical}. {claim}.",
        f"{hypothetical}; {claim}.",
        f"{hypothetical}, {contrast} {claim}.",
    ):
        with pytest.raises(AssertionError, match="Conflicting readiness"):
            assert_summary_readiness(summary, language, **signals)


def test_conditional_loss_of_readiness_preserves_the_positive_verdict():
    signals = {"issues": [], "missing_fields": [], "questions": []}
    opening = "The brief is ready to start"
    opposite = "the brief is not ready to start."
    assert_summary_readiness(f"{opening}. If funding is withdrawn, {opposite}", "en", **signals)
    for intro in ("once again", "if anything", "and if anything", "whether funding changes or not"):
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(f"{opening}, {intro}, {opposite}", "en", **signals)
        with pytest.raises(AssertionError, match="Conflicting readiness"):
            assert_summary_readiness(f"{opening}. {intro}, {opposite}", "en", **signals)


@pytest.mark.parametrize(
    ("language", "positive", "negative", "condition", "additional_conditions", "contrast", "other"),
    [
        ("en", "the brief is ready to start", "the brief is not ready to start",
         "if funding changes", ("and if the client signs", "or when the grant arrives"),
         "however", "the artwork"),
        ("ru", "бриф готов к работе", "бриф не готов к работе",
         "если бюджет изменится", ("и если клиент подпишет договор", "или когда поступит грант"),
         "однако", "макет"),
        ("es", "el encargo está listo para empezar", "el encargo no está listo para empezar",
         "si cambia el presupuesto", ("y si el cliente firma", "o cuando llegue la subvención"),
         "sin embargo", "el equipo"),
    ],
)
@pytest.mark.parametrize("ready", [False, True], ids=["not-ready", "ready"])
def test_independent_verdict_after_conditional_consequence(
    language, positive, negative, condition, additional_conditions, contrast, other, ready
):
    opening, opposite = (positive, negative) if ready else (negative, positive)
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    subject = {"en": "the brief", "ru": "бриф", "es": "el encargo"}[language]
    unrelated = opposite.replace(subject, other)
    trailing = f"{opening}. {opposite} {condition}"
    assert_summary_readiness(trailing + ".", language, **signals)
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_readiness(f"{trailing}, {contrast} {opposite}.", language, **signals)
    extended = f"{trailing}, {additional_conditions[0]}"
    assert_summary_readiness(extended + ".", language, **signals)
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_readiness(f"{extended}, {contrast} {opposite}.", language, **signals)
    prerequisites = []
    for clause in (condition, *additional_conditions):
        prerequisites.append(clause)
        hypothetical = f"{opening}. {', '.join(prerequisites)}, {opposite}"
        assert_summary_readiness(hypothetical + ".", language, **signals)
        assert_summary_readiness(f"{hypothetical}, {condition}, {opposite}.", language, **signals)
        assert_summary_readiness(f"{hypothetical}, {contrast} {unrelated}.", language, **signals)
        for independent in (opposite, f"{contrast} {opposite}", f"{contrast}, {opposite}"):
            with pytest.raises(AssertionError, match="Conflicting readiness"):
                assert_summary_readiness(f"{hypothetical}, {independent}.", language, **signals)


@pytest.mark.parametrize(
    ("language", "positive", "negative", "condition", "modifier", "action", "intro"),
    [
        ("en", "the brief is ready to start", "the brief is not ready to start",
         "if anything changes", "when necessary", "we will revisit the scope", "and in any case"),
        ("ru", "бриф готов к работе", "бриф не готов к работе",
         "если планы изменятся", "когда потребуется", "мы пересмотрим объём работ",
         "и в любом случае"),
        ("es", "el encargo está listo para empezar", "el encargo no está listo para empezar",
         "si algo cambia", "cuando sea necesario", "revisaremos el alcance", "y en cualquier caso"),
    ],
    ids=["en", "ru", "es"],
)
@pytest.mark.parametrize("ready", [False, True], ids=["not-ready", "ready"])
def test_condition_inside_consequence_does_not_hide_next_verdict(
    language, positive, negative, condition, modifier, action, intro, ready
):
    opening, opposite = (positive, negative) if ready else (negative, positive)
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    _, _, unjoined_intro = intro.partition(" ")
    for consequence in (f"{modifier} {action}", f"{modifier}, {action}", f"{action} {modifier}"):
        explanation = f"{opening}. {condition}, {consequence}"
        assert_summary_readiness(explanation + ".", language, **signals)
        assert_summary_readiness(f"{explanation}, {intro} {opening}.", language, **signals)
        for separator in (". ", "; ", f", {intro} ", f", {unjoined_intro} "):
            with pytest.raises(AssertionError, match="Conflicting readiness"):
                summary = f"{explanation}{separator}{opposite}."
                assert_summary_readiness(summary, language, **signals)

    # Asyndetic prerequisites still govern a bare verdict. If the intervening
    # clause already supplies the readiness consequence, the next verdict is independent.
    prerequisites = f"{opening}. {condition}, {modifier}"
    assert_summary_readiness(f"{prerequisites}, {opposite}.", language, **signals)
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_readiness(f"{prerequisites} {opposite}, {opposite}.", language, **signals)


_readiness_scope_cases = pytest.mark.parametrize(
    ("language", "positive", "negative", "condition", "alternative", "action"),
    [
        ("en", "The brief is ready to start", "The brief is not ready to start",
         "if funding is withdrawn", "or", "postpone kickoff"),
        ("ru", "Бриф готов к работе", "Бриф не готов к работе",
         "если финансирование отзовут", "или", "перенесите старт"),
        ("es", "El encargo está listo para empezar", "El encargo no está listo para empezar",
         "si se retira la financiación", "o", "pospongan el inicio"),
    ],
    ids=["en", "ru", "es"],
)


@_readiness_scope_cases
@pytest.mark.parametrize("ready", [True, False], ids=["ready", "not-ready"])
def test_opening_requires_current_readiness(
    language, positive, negative, condition, alternative, action, ready
):
    opening = positive if ready else negative
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    only = {"en": "only", "ru": "только", "es": "solo"}[language]
    for qualifier in (condition, f"{only} {condition}"):
        for separator in (", ", " ", ": ", " — "):
            with pytest.raises(AssertionError, match="opening readiness"):
                assert_summary_readiness(f"{opening}{separator}{qualifier}.", language, **signals)
    with pytest.raises(AssertionError, match="opening readiness"):
        summary = f"{opening}, {condition}, {alternative} {condition}."
        assert_summary_readiness(summary, language, **signals)
    for ending in ("", "?"):
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(opening + ending, language, **signals)
    for ending in (".", "!"):
        assert_summary_readiness(opening + ending, language, **signals)
    assert_summary_readiness(f"{opening}. {condition}, {action}.", language, **signals)
    for separator in (": ", " — ", "; ", ", "):
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(f"{opening}{separator}{action}.", language, **signals)


@pytest.mark.parametrize(("language", "positive", "negative", "restriction", "instruction"), [
    ("en", "The brief is ready to start work", "The brief is not ready to start work",
     "only after the client signs off, which is still pending", "Send the signed copy to finance"),
    ("ru", "Бриф готов к работе", "Бриф не готов к работе",
     "только после согласования, которого мы ещё ждём", "Отправьте копию бухгалтеру"),
    ("es", "El encargo está listo para empezar", "El encargo no está listo para empezar",
     "solo después de la aprobación, que sigue pendiente", "Envíe la copia a contabilidad"),
])
@pytest.mark.parametrize("ready", [True, False], ids=["ready", "not-ready"])
def test_relative_clause_cannot_complete_an_opening_verdict(
    language, positive, negative, restriction, instruction, ready
):
    opening, opposite = (positive, negative) if ready else (negative, positive)
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    for separator in (": ", ", ", " — ", " – ", "; ", " "):
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(f"{opening}{separator}{restriction}.", language, **signals)
    explanation = f"{instruction} {restriction}."
    assert_summary_readiness(f"{opening}. {explanation}", language, **signals)
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_readiness(f"{opening}. {explanation} {opposite}.", language, **signals)


@pytest.mark.parametrize(("language", "positive", "negative", "condition", "action"), [
    ("en", "The brief is ready to start", "The brief is not ready to start",
     "after 10:00", "notify the client"),
    ("ru", "Бриф готов к работе", "Бриф не готов к работе",
     "после 10:00", "уведомите клиента"),
    ("es", "El encargo está listo para empezar", "El encargo no está listo para empezar",
     "después de las 10:00", "avise al cliente"),
    ("en", "The brief is ready to start", "The brief is not ready to start",
     "after the 10:00–12:00 review", "notify the client"),
    ("ru", "Бриф готов к работе", "Бриф не готов к работе",
     "после встречи в 10:00 — 12:00", "уведомите клиента"),
    ("es", "El encargo está listo para empezar", "El encargo no está listo para empezar",
     "después de la reunión de 10:00–12:00", "avise al cliente"),
    ("en", "The brief is ready to start work", "The brief is not ready to start work",
     "if the client approves $750.50", "notify the client"),
    ("en", "The brief is ready to start work", "The brief is not ready to start work",
     "if the client approves $3,000", "notify the client"),
    ("en", "The brief is ready to start work", "The brief is not ready to start work",
     "if the client approves $3,000.50", "notify the client"),
    ("ru", "Бриф готов к работе", "Бриф не готов к работе",
     "если клиент согласует 3 000,50 ₽", "уведомите клиента"),
    ("es", "El encargo está listo para empezar", "El encargo no está listo para empezar",
     "si el cliente aprueba 3.000,50 €", "avise al cliente"),
    ("en", "The brief is ready to start", "The brief is not ready to start",
     "only after the client signs off, which is still pending", "notify the client"),
    ("ru", "Бриф готов к работе", "Бриф не готов к работе",
     "только после согласования, которого мы ещё ждём", "уведомите клиента"),
    ("es", "El encargo está listo para empezar", "El encargo no está listo para empezar",
     "solo después de la aprobación, que sigue pendiente", "avise al cliente"),
], ids=["en-time", "ru-time", "es-time", "en-range", "ru-range", "es-range",
        "en-decimal-amount", "en-grouped-amount", "en-mixed-amount", "ru-amount", "es-amount",
        "en-relative", "ru-relative", "es-relative"])
@pytest.mark.parametrize("ready", [True, False], ids=["ready", "not-ready"])
def test_explanation_keeps_condition_intact(language, positive, negative, condition, action, ready):
    opening, opposite = (positive, negative) if ready else (negative, positive)
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    however = {"en": "however", "ru": "однако", "es": "sin embargo"}[language]
    for explanation in (f"{condition}, {opposite}", f"{condition}: {opposite}",
                        f"{opposite} — {condition}", f"{condition}, {action}"):
        summary = f"{opening}. {explanation}"
        assert_summary_readiness(summary + ".", language, **signals)
        for separator in (". ", f", {however} "):
            with pytest.raises(AssertionError, match="Conflicting readiness"):
                assert_summary_readiness(f"{summary}{separator}{opposite}.", language, **signals)
    # The action owns the condition here, so the preceding contrary assertion counts.
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        summary = f"{opening}. {opposite} — {condition}, {action}."
        assert_summary_readiness(summary, language, **signals)
    aside = {"en": "which is surprising", "ru": "что удивительно", "es": "lo que sorprende"}
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_readiness(f"{opening}. {opposite}, {aside[language]}.", language, **signals)


@_readiness_scope_cases
@pytest.mark.parametrize("ready", [True, False], ids=["ready", "not-ready"])
@pytest.mark.parametrize(
    "separator", [", ", ": ", " — ", " – "], ids=["comma", "colon", "em-dash", "en-dash"]
)
def test_qualification_attaches_to_opening_verdict(
    language, positive, negative, condition, alternative, action, ready, separator
):
    opening, opposite = (positive, negative) if ready else (negative, positive)
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    qualifiers = {
        "en": ("subject to final approval",),
        "ru": ("при условии окончательного согласования", "при условии, что бюджет утвердят"),
        "es": ("a condición de que se dé la aprobación final",),
    }[language]
    for qualifier in qualifiers:
        summary = f"{opening}{separator}{qualifier}"
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(summary + ".", language, **signals)
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(f"{summary}, {action}.", language, **signals)
        alternatives = f"{summary}, {alternative} {condition}"
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(alternatives + ".", language, **signals)
        explanation = f"{opening}. {qualifier}, {alternative} {condition}, {action}"
        assert_summary_readiness(explanation + ".", language, **signals)
        with pytest.raises(AssertionError, match="Conflicting readiness"):
            assert_summary_readiness(f"{explanation}, {opposite.lower()}.", language, **signals)


@_readiness_scope_cases
@pytest.mark.parametrize("ready", [True, False], ids=["ready", "not-ready"])
def test_alternatives_share_their_condition_and_consequence(
    language, positive, negative, condition, alternative, action, ready
):
    opening, opposite = (positive, negative) if ready else (negative, positive)
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    for separator in (", ", " "):
        choices = f"{condition}{separator}{alternative} {opposite.lower()}"
        for consequence in (action, opposite.lower()):
            explanation = f"{opening}. {choices}, {consequence}"
            assert_summary_readiness(explanation + ".", language, **signals)
            with pytest.raises(AssertionError, match="Conflicting readiness"):
                assert_summary_readiness(f"{explanation}, {opposite.lower()}.", language, **signals)


@_readiness_scope_cases
@pytest.mark.parametrize("ready", [True, False], ids=["ready", "not-ready"])
@pytest.mark.parametrize(
    "separator", [", ", ": ", " — ", " – "], ids=["comma", "colon", "em-dash", "en-dash"]
)
def test_time_restriction_on_verdict_or_instruction(
    language, positive, negative, condition, alternative, action, ready, separator
):
    opening, opposite = (positive, negative) if ready else (negative, positive)
    signals = {"issues": [], "missing_fields": [] if ready else ["budget"], "questions": []}
    timings = {
        "en": ("after approval", "only after approval",
               "only after the client approves the budget"),
        "ru": ("после согласования", "только после согласования", "лишь после согласования",
               "только после того, как клиент утвердит бюджет"),
        "es": ("solo después de la aprobación", "sólo tras la aprobación",
               "solamente después de que el cliente apruebe el presupuesto",
               "únicamente tras la aprobación"),
    }[language]
    contrast = {"en": "but", "ru": "но", "es": "pero"}[language]
    for timing in timings:
        restricted = f"{opening}{separator}{timing}"
        with pytest.raises(AssertionError, match="opening readiness"):
            assert_summary_readiness(restricted + ".", language, **signals)
        with pytest.raises(AssertionError, match="opening readiness"):
            summary = f"{opening}{separator}{contrast} {timing}."
            assert_summary_readiness(summary, language, **signals)
        with pytest.raises(AssertionError, match="opening readiness"):
            summary = f"{restricted}, {alternative} {condition}."
            assert_summary_readiness(summary, language, **signals)

        instruction = f"{opening}. {timing}, {action}"
        assert_summary_readiness(instruction + ".", language, **signals)
        with pytest.raises(AssertionError, match="Conflicting readiness"):
            assert_summary_readiness(f"{instruction}, {opposite.lower()}.", language, **signals)
        assert_summary_readiness(f"{opening}. {action} {timing}.", language, **signals)
        assert_summary_readiness(f"{opening}. {timing} {action}.", language, **signals)
        hypothetical = f"{opening}. {opposite}{separator}{timing}"
        assert_summary_readiness(hypothetical + ".", language, **signals)
        with pytest.raises(AssertionError, match="Conflicting readiness"):
            assert_summary_readiness(f"{hypothetical}. {opposite}.", language, **signals)
        with pytest.raises(AssertionError, match="Conflicting readiness"):
            assert_summary_readiness(f"{hypothetical}, {action}.", language, **signals)


@pytest.mark.parametrize(
    ("suffix", "wrong_summary"),
    [
        (".weak_input", "The brief is ready to start work."),
        (".no_issues", "The brief is not ready to start work."),
        (".no_issues", "The brief is ready to start work: only after the client signs off, "
         "which is still pending."),
        (".weak_input", "Confirm the budget first."),
        (".weak_input", "The brief is not ready to start. The brief is ready to start."),
        (".ru", "Бриф готов к работе."),
        (".es", "El resumen todavía no está listo para empezar."),
        (".es", "El encargo no está lista para empezar."),
        (".es", "La solicitud no está listo para empezar."),
        (".es", "El resumen no está listo para empezar. La solicitud no está lista para empezar."),
        (
            ".es",
            "La solicitud no está lista para empezar, pero el encargo está listo para empezar.",
        ),
        (".es", "La solicitud no está lista para empezar; está lista para empezar."),
        (".weak_input", "The brief is not ready to start. It is ready to start."),
        (".weak_input", "The brief is not ready to start work. It is ready to start work now."),
        (".ru", "Запрос не готов к работе, но готов к работе."),
        (".ru", "Отчёт пока не готов к работе."),
        (".weak_input", "The summary is workable but not ready to start."),
        (".no_issues", "The summary has been checked; it is ready to start work."),
        (".es", "El encargo está listo para empezar."),
    ],
)
def test_summary_fixture_rejects_wrong_readiness(
    monkeypatch: pytest.MonkeyPatch, suffix: str, wrong_summary: str
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1" + suffix
    document = {**original(stem), "summary": wrong_summary}
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(AssertionError, match="readiness"):
        test_summary_fixtures_copy_lists_verbatim(suffix)


@pytest.mark.parametrize(
    ("suffix", "section_id", "replacements"),
    [
        ("", "key-details", {"should look modern": "the look should be modern"}),
        (
            ".no_issues",
            "key-details",
            {
                "- checkout goes through a third-party payment processor, "
                "not a custom payment system\n": ""
            },
        ),
        (
            "",
            "next-steps",
            {"the exact date the website needs to be live": "the exact launch date"},
        ),
        ("", "next-steps", {"live?\n- Could": "live? Could"}),
        ("", "key-details", {"- menu page\n- order form": "- order form\n- menu page"}),
        (".no_issues", "key-details", {"2026-11-02": "2026-11-01 – 2026-11-02"}),
        pytest.param(
            ".no_issues",
            "overview",
            {"Target audience:": "Deadline:"},
            id="wrong-audience-label",
        ),
        pytest.param(
            ".es",
            "overview",
            {"panadería.": "panadería.\nCrear un sitio web."},
            id="extra-overview-line",
        ),
        pytest.param(
            "",
            "next-steps",
            {"yourself?": "yourself?\nRationale: Ask this first."},
            id="appended-question-rationale",
        ),
        pytest.param(
            ".no_issues",
            "next-steps",
            {"this brief.": "this brief. Work can start."},
            id="altered-empty-questions",
        ),
        pytest.param(
            ".ru",
            "gaps",
            {"ограничения.": "ограничения.\nБюджет согласован."},
            id="appended-gap-claim",
        ),
        pytest.param(
            ".es",
            "gaps",
            {"El cliente debe": "Presupuesto aprobado. El cliente debe"},
            id="extra-claim-on-confirmation-line",
        ),
        pytest.param(
            ".no_issues",
            "gaps",
            {"is missing.": "is missing. Payment is approved."},
            id="altered-empty-gaps",
        ),
        pytest.param(
            ".no_issues",
            "key-details",
            {"Deliverables:": "Constraints:", "Constraints:": "Deliverables:"},
            id="swapped-list-headings",
        ),
        pytest.param(
            ".no_issues",
            "key-details",
            {"Deadline:": "Budget:", "Budget:": "Deadline:"},
            id="swapped-scalar-labels",
        ),
        pytest.param(
            ".no_issues",
            "key-details",
            {"- menu page": "menu page\n- menu page"},
            id="unexpected-non-bullet-line",
        ),
    ],
)
def test_summary_fixture_rejects_changed_source_items(
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    section_id: str,
    replacements: dict[str, str],
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1" + suffix
    document = original(stem)
    section = next(s for s in document["sections"] if s["id"] == section_id)
    assert all(section["content"].count(text) == 1 for text in replacements)
    # Replace simultaneously so swapping labels cannot undo the first substitution.
    section["content"] = re.sub(
        "|".join(map(re.escape, replacements)),
        lambda match: replacements[match[0]],
        section["content"],
    )
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(AssertionError):
        test_summary_fixtures_copy_lists_verbatim(suffix)


@pytest.mark.parametrize("suffix", _SUMMARY_FIXTURES)
@pytest.mark.parametrize(
    ("section_index", "field"),
    [(None, "summary"), *[(i, field) for i in range(4) for field in ("title", "content")]],
)
def test_summary_fixture_guard_rejects_leaks_in_every_copied_field(
    monkeypatch: pytest.MonkeyPatch, suffix: str, section_index: int | None, field: str
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1" + suffix
    document = original(stem)
    target = document if section_index is None else document["sections"][section_index]
    target[field] = "Missing field: target_audience"
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, *_SUMMARY_FIXTURES[suffix])


@pytest.mark.parametrize("delimiter", ["", "`", "``", '"', "'"])
def test_summary_fixture_guard_preserves_identifiers_from_extracted_values(
    monkeypatch: pytest.MonkeyPatch, delimiter: str
) -> None:
    original = _fixture_response
    source = (
        f"Fix the {delimiter}reset_password{delimiter} handler and preserve the "
        f"{delimiter}api_v2{delimiter} and {delimiter}target_audience{delimiter} routes."
    )

    def fixture_response(name: str) -> dict[str, Any]:
        response = original(name)
        if name == "brief_decoder.extract_brief_v1":
            response["values"]["project_goal"] = source
        elif name == "brief_decoder.generate_summary_v1":
            response["sections"][0]["content"] = source
        return response

    monkeypatch.setitem(globals(), "_fixture_response", fixture_response)
    test_summary_fixtures_obey_the_a10_prompt("", "", "en")


@pytest.mark.parametrize("language", ["en", "ru", "es"])
@pytest.mark.parametrize(
    ("field", "section"), [("target_audience", 0), ("deadline", 1), ("budget", 1)]
)
def test_labeled_identifiers_preserve_only_the_copied_value(monkeypatch, language, field, section):
    suffix = ".no_issues" if language == "en" else "." + language
    original = _fixture_response
    brief = original("brief_decoder.extract_brief_v1" + suffix)
    document = original("brief_decoder.generate_summary_v1" + suffix)
    source = "After the `target_audience` migration."
    old = brief["values"].get(field)
    brief["values"][field] = source
    content = document["sections"][section]["content"]
    line = labeled_brief_value(field, source, language)
    if old is None:
        content += "\n" + line
    else:
        content = content.replace(labeled_brief_value(field, old, language), line)
    document["sections"][section]["content"] = content
    responses = {
        "brief_decoder.extract_brief_v1" + suffix: brief,
        "brief_decoder.generate_summary_v1" + suffix: document,
    }
    _override_fixture_responses(monkeypatch, responses)
    test_summary_fixtures_obey_the_a10_prompt(suffix, suffix, language)
    document["sections"][section]["content"] += " Missing field: target_audience."
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, suffix, language)


@pytest.mark.parametrize(
    ("stem", "collection", "key", "section"),
    [
        ("brief_decoder.detect_issues_v1", "issues", "description", 2),
        ("brief_decoder.generate_questions_v1", "questions", "question", 3),
    ],
)
def test_multiline_issue_and_question_keep_source_identifiers(
    monkeypatch, stem, collection, key, section
):
    response = _fixture_response(stem)
    document = _fixture_response("brief_decoder.generate_summary_v1")
    original = response[collection][0][key]
    source = original + "\n  Preserve `target_audience`."
    response[collection][0][key] = source
    content = document["sections"][section]["content"]
    document["sections"][section]["content"] = content.replace(original, source)
    _override_fixture_responses(
        monkeypatch, {stem: response, "brief_decoder.generate_summary_v1": document}
    )
    test_summary_fixtures_obey_the_a10_prompt("", "", "en")
    test_summary_fixtures_copy_lists_verbatim("")


@pytest.mark.parametrize("source", _CLIENT_FACTS_WITH_COLLIDING_IDENTIFIERS)
@pytest.mark.parametrize("source_field", ["project_goal", "deliverables"])
def test_summary_fixture_guard_preserves_complete_client_facts(
    monkeypatch: pytest.MonkeyPatch, source: str, source_field: str
) -> None:
    original = _fixture_response

    def fixture_response(name: str) -> dict[str, Any]:
        response = original(name)
        if name == "brief_decoder.extract_brief_v1":
            assert "target_audience" in response["missing_fields"]
            if source_field == "deliverables":
                response["values"][source_field].append(source)
            else:
                response["values"][source_field] = source
        elif name == "brief_decoder.generate_summary_v1":
            response["sections"][0]["content"] = source
        return response

    monkeypatch.setitem(globals(), "_fixture_response", fixture_response)
    test_summary_fixtures_obey_the_a10_prompt("", "", "en")


@pytest.mark.parametrize("key", [key for key in _GAPS_KEYWORD if "_" not in key])
@pytest.mark.parametrize("template", _TECHNICAL_GAP_SENTENCES)
def test_summary_fixture_guard_rejects_code_formatted_single_word_fields(
    monkeypatch: pytest.MonkeyPatch, key: str, template: str
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1.weak_input"
    document = original(stem)
    document["sections"][2]["content"] += " " + template.format(key=f"`{key}`")
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(".weak_input", ".weak_input", "en")


@pytest.mark.parametrize(
    "leak",
    [
        "target_audience is missing.",
        "target_audience не указан.",
        "Falta target_audience.",
        "The `target_audience` field is missing.",
        "Поле `target_audience` не указано.",
        "No se ha indicado el campo `target_audience`.",
    ],
)
def test_source_identifier_does_not_hide_a_still_missing_brief_field(
    monkeypatch: pytest.MonkeyPatch, leak: str
) -> None:
    original = _fixture_response

    def fixture_response(name: str) -> dict[str, Any]:
        response = original(name)
        if name == "brief_decoder.extract_brief_v1":
            assert "target_audience" in response["missing_fields"]
            response["values"]["project_goal"] += " Preserve the `target_audience` database column."
        elif name == "brief_decoder.generate_summary_v1":
            response["sections"][2]["content"] += " " + leak
        return response

    monkeypatch.setitem(globals(), "_fixture_response", fixture_response)
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt("", "", "en")


@pytest.mark.parametrize("key", [key for key in _GAPS_KEYWORD if "_" not in key])
def test_json_quoting_of_extracted_values_cannot_authorize_a_literal(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    original = _fixture_response

    def fixture_response(name: str) -> dict[str, Any]:
        response = original(name)
        if name == "brief_decoder.extract_brief_v1":
            response["values"]["deliverables"].append(key)
        elif name == "brief_decoder.generate_summary_v1":
            response["sections"][2]["content"] += f' The "{key}" field is not present.'
        return response

    monkeypatch.setitem(globals(), "_fixture_response", fixture_response)
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt("", "", "en")


@pytest.mark.parametrize("key", [key for key in _GAPS_KEYWORD if "_" not in key])
@pytest.mark.parametrize("label", ["Missing field", "Не заполнено поле", "Falta el campo"])
@pytest.mark.parametrize("notation", ["({key})", "[{key}]", "= {key}", "- {key}", "«{key}»"])
def test_summary_fixture_rejects_field_labels_across_punctuation(
    monkeypatch: pytest.MonkeyPatch, key: str, label: str, notation: str
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1.weak_input"
    document = original(stem)
    document["sections"][2]["content"] += " " + label + " " + notation.format(key=key)
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(".weak_input", ".weak_input", "en")


@pytest.mark.parametrize("prefix", ["- ", "• ", "* ", "+ ", "1. ", "2) ", "  - ", "\t• "])
@pytest.mark.parametrize("suffix", ["", ".ru", ".es"])
def test_summary_fixture_preserves_deliverables_in_list_items(
    monkeypatch: pytest.MonkeyPatch, prefix: str, suffix: str
) -> None:
    original = _fixture_response
    source = "Rename target_audience to intended_audience."
    extract_suffix, language = _SUMMARY_FIXTURES[suffix]
    extra_gap = ""

    def fixture_response(name: str) -> dict[str, Any]:
        response = original(name)
        if name == "brief_decoder.extract_brief_v1" + extract_suffix:
            response["values"]["deliverables"].append(source)
        elif name == "brief_decoder.generate_summary_v1" + suffix:
            response["sections"][1]["content"] = (
                prefix + source + "\n" + prefix + source + extra_gap
            )
        return response

    monkeypatch.setitem(globals(), "_fixture_response", fixture_response)
    test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)
    for separator in (" ", "\n" + prefix):
        extra_gap = separator + "The target_audience field is missing."
        with pytest.raises(AssertionError, match="field key leaks"):
            test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)


@pytest.mark.parametrize("prefix", ["Do not - ", "Missing: • ", "Ignore + ", "Exclude 2) "])
def test_inline_list_markers_do_not_authorize_changed_client_facts(prefix: str) -> None:
    source = "Rename target_audience to intended_audience."
    assert _field_key_leaks(prefix + source, source_facts=(source,))


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_list_items_without_terminal_punctuation_keep_source_provenance(line_ending: str) -> None:
    source = "Rename target_audience to intended_audience"
    text = "- " + source + line_ending + "1) " + source
    assert not _field_key_leaks(text, source_facts=(source,))
    assert _field_key_leaks(
        text + line_ending + "- target_audience is missing.", source_facts=(source,)
    )


@pytest.mark.parametrize(
    "marker", ["field", "поле", "campo", "field name", "field identifier", "schema key"]
)
@pytest.mark.parametrize("separator", [" (", " [", " = ", " - ", " — ", " «", " / ", " ~ "])
def test_field_marker_punctuation_is_checked_in_both_directions(
    marker: str, separator: str
) -> None:
    assert _field_key_leaks(marker + separator + "budget") == ["budget"]
    assert _field_key_leaks("budget" + separator + marker) == ["budget"]
    source = marker + separator + "budget"
    assert not _field_key_leaks(source, source_facts=(source,))


@pytest.mark.parametrize("separator", [". ", "! ", "? ", "\n", "\r\n"])
@pytest.mark.parametrize("marker", ["field", "field name", "field identifier", "schema key"])
def test_field_labels_cannot_cross_independent_assertions(
    separator: str, marker: str
) -> None:
    assert not _field_key_leaks(marker + separator + "budget")
    assert not _field_key_leaks("budget" + separator + marker)


@pytest.mark.parametrize("suffix", [".weak_input", ".ru", ".es"])
@pytest.mark.parametrize("key", [key for key in _GAPS_KEYWORD if "_" not in key])
@pytest.mark.parametrize(
    "label",
    [
        "field name",
        "field identifier",
        "field label",
        "field key",
        "fields' names",
        "FIELD IDENTIFIERS",
        "schema key",
        "internal keys",
    ],
)
def test_summary_fixture_distinguishes_technical_label_phrases_from_client_facts(
    monkeypatch: pytest.MonkeyPatch, suffix: str, key: str, label: str
) -> None:
    extract_suffix, language = _SUMMARY_FIXTURES[suffix]
    extract_stem = "brief_decoder.extract_brief_v1" + extract_suffix
    summary_stem = "brief_decoder.generate_summary_v1" + suffix
    brief, document = _fixture_response(extract_stem), _fixture_response(summary_stem)
    source = f"The {label} {key} is missing from the database; restore it."
    brief["values"]["project_goal"] = source
    document["sections"][0]["content"] = source
    responses = {extract_stem: brief, summary_stem: document}
    _override_fixture_responses(monkeypatch, responses)
    test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)

    document["sections"][2]["content"] += f" Missing {label}: {key}."
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)


@pytest.mark.parametrize(
    "text",
    [
        "Confirm the budget with the client.",
        "The name of the project is missing; confirm the budget.",
        "The field name is unknown. Budget needs confirmation.",
        "fieldname budget",
        "schema keyboard budget",
    ],
)
def test_technical_label_phrases_do_not_reject_ordinary_english(text: str) -> None:
    assert not _field_key_leaks(text)


@pytest.mark.parametrize(
    "text",
    [
        "Choose a field name after confirming the budget.",
        "field unrelated budget",
        "budget unrelated field",
        "field namesake budget",
    ],
)
def test_unverified_technical_assertions_require_source_evidence(text: str) -> None:
    # These can be valid prose; the fixture guard cannot establish their meaning without a source.
    assert _field_key_leaks(text) == ["budget"]
    assert not _field_key_leaks(text, source_facts=(text,))


@pytest.mark.parametrize("key", [key for key in _GAPS_KEYWORD if "_" not in key])
@pytest.mark.parametrize(
    "template",
    [
        "Missing field name is {key}.",
        "The missing field would be {key}.",
        "The field was identified as {key}.",
        "The field is commonly referred to as {key}.",
        "The schema key that remains unfilled is {key}.",
        "{key} is the name of the missing field.",
        "{key} has been described as an internal key.",
        "The field which needs clarification, according to the analysis, is {key}.",
        "The missing field in API v1.0 is {key}.",
    ],
)
@pytest.mark.parametrize("suffix", [".weak_input", ".ru", ".es"])
def test_summary_fixture_reviews_technical_assertions_independently_of_linking_words(
    monkeypatch: pytest.MonkeyPatch, key: str, template: str, suffix: str
) -> None:
    extract_suffix, language = _SUMMARY_FIXTURES[suffix]
    extract_stem = "brief_decoder.extract_brief_v1" + extract_suffix
    summary_stem = "brief_decoder.generate_summary_v1" + suffix
    brief, document = _fixture_response(extract_stem), _fixture_response(summary_stem)
    source = template.format(key=key)
    brief["values"]["project_goal"] = source
    document["sections"][0]["content"] = source
    responses = {extract_stem: brief, summary_stem: document}
    _override_fixture_responses(monkeypatch, responses)
    test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)

    # A different assertion about the same key cannot inherit the source fact's exemption.
    document["sections"][2]["content"] += " " + source.removesuffix(".") + " in this brief."
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)


@pytest.mark.parametrize(
    "text",
    [
        "Missing fields are budget, deadline, deliverables and constraints.",
        "The schema keys would be budget / deadline / deliverables / constraints.",
        "budget, deadline, deliverables and constraints are the missing fields.",
        "The field names are: (budget), [deadline], deliverables & constraints.",
        "Missing fields in API v1.0 are budget, deadline, deliverables and constraints.",
    ],
)
def test_technical_context_covers_every_key_in_an_assertion(text: str) -> None:
    assert _field_key_leaks(text) == ["budget", "deadline", "deliverables", "constraints"]
    assert not _field_key_leaks(text, source_facts=(text,))


@pytest.mark.parametrize(
    ("section_index", "field"),
    [(None, "summary"), *[(i, field) for i in range(4) for field in ("title", "content")]],
)
def test_linked_field_name_is_rejected_in_every_copied_location(
    monkeypatch: pytest.MonkeyPatch, section_index: int | None, field: str
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1.weak_input"
    document = original(stem)
    target = document if section_index is None else document["sections"][section_index]
    target[field] += " Missing field name is budget."
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(".weak_input", ".weak_input", "en")


@pytest.mark.parametrize("key", [key for key in _GAPS_KEYWORD if "_" not in key])
@pytest.mark.parametrize(("suffix", "prefix"), [(".ru", "Не указан "), (".es", "Falta ")])
@pytest.mark.parametrize(
    ("section_index", "field"),
    [(None, "summary"), *[(i, field) for i in range(4) for field in ("title", "content")]],
)
def test_localized_fixtures_reject_untranslated_keys_but_preserve_client_facts(
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    suffix: str,
    prefix: str,
    section_index: int | None,
    field: str,
) -> None:
    original = _fixture_response
    extract_suffix, language = _SUMMARY_FIXTURES[suffix]
    extract_stem = "brief_decoder.extract_brief_v1" + extract_suffix
    summary_stem = "brief_decoder.generate_summary_v1" + suffix
    brief, document = original(extract_stem), original(summary_stem)
    source = f"The {key} database field is missing; restore it."
    brief["values"]["deliverables"].append(source)
    document["sections"][1]["content"] += "\n- " + source
    responses = {extract_stem: brief, summary_stem: document}
    _override_fixture_responses(monkeypatch, responses)
    test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)

    target = document if section_index is None else document["sections"][section_index]
    target[field] += " " + prefix + key + "."
    with pytest.raises(AssertionError, match="field key leaks"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)


@pytest.mark.parametrize("suffix", [".weak_input", ".ru", ".es"])
def test_fixture_completeness_requires_gap_words_in_the_declared_language(
    monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    original = _fixture_response
    extract_suffix, language = _SUMMARY_FIXTURES[suffix]
    brief = original("brief_decoder.extract_brief_v1" + extract_suffix)
    stem = "brief_decoder.generate_summary_v1" + suffix
    for key in brief["missing_fields"]:
        document = original(stem)
        gap = document["sections"][2]
        keyword = _GAPS_KEYWORDS_BY_LANGUAGE[language][key]
        gap["content"] = re.sub(re.escape(keyword), "…", gap["content"], flags=re.IGNORECASE)
        monkeypatch.setitem(
            globals(),
            "_fixture_response",
            lambda name, document=document: document if name == stem else original(name),
        )
        with pytest.raises(AssertionError, match=key):
            test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)


@pytest.mark.parametrize(
    ("suffix", "goal_gap"),
    [
        (".ru", "Цель проекта не определена."),
        (".es", "El objetivo del proyecto no está definido."),
    ],
)
def test_localized_audience_gap_cannot_cover_a_missing_project_goal(
    monkeypatch: pytest.MonkeyPatch, suffix: str, goal_gap: str
) -> None:
    extract_suffix, language = _SUMMARY_FIXTURES[suffix]
    extract_stem = "brief_decoder.extract_brief_v1" + extract_suffix
    summary_stem = "brief_decoder.generate_summary_v1" + suffix
    brief, document = _fixture_response(extract_stem), _fixture_response(summary_stem)
    del brief["values"]["project_goal"]
    del brief["confidence"]["project_goal"]
    brief["missing_fields"].append("project_goal")
    weak = CANONICAL[f"ANY761-BD-{language.upper()}-weak"]
    document["sections"][0]["content"] = weak["document"]["sections"][0]["content"]
    responses = {extract_stem: brief, summary_stem: document}
    _override_fixture_responses(monkeypatch, responses)
    with pytest.raises(AssertionError, match="project_goal"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)
    document["sections"][2]["content"] += " " + goal_gap
    test_summary_fixtures_obey_the_a10_prompt(suffix, extract_suffix, language)


@pytest.mark.parametrize(
    ("suffix", "invented"), [(".ru", "Неподтверждённый факт."), (".es", "Afirmación inventada.")]
)
def test_localized_fixture_grounding_checks_unicode_words(
    monkeypatch: pytest.MonkeyPatch, suffix: str, invented: str
) -> None:
    original = _fixture_response
    stem = "brief_decoder.generate_summary_v1" + suffix
    document = original(stem)
    document["sections"][0]["content"] += " " + invented
    monkeypatch.setitem(
        globals(), "_fixture_response", lambda name: document if name == stem else original(name)
    )
    with pytest.raises(AssertionError, match="overview"):
        test_summary_fixtures_obey_the_a10_prompt(suffix, *_SUMMARY_FIXTURES[suffix])


def test_field_key_guard_rejects_unknown_document_languages() -> None:
    with pytest.raises(AssertionError, match="unsupported document language"):
        _field_key_leaks("Confirm the budget.", language="de")  # type: ignore[arg-type]


def test_schemas_are_closed() -> None:
    def assert_closed(node: Any, where: str) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                assert node.get("additionalProperties") is False, where
            for key, child in node.items():
                assert_closed(child, f"{where}.{key}")
        elif isinstance(node, list):
            for index, child in enumerate(node):
                assert_closed(child, f"{where}[{index}]")

    for schema_ref in ("brief_decoder.decode_input_v1", "brief_decoder.decode_output_v1"):
        assert_closed(_load_schema(schema_ref), schema_ref)


def test_quota_policy_ref_resolves_to_the_declared_lifetime_product_quota() -> None:
    """Mirrors proposal_ai's own quota test (round #1 code review, finding #6): nothing previously
    checked that `product.yaml`'s `quota_policy_ref` actually resolves to a real, sane policy --
    a typo'd ref or e.g. `limit_count: 300`/`dimension: scenario` would have passed every other
    test here."""
    product = _load_yaml("product.yaml")
    quotas = _load_yaml("quotas.yaml")["quota_policies"]

    assert product["quota_policy_ref"] == "brief_decoder.guest_quota_v1"
    (policy,) = [
        policy for policy in quotas if policy["quota_policy_id"] == "brief_decoder.guest_quota_v1"
    ]
    assert policy["unit"] == "scenario_run"
    assert policy["period"] == "lifetime"
    assert policy["dimension"] == "product"
    assert isinstance(policy["limit_count"], int) and policy["limit_count"] > 0


def _assert_same_shape(ours: dict[str, Any], kernel: dict[str, Any], where: str) -> None:
    """A locally-inlined copy of a kernel atom-output schema must keep its properties, required
    set, and per-property types in sync with the kernel original it was copied from, since
    cross-file `$ref` isn't supported. `category`'s `enum` is deliberately narrower than the
    kernel's plain string (our taxonomy is a subset), so it is excluded from the check."""
    assert set(ours.get("properties", {})) == set(kernel.get("properties", {})), where
    assert set(ours.get("required", [])) == set(kernel.get("required", [])), where
    for name, kernel_property in kernel.get("properties", {}).items():
        if name == "category":
            continue  # intentionally narrowed to our own taxonomy subset
        assert ours["properties"][name]["type"] == kernel_property["type"], (where, name)


def test_inlined_kernel_atom_output_copies_stay_in_sync_with_the_kernel_schemas() -> None:
    output_schema = _load_schema("brief_decoder.decode_output_v1")["properties"]

    _assert_same_shape(
        output_schema["issues"]["items"],
        _load_schema("kernel.schemas.issue_detection_output_v1")["properties"]["issues"]["items"],
        "issues.items",
    )
    _assert_same_shape(
        output_schema["questions"]["items"],
        _load_schema("kernel.schemas.generate_questions_output_v1")["properties"]["questions"][
            "items"
        ],
        "questions.items",
    )
    _assert_same_shape(
        output_schema["document"],
        _load_schema("kernel.schemas.generate_document_output_v1"),
        "document",
    )


def test_renderer_contract_agrees_with_workflow_and_scenario() -> None:
    contract = _load_yaml("renderer_contract.yaml")["renderer_contract"]
    (scenario,) = _load_yaml("scenarios.yaml")["scenarios"]
    output_schema = _load_schema(_workflow()["output_schema_ref"])

    assert contract["scenario_id"] == scenario["scenario_id"]
    assert contract["output_schema_ref"] == _workflow()["output_schema_ref"]
    assert contract["next_action"] in scenario["allowed_next_actions"]
    assert [part["part_id"] for part in contract["parts"]] == [
        "brief",
        "issues",
        "clarifying_questions",
        "summary_document",
    ]
    # The original input is only used for handoff.
    assert contract["excluded_fields"] == ["brief_text"]
    issues_part = next(part for part in contract["parts"] if part["part_id"] == "issues")
    assert "missing_task_description" in issues_part["description"]
    assert {part["field"] for part in contract["parts"]} | set(contract["excluded_fields"]) == set(
        output_schema["properties"]
    )
    # The model-written document must never be the copy authority (ANY-616).
    assert "canonical_field" not in contract
    copy_text = contract["copy_text"]
    assert copy_text["authority"] == "structured_fields_only"
    assert copy_text["sources"] == ["brief.values", "brief.missing_fields", "issues", "questions"]
    assert copy_text["not_copyable_fields"] == ["document", "brief.confidence"]
    for source in copy_text["sources"]:
        head, *rest = source.split(".")
        node = output_schema["properties"][head]
        for key in rest:
            node = node["properties"][key]
    assert contract["canonical_field_composition"].strip()
    assert "never from `document`" in contract["canonical_field_composition"]

    # Code review finding (me #2): the `clarifying_questions` part used to describe an empty
    # `questions` list as "no clarification needed" -- a readiness claim that contradicts
    # generate_summary.v1.md's own rule (empty `questions` alone never implies the brief is
    # ready). The complete-brief fixture is ready because all three inputs are empty.
    (questions_part,) = (
        part for part in contract["parts"] if part["part_id"] == "clarifying_questions"
    )
    assert "no clarification needed" not in questions_part["description"].lower()


@pytest.mark.parametrize(
    "fixture_path", sorted(FIXTURE_ROOT.glob("brief_decoder.*.json")), ids=lambda p: p.stem
)
def test_fixture_satisfies_its_atoms_output_schema(fixture_path: Path) -> None:
    (stem,) = (s for s in FIXTURE_KERNEL_SCHEMAS if fixture_path.name.startswith(s + "."))
    schema = _load_schema(FIXTURE_KERNEL_SCHEMAS[stem])
    jsonschema.validate(_fixture_response(fixture_path.stem), schema)


def test_every_action_config_has_a_happy_and_a_weak_input_fixture() -> None:
    action_config_ids = {
        entry["action_config_id"] for entry in _load_yaml("action_configs.yaml")["action_configs"]
    }
    assert action_config_ids == set(FIXTURE_KERNEL_SCHEMAS)
    for action_config_id in action_config_ids:
        assert (FIXTURE_ROOT / f"{action_config_id}.json").is_file()
        assert (FIXTURE_ROOT / f"{action_config_id}.weak_input.json").is_file()


def test_prompt_and_schema_manifests_point_at_existing_files() -> None:
    for entry in _load_yaml("prompts.yaml")["prompts"]:
        assert (PRODUCT_DIR / entry["template_path"]).is_file(), entry["prompt_ref"]
    for entry in _load_yaml("schemas.yaml")["schemas"]:
        assert (PRODUCT_DIR / entry["file_path"]).is_file(), entry["schema_ref"]


def test_handoff_route_is_allowlisted_declarative_and_leak_free() -> None:
    """ANY-26: the Brief Decoder -> Acceptance Builder route maps only always-present paths."""
    (route,) = _test_support.load_yaml(PRODUCT_DIR, "handoffs.yaml")["handoffs"]
    acceptance_dir = PRODUCT_DIR.parent / "acceptance_builder"
    target = _test_support.load_yaml(acceptance_dir, "scenarios.yaml")["scenarios"]
    frontends = _test_support.load_yaml(acceptance_dir, "frontends.yaml")["frontends"]

    assert HandoffDefinition.model_validate(route).preview_readiness is True
    assert route["source_scenario_id"] == WORKFLOW_ID
    assert route["target_scenario_id"] in {s["scenario_id"] for s in target}
    assert route["target_frontend_id"] in {f["frontend_id"] for f in frontends if f["enabled"]}
    assert (route["target_start_policy"], route["consent_required"]) == ("immediate", True)
    assert route["context_mapping"] == {"brief_text": "artifact.content_json.brief_text"}
    # preview_mapping: direct artifact paths only -- no literals, no optional brief.values.*
    assert set(route["preview_mapping"].values()) == {
        "artifact.content_json.document.summary",
        "artifact.content_json.brief.missing_fields",
    }
    # `continue_to_target` is deliberately not advertised: the target may be disabled in a
    # supported deployment, and the web handoff journey belongs to ANY-244.
    scenarios = _test_support.load_yaml(PRODUCT_DIR, "scenarios.yaml")["scenarios"]
    assert scenarios[0]["allowed_next_actions"] == ["copy_result"]


def test_changed_output_contract_carries_a_bumped_version() -> None:
    """The three-step workflow has its own version and still reads version 2 artifacts."""
    schemas = _test_support.load_yaml(PRODUCT_DIR, "schemas.yaml")["schemas"]
    versions = {schema["schema_ref"]: schema["version"] for schema in schemas}
    assert versions == {"brief_decoder.decode_input_v1": 1, "brief_decoder.decode_output_v1": 2}
    assert _workflow()["version"] == WORKFLOW_VERSION
    (scenario,) = _test_support.load_yaml(PRODUCT_DIR, "scenarios.yaml")["scenarios"]
    assert scenario["version"] == 1


def test_handoff_brief_text_is_the_verbatim_input_and_never_looser_than_the_target() -> None:
    """ANY-26 review: the handoff source is the caller's brief passed through untouched, so its
    output schema must equal the decode input's and the target's `brief_text` (a valid decode can
    never fail handoff creation), and the workflow must copy `scenario.input.brief_text`."""
    schemas = PRODUCT_DIR / "schemas"
    source = json.loads((schemas / "decode_output.schema.json").read_text())
    decode_input = json.loads((schemas / "decode_input.schema.json").read_text())
    target_dir = PRODUCT_DIR.parent / "acceptance_builder" / "schemas"
    target = json.loads((target_dir / "draft_input.schema.json").read_text())
    brief_text = source["properties"]["brief_text"]
    assert "brief_text" in source["required"]
    assert brief_text == decode_input["properties"]["brief_text"]
    assert brief_text == target["properties"]["brief_text"]
    steps = _workflow()["steps"]
    passthrough = [s["output_mapping"].get("context.workflow_output.brief_text") for s in steps]
    assert passthrough.count("scenario.input.brief_text") == 1

    validator = jsonschema.validators.validator_for(brief_text)(brief_text)
    assert validator.is_valid("x" * 8000)
    assert validator.is_valid("a\n\nb")
    for bad in ("x" * 8001, " a", "a ", "\na", "a\n", ""):
        assert not validator.is_valid(bad), repr(bad)
