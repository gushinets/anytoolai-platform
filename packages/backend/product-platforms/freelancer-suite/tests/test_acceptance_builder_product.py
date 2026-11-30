"""ANY-228 full-check-covered deeper evidence for the acceptance_builder product: config-graph
shape, renderer-contract agreement, fixture/schema agreement, mapping-path safety, and the
"product code contains no PydanticAI/LiteLLM/provider SDK/model-string usage" acceptance
criterion.

Reads raw YAML/JSON instead of ConfigLoader -- ATAI007 forbids product-platforms code, tests
included, from importing anytoolai_platform_core (same reason as test_brief_decoder_product.py).
Config-load through the real composition boundary and the end-to-end runs live in
apps/platform-api/tests/test_acceptance_builder_bundle.py (quick-check).
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from anytoolai_freelancer_suite.bundle import FreelancerSuiteBundle

REPO_ROOT = Path(__file__).resolve().parents[5]
KERNEL_DIR = REPO_ROOT / "configs" / "kernel"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "provider" / "fake_provider_outputs"
(PRODUCT_DIR,) = (
    root for root in FreelancerSuiteBundle().config_roots() if root.name == "acceptance_builder"
)

DRAFT = "acceptance_builder.draft_v1"
CHECK = "acceptance_builder.check_v1"
STEP_ACTION_TYPES = {
    DRAFT: (
        "text.extract_structured_fields",
        "text.detect_issues_by_taxonomy",
        "text.generate_clarifying_questions",
    ),
    CHECK: (
        "text.extract_structured_fields",
        "text.compare_and_classify",
    ),
}
OUTPUT_SCHEMA_REFS = {
    DRAFT: "acceptance_builder.draft_output_v1",
    CHECK: "acceptance_builder.check_output_v1",
}
# fixture stem -> kernel schema its response_json must satisfy (the atom's own output schema)
FIXTURE_KERNEL_SCHEMAS = {
    "acceptance_builder.extract_v1": "kernel.schemas.extract_output_v1",
    "acceptance_builder.detect_issues_v1": "kernel.schemas.issue_detection_output_v1",
    "acceptance_builder.generate_questions_v1": "kernel.schemas.generate_questions_output_v1",
    "acceptance_builder.compare_v1": "kernel.schemas.compare_classify_output_v1",
    "acceptance_builder.draft_document_v1": "kernel.schemas.generate_document_output_v1",
    "acceptance_builder.check_document_v1": "kernel.schemas.generate_document_output_v1",
}
EXTRACTED_FIELDS = ["acceptance_criteria", "assumptions", "deliverables"]


def _load_test_support_module() -> Any:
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
    manifest_dir = KERNEL_DIR if schema_ref.startswith("kernel.") else PRODUCT_DIR
    manifest = yaml.safe_load((manifest_dir / "schemas.yaml").read_text(encoding="utf-8"))
    (entry,) = (item for item in manifest["schemas"] if item["schema_ref"] == schema_ref)
    return json.loads((manifest_dir / entry["file_path"]).read_text(encoding="utf-8"))


def _workflows() -> dict[str, dict[str, Any]]:
    return {w["workflow_id"]: w for w in _load_yaml("workflows.yaml")["workflows"]}


def _steps(workflow_id: str) -> dict[str, dict[str, Any]]:
    return {step["step_id"]: step for step in _workflows()[workflow_id]["steps"]}


def _literal(value: str) -> Any:
    assert value.startswith("literal:"), value
    return json.loads(value[len("literal:") :])


def _fixture_response(stem: str) -> dict[str, Any]:
    return json.loads((FIXTURE_ROOT / f"{stem}.json").read_text(encoding="utf-8"))["response_json"]


def test_product_directory_contains_no_python_or_forbidden_provider_references() -> None:
    all_files = [path for path in PRODUCT_DIR.rglob("*") if path.is_file()]
    assert all_files

    python_files = [path for path in all_files if path.suffix == ".py"]
    assert python_files == [], f"product config must be YAML/JSON/Markdown only: {python_files}"

    for path in all_files:
        content = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_TOKENS:
            assert _forbidden_token_pattern(token).search(content) is None, (path, token)


def test_workflows_use_only_generic_atom_action_types_with_backend_resolved_policies() -> None:
    action_configs = {
        entry["action_config_id"]: entry
        for entry in _load_yaml("action_configs.yaml")["action_configs"]
    }

    for workflow_id, workflow in _workflows().items():
        assert (
            tuple(
                action_configs[step["action_config_id"]]["action_type"]
                for step in workflow["steps"]
            )
            == STEP_ACTION_TYPES[workflow_id]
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


def test_product_has_exactly_the_two_one_run_scenarios() -> None:
    """Each scenario is one workflow run (atom-ready-product-inventory.md: "Workflow runs: 1"),
    so no "explicit user-selected string" second-run input exists to be indexed out of an array."""
    assert _load_yaml("product.yaml")["scenarios"] == [DRAFT, CHECK]
    scenarios = _load_yaml("scenarios.yaml")["scenarios"]
    assert [s["scenario_id"] for s in scenarios] == [DRAFT, CHECK]
    assert set(_workflows()) == {DRAFT, CHECK}
    for scenario in scenarios:
        assert scenario["workflow_id"] == scenario["scenario_id"]
        assert scenario["allowed_next_actions"] == ["copy_result"]


def test_no_mapping_path_uses_brackets_or_numeric_segments() -> None:
    """Bracket indexing is rejected by config validation, but a numeric dotted segment passes it
    and only fails at runtime -- pin both here."""
    paths: list[str] = []
    for workflow in _workflows().values():
        for step in workflow["steps"]:
            for mapping in (step.get("input_mapping", {}), step.get("output_mapping", {})):
                for target, source in mapping.items():
                    paths.append(target)
                    if not source.startswith("literal:"):
                        paths.append(source.removeprefix("?"))
            if workflow["workflow_id"] == DRAFT and step["step_id"] == "generate_questions":
                assert step["when"] == "steps.detect_issues.output.issues"
            else:
                assert "when" not in step

    assert paths
    for path in paths:
        assert "[" not in path and "]" not in path, path
        assert not any(segment.isdigit() for segment in path.split(".")), path


@pytest.mark.parametrize("workflow_id", [DRAFT, CHECK])
def test_every_step_writes_its_own_key_of_the_composed_workflow_output(workflow_id: str) -> None:
    targets = [t for step in _workflows()[workflow_id]["steps"] for t in step["output_mapping"]]
    schema = _load_schema(OUTPUT_SCHEMA_REFS[workflow_id])

    assert all(t.startswith("context.workflow_output.") for t in targets)  # never the whole output
    keys = {t.removeprefix("context.workflow_output.") for t in targets}
    if workflow_id == DRAFT:
        target = "context.workflow_output.questions"
        assert targets.count(target) == 2
        assert _steps(DRAFT)["detect_issues"]["output_mapping"][target] == "literal:[]"
        assert len(keys) == len(targets) - 1
    else:
        assert len(keys) == len(targets)
    assert keys == set(schema["properties"])
    if workflow_id == DRAFT:
        assert schema["required"] == ["extracted"]
        assert schema["dependentRequired"] == {"issues": ["questions"], "questions": ["issues"]}
    else:
        assert keys == set(schema["required"])


def test_config_owned_literals_agree_with_the_output_schemas() -> None:
    """The A01 field list and A11 categories/criteria live in workflows.yaml but bound the output
    schemas' closed shapes; editing one without the other must fail here."""
    for workflow_id in (DRAFT, CHECK):
        extract = _steps(workflow_id)["extract"]["input_mapping"]
        fields = _literal(extract["fields"])
        assert _literal(extract["strict"]) is True
        assert [f["name"] for f in fields] == EXTRACTED_FIELDS + ["analysis_language"]
        list_type, language_type = (
            ("nonempty_text_list", "language_tag") if workflow_id == DRAFT else ("array_of_strings", "string")
        )
        assert [f["type"] for f in fields] == [list_type] * len(EXTRACTED_FIELDS) + [language_type]
        extracted = _load_schema(OUTPUT_SCHEMA_REFS[workflow_id])["properties"]["extracted"][
            "properties"
        ]
        assert set(extracted["values"]["properties"]) == set(
            EXTRACTED_FIELDS + ["analysis_language"]
        )
        assert set(extracted["missing_fields"]["items"]["enum"]) == set(EXTRACTED_FIELDS)
        assert set(extracted["confidence"]["properties"]) == set(
            EXTRACTED_FIELDS + ["analysis_language"]
        )
        for name in EXTRACTED_FIELDS:
            assert extracted["values"]["properties"][name]["type"] == "array"

    compare = _steps(CHECK)["compare"]["input_mapping"]
    categories = _literal(compare["categories"])
    criteria = _literal(compare["criteria"])
    criterion_ids = [c["id"] for c in criteria]
    comparison = _load_schema(OUTPUT_SCHEMA_REFS[CHECK])["properties"]["comparison"]

    assert set(comparison["properties"]["verdict"]["enum"]) == set(categories)
    assert len(set(criterion_ids)) == len(criterion_ids)
    assert all(c["weight"] > 0 and c["description"].strip() for c in criteria)
    # deltas is fixed to one entry per criterion, in workflow order, each pinned to its id.
    assert comparison["properties"]["deltas"]["minItems"] == len(criteria)
    assert comparison["properties"]["deltas"]["maxItems"] == len(criteria)
    defs = _load_schema(OUTPUT_SCHEMA_REFS[CHECK])["$defs"]
    prefix = comparison["properties"]["deltas"]["prefixItems"]
    assert [
        defs[ref["$ref"].rsplit("/", 1)[1]]["properties"]["criterion_id"]["const"] for ref in prefix
    ] == (criterion_ids)
    assert comparison["properties"]["rationale"]["maxLength"] == 500  # A11's own cap


