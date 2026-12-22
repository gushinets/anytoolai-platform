"""Collect multilingual brief evaluations and ledger evidence on an isolated local live stack.

Model selection belongs to the stack's backend configuration. This collector never changes it.
Each invocation creates a new directory; failures and previous series are never overwritten.
The report requires a human decision for every authored field, semantic criterion, and strict Check quote.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from enum import StrEnum
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from anytoolai_platform_core.structured_output.schemas import publication_schema
from draft_risk_review import DECISION_FIELDS, decision_questions
from jsonschema import Draft202012Validator
from proposal_ai_eval import _docker, _git_state, _parse_compose_project, _request

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SUITE = "tests/fixtures/brief_language_eval/cases.json"
VERDICT_SUITE = "tests/fixtures/acceptance_verdict_eval/cases.json"
CLARIFICATION_SUITE = "brief-decoder-clarifications"
SUITE_PATHS = {
    DEFAULT_SUITE: ROOT / DEFAULT_SUITE,
    VERDICT_SUITE: ROOT / VERDICT_SUITE,
    "acceptance-coverage": ROOT / "tests/fixtures/acceptance_builder_eval/any-613-coverage.json",
    "task-presence": ROOT / "tests/fixtures/brief_decoder_eval/task_presence.json",
    "date-status-questions": ROOT / "tests/fixtures/brief_decoder_eval/date_status_questions.json",
    CLARIFICATION_SUITE: ROOT / "tests/fixtures/brief_decoder_eval/clarification_coverage.json",
}
WORKER_PYTHON = "/app/apps/platform-worker/.venv/bin/python"
PRODUCTS = (
    ROOT / "packages/backend/product-platforms/freelancer-suite/src"
    / "anytoolai_freelancer_suite/products"
)
BRIEF_DECODER = "brief_decoder.decode_v1"
BRIEF_DECODER_LEGACY_VERSION = 2
BRIEF_DECODER_PROJECTED_VERSION = 3
DRAFT = "acceptance_builder.draft_v1"
CHECK = "acceptance_builder.check_v1"
OUTPUT_SCHEMAS = {
    BRIEF_DECODER: "brief_decoder/schemas/decode_output.schema.json",
    DRAFT: "acceptance_builder/schemas/draft_output.schema.json",
    CHECK: "acceptance_builder/schemas/check_output.schema.json",
}
SCENARIOS = tuple(OUTPUT_SCHEMAS)


class EvidenceContract(StrEnum):
    ANY761_ARCHIVE = "any761-archive"
    EXPLANATORY_CHECK_V1 = "explanatory-check-v1"
    VERBATIM_CHECK_V1 = "verbatim-check-v1"
    VERBATIM_CHECK_V2 = "verbatim-check-v2"


EVIDENCE_CONTRACT = EvidenceContract.VERBATIM_CHECK_V2
# These suites measure a planned acceptance matrix, rather than a fail-fast diagnostic.
COMPLETE_MATRIX_SUITES = frozenset({"acceptance-coverage", VERDICT_SUITE, CLARIFICATION_SUITE})
# Pre-ANY-613 Check schema fingerprints: ANY-893 worker evidence and the versioned
# collector releases (including CRLF checkouts).
_LEGACY_CHECK_SCHEMA_HASHES = {
    "ce14623df715d4d33b6030aad11afe202d0075180ec0c84728e7be5c233a6b30",
    "9ec60dcc828cacd100cd3259821826e9c34934930d1ec2113073cfbf506b02ef",
    "0d5b42354469f49328440262f1b44c161ed8aee80c90b29ec749c43d6803e2d5",
    "d23b68014abb4dc4bf3abf6a43ad1602337a71857ce22a696cc66277ce0fb44e",
    "87ed45a4e576fb0a25eb021a0b6a1b00e50be1c9a7d9e788427528f05c9c0e3c",
}
_CHECK_SCHEMA_PATH = (PRODUCTS / OUTPUT_SCHEMAS[CHECK]).relative_to(ROOT).as_posix()


def _legacy_check_manifest(manifest: dict) -> bool:
    hashes = manifest.get("snapshot", {}).get("source_sha256", {})
    return (
        manifest.get("evidence_contract") == "current"
        and hashes.get(_CHECK_SCHEMA_PATH) in _LEGACY_CHECK_SCHEMA_HASHES
        and "configs/kernel/schemas/compare_classify_output.schema.json" not in hashes
    )


def manifest_contract(
    manifest: dict, *, historical_any761: bool = False
) -> EvidenceContract:
    if historical_any761:
        cases = manifest.get("cases", [])
        if "evidence_contract" in manifest or not cases or not all(
            _is_any761_archive_case(case) for case in cases
        ):
            raise ValueError("--historical-any-761 requires an unversioned ANY-761 AB archive")
        return EvidenceContract.ANY761_ARCHIVE
    version = manifest.get("evidence_contract")
    if version is None:
        return EVIDENCE_CONTRACT
    if version == "current":
        return (
            EvidenceContract.EXPLANATORY_CHECK_V1
            if _legacy_check_manifest(manifest)
            else EvidenceContract.VERBATIM_CHECK_V1
        )
    if version in (EvidenceContract.VERBATIM_CHECK_V1, EVIDENCE_CONTRACT):
        return EvidenceContract(version)
    raise ValueError("unknown evidence contract")


# Read the running worker's files, not a potentially different host checkout. Never export keys.
SNAPSHOT = """
import hashlib, json
from pathlib import Path
import yaml
root = Path('/app')
products = (root / 'packages/backend/product-platforms/freelancer-suite/src'
            / 'anytoolai_freelancer_suite/products')
