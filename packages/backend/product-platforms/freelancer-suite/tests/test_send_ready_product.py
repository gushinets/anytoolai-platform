"""Product-owned schema and renderer contract tests for ANY-230."""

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

(PRODUCT,) = (p for p in FreelancerSuiteBundle().config_roots() if p.name == "send_ready")
ROOT = Path(__file__).resolve().parents[5]
AXES = ["clarity", "tone", "actionability"]
READY_SCORE = 7


def load_yaml(path: str) -> Any:
    return yaml.safe_load((PRODUCT / path).read_text(encoding="utf-8"))


def schema(name: str) -> dict:
    return json.loads((PRODUCT / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))


def validate(name: str, payload: dict) -> None:
    jsonschema.validate(payload, schema(name))


def fixture(step: str, suffix: str = "") -> dict:
    path = (
        ROOT
        / "tests/fixtures/provider/fake_provider_outputs"
        / f"send_ready.{step}_v1{suffix}.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))["response_json"]


def diagnosis() -> dict:
    return {"source_text": "Draft", **fixture("detect"), "assessment": fixture("score")}


def test_provider_neutral_resources():
    spec = importlib.util.spec_from_file_location(
        "freelancer_suite_test_support", Path(__file__).with_name("_test_support.py")
    )
    assert spec and spec.loader
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    for path in PRODUCT.rglob("*"):
        if path.is_file():
            assert path.suffix in {".yaml", ".json", ".md"}
            for token in support.FORBIDDEN_PROVIDER_TERMS:
                pattern = rf"\b{re.escape(token)}\b" if token.isidentifier() else re.escape(token)
                assert not re.search(pattern, path.read_text(encoding="utf-8"), re.IGNORECASE), (
                    path,
                    token,
                )


@pytest.mark.parametrize("suffix", ["", ".weak_input"])
def test_fixture_shapes(suffix):
    output = {
        "source_text": "Draft",
        **fixture("detect", suffix),
        "assessment": fixture("score", suffix),
    }
    validate("diagnose_output", output)
    for gap in [item["description"] for item in output["issues"]] + [
        item["commentary"] for item in output["assessment"]["scores"]
    ]:
        validate("rewrite_input", {"source_text": output["source_text"], "selected_gap": gap})
        validate("rewrite_output", {"selected_gap": gap, **fixture("rewrite", suffix)})


def test_authored_strings_and_limits_match():
    source = "  " + "a" * 3997 + "\n"
    gap = " \n" + "g" * 5000 + " "
    validate("diagnose_input", {"source_text": source})
    validate("rewrite_input", {"source_text": source, "selected_gap": gap})
    output = diagnosis()
    output["source_text"] = source
    output["issues"][0]["description"] = gap
    validate("diagnose_output", output)
    validate("rewrite_output", {"selected_gap": gap, **fixture("rewrite")})
    pattern = json.loads(
        (ROOT / "configs/kernel/schemas/issue_detection_output.schema.json").read_text(
            encoding="utf-8"
        )
    )["$defs"]["authoredText"]["pattern"]
    assert schema("diagnose_input")["properties"]["source_text"]["pattern"] == pattern
    assert (
        schema("diagnose_input")["properties"]["source_text"]
        == schema("rewrite_input")["properties"]["source_text"]
        == schema("diagnose_output")["properties"]["source_text"]
    )


@pytest.mark.parametrize(
    ("values", "has_issues", "verdict", "choices"),
    [
        ([7, 7, 7], False, "ready_to_send", 0),
        ([7, 8, 6.9], False, "review_before_sending", 1),
        ([8, 8, 8], True, "review_before_sending", 2),
        ([4, 5, 4], True, "review_before_sending", 5),
    ],
)
def test_verdict_and_gap_contract(values, has_issues, verdict, choices):
    contract = load_yaml("renderer_contract.yaml")["renderer_contract"]["scenarios"][0]
    output = diagnosis()
    output["issues"] = output["issues"] if has_issues else []
    for item, value in zip(output["assessment"]["scores"], values, strict=True):
        item["score"] = value
    output["assessment"]["dominant_axes"] = [
        axis for axis, score in zip(AXES, values, strict=True) if score == max(values)
    ]
    output["assessment"]["weakest_axes"] = [
        axis for axis, score in zip(AXES, values, strict=True) if score == min(values)
    ]
    validate("diagnose_output", output)
    ready = contract["verdict"]["ready_to_send"]
    assert ready["issues_empty"] is True
    cutoff = ready["minimum_axis_score"]
    assert cutoff == READY_SCORE
    assert contract["gap_selection"]["sources"][1]["when_score_below"] == cutoff
    actual = (
        "ready_to_send"
        if not output["issues"] and min(values) >= cutoff
        else contract["verdict"]["otherwise"]
    )
    assert actual == verdict
    gaps = [issue["description"] for issue in output["issues"]] + [
        score["commentary"] for score in output["assessment"]["scores"] if score["score"] < cutoff
    ]
    assert len(gaps) == choices
    for gap in gaps:
        validate("rewrite_input", {"source_text": output["source_text"], "selected_gap": gap})


@pytest.mark.parametrize(
    "mutation",
    [
        lambda x: x.update(extra=True),
        lambda x: x["issues"][0].update(extra=True),
        lambda x: x["issues"][0].update(severity="critical"),
        lambda x: x["issues"][0].update(description="\u200b"),
        lambda x: x["issues"][0].update(category="unknown"),
        lambda x: x["assessment"].update(extra=True),
        lambda x: x["assessment"]["scores"][0].pop("commentary"),
        lambda x: x["assessment"]["scores"][0].update(commentary="\u200b"),
        lambda x: x["assessment"]["scores"][0].update(score=10.1),
        lambda x: x["assessment"]["scores"][0].update(score=0),
        lambda x: x["assessment"]["scores"][0].update(axis_id="tone"),
        lambda x: x["assessment"]["scores"][0].update(extra=True),
        lambda x: x["assessment"]["scores"].pop(),
    ],
)
def test_diagnosis_rejects_malformed_artifacts(mutation):
    output = diagnosis()
    mutation(output)
    with pytest.raises(jsonschema.ValidationError):
        validate("diagnose_output", output)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda x: x.update(extra=True),
        lambda x: x["rewrites"][0].update(extra=True),
        lambda x: x["rewrites"][0].update(text="\u200b"),
        lambda x: x["rewrites"].pop(),
        lambda x: x.update(best_pick=3),
    ],
)
def test_rewrite_rejects_malformed_artifacts(mutation):
    output = {"selected_gap": "gap", **fixture("rewrite")}
    mutation(output)
    with pytest.raises(jsonschema.ValidationError):
        validate("rewrite_output", output)