@pytest.mark.parametrize("suffix", ["", ".weak_input"])
def test_fixture_deltas_cover_the_workflows_criterion_ids_in_order(suffix: str) -> None:
    criterion_ids = [
        c["id"] for c in _literal(_steps(CHECK)["compare"]["input_mapping"]["criteria"])
    ]
    deltas = _fixture_response("acceptance_builder.compare_v1" + suffix)["deltas"]

    assert [d["criterion_id"] for d in deltas] == criterion_ids


@pytest.mark.parametrize("state", ["present_and_missing", "absent_from_both", "confidence_only"])
def test_a01_field_invariants_hold_for_every_configured_field(state: str) -> None:
    """The canonical schema must reject what A01's cross-validator rejects, for every field in the
    workflow's own A01 field list."""
    schema = _load_schema(OUTPUT_SCHEMA_REFS[DRAFT])
    validator = jsonschema.validators.validator_for(schema)(schema)
    complete = _fixture_response("acceptance_builder.extract_v1")

    def output(extracted: dict[str, Any]) -> dict[str, Any]:
        return {"extracted": extracted, "issues": [], "questions": []}

    assert validator.is_valid(output(complete))  # control: every field present, none missing
    for name in EXTRACTED_FIELDS:
        extracted = json.loads(json.dumps(complete))
        if state == "present_and_missing":
            extracted["missing_fields"] = [name]
        elif state == "absent_from_both":
            del extracted["values"][name]
            extracted["confidence"].pop(name, None)
        else:
            del extracted["values"][name]
            extracted["missing_fields"] = [name]
        assert not validator.is_valid(output(extracted)), (state, name)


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

    for entry in _load_yaml("schemas.yaml")["schemas"]:
        assert_closed(_load_schema(entry["schema_ref"]), entry["schema_ref"])