files = [root / 'configs/kernel/litellm_router.yaml',
         products.parent / 'brief_decoder_result.py']
kernel = root / 'configs/kernel/schemas'
files.extend(kernel / name for name in (
    'extract_input.schema.json', 'extract_output.schema.json', 'issue_detection_output.schema.json',
    'generate_questions_input.schema.json', 'generate_questions_output.schema.json',
    'compare_classify_input.schema.json', 'compare_classify_output.schema.json',
))
for name in ('brief_decoder', 'acceptance_builder'):
    files += sorted(p for p in (products / name).rglob('*') if p.is_file())
hashes = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
router = yaml.safe_load(files[0].read_text(encoding="utf-8"))
models = [{k: e['litellm_params'].get(k) for k in ('model', 'reasoning_effort')}
          | {'alias': e['model_name']} for e in router['model_list']]
print(json.dumps({'source_sha256': hashes, 'configured_models': models}))
"""

# SQLAlchemy binds the session ID; all credentials stay inside the worker.
LEDGER = """
import json, sys
import sqlalchemy as sa
from anytoolai_platform_worker.settings import WorkerSettings
from anytoolai_platform_core.storage.db import (
    action_runs_table, artifacts_table, provider_calls_table, create_sync_engine,
)
settings = WorkerSettings.from_env()
engine = create_sync_engine(settings.database_url,
                            decode_database_name=settings.decode_database_name)
with engine.connect() as connection:
    result = {}
    tables = [('actions', action_runs_table), ('artifacts', artifacts_table),
              ('calls', provider_calls_table)]
    for name, table in tables:
        query = sa.select(table).where(table.c.scenario_session_id == sys.argv[1])
        rows = connection.execute(query).mappings()
        result[name] = [dict(row) for row in rows]