def test_renderer_references_resolve():
    contract = load_yaml("renderer_contract.yaml")["renderer_contract"]
    workflows = {w["workflow_id"]: w for w in load_yaml("workflows.yaml")["workflows"]}
    scenarios = {s["scenario_id"]: s for s in load_yaml("scenarios.yaml")["scenarios"]}
    schemas = {s["schema_ref"]: s for s in load_yaml("schemas.yaml")["schemas"]}
    parts = {p["part_id"]: p for p in contract["parts"]}
    for entry in contract["scenarios"]:
        scenario = scenarios[entry["scenario_id"]]
        assert entry["next_action"] in scenario["allowed_next_actions"]
        assert entry["output_schema_ref"] == workflows[scenario["workflow_id"]]["output_schema_ref"]
        definition = schemas[entry["output_schema_ref"]]
        assert entry["output_schema_version"] == definition["version"]
        output_schema = json.loads((PRODUCT / definition["file_path"]).read_text(encoding="utf-8"))
        paths = [*entry["copyable_fields"]]
        for part_id in entry["parts"]:
            part = parts[part_id]
            paths.extend(part["fields"] if "fields" in part else [part["field"]])
        paths.extend(
            source["field"] for source in entry.get("gap_selection", {}).get("sources", [])
        )
        for path in paths:
            node = output_schema
            for key in path.split("."):
                if node["type"] == "array":
                    node = node["items"]
                node = node["properties"][key]
    rewrite = contract["scenarios"][1]
    assert rewrite["copyable_fields"] == ["rewrites.text"]
    assert rewrite["activation"] == {
        "event_type": "client.next_action_clicked",
        "checkpoint_id": "result_ready",
        "next_action_id": "copy_result",
        "trigger": "first_successful_clipboard_copy",
    }