def test_quota_policy_ref_resolves_to_the_declared_lifetime_product_quota() -> None:
    product = _load_yaml("product.yaml")
    quotas = _load_yaml("quotas.yaml")["quota_policies"]

    assert product["quota_policy_ref"] == "acceptance_builder.guest_quota_v1"
    (policy,) = [p for p in quotas if p["quota_policy_id"] == "acceptance_builder.guest_quota_v1"]
    assert policy["unit"] == "scenario_run"
    assert policy["period"] == "lifetime"
    assert policy["dimension"] == "product"
    assert isinstance(policy["limit_count"], int) and policy["limit_count"] > 0


def _assert_same_shape(ours: dict[str, Any], kernel: dict[str, Any], where: str) -> None:
    """A locally-inlined copy of a kernel atom-output schema must keep its properties, required
    set, and per-property types in sync with the kernel original, since cross-file `$ref` isn't
    supported. Properties this product deliberately narrows (enum/const) are compared by name
    only."""
    assert set(ours["properties"]) == set(kernel["properties"]), where
    assert set(ours["required"]) == set(kernel["required"]), where
    for name, kernel_property in kernel["properties"].items():
        if "type" in ours["properties"][name]:
            assert ours["properties"][name]["type"] == kernel_property["type"], (where, name)