print(json.dumps(result, default=str))
"""


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def evidence_path(directory: Path, filename: str) -> Path:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.review)?\.json", filename) is None:
        raise ValueError("invalid evidence filename")
    path = directory / filename
    if not path.resolve().is_relative_to(directory.resolve()):
        raise ValueError("evidence path resolves outside the output directory")
    return path


def write_json(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def authored_fields(output: dict) -> dict[str, str]:
    """Enumerate authored prose; legacy mixed evidence remains reviewable."""
    fields = {}

    def visit(value: object, path: str) -> None:
        if isinstance(value, str):
            fields[path] = value
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}/{index}")
        elif isinstance(value, dict):
            for key, item in value.items():
                visit(item, f"{path}/{key}")

    for key in ("brief", "extracted"):
        values = output.get(key, {}).get("values", {})
        visit(
            {name: value for name, value in values.items() if name != "analysis_language"},
            f"/{key}/values",
        )
    for key, names in (
        ("issues", ("description", "evidence")),
        ("questions", ("question", "rationale")),
    ):
        for index, item in enumerate(output.get(key, [])):
            for name in names:
                if name in item:
                    visit(item[name], f"/{key}/{index}/{name}")
    comparison = output.get("comparison", {})
    if "rationale" in comparison:
        visit(comparison["rationale"], "/comparison/rationale")
    for index, delta in enumerate(comparison.get("deltas", [])):
        name = "explanation" if "explanation" in delta else "evidence"
        visit(delta[name], f"/comparison/deltas/{index}/{name}")
    document = output.get("document", {})
    if "summary" in document:
        visit(document["summary"], "/document/summary")
    for index, section in enumerate(document.get("sections", [])):
        visit(section["content"], f"/document/sections/{index}/content")
    return fields


@cache
def _output_validator(scenario: str, *, historical: bool = False) -> Draft202012Validator:
    path = PRODUCTS / OUTPUT_SCHEMAS[scenario]
    schema = json.loads(path.read_text(encoding="utf-8"))
    return Draft202012Validator(schema if historical else publication_schema(schema))


def _brief_decoder_version(record: dict) -> int | None:
    # Historical records predate capture of the Result API's workflow_version.
    version = record.get("workflow_version", BRIEF_DECODER_LEGACY_VERSION)
    return version if type(version) is int else None


def _brief_presentation_error(record: dict, output: dict) -> str | None:
    version = _brief_decoder_version(record)
    if version == BRIEF_DECODER_LEGACY_VERSION:
        return None
    if version != BRIEF_DECODER_PROJECTED_VERSION:
        return f"{BRIEF_DECODER} has an unsupported workflow version"
    presentation = record.get("presentation")
    if (
        not isinstance(presentation, dict)
        or primary_language(presentation.get("analysis_language")) is None
    ):
        return f"{BRIEF_DECODER} v3 output requires a valid presentation.analysis_language"
    ready = not (output["issues"] or output["brief"]["missing_fields"] or output["questions"])
    if presentation.get("ready") is not ready:
        return f"{BRIEF_DECODER} v3 presentation.ready disagrees with structured output"
    return None


def output_contract_error(
    record: dict, *, contract: EvidenceContract = EVIDENCE_CONTRACT
) -> str | None:
    """Check the planned scenario before treating its output as reviewable evidence."""
    output = record.get("output")
    # A clarification run can have an observed result ID despite a failed result fetch.
    if output is None and (
        not record.get("result_id") or ("terminal_status" in record and record.get("error"))
    ):
        return None
    scenario = record["case"]["scenario_id"]
    historical = contract == EvidenceContract.ANY761_ARCHIVE
    if isinstance(output, dict):
        if historical and scenario.startswith("acceptance_builder.") and "document" in output:
            # The archived document shape predates the current stored-result schema.
            return None
        if scenario == DRAFT and not historical and not {"issues", "questions"} <= output.keys():
            return f"{scenario} output requires both issues and questions"
    legacy_check = contract == EvidenceContract.EXPLANATORY_CHECK_V1 and scenario == CHECK
    error = next(
        _output_validator(scenario, historical=historical or legacy_check).iter_errors(output), None
    )
    if error is not None:
        return f"{scenario} output violates {error.validator} at {error.json_path}"
    if scenario == BRIEF_DECODER:
        source = record["case"].get("input")
        if not isinstance(source, dict) or output["brief_text"] != source.get("brief_text"):
            return f"{scenario} output at $.brief_text must match the planned brief verbatim"
    if legacy_check and any("explanation" in delta for delta in output["comparison"]["deltas"]):
        return f"{scenario} legacy evidence does not allow explanation"
    if scenario == CHECK and not historical and not legacy_check:
        sources = record["case"]["input"]
        for index, delta in enumerate(output["comparison"]["deltas"]):
            if not any(
                delta["evidence"] in sources[name] for name in ("brief_text", "deliverable_text")
            ):
                return f"{scenario} delta {index} evidence is not a verbatim source excerpt"
    if "issues" in output:
        issue_count = len(output["issues"])
        for index, question in enumerate(output["questions"]):
            if not 0 <= question["source_issue_index"] < issue_count:
                return (
                    f"{scenario} output at $.questions[{index}].source_issue_index "
                    f"must reference an issue (expected 0 <= index < {issue_count})"
                )
    return _brief_presentation_error(record, output) if scenario == BRIEF_DECODER else None


def review_decision_groups(
    record: dict, *, contract: EvidenceContract = EVIDENCE_CONTRACT
) -> dict[str, dict[str, bool | None]]:
    """Build the mandatory review decisions for a particular evidence contract.

    Each quote relevance decision asks whether that excerpt supports its own criterion,
    status and explanation, independently of the language of the quoted source.
    """
    output = record.get("output") or {}
    valid = not output_contract_error(record, contract=contract)
    groups = {
        "fields": dict.fromkeys(authored_fields(output) if valid else ()),
        "criteria": dict.fromkeys(record["case"]["criteria"]),
    }
    if contract == EvidenceContract.VERBATIM_CHECK_V2 and record["case"]["scenario_id"] == CHECK:
        groups["quote_relevance"] = dict.fromkeys(
            f"/comparison/deltas/{index}/evidence"
            for index, _ in enumerate(output.get("comparison", {}).get("deltas", []) if valid else ())
        )
    return groups


def review_template(
    record: dict, *, contract: EvidenceContract = EVIDENCE_CONTRACT
) -> dict:
    decision_field = DECISION_FIELDS.get(record["case"].get("family"))
    return {
        "evidence_sha256": digest(record),
        **({decision_field: None} if decision_field else {}),
        "reviewer": "",
        **review_decision_groups(record, contract=contract),
        "notes": "",
    }


def primary_language(tag: object) -> str | None:
    """Accept the AB contract's language tags, matching the presenter's primary subtag."""
    if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", tag):
        return None
    return tag.split("-")[0].lower()


def analysis_language_matches(record: dict, *, historical: bool = False) -> bool:
    output = record.get("output")
    if not output:
        return True
    if record["case"]["scenario_id"] == BRIEF_DECODER:
        if _brief_decoder_version(record) == BRIEF_DECODER_LEGACY_VERSION:
            return True
        values = record.get("presentation") or {}
    else:
        values = output.get("extracted", {}).get("values", {})
        # Historical document outputs also pass the generate_document ledger check.
        if historical and "document" in output and "analysis_language" not in values:
            return True
    actual = primary_language(values.get("analysis_language"))
    expected = primary_language(record["case"].get("expected_language"))
    return actual is not None and expected is not None and actual == expected


def task_presence_matches(case: dict, output: dict) -> bool:
    issues = output["issues"]
    marker = "missing_task_description"
    if not case["expected_missing_task"]:
        return all(issue["category"] != marker for issue in issues)
    return (
        len(issues) == 1
        and issues[0]["category"] == marker
        and issues[0]["severity"] == "high"
        and "evidence" not in issues[0]
        and not output["questions"]
    )


def _matches_result_artifact(record: dict, artifact: dict) -> bool:
    if artifact.get("content_json") != record["output"]:
        return False
    if record["case"]["scenario_id"] != BRIEF_DECODER:
        return True
    version = _brief_decoder_version(record)
    metadata = artifact.get("metadata") or {}
    if version == BRIEF_DECODER_LEGACY_VERSION:
        return metadata.get("workflow_version", version) == version
    return (
        metadata.get("workflow_version") == version
        and metadata.get("presentation") == record["presentation"]
    )


def review_status(
    record: dict, review: dict, *, contract: EvidenceContract = EVIDENCE_CONTRACT
) -> str:
    """Grade current evidence. Historical contracts require an explicit archive replay."""
    if review.get("evidence_sha256") != digest(record):
        raise ValueError("review does not belong to this evidence")
    if record.get("error") or record.get("evidence_error") or output_contract_error(
        record, contract=contract
    ):
        return "FAIL"
    expected = review_decision_groups(record, contract=contract)
    decisions = []
    for group, required in expected.items():
        actual = review.get(group)
        if not isinstance(actual, dict) or actual.keys() != required.keys():
            raise ValueError(f"incomplete or unexpected review {group}")
        decisions.extend(actual.values())
    historical = contract == EvidenceContract.ANY761_ARCHIVE
    if any(value is not None and type(value) is not bool for value in decisions):
        raise ValueError("review decisions must be true, false or null")
    output = record.get("output")
    case = record["case"]
    if (
        False in decisions
        or not analysis_language_matches(record, historical=historical)
        or (
            output
            and case.get("family") == "task-presence"
            and not task_presence_matches(case, output)
        )
    ):
        return "FAIL"
    ledger = record.get("ledger") or {}
    if not output or not ledger.get("calls"):
        return "PENDING"
    actions, artifacts = ledger.get("actions", []), ledger.get("artifacts", [])
    if not actions or not artifacts or not record.get("session_id") or not record.get("result_id"):
        return "PENDING"
    if any(
        row.get("scenario_session_id") != record["session_id"]
        for row in [*actions, *artifacts, *ledger["calls"]]
    ):
        raise ValueError("ledger belongs to another session")
    artifact_ids = {artifact["id"] for artifact in artifacts}
    action_ids = {action["id"] for action in actions}
    scenario = case["scenario_id"]
    expected_steps = {
        BRIEF_DECODER: {"extract", "detect_issues", "generate_questions"},
        DRAFT: {"extract", "detect_issues", "generate_questions"},
        CHECK: {"extract", "compare"},
    }[scenario]
    brief_version = _brief_decoder_version(record) if scenario == BRIEF_DECODER else None
    if brief_version == BRIEF_DECODER_LEGACY_VERSION:
        expected_steps.add("generate_document")
    if historical and scenario.startswith("acceptance_builder.") and "document" in output:
        expected_steps.add("generate_document")
    if historical and scenario == DRAFT and "issues" not in output:
        expected_steps -= {"detect_issues", "generate_questions"}
    elif "generate_questions" in expected_steps and not output["issues"]:
        expected_steps.remove("generate_questions")
    completed = [action for action in actions if action["status"] != "skipped"]
    successful_calls = {
        call["action_run_id"] for call in ledger["calls"] if call["status"] == "succeeded"
    }
    result = next((artifact for artifact in artifacts if artifact["id"] == record["result_id"]), {})
    if (
        {action["step_id"] for action in completed} != expected_steps
        or len(completed) != len(expected_steps)
        or any(
            action["status"] != "succeeded" or action["id"] not in successful_calls
            for action in completed
        )
        or any(action.get("output_artifact_id") not in artifact_ids for action in completed)
        or any(call.get("action_run_id") not in action_ids for call in ledger["calls"])
        or not _matches_result_artifact(record, result)
    ):
        return "PENDING"
    if (
        any(not call.get("model") or not call.get("id") for call in ledger["calls"])
        or not review.get("reviewer", "").strip()
        or None in decisions
    ):
        return "PENDING"
    family = case.get("family")
    if family in DECISION_FIELDS:
        if "detect_issues" not in expected_steps:
            return "FAIL"
        language = primary_language(record["case"].get("expected_language"))
        if language not in {"ru", "en", "es"}:
            return "FAIL"
        eligible = decision_questions(output, family, language)
        if not eligible:
            return "FAIL"
        field = DECISION_FIELDS[family]
        quotes = [q["question"] for q in eligible]
        if field in review or family == "feasibility":
            if review.get(field) not in quotes:
                return "PENDING"
        # Earlier contradiction reviews recorded the exact linked quotation at the end of notes.
        elif not any(quote and review.get("notes", "").endswith(quote) for quote in quotes):
            return "PENDING"
    return "PASS"


def collect(args: argparse.Namespace, case: dict, attempt: int, snapshot: dict) -> dict:
    capture_terminal_status = getattr(args, "capture_terminal_status", False)
    record = {
        "case": case,
        "attempt": attempt,
        "snapshot": snapshot,
        "channel": "api",
        "session_id": None,
        "job_id": None,
        "result_id": None,
        "output": None,
        "error": None,
        "evidence_error": None,
        "ledger": None,
        "confirmed_reasoning_effort": None,
    }
    if capture_terminal_status:
        record["terminal_status"] = None
    started = time.monotonic()
    try:
        guest = _request(f"{args.api_url}/v1/identity/guest", method="POST")["guest_id"]
        scenario = case["scenario_id"]
        product = scenario.split(".")[0]
        start = _request(
            f"{args.api_url}/v1/products/{product}/scenarios/{scenario}/start",
            method="POST",
            payload={"frontend_id": "web_mirror", "guest_id": guest, "input": case["input"]},
        )
        record.update(session_id=start["scenario_session_id"], job_id=start["job_id"])
        while time.monotonic() - started < args.timeout:
            session = _request(f"{args.api_url}/v1/scenario-sessions/{record['session_id']}")
            status = session["status"]
            if status not in ("completed", "failed", "cancelled", "expired"):
                time.sleep(1)
                continue
            if capture_terminal_status:
                record["terminal_status"] = status
            if status != "completed":
                raise RuntimeError(f"session ended: {status}")
            record["result_id"] = session["result_artifact_id"]
            result = _request(f"{args.api_url}/v1/results/{record['result_id']}")
            record["output"] = result["output"]
            if scenario == BRIEF_DECODER:
                record["workflow_version"] = result["workflow_version"]
                record["presentation"] = result.get("presentation")
            break
        else:
            raise TimeoutError("workflow timed out")
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        record["latency_ms"] = round((time.monotonic() - started) * 1000)
        if record["session_id"]:
            try:
                record["ledger"] = json.loads(
                    _docker(
                        args.project,
                        "platform-worker",
                        WORKER_PYTHON,
                        "-c",
                        LEDGER,
                        record["session_id"],
                    )
                )
                after = json.loads(
                    _docker(args.project, "platform-worker", WORKER_PYTHON, "-c", SNAPSHOT)
                )
                if after != snapshot:
                    record["evidence_error"] = "running configuration changed during collection"
            except (
                Exception
            ) as exc:  # Preserve the completed run even when evidence retrieval fails.
                record["evidence_error"] = f"{type(exc).__name__}: {exc}"
    record["evidence_error"] = output_contract_error(record) or record["evidence_error"]
    return record


def draft_risk_cases() -> list[dict]:
    suite = json.loads(
        (ROOT / "tests/fixtures/acceptance_builder_eval/draft_risks_questions.json").read_text(
            encoding="utf-8"
        )
    )
    cases = []
    for case in suite["cases"]:
        briefs = {case["language"]: case["input"]["brief_text"], **case.get("translations", {})}
        for lang, brief in briefs.items():
            cases.append(
                {
                    "id": f"{case['id'].rsplit('-', 1)[0]}-{lang.upper()}",
                    "scenario_id": "acceptance_builder.draft_v1",
                    "family": case["checks"],
                    "expected_language": lang,
                    "input": {"brief_text": brief},
                    "criteria": suite["review_rubric"][case["checks"]],
                }
            )
    return cases


def _is_any761_archive_case(case: dict) -> bool:
    prefix = {DRAFT: "ANY761-AB-D", CHECK: "ANY761-AB-C"}.get(case["scenario_id"])
    return (
        prefix is not None
        and re.fullmatch(rf"{prefix}-(?:RU|EN|ES)-(?:basic|weak|mixed|override)", case["id"])
        is not None
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--api-url", required=True)
    run.add_argument("--project", required=True, type=_parse_compose_project)
    run.add_argument("--suite", choices=("language", "draft-risks", *SUITE_PATHS), default=DEFAULT_SUITE)
    run.add_argument("--scenario", choices=SCENARIOS, required=True)
    run.add_argument("--family", help="Filter by a family in the selected suite and scenario")
    run.add_argument("--repeats", type=int, default=3)
    run.add_argument("--timeout", type=int, default=240)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument(
        "--continue-on-error", action="store_true",
        help="Collect the complete planned matrix even if individual attempts fail "
             "(default for acceptance-coverage, acceptance verdict, and Brief Decoder clarification suites)",
    )
    report = commands.add_parser("report")
    report.add_argument("--out", type=Path, required=True)
    report.add_argument(
        "--historical-any-761",
        action="store_true",
        help="Read an unversioned ANY-761 Acceptance Builder archive under its original contract",
    )
    args = parser.parse_args()
    if args.command == "report":
        manifest = json.loads(evidence_path(args.out, "manifest.json").read_text(encoding="utf-8"))
        try:
            contract = manifest_contract(manifest, historical_any761=args.historical_any_761)
        except ValueError as exc:
            report.error(str(exc))
        manifest_version = manifest.get("evidence_contract")
        statuses = []
        for key in manifest["runs"]:
            reason = None
            path = evidence_path(args.out, f"{key}.json")
            if not path.exists():
                status = "PENDING"
            else:
                record = json.loads(path.read_text(encoding="utf-8"))
                case_id, attempt = key.rsplit("--", 1)
                expected_case = next(case for case in manifest["cases"] if case["id"] == case_id)
                if (
                    record["case"] != expected_case
                    or record["attempt"] != int(attempt)
                    or record["snapshot"] != manifest["snapshot"]
                ):
                    raise ValueError("run differs from the planned case/configuration")
                record_version = record.get("evidence_contract")
                if (
                    (manifest_version == EVIDENCE_CONTRACT or record_version is not None)
                    and record_version != manifest_version
                ):
                    raise ValueError("run differs from the planned evidence contract")
                reason = output_contract_error(record, contract=contract)
                if reason or record.get("error") or record.get("evidence_error"):
                    status = "FAIL"
                else:
                    review_path = evidence_path(args.out, f"{key}.review.json")
                    status = (
                        review_status(
                            record,
                            json.loads(review_path.read_text(encoding="utf-8")),
                            contract=contract,
                        )
                        if review_path.exists()
                        else "PENDING"
                    )
            statuses.append(status)
            print(f"{key}: {status}" + (f" ({reason})" if reason else ""))
        return 0 if statuses and set(statuses) == {"PASS"} else 1
    url = urlsplit(args.api_url)
    if (
        url.scheme != "http"
        or url.hostname not in ("localhost", "127.0.0.1", "::1")
        or url.username
        or url.password
        or url.query
        or url.fragment
        or url.path not in ("", "/")
    ):
        parser.error("use the isolated local development API URL")
    if args.repeats < 1 or args.timeout < 1:
        parser.error("repeats and timeout must be positive")
    args.api_url = args.api_url.rstrip("/")
    suite = DEFAULT_SUITE if args.suite == "language" else args.suite
    args.capture_terminal_status = suite == CLARIFICATION_SUITE
    cases = (
        draft_risk_cases()
        if args.suite == "draft-risks"
        else json.loads(SUITE_PATHS[suite].read_text(encoding="utf-8"))["cases"]
    )
    cases = [case for case in cases if case["scenario_id"] == args.scenario]
    if not cases:
        parser.error("no cases match the selected suite and scenario")
    if args.family is not None:
        families = sorted({case["family"] for case in cases})
        if args.family not in families:
            parser.error(
                f"unknown family for {args.suite}/{args.scenario}; choose from {', '.join(families)}"
            )
        cases = [case for case in cases if case["family"] == args.family]
    continue_on_error = args.continue_on_error or suite in COMPLETE_MATRIX_SUITES
    planned = [(case, attempt) for attempt in range(1, args.repeats + 1) for case in cases]
    runs = [f"{case['id']}--{attempt}" for case, attempt in planned]
    if len(set(runs)) != len(runs):
        parser.error("duplicate planned run IDs")
    for key in runs:
        evidence_path(args.out, f"{key}.json")
    snapshot = json.loads(_docker(args.project, "platform-worker", WORKER_PYTHON, "-c", SNAPSHOT))
    args.out.mkdir(parents=True, exist_ok=False)
    write_json(
        evidence_path(args.out, "manifest.json"),
        {
            "cases": cases,
            "runs": runs,
            "snapshot": snapshot,
            "source": _git_state(),
            "evidence_contract": EVIDENCE_CONTRACT,
            "collection_policy": "complete-matrix" if continue_on_error else "fail-fast",
        },
    )
    failed = False
    for key, (case, attempt) in zip(runs, planned, strict=True):
        record = collect(args, case, attempt, snapshot)
        record["evidence_contract"] = EVIDENCE_CONTRACT
        write_json(evidence_path(args.out, f"{key}.json"), record)
        write_json(
            evidence_path(args.out, f"{key}.review.json"), review_template(record)
        )
        error = record["error"] or record["evidence_error"]
        if error:
            print(f"{key}: ERROR ({error})", flush=True)
            failed = True
            if not continue_on_error:
                return 1
        else:
            print(f"{key}: collected; review pending", flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