def test_inlined_kernel_atom_output_copies_stay_in_sync_with_the_kernel_schemas() -> None:
    check = _load_schema(OUTPUT_SCHEMA_REFS[CHECK])
    draft = _load_schema(OUTPUT_SCHEMA_REFS[DRAFT])
    kernel_extract = _load_schema("kernel.schemas.extract_output_v1")
    kernel_compare = _load_schema("kernel.schemas.compare_classify_output_v1")

    steps = _steps(DRAFT)
    props = draft["properties"]
    taxonomy = _literal(steps["detect_issues"]["input_mapping"]["taxonomy"])
    assert _literal(steps["generate_questions"]["input_mapping"]["taxonomy"]) == taxonomy
    for field, atom in (("issues", "issue_detection"), ("questions", "generate_questions")):
        item = props[field]["items"]
        kernel = _load_schema(f"kernel.schemas.{atom}_output_v1")
        _assert_same_shape(item, kernel["properties"][field]["items"], field)
        assert item["properties"]["category"]["enum"] == taxonomy
    assert (
        _literal(steps["generate_questions"]["input_mapping"]["max_questions"])
        == props["questions"]["maxItems"]
        == 5
    )

    # The extract copy is identical in both product schemas.
    assert draft["properties"]["extracted"] == check["properties"]["extracted"]
    for output in (draft, check):
        _assert_same_shape(output["properties"]["extracted"], kernel_extract, "extracted")
    comparison = check["properties"]["comparison"]
    _assert_same_shape(comparison, kernel_compare, "comparison")
    for criterion in _literal(_steps(CHECK)["compare"]["input_mapping"]["criteria"]):
        _assert_same_shape(
            check["$defs"][f"delta_{criterion['id']}"],
            kernel_compare["properties"]["deltas"]["items"],
            criterion["id"],
        )
    assert comparison["properties"]["confidence"] == kernel_compare["properties"]["confidence"]


def _resolves(schema: dict[str, Any], path: str) -> bool:
    """Whether dotted `path` names a property chain in the closed object schema `schema`."""
    node = schema
    for segment in path.split("."):
        if segment not in node.get("properties", {}):
            return False
        node = node["properties"][segment]
    return True


def test_renderer_contract_agrees_with_workflows_and_scenarios() -> None:
    contract = _load_yaml("renderer_contract.yaml")["renderer_contract"]
    scenarios = {s["scenario_id"]: s for s in _load_yaml("scenarios.yaml")["scenarios"]}
    parts = {part["part_id"]: part for part in contract["parts"]}

    assert {s["scenario_id"] for s in contract["scenarios"]} == set(scenarios)
    for entry in contract["scenarios"]:
        workflow = _workflows()[entry["scenario_id"]]
        assert entry["output_schema_ref"] == workflow["output_schema_ref"]
        output_schema = _load_schema(workflow["output_schema_ref"])
        assert set(entry["parts"]) <= set(parts)
        top_level_fields = {parts[p]["field"].split(".")[0] for p in entry["parts"]}
        assert top_level_fields == set(output_schema["properties"]), entry["scenario_id"]
        assert all(_resolves(output_schema, parts[p]["field"]) for p in entry["parts"])
    assert contract["next_action"] in scenarios[DRAFT]["allowed_next_actions"]
    assert contract["next_action"] in scenarios[CHECK]["allowed_next_actions"]
    assert parts["comparison_verdict"]["field"] == "comparison"
    # Only check_v1 has a verdict; the contract must not present it for draft_v1.
    draft_parts = next(s for s in contract["scenarios"] if s["scenario_id"] == DRAFT)["parts"]
    assert "comparison_verdict" not in draft_parts
    # The verdict is on general criteria, not the extracted list -- the contract must say so.
    assert (
        "not item by item" in " ".join(parts["comparison_verdict"]["description"].split()).lower()
    )


def test_copy_text_is_derived_from_structured_fields_never_from_the_a10_document() -> None:
    """The copy-ready text must not have a free-form model output as its authority: `document` is
    A10's narrative and is display-only, so nothing it invents can reach what the user sends."""
    contract = _load_yaml("renderer_contract.yaml")["renderer_contract"]
    copy_text = contract["copy_text"]
    parts = {part["part_id"]: part for part in contract["parts"]}
    schemas = {
        entry["scenario_id"]: _load_schema(entry["output_schema_ref"])
        for entry in contract["scenarios"]
    }

    assert copy_text["authority"] == "structured_fields_only"
    assert copy_text["not_copyable_fields"] == ["document"]
    assert "canonical_field" not in contract  # `document` is deliberately not the canonical field
    assert "narrative_document" not in parts

    blocks = {block["block_id"]: block for block in copy_text["blocks"]}
    assert list(blocks) == [
        "verdict",
        "acceptance_criteria",
        "assumptions",
        "deliverables",
        "risks",
        "client_questions",
        "open_gaps",
    ]
    for block in blocks.values():
        applies_to = block.get("scenarios", list(schemas))
        assert applies_to
        for scenario_id in applies_to:
            for path in [block["source"], *block.get("also_uses", [])]:
                assert path.split(".")[0] != "document", (block["block_id"], path)
                assert _resolves(schemas[scenario_id], path), (scenario_id, path)
    # The verdict block exists only where there is a comparison.
    assert blocks["verdict"]["scenarios"] == [CHECK]
    for key in ("risks", "client_questions"):
        assert blocks[key]["scenarios"] == [DRAFT]
    for key in (*EXTRACTED_FIELDS, "open_gaps"):
        assert "scenarios" not in blocks[key]
    # Every list block's absent-list text is the one the output schemas pin for the document.
    for block_id in ("acceptance_criteria", "assumptions", "deliverables"):
        assert blocks[block_id]["when_absent"] == "analysis_language.missing"
    # Fallback semantics follow the source schema: the list sources are optional keys of `values`
    # (and an empty array is invalid), so their fallback is `when_absent`; `missing_fields` is
    # required and is `[]` for a complete brief, so its fallback is `when_empty`.
    for scenario_id, schema in schemas.items():
        extracted = schema["properties"]["extracted"]
        assert "missing_fields" in extracted["required"], scenario_id
        for block_id in ("acceptance_criteria", "assumptions", "deliverables"):
            field = blocks[block_id]["source"].rsplit(".", 1)[1]
            assert field not in extracted["properties"]["values"].get("required", []), field
            assert extracted["properties"]["values"]["properties"][field]["minItems"] == 1, field
            assert "when_absent" in blocks[block_id] and "when_empty" not in blocks[block_id]
    assert "when_empty" in blocks["open_gaps"] and "when_absent" not in blocks["open_gaps"]
    complete = _fixture_response("acceptance_builder.extract_v1")
    assert complete["missing_fields"] == []  # the normal no-gap case is empty, not absent
    assert blocks["open_gaps"]["when_empty"] == "analysis_language.lists_present"
    assert blocks["open_gaps"]["when_empty_check"] == "analysis_language.complete"
    # Each block's source is also a rendered part, so the page and the copy agree on the authority.
    part_fields = {part["field"] for part in contract["parts"]}
    assert {block["source"] for block in copy_text["blocks"]} - {
        "comparison.verdict"
    } <= part_fields
    assert "comparison" in part_fields


@pytest.mark.parametrize(
    "fixture_path", sorted(FIXTURE_ROOT.glob("acceptance_builder.*.json")), ids=lambda p: p.stem
)
def test_fixture_satisfies_its_atoms_output_schema(fixture_path: Path) -> None:
    (stem,) = (s for s in FIXTURE_KERNEL_SCHEMAS if fixture_path.name.startswith(s + "."))
    schema = _load_schema(FIXTURE_KERNEL_SCHEMAS[stem])
    jsonschema.validate(_fixture_response(fixture_path.stem), schema)


def test_every_action_config_has_a_happy_and_a_weak_input_fixture() -> None:
    action_config_ids = {
        entry["action_config_id"] for entry in _load_yaml("action_configs.yaml")["action_configs"]
    }
    assert action_config_ids <= set(
        FIXTURE_KERNEL_SCHEMAS
    )  # Older document fixtures remain historical test data.
    for action_config_id in action_config_ids:
        assert (FIXTURE_ROOT / f"{action_config_id}.json").is_file()
        assert (FIXTURE_ROOT / f"{action_config_id}.weak_input.json").is_file()


def test_prompt_and_schema_manifests_point_at_existing_files() -> None:
    prompt_refs = set()
    for entry in _load_yaml("prompts.yaml")["prompts"]:
        assert (PRODUCT_DIR / entry["template_path"]).is_file(), entry["prompt_ref"]
        prompt_refs.add(entry["prompt_ref"])
    for entry in _load_yaml("schemas.yaml")["schemas"]:
        assert (PRODUCT_DIR / entry["file_path"]).is_file(), entry["schema_ref"]
    for entry in _load_yaml("action_configs.yaml")["action_configs"]:
        assert entry["prompt_ref"] in prompt_refs, entry["action_config_id"]


@pytest.mark.parametrize(
    ("verdict", "statuses", "valid"),
    [
        ("insufficient_brief", ["partial"] * 4, True),
        ("insufficient_brief", ["partial"] * 3 + ["match"], True),
        ("insufficient_brief", ["mismatch", "match", "partial", "mismatch"], True),
        ("insufficient_brief", ["partial"] * 3 + ["unknown"], False),
        ("partially_meets", ["partial", "partial", "match", "match"], True),
        ("does_not_meet", ["partial", "partial", "match", "match"], False),
        ("does_not_meet", ["mismatch", "partial", "match", "match"], True),
        ("partially_meets", ["mismatch", "partial", "match", "match"], False),
        ("meets_expectations", ["match"] * 4, True),
    ],
)
def test_delivery_evidence_verdict(verdict: str, statuses: list[str], valid: bool) -> None:
    comparison = _fixture_response("acceptance_builder.compare_v1")
    comparison["verdict"] = verdict
    for delta, status in zip(comparison["deltas"], statuses, strict=True):
        delta["status"] = status
    schema = _load_schema(OUTPUT_SCHEMA_REFS[CHECK])
    validator = jsonschema.validators.validator_for(schema)(schema)
    assert (
        validator.is_valid(
            {
                "extracted": _fixture_response("acceptance_builder.extract_v1"),
                "comparison": comparison,
            }
        )
        is valid
    )


def test_clarity_and_comparison_rules_distinguish_silence_from_failure() -> None:
    criteria = _literal(_steps(CHECK)["compare"]["input_mapping"]["criteria"])
    clarity = next(item["description"] for item in criteria if item["id"] == "clarity")
    assert "what was not" not in clarity
    assert "does not have to list work that was not done" in clarity
    rules = (PRODUCT_DIR / "prompts/compare.v1.md").read_text(encoding="utf-8")
    assert "says too little to judge a criterion is a `mismatch`" not in rules
    for phrase in (
        "insufficient_brief",
        "Silence or missing detail is never a `mismatch`",
        "three weeks from the start",
    ):
        assert phrase in rules


def test_check_quote_mode_and_extraction_coverage_contract() -> None:
    assert _literal(_steps(CHECK)["compare"]["input_mapping"]["require_verbatim_evidence"]) is True
    for scenario in (DRAFT, CHECK):
        fields = _literal(_steps(scenario)["extract"]["input_mapping"]["fields"])
        deliverables = next(field for field in fields if field["name"] == "deliverables")
        assert "Every distinct named output" in deliverables["description"]
        assert "unresolved dependencies" in deliverables["description"]
    prompt = (PRODUCT_DIR / "prompts/compare.v1.md").read_text(encoding="utf-8")
    assert "When the flag is absent or false, omit `explanation`" in prompt
