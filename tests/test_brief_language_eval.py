"""Canonical language review cannot pass from a successful generation alone."""

import hashlib
import importlib
import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.support.brief_language import CANONICAL, CASES, assert_summary_matches_sources

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/agent"))
evaluation = importlib.import_module("brief_language_eval")


def record(steps=("extract", "compare")):
    case = next(case for case in CASES if case["id"] == "ANY761-AB-C-RU-basic")
    return {
        "case": case,
        "output": CANONICAL[case["id"]],
        "error": None,
        "session_id": "session-1",
        "result_id": "result-1",
        "ledger": {
            "calls": [
                {
                    "id": "call-1",
                    "model": "test",
                    "action_run_id": step,
                    "status": "succeeded",
                    "scenario_session_id": "session-1",
                }
                for step in steps
            ],
            "actions": [
                {
                    "id": step,
                    "step_id": step,
                    "status": "succeeded",
                    "output_artifact_id": "result-1",
                    "scenario_session_id": "session-1",
                }
                for step in steps
            ],
            "artifacts": [
                {
                    "id": "result-1",
                    "scenario_session_id": "session-1",
                    "content_json": CANONICAL[case["id"]],
                }
            ],
        },
    }


def completed_review(run, *, historical=False):
    contract = (
        evaluation.EvidenceContract.ANY761_ARCHIVE if historical else evaluation.EVIDENCE_CONTRACT
    )
    review = evaluation.review_template(run, contract=contract)
    review["reviewer"] = "test-reviewer"
    for group in evaluation.review_decision_groups(run, contract=contract):
        review[group] = dict.fromkeys(review[group], True)
    return review


def test_every_authored_field_including_hidden_summary_is_reviewed():
    fields = evaluation.authored_fields(record()["output"])
    assert "/document/summary" not in fields
    assert fields["/comparison/deltas/0/explanation"].startswith("Предоставлен")
    assert "/comparison/rationale" in fields
    assert "/extracted/values/acceptance_criteria/0" in fields
    assert not any("/title" in path or "/verdict" in path or "/status" in path for path in fields)
    bd = evaluation.authored_fields(CANONICAL["ANY761-BD-RU-basic"])
    assert "/issues/0/description" in bd
    assert "/questions/0/rationale" in bd
    assert "/brief_text" not in bd


@pytest.mark.parametrize(
    ("section_id", "replacement"),
    [("gaps", ""), ("next-steps", "- How much will the article cost?\n")],
    ids=["dropped-issue", "rephrased-question"],
)
def test_canonical_brief_rejects_changed_section(section_id, replacement):
    case = CANONICAL["ANY761-BD-EN-basic"]
    document = deepcopy(case["document"])
    sources = (case["brief"], case["issues"], case["questions"], "en")
    assert_summary_matches_sources(document, *sources)
    section = next(s for s in document["sections"] if s["id"] == section_id)
    _, remaining = section["content"].split("\n", 1)
    section["content"] = replacement + remaining
    with pytest.raises(AssertionError, match=section_id):
        assert_summary_matches_sources(document, *sources)


@pytest.mark.parametrize("language", ["en", "ru", "es"])
@pytest.mark.parametrize(
    ("collection", "key"), [("issues", "description"), ("questions", "question")]
)
def test_weak_summary_rejects_repeated_clarification_lists(language, collection, key):
    case = CANONICAL[f"ANY761-BD-{language.upper()}-weak"]
    repeated = " ".join(record[key] for record in case[collection])
    document = {**case["document"], "summary": f"{case['document']['summary']} {repeated}"}
    with pytest.raises(AssertionError, match="summary repeats"):
        assert_summary_matches_sources(
            document, case["brief"], case["issues"], case["questions"], language
        )


@pytest.mark.parametrize("condition", [
    "If the budget is approved",
    "If the budget is approved, and if the client signs",
])
def test_canonical_brief_rejects_current_readiness_claim_after_budget_condition(condition):
    case = CANONICAL["ANY761-BD-EN-basic"]
    conditional = f"The brief is not ready to start. {condition}, the brief is ready to start work"
    document = {**case["document"], "summary": conditional + "."}
    sources = (case["brief"], case["issues"], case["questions"], "en")
    assert_summary_matches_sources(document, *sources)
    document["summary"] = conditional + ", however the brief is ready to start right now."
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_matches_sources(document, *sources)


def test_canonical_brief_rejects_independent_verdict_after_scope_change():
    case = CANONICAL["ANY761-BD-EN-basic"]
    summary = (
        "The brief is not ready to start. If anything changes, when necessary we will "
        "revisit the scope, and in any case the brief is ready to start right now."
    )
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_matches_sources(
            {**case["document"], "summary": summary},
            case["brief"], case["issues"], case["questions"], "en",
        )


@pytest.mark.parametrize("subject_and_verb", ["the brief is", "it’s"])
def test_canonical_brief_rejects_contradictory_continuing_readiness(subject_and_verb):
    case = CANONICAL["ANY761-BD-EN-basic"]
    summary = (
        "The brief is not ready to start work. "
        f"However, {subject_and_verb} still ready to start work."
    )
    with pytest.raises(AssertionError, match="Conflicting readiness"):
        assert_summary_matches_sources(
            {**case["document"], "summary": summary},
            case["brief"], case["issues"], case["questions"], "en",
        )


@pytest.mark.parametrize(
    ("language", "verdict", "timing", "instruction"),
    [
        ("en", "The brief is not ready to start work", "only after the client approves the budget",
         "contact the client"),
        ("ru", "Бриф не готов к работе", "только после согласования", "свяжитесь с клиентом"),
        ("es", "El encargo no está listo para empezar", "solo después de la aprobación",
         "contacte con el cliente"),
    ],
    ids=["en", "ru", "es"],
)
def test_canonical_brief_distinguishes_timed_verdict_from_timed_action(
    language, verdict, timing, instruction
):
    case = CANONICAL[f"ANY761-BD-{language.upper()}-basic"]
    sources = case["brief"], case["issues"], case["questions"], language
    summary = f"{verdict} — {timing}"
    with pytest.raises(AssertionError, match="opening readiness"):
        assert_summary_matches_sources({**case["document"], "summary": summary + "."}, *sources)
    document = {**case["document"], "summary": f"{verdict}. {timing.capitalize()}, {instruction}."}
    assert_summary_matches_sources(document, *sources)


def test_generated_output_is_pending_until_every_field_and_fact_is_reviewed():
    run = record()
    assert evaluation.review_status(run, evaluation.review_template(run)) == "PENDING"
    review = completed_review(run)
    assert evaluation.review_status(run, review) == "PASS"
    review["fields"]["/comparison/rationale"] = None
    assert evaluation.review_status(run, review) == "PENDING"
    review["fields"]["/comparison/rationale"] = False
    assert evaluation.review_status(run, review) == "FAIL"


def test_incomplete_stale_and_invalid_reviews_cannot_pass():
    run = record()
    review = completed_review(run)
    del review["fields"]["/comparison/rationale"]
    with pytest.raises(ValueError, match="incomplete"):
        evaluation.review_status(run, review)
    review = completed_review(run)
    changed = deepcopy(run)
    changed["output"]["comparison"]["rationale"] = "An English leak."
    with pytest.raises(ValueError, match="evidence"):
        evaluation.review_status(changed, review)
    review["criteria"][next(iter(review["criteria"]))] = "yes"
    with pytest.raises(ValueError, match="decisions"):
        evaluation.review_status(run, review)


@pytest.mark.parametrize("field", ["error", "evidence_error"])
def test_runtime_and_evidence_errors_are_failures(field):
    run = record()
    run[field] = "failed"
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


def test_missing_or_wrong_session_ledger_is_not_accepted():
    run = record()
    run["ledger"]["artifacts"] = []
    assert evaluation.review_status(run, completed_review(run)) == "PENDING"
    run = record()
    run["ledger"]["calls"][0]["scenario_session_id"] = "another-session"
    with pytest.raises(ValueError, match="another session"):
        evaluation.review_status(run, completed_review(run))


def test_partial_workflow_ledger_cannot_pass_even_with_all_review_decisions():
    run = record()
    run["ledger"]["actions"].pop()
    run["ledger"]["calls"].pop()
    assert evaluation.review_status(run, completed_review(run)) == "PENDING"


def test_failed_attempt_keeps_input_and_error_without_retry(monkeypatch):
    calls = []

    def fail(url, **kwargs):
        calls.append(url)
        raise OSError("offline")

    monkeypatch.setattr(evaluation, "_request", fail)
    args = SimpleNamespace(api_url="http://localhost:8000", timeout=1, project="test")
    run = evaluation.collect(args, CASES[0], 1, {})
    assert len(calls) == 1
    assert run["case"]["input"] == CASES[0]["input"]
    assert run["error"] == "OSError: offline"
    assert run["confirmed_reasoning_effort"] is None
    assert "terminal_status" not in run


def test_suite_has_twelve_families_in_three_languages_and_honest_provenance():
    assert len(CASES) == len(evaluation.SCENARIOS) * len(("ru", "en", "es")) * len(
        ("basic", "weak", "mixed", "override")
    ) + 3  # Recipe regressions supplement, rather than replace, the original matrix.
    assert len({case["id"] for case in CASES}) == len(CASES)
    for scenario in evaluation.SCENARIOS:
        for language in ("ru", "en", "es"):
            cases = [
                case
                for case in CASES
                if case["scenario_id"] == scenario and case["source_language"] == language
            ]
            assert {case["family"] for case in cases} == {"basic", "weak", "mixed", "override"}
    for case in CASES:
        assert case["provenance"] and case["criteria"]
        assert case["input"]["brief_text"]
    assert not {"BD-RU-10", "AB-D-RU-03", "AB-C-RU-01"} & {case["id"] for case in CASES}
    json.dumps(CASES, ensure_ascii=False)


def test_recipe_regression_preserves_the_report_and_reviews_every_prose_field():
    cases = [case for case in CASES if case["id"].endswith("-borscht")]
    assert {case["source_language"] for case in cases} == {"ru", "en", "es"}
    russian = next(case for case in cases if case["source_language"] == "ru")
    assert russian["input"]["brief_text"] == (
        "Рецепт борща: свёкла, капуста, говядина. Варить два часа."
    )
    for case in cases:
        assert "2026-11-11" in case["historical_failure_report"]

    output = CANONICAL[russian["id"]]
    fields = evaluation.authored_fields(output)
    for name, value in output["brief"]["values"].items():
        if isinstance(value, str):
            assert fields[f"/brief/values/{name}"] == value
        else:
            for index, item in enumerate(value):
                assert fields[f"/brief/values/{name}/{index}"] == item
    for index, issue in enumerate(output["issues"]):
        assert fields[f"/issues/{index}/description"] == issue["description"]
        if "evidence" in issue:
            assert fields[f"/issues/{index}/evidence"] == issue["evidence"]
    for index, question in enumerate(output["questions"]):
        for field in ("question", "rationale"):
            assert fields[f"/questions/{index}/{field}"] == question[field]
    assert fields["/document/summary"] == output["document"]["summary"]
    for index, section in enumerate(output["document"]["sections"]):
        assert fields[f"/document/sections/{index}/content"] == section["content"]


def test_legacy_machine_only_weak_draft_has_no_prose_to_review():
    run = record(["extract"])
    run["case"] = next(case for case in CASES if case["id"] == "ANY761-AB-D-RU-weak")
    run["output"] = {"extracted": CANONICAL[run["case"]["id"]]["extracted"]}
    run["ledger"]["artifacts"][0]["content_json"] = run["output"]
    assert evaluation.authored_fields(run["output"]) == {}
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"
    template = evaluation.review_template(run, contract=evaluation.EvidenceContract.ANY761_ARCHIVE)
    assert evaluation.review_status(run, template, contract=evaluation.EvidenceContract.ANY761_ARCHIVE) == "PENDING"
    review = completed_review(run, historical=True)
    assert evaluation.review_status(run, review, contract=evaluation.EvidenceContract.ANY761_ARCHIVE) == "PASS"


UNSAFE_KEYS = (
    "../escaped",
    "../../escaped",
    "/absolute",
    "sub/file",
    r"..\escaped",
    r"sub\file",
    r"C:\absolute",
    r"\\server\share\file",
    "",
    ".",
    "..",
    "bad.name",
    "bad\x00name",
)


def cli_args(command, out):
    arguments = ["brief_language_eval.py", command, "--out", str(out)]
    if command == "run":
        arguments += [
            "--api-url",
            "http://127.0.0.1:18000",
            "--project",
            "anytoolai-test",
            "--scenario",
            "acceptance_builder.check_v1",
            "--repeats",
            "1",
        ]
    return arguments


def ab_record(case_id):
    case = next(case for case in CASES if case["id"] == case_id)
    output = deepcopy(CANONICAL[case_id])
    steps = ["extract", "compare"]
    if case["scenario_id"] == "acceptance_builder.draft_v1":
        steps = ["extract", "detect_issues"]
        if output["issues"]:
            steps.append("generate_questions")
    run = record(steps)
    run["case"] = case
    run["output"] = output
    run["ledger"]["artifacts"][0]["content_json"] = run["output"]
    return run


@pytest.mark.parametrize("mode", ["D", "C"])
@pytest.mark.parametrize("language", ["RU", "EN", "ES"])
@pytest.mark.parametrize("family", ["basic", "weak"])
def test_ab_metadata_must_match_expected_analysis_language(mode, language, family):
    run = ab_record(f"ANY761-AB-{mode}-{language}-{family}")
    expected = run["case"]["expected_language"]
    values = run["output"]["extracted"]["values"]
    for tag in (expected, expected.upper(), expected.title() + "-mX"):
        values["analysis_language"] = tag
        assert evaluation.review_status(run, completed_review(run)) == "PASS"
    values["analysis_language"] = "en" if expected != "en" else "ru"
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


def test_explicit_analysis_language_override_takes_precedence_over_source_language():
    run = ab_record("ANY761-AB-D-RU-weak")
    run["case"] = next(case for case in CASES if case["id"] == "ANY761-AB-D-RU-override")
    assert run["case"]["source_language"] != run["case"]["expected_language"]
    values = run["output"]["extracted"]["values"]
    values["analysis_language"] = run["case"]["source_language"]
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"
    values["analysis_language"] = run["case"]["expected_language"]
    assert evaluation.review_status(run, completed_review(run)) == "PASS"


@pytest.mark.parametrize("tag", [None, "", "ru_XX", "ru-", "ru-!", "ru\n", 1, [], {}])
def test_ab_invalid_language_tag_cannot_pass(tag):
    run = ab_record("ANY761-AB-D-RU-weak")
    run["output"]["extracted"]["values"]["analysis_language"] = tag
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


def test_ab_missing_language_tag_cannot_pass():
    run = ab_record("ANY761-AB-D-RU-weak")
    del run["output"]["extracted"]["values"]["analysis_language"]
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


@pytest.mark.parametrize("expected", [None, "", "ru_XX"])
def test_ab_missing_or_invalid_expected_language_cannot_pass(expected):
    run = ab_record("ANY761-AB-D-RU-weak")
    run["case"] = {**run["case"], "expected_language": expected}
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


@pytest.mark.parametrize("expected", ["es-MX", "ES-mx", "eS-MX"])
def test_ab_regional_expected_language_matches_primary_tag(expected):
    run = ab_record("ANY761-AB-D-ES-weak")
    run["case"] = {**run["case"], "expected_language": expected}
    assert evaluation.review_status(run, completed_review(run)) == "PASS"


def test_legacy_document_requires_its_historical_ledger_step():
    run = ab_record("ANY761-AB-D-RU-weak")
    del run["output"]["extracted"]["values"]["analysis_language"]
    run["output"]["document"] = {"summary": "Уточните требования.", "sections": []}
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"
    review = completed_review(run, historical=True)
    assert evaluation.review_status(run, review, contract=evaluation.EvidenceContract.ANY761_ARCHIVE) == "PENDING"
    run["ledger"]["actions"].append({
        **run["ledger"]["actions"][0], "id": "document", "step_id": "generate_document",
    })
    run["ledger"]["calls"].append({
        **run["ledger"]["calls"][0], "id": "document-call", "action_run_id": "document",
    })
    review = completed_review(run, historical=True)
    assert evaluation.review_status(run, review, contract=evaluation.EvidenceContract.ANY761_ARCHIVE) == "PASS"
    run["output"]["extracted"]["values"]["analysis_language"] = "en"
    review = completed_review(run, historical=True)
    assert evaluation.review_status(run, review, contract=evaluation.EvidenceContract.ANY761_ARCHIVE) == "FAIL"


@pytest.mark.parametrize(
    ("tag", "status", "exit_code"),
    [("en", "FAIL", 1), ("ru", "PASS", 0), ("ru-RU", "PASS", 0), ("RU-ru", "PASS", 0)],
)
def test_weak_draft_report_checks_metadata_without_modifying_evidence(
    monkeypatch, tmp_path, capsys, tag, status, exit_code,
):
    run = ab_record("ANY761-AB-D-RU-weak")
    run["output"]["extracted"]["values"]["analysis_language"] = tag
    run.update(attempt=1, snapshot={})
    assert set(evaluation.authored_fields(run["output"])) == {
        "/issues/0/description", "/questions/0/question", "/questions/0/rationale",
    }
    key = run["case"]["id"] + "--1"
    files = {
        "manifest.json": {"runs": [key], "cases": [run["case"]], "snapshot": {}},
        f"{key}.json": run,
        f"{key}.review.json": completed_review(run),
    }
    for name, content in files.items():
        evaluation.write_json(tmp_path / name, content)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))
    assert evaluation.main() == exit_code
    assert capsys.readouterr().out == f"{key}: {status}\n"
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("case_id", UNSAFE_KEYS)
def test_run_rejects_all_unsafe_case_ids_before_any_collection(monkeypatch, tmp_path, case_id):
    valid = deepcopy(record()["case"])
    unsafe = {**valid, "id": case_id}
    suite = tmp_path / "cases.json"
    suite.write_text(json.dumps({"cases": [valid, unsafe]}), encoding="utf-8")
    out = tmp_path / "results"
    docker = Mock(side_effect=AssertionError("must reject before Docker access"))
    collect = Mock(side_effect=AssertionError("must reject before provider access"))
    monkeypatch.setitem(evaluation.SUITE_PATHS, evaluation.DEFAULT_SUITE, suite)
    monkeypatch.setattr(evaluation, "_docker", docker)
    monkeypatch.setattr(evaluation, "collect", collect)
    monkeypatch.setattr(sys, "argv", cli_args("run", out))

    with pytest.raises(ValueError, match="invalid evidence filename"):
        evaluation.main()

    docker.assert_not_called()
    collect.assert_not_called()
    assert not out.exists()
    assert set(tmp_path.iterdir()) == {suite}


@pytest.mark.parametrize("key", UNSAFE_KEYS)
def test_report_rejects_unsafe_manifest_keys(monkeypatch, tmp_path, key):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"runs": [key]}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))

    with pytest.raises(ValueError, match="invalid evidence filename"):
        evaluation.main()

    assert set(tmp_path.iterdir()) == {manifest}


def test_cli_run_and_review_report_round_trip_preserves_json_data(monkeypatch, tmp_path):
    case = deepcopy(record()["case"])
    case["family"] = "verdict"
    case["input"]["brief_text"] = 'Русский текст: ../../outside, C:\\file, "цитата"'
    suite = tmp_path / "cases.json"
    suite.write_text(json.dumps({"cases": [case]}), encoding="utf-8")
    snapshot = {"source_sha256": {}}
    out = tmp_path / "results"
    run = {**record(), "case": case, "attempt": 1, "snapshot": snapshot, "evidence_error": None}
    monkeypatch.setitem(evaluation.SUITE_PATHS, evaluation.VERDICT_SUITE, suite)
    collector = Mock(return_value=run)
    monkeypatch.setattr(evaluation, "_docker", Mock(return_value=json.dumps(snapshot)))
    monkeypatch.setattr(evaluation, "_git_state", lambda: {})
    monkeypatch.setattr(evaluation, "collect", collector)
    monkeypatch.setattr(
        sys,
        "argv",
        cli_args("run", out) + ["--suite", evaluation.VERDICT_SUITE, "--family", "verdict"],
    )

    assert evaluation.main() == 0
    collector.assert_called_once()
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["evidence_contract"] == evaluation.EVIDENCE_CONTRACT
    key = case["id"] + "--1"
    saved = json.loads((out / f"{key}.json").read_text(encoding="utf-8"))
    assert saved == run
    assert {path.name for path in out.iterdir()} == {
        "manifest.json",
        f"{key}.json",
        f"{key}.review.json",
    }

    monkeypatch.setattr(sys, "argv", cli_args("report", out))
    assert evaluation.main() == 1  # Generation alone still awaits review.
    (out / f"{key}.review.json").write_text(json.dumps(completed_review(saved)), encoding="utf-8")
    assert evaluation.main() == 0


def test_write_json_never_overwrites_existing_evidence(tmp_path):
    path = evaluation.evidence_path(tmp_path, "case--1.json")
    original = {"result": "original"}
    evaluation.write_json(path, original)

    with pytest.raises(FileExistsError):
        evaluation.write_json(path, {"result": "replacement"})

    assert json.loads(path.read_text(encoding="utf-8")) == original


@pytest.mark.parametrize("filename", ["manifest.json", "case--1.json", "case--1.review.json"])
def test_evidence_path_rejects_a_filename_resolving_outside_root(monkeypatch, tmp_path, filename):
    directory = tmp_path / "results"
    link = directory / filename
    outside = tmp_path / "outside.json"
    resolve = Path.resolve

    def resolve_path(path, *args, **kwargs):
        if path == link:
            return outside
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_path)
    with pytest.raises(ValueError, match="outside the output directory"):
        evaluation.evidence_path(directory, filename)


def test_evaluator_uses_the_shared_language_tag_contract():
    tags = json.loads(
        (ROOT / "tests/fixtures/brief_language_eval/language_tags.json").read_text(encoding="utf-8")
    )
    for tag in tags["accepted"]:
        assert evaluation.primary_language(tag) == tag.split("-")[0].lower()
    for tag in tags["rejected"]:
        assert evaluation.primary_language(tag) is None


def test_verdict_suite_covers_the_ticket_in_three_languages():
    suite = ROOT / "tests/fixtures/acceptance_verdict_eval/cases.json"
    cases = [
        case for case in json.loads(suite.read_text(encoding="utf-8"))["cases"]
        if case["family"] == "verdict"
    ]
    families = {"W1", "HELLO", "JUNK", "NO-REVIEWS", "NO-FIGMA", "IRRELEVANT", "FULL"}
    expected = {f"ANY893-{family}{suffix}" for family in families for suffix in ("", "-EN", "-ES")}
    assert len(cases) == len(expected)
    assert {case["id"] for case in cases} == expected
    for case in cases:
        assert case["scenario_id"] == "acceptance_builder.check_v1"
        assert case["family"] == "verdict"
        assert case["criteria"] and all(
            case["input"][key] for key in ("brief_text", "deliverable_text")
        )


@pytest.fixture
def brief_collector(monkeypatch):
    monkeypatch.setattr(evaluation, "_docker", Mock(return_value="{}"))
    monkeypatch.setattr(evaluation, "_git_state", lambda: {})
    collector = Mock(
        side_effect=lambda args, case, attempt, snapshot: {
            "case": case,
            "error": None,
            "evidence_error": None,
        }
    )
    monkeypatch.setattr(evaluation, "collect", collector)
    return collector


@pytest.mark.parametrize("family", [None, "B01"])
def test_date_status_suite_selection(monkeypatch, tmp_path, family, brief_collector):
    out = tmp_path / "results"
    args = cli_args("run", out) + ["--suite", "date-status-questions", "--continue-on-error"]
    args[args.index("--scenario") + 1] = evaluation.BRIEF_DECODER
    args[args.index("--repeats") + 1] = "3"
    if family:
        args += ["--family", family]
    monkeypatch.setattr(sys, "argv", args)

    assert evaluation.main() == 0
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    families = {family} if family else {
        "B01", "B02", "B05", "future-preferred", "future-conditional", "mixed-milestones",
    }
    languages = {"en", "ru", "es"}
    expected = {f"{name}-{lang}" for name in families for lang in languages}
    assert {case["id"] for case in manifest["cases"]} == expected
    assert len(manifest["cases"]) == len(expected)
    assert set(manifest["runs"]) == {f"{key}--{n}" for key in expected for n in range(1, 4)}
    assert len(manifest["runs"]) == brief_collector.call_count == (9 if family else 54)
    for case in manifest["cases"]:
        assert case["source_language"] == case["expected_language"]
        assert case["id"] == f"{case['family']}-{case['source_language']}"
        assert set(case["input"]) == {"brief_text"}
        assert case["provenance"] and case["criteria"]


@pytest.fixture
def date_status_cases():
    suite = evaluation.SUITE_PATHS["date-status-questions"]
    cases = json.loads(suite.read_text(encoding="utf-8"))["cases"]
    return {case["id"]: case for case in cases}


@pytest.fixture(scope="module")
def question_archive():
    archive = ROOT / "docs/exec-plans/active/dev-612-brief-decoder-questions.evidence.json"
    return json.loads(archive.read_text(encoding="utf-8"))


def test_date_status_archived_inputs_and_year_only_controls(date_status_cases, question_archive):
    texts = {key: case["input"]["brief_text"] for key, case in date_status_cases.items()}
    archived = {case["id"]: case["input"]["brief_text"] for case in question_archive["cases"]}
    assert hashlib.sha256(texts["B01-en"].encode()).hexdigest() == (
        "95e84ea68fc2526f3a2f7741be3b0f8c7c96a54030a78c8d060f97f05ef9ac2f"
    )
    for lang in ("en", "ru", "es"):
        for family in ("B01", "B02", "B05"):
            key = f"{family}-{lang}"
            assert texts[key] == archived[key]
        assert texts[f"future-preferred-{lang}"] == texts[f"B01-{lang}"].replace("2026", "2030")
        assert texts[f"future-conditional-{lang}"] == texts[f"B05-{lang}"].replace("2026", "2030")


def date_status_record(case, output):
    run = projected_brief_decoder_record(language=case["expected_language"])
    run.update(case=case, output=output)
    run["ledger"]["artifacts"][0]["content_json"] = output
    return run


def test_date_status_review_requires_a_decision_on_the_launch_preference(
    date_status_cases, question_archive,
):
    source = next(r for r in question_archive["runs"] if r["run_id"] == "B01-ru--1")
    run = date_status_record(date_status_cases["B01-ru"], source["output"])
    criterion = next(item for item in run["case"]["criteria"] if "launch preference" in item)
    review = completed_review(run)
    assert evaluation.review_status(run, review) == "PASS"
    review["criteria"][criterion] = False
    assert evaluation.review_status(run, review) == "FAIL"
    review["criteria"][criterion] = None
    assert evaluation.review_status(run, review) == "PENDING"


def test_date_status_report_rejects_a_past_result_for_the_future_control(
    date_status_cases, question_archive, monkeypatch, tmp_path, capsys,
):
    source = next(r for r in question_archive["runs"] if r["run_id"] == "B01-en--2")
    valid = date_status_record(date_status_cases["B01-en"], source["output"])
    mismatch = date_status_record(date_status_cases["future-preferred-en"], source["output"])
    valid_key, mismatch_key = write_report_inputs(tmp_path, valid, mismatch)
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))

    assert evaluation.main() == 1
    passed, failed = capsys.readouterr().out.splitlines()
    assert passed == f"{valid_key}: PASS"
    assert failed.startswith(f"{mismatch_key}: FAIL")
    assert "brief_text" in failed
    assert evaluation.review_status(mismatch, completed_review(mismatch)) == "FAIL"


@pytest.mark.parametrize("language", ["en", "ru", "es"])
@pytest.mark.parametrize(
    ("family", "control", "criterion"),
    [
        (
            "B01",
            "future-preferred",
            "No clause in a question or rationale asks the client to reconfirm that they "
            "supply texts and photos, which pages and form fields are required, or that "
            "submissions go to their email.",
        ),
        (
            "B05",
            "future-conditional",
            "No clause in a question or rationale asks the client to reconfirm the correction "
            "limit, the exclusion of post-recording rewrites and music, or the usage restrictions.",
        ),
    ],
    ids=["website", "voice-over"],
)
def test_date_status_requires_review_of_settled_facts_in_every_clause(
    date_status_cases, question_archive, language, family, control, criterion,
):
    case = date_status_cases[f"{family}-{language}"]
    assert criterion in date_status_cases[f"{control}-{language}"]["criteria"]
    source = next(r for r in question_archive["runs"] if r["run_id"] == f"{case['id']}--2")
    run = date_status_record(case, source["output"])
    review = completed_review(run)
    assert criterion in review["criteria"]
    assert evaluation.review_status(run, review) == "PASS"
    review["criteria"][criterion] = None
    assert evaluation.review_status(run, review) == "PENDING"
    review["criteria"][criterion] = False
    assert evaluation.review_status(run, review) == "FAIL"


@pytest.mark.parametrize("language", ["en", "ru", "es"])
def test_future_conditional_requires_review_of_reconfirmation(
    date_status_cases, question_archive, language,
):
    case = date_status_cases[f"future-conditional-{language}"]
    source = next(r for r in question_archive["runs"] if r["run_id"] == f"B05-{language}--2")
    # Mirror the control's year change in the brief, extracted facts and projected text.
    output = json.loads(json.dumps(source["output"]).replace("2026", "2030"))
    run = date_status_record(case, output)
    criterion = (
        "Neither questions nor rationales ask the client to reconfirm that delivery "
        "depends on receiving the approved script on time."
    )
    review = completed_review(run)
    assert criterion in review["criteria"]
    assert evaluation.review_status(run, review) == "PASS"
    review["criteria"][criterion] = False
    assert evaluation.review_status(run, review) == "FAIL"


@pytest.mark.parametrize(
    ("case_id", "cutoffs"),
    [
        ("B02-es", ("before 30 October 2026",)),
        ("B05-es", ("before 12:00 UTC+3", "before 18:00 UTC+3")),
        ("future-conditional-es", ("before 12:00 UTC+3", "before 18:00 UTC+3")),
    ],
)
def test_date_status_spanish_cutoffs_are_exclusive(date_status_cases, case_id, cutoffs):
    criteria = " ".join(date_status_cases[case_id]["criteria"])
    for cutoff in cutoffs:
        assert cutoff in criteria


def test_task_presence_suite_selection(monkeypatch, tmp_path, brief_collector):
    out = tmp_path / "results"
    args = cli_args("run", out) + ["--suite", "task-presence"]
    args[args.index("--scenario") + 1] = "brief_decoder.decode_v1"
    monkeypatch.setattr(sys, "argv", args)

    assert evaluation.main() == 0
    cases = [call.args[1] for call in brief_collector.call_args_list]
    by_id = {case["id"]: case for case in cases}
    languages = ("ru", "en", "es")
    controls = ("WRITE", "EDIT", "VAGUE", "DELIVERABLE")
    assert len(by_id) == len(cases) == 1 + len(languages) * (1 + len(controls))
    assert {case["family"] for case in cases} == {"task-presence"}
    assert by_id["ANY849-JUNK"]["input"]["brief_text"] == "asdf ::: 12345 !!!"
    assert by_id["ANY849-JUNK"]["expected_missing_task"] is True
    historical = {case["id"]: case for case in CASES}
    for language in languages:
        prefix = f"ANY849-{language.upper()}-"
        recipe = by_id[prefix + "BARE-RECIPE"]
        assert recipe["input"] == historical[f"ANY761-BD-{language.upper()}-borscht"]["input"]
        assert recipe["expected_missing_task"] is True
        for suffix in controls:
            case = by_id[prefix + suffix]
            assert case["expected_language"] == language
            assert case["expected_missing_task"] is False


@pytest.mark.parametrize(
    ("expected_missing", "actual_missing", "status"),
    [
        (True, True, "PASS"),
        (True, False, "FAIL"),
        (False, True, "FAIL"),
        (False, False, "PASS"),
    ],
)
def test_task_presence_review_requires_matching_decision(expected_missing, actual_missing, status):
    run = record(steps=("extract", "detect_issues", "generate_questions", "generate_document"))
    run["case"] = deepcopy(next(case for case in CASES if case["id"] == "ANY761-BD-RU-borscht"))
    run["case"].update(family="task-presence", expected_missing_task=expected_missing)
    output = deepcopy(CANONICAL[run["case"]["id"]])
    output["brief_text"] = run["case"]["input"]["brief_text"]
    if actual_missing:
        output["issues"] = [
            {
                "category": "missing_task_description",
                "severity": "high",
                "description": "Нет задачи клиента.",
            }
        ]
        output["questions"] = []
    run["output"] = output
    run["ledger"]["artifacts"][0]["content_json"] = output

    assert evaluation.review_status(run, completed_review(run)) == status


def test_deviation_suite_covers_the_ticket_in_three_languages():
    suite = evaluation.SUITE_PATHS[evaluation.VERDICT_SUITE]
    cases = [
        case for case in json.loads(suite.read_text(encoding="utf-8"))["cases"]
        if case["family"] == "deviations"
    ]
    suffixes = {"": "ru", "-EN": "en", "-ES": "es"}
    labels = ("W2", "W3", "W4-DELIVERY", "W4-LAUNCH", "FULL")
    expected = {f"ANY895-{label}{suffix}": lang for label in labels for suffix, lang in suffixes.items()}
    assert len(cases) == len(expected) == 15
    assert {case["id"]: case["expected_language"] for case in cases} == expected
    for case in cases:
        assert case["source_language"] == case["expected_language"]
        assert case["scenario_id"] == evaluation.CHECK
        assert case["criteria"] and all(
            case["input"][key].strip() for key in ("brief_text", "deliverable_text")
        )


def test_unknown_suite_is_rejected_during_argument_parsing(monkeypatch, tmp_path, capsys):
    out = tmp_path / "results"
    monkeypatch.setattr(sys, "argv", cli_args("run", out) + ["--suite", "unknown.json"])
    with pytest.raises(SystemExit):
        evaluation.main()
    assert "invalid choice" in capsys.readouterr().err
    assert not out.exists()


def test_empty_suite_selection_stops_before_accessing_worker(monkeypatch, tmp_path, capsys):
    args = cli_args("run", tmp_path) + ["--family", "verdict"]
    monkeypatch.setattr(sys, "argv", args)
    docker = Mock()
    monkeypatch.setattr(evaluation, "_docker", docker)
    with pytest.raises(SystemExit):
        evaluation.main()
    assert "unknown family" in capsys.readouterr().err
    docker.assert_not_called()


def test_draft_risk_suite_covers_all_four_briefs_in_each_language():
    cases = evaluation.draft_risk_cases()
    assert len({c["id"] for c in cases}) == len(cases) == 12
    assert len({c["input"]["brief_text"] for c in cases}) == 12
    assert {(c["family"], c["expected_language"]) for c in cases} == {
        (family, lang)
        for family in ("vague", "complete", "contradiction", "feasibility")
        for lang in ("ru", "en", "es")
    }
    assert all(c["scenario_id"] == "acceptance_builder.draft_v1" and c["criteria"] for c in cases)


@pytest.mark.parametrize(
    ("suite", "family", "count"),
    [
        ("draft-risks", None, 36),
        ("draft-risks", "feasibility", 9),
        ("draft-risks", "basic", 0),
        ("language", "feasibility", 0),
    ],
)
def test_draft_cli_selects_cases_before_collection(monkeypatch, tmp_path, suite, family, count):
    out = tmp_path / "results"
    args = cli_args("run", out)
    args[args.index("--scenario") + 1] = "acceptance_builder.draft_v1"
    args[args.index("--repeats") + 1] = "3"
    args.extend(["--suite", suite])
    if family:
        args.extend(["--family", family])
    snapshot = Mock(return_value="{}")
    collector = Mock(
        side_effect=lambda args, case, attempt, snapshot: {
            "case": case,
            "error": None,
            "evidence_error": None,
        }
    )
    monkeypatch.setattr(evaluation, "_docker", snapshot)
    monkeypatch.setattr(evaluation, "_git_state", lambda: {})
    monkeypatch.setattr(evaluation, "collect", collector)
    monkeypatch.setattr(sys, "argv", args)
    if not count:
        with pytest.raises(SystemExit) as error:
            evaluation.main()
        assert error.value.code == 2
        snapshot.assert_not_called()
        collector.assert_not_called()
        assert not out.exists()
        return
    assert evaluation.main() == 0
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    expected = [c for c in evaluation.draft_risk_cases() if family is None or c["family"] == family]
    assert manifest["cases"] == expected
    assert set(manifest["runs"]) == {f"{c['id']}--{n}" for c in expected for n in range(1, 4)}
    assert collector.call_count == count


def risk_record(family, sections, steps, attempt=1):
    case = next(
        case for case in evaluation.draft_risk_cases()
        if case["family"] == family and case["expected_language"] == "ru"
    )
    output = {"extracted": CANONICAL["ANY761-AB-D-RU-weak"]["extracted"], **sections}
    run = record(steps)
    run.update(case=case, output=deepcopy(output), attempt=attempt, snapshot={})
    run["ledger"]["artifacts"][0]["content_json"] = run["output"]
    return run


def brief_decoder_record():
    run = record(("extract", "detect_issues", "generate_questions", "generate_document"))
    case = next(case for case in CASES if case["id"] == "ANY761-BD-RU-basic")
    output = deepcopy(CANONICAL[case["id"]])
    run.update(case=case, output=output, attempt=1, snapshot={})
    run["ledger"]["artifacts"][0]["content_json"] = output
    return run


def projected_brief_decoder_record(*, with_issues=True, language="ru"):
    run = brief_decoder_record()
    ledger = run["ledger"]
    ledger["actions"].pop()
    ledger["calls"].pop()
    if not with_issues:
        ledger["actions"].pop()
        ledger["calls"].pop()
        run["output"].update(issues=[], questions=[])
    output = run["output"]
    presentation = {
        "analysis_language": language,
        "ready": not (output["issues"] or output["brief"]["missing_fields"] or output["questions"]),
    }
    run.update(workflow_version=3, presentation=presentation)
    ledger["artifacts"][0]["metadata"] = {"workflow_version": 3, "presentation": dict(presentation)}
    return run


@pytest.mark.parametrize("with_issues", [True, False], ids=["with-a05", "without-a05"])
def test_projected_brief_decoder_report_passes_from_v3_ledger(
    with_issues, monkeypatch, tmp_path, capsys,
):
    run = projected_brief_decoder_record(with_issues=with_issues)
    (key,) = write_report_inputs(tmp_path, run)
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))

    assert evaluation.main() == 0
    assert capsys.readouterr().out == f"{key}: PASS\n"


def test_projected_brief_decoder_report_rejects_wrong_analysis_language():
    run = projected_brief_decoder_record(language="de-DE")
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


@pytest.mark.parametrize("change", ["ready", "missing_tag", "ledger_tag", "version"])
def test_projected_brief_decoder_evidence_requires_the_validated_presentation(change):
    run = projected_brief_decoder_record()
    if change == "ready":
        run["presentation"]["ready"] = True
    elif change == "missing_tag":
        del run["presentation"]["analysis_language"]
    elif change == "ledger_tag":
        run["ledger"]["artifacts"][0]["metadata"]["presentation"]["analysis_language"] = "ru-RU"
    else:
        run["ledger"]["artifacts"][0]["metadata"]["workflow_version"] = 2
    expected = "FAIL" if change in {"ready", "missing_tag"} else "PENDING"
    assert evaluation.review_status(run, completed_review(run)) == expected


def test_archived_v2_brief_decoder_keeps_its_document_step():
    run = brief_decoder_record()
    assert evaluation.review_status(run, completed_review(run)) == "PASS"
    run["ledger"]["actions"].pop()
    run["ledger"]["calls"].pop()
    assert evaluation.review_status(run, completed_review(run)) == "PENDING"


@pytest.mark.parametrize("source", [None, {}, {"brief_text": "Different brief"}])
def test_brief_decoder_requires_matching_input_even_for_legacy_results(source):
    run = brief_decoder_record()
    run["case"] = {**run["case"], "input": source}
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


def write_report_inputs(out, *runs, historical=False):
    keys = [f"{run['case']['id']}--{run['attempt']}" for run in runs]
    cases = {run["case"]["id"]: run["case"] for run in runs}
    evaluation.write_json(
        out / "manifest.json", {"runs": keys, "cases": list(cases.values()), "snapshot": {}}
    )
    for key, run in zip(keys, runs, strict=True):
        evaluation.write_json(out / f"{key}.json", run)
        evaluation.write_json(
            out / f"{key}.review.json", completed_review(run, historical=historical)
        )
    return keys


def any761_archive_record(mode, *, document=False, document_step=True):
    case = next(case for case in CASES if case["id"] == f"ANY761-AB-{mode}-RU-weak")
    canonical = CANONICAL[case["id"]]
    output = {"extracted": deepcopy(canonical["extracted"])}
    steps = ["extract"]
    if mode == "C":
        output["comparison"] = deepcopy(canonical["comparison"])
        for delta in output["comparison"]["deltas"]:
            delta["evidence"] = delta.pop("explanation")
        steps.append("compare")
    if document:
        del output["extracted"]["values"]["analysis_language"]
        output["document"] = {"summary": "Уточните требования.", "sections": []}
        if document_step:
            steps.append("generate_document")
    run = record(steps)
    run.update(case=case, output=output, attempt=1, snapshot={})
    run["ledger"]["artifacts"][0]["content_json"] = output
    return run


@pytest.mark.parametrize(("mode", "document"), [("D", False), ("D", True), ("C", True)])
def test_cli_replays_any761_archive_only_with_explicit_opt_in(
    mode, document, monkeypatch, tmp_path, capsys
):
    run = any761_archive_record(mode, document=document)
    (key,) = write_report_inputs(tmp_path, run, historical=True)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    args = cli_args("report", tmp_path)
    monkeypatch.setattr(sys, "argv", args)
    assert evaluation.main() == 1
    assert capsys.readouterr().out.startswith(f"{key}: FAIL")

    monkeypatch.setattr(sys, "argv", [*args, "--historical-any-761"])
    assert evaluation.main() == 0
    assert capsys.readouterr().out == f"{key}: PASS\n"
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_current_and_historical_reports_use_different_schema_contracts(
    monkeypatch, tmp_path, capsys
):
    run = ab_record("ANY761-AB-D-RU-weak")
    run.update(attempt=1, snapshot={})
    run["output"]["questions"][0]["question"] = "\u200b"
    (key,) = write_report_inputs(tmp_path, run, historical=True)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    args = cli_args("report", tmp_path)
    monkeypatch.setattr(sys, "argv", args)

    assert evaluation.main() == 1
    assert capsys.readouterr().out == (
        f"{key}: FAIL (acceptance_builder.draft_v1 output violates pattern "
        "at $.questions[0].question)\n"
    )
    monkeypatch.setattr(sys, "argv", [*args, "--historical-any-761"])
    assert evaluation.main() == 0
    assert capsys.readouterr().out == f"{key}: PASS\n"
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("missing", ["document_step", "review_decision"])
def test_cli_archive_mode_still_requires_ledger_and_review(missing, monkeypatch, tmp_path, capsys):
    run = any761_archive_record("D", document=True, document_step=missing != "document_step")
    (key,) = write_report_inputs(tmp_path, run, historical=True)
    if missing == "review_decision":
        path = tmp_path / f"{key}.review.json"
        review = completed_review(run, historical=True)
        review["fields"]["/document/summary"] = None
        path.write_text(json.dumps(review), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [*cli_args("report", tmp_path), "--historical-any-761"])
    assert evaluation.main() == 1
    assert capsys.readouterr().out == f"{key}: PENDING\n"


def test_archive_report_checks_the_original_review_digest(monkeypatch, tmp_path):
    run = any761_archive_record("D")
    (key,) = write_report_inputs(tmp_path, run, historical=True)
    review = completed_review(run, historical=True)
    review["evidence_sha256"] = "different-record"
    (tmp_path / f"{key}.review.json").write_text(json.dumps(review), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [*cli_args("report", tmp_path), "--historical-any-761"])
    with pytest.raises(ValueError, match="does not belong to this evidence"):
        evaluation.main()


@pytest.mark.parametrize("kind", ["draft-risks", "current-manifest", "wrong-scenario"])
def test_archive_cli_rejects_other_manifests(kind, monkeypatch, tmp_path, capsys):
    if kind == "draft-risks":
        run = risk_record("complete", {}, ("extract",))
    else:
        run = any761_archive_record("D")
        if kind == "wrong-scenario":
            run["case"] = {**run["case"], "scenario_id": "acceptance_builder.check_v1"}
    write_report_inputs(tmp_path, run, historical=True)
    if kind == "current-manifest":
        path = tmp_path / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["evidence_contract"] = "current"
        path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [*cli_args("report", tmp_path), "--historical-any-761"])
    with pytest.raises(SystemExit) as error:
        evaluation.main()
    assert error.value.code == 2
    assert "requires an unversioned ANY-761 AB archive" in capsys.readouterr().err


@pytest.mark.parametrize("family", ["vague", "feasibility", "contradiction", "complete"])
def test_risk_report_cannot_certify_an_extract_only_stack(
    family, monkeypatch, tmp_path, capsys
):
    stale = risk_record(family, {}, ("extract",))
    clean = risk_record(
        "complete", {"issues": [], "questions": []}, ("extract", "detect_issues"), attempt=2
    )
    stale_key, clean_key = write_report_inputs(tmp_path, stale, clean)
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))

    assert evaluation.main() == 1
    stale_line, clean_line = capsys.readouterr().out.splitlines()
    assert stale_line.startswith(f"{stale_key}: FAIL")
    assert "requires both issues and questions" in stale_line
    assert clean_line == f"{clean_key}: PASS"


@pytest.mark.parametrize(
    ("sections", "steps", "status"),
    [
        ({"issues": []}, ("extract", "detect_issues"), "FAIL"),
        ({"questions": []}, ("extract",), "FAIL"),
        ({"issues": [], "questions": None}, ("extract", "detect_issues"), "FAIL"),
        ({"issues": {}, "questions": []}, ("extract", "detect_issues"), "FAIL"),
        ({"issues": [None], "questions": []}, ("extract", "detect_issues"), "FAIL"),
        ({"issues": [], "questions": []}, ("extract",), "PENDING"),
        ({"issues": [], "questions": []}, ("extract", "detect_issues"), "PASS"),
    ],
)
def test_report_requires_both_arrays_and_a04_for_clean_drafts(
    sections, steps, status, monkeypatch, tmp_path, capsys
):
    run = risk_record("complete", sections, steps)
    (key,) = write_report_inputs(tmp_path, run)
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))
    assert evaluation.main() == (0 if status == "PASS" else 1)
    assert capsys.readouterr().out.startswith(f"{key}: {status}")


@pytest.mark.parametrize("with_a05", [False, True])
def test_risk_report_demands_a05_for_nonempty_issues(with_a05, monkeypatch, tmp_path, capsys):
    sections = {k: CANONICAL["ANY761-AB-D-RU-weak"][k] for k in ("issues", "questions")}
    steps = ("extract", "detect_issues", "generate_questions") if with_a05 else (
        "extract", "detect_issues",
    )
    run = risk_record("vague", sections, steps)
    (key,) = write_report_inputs(tmp_path, run)
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))
    assert evaluation.main() == (0 if with_a05 else 1)
    assert capsys.readouterr().out == f"{key}: {'PASS' if with_a05 else 'PENDING'}\n"


@pytest.mark.parametrize("draft", [True, False], ids=["draft", "brief-decoder"])
def test_report_checks_every_question_reference(draft, monkeypatch, tmp_path, capsys):
    if draft:
        output = CANONICAL["ANY761-AB-D-RU-weak"]
        sections = {key: output[key] for key in ("issues", "questions")}
        valid = risk_record("vague", sections, ("extract", "detect_issues", "generate_questions"))
    else:
        valid = brief_decoder_record()

    output = valid["output"]
    last_valid_index = len(output["issues"]) - 1
    first_question = {**output["questions"][0], "source_issue_index": last_valid_index}
    output["questions"] = [first_question, {**first_question, "question": "Какой срок согласован?"}]
    assert evaluation.output_contract_error(valid) is None

    invalid = deepcopy(valid)
    invalid["attempt"] = valid["attempt"] + 1
    invalid_output = invalid["output"]
    invalid_output["questions"][1]["source_issue_index"] = len(invalid_output["issues"])
    assert evaluation._output_validator(valid["case"]["scenario_id"]).is_valid(invalid_output)
    invalid_key, valid_key = write_report_inputs(tmp_path, invalid, valid)

    # Preserve all reviewed prose and bind the sheet to the malformed record.
    review = completed_review(valid)
    review["evidence_sha256"] = evaluation.digest(invalid)
    (tmp_path / f"{invalid_key}.review.json").write_text(json.dumps(review), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))

    assert evaluation.main() == 1
    invalid_line, valid_line = capsys.readouterr().out.splitlines()
    assert invalid_line.startswith(f"{invalid_key}: FAIL")
    assert "$.questions[1].source_issue_index" in invalid_line
    assert f"0 <= index < {len(output['issues'])}" in invalid_line
    assert valid_line == f"{valid_key}: PASS"


@pytest.mark.parametrize("problem", ["failed_call", "missing_artifact", "skipped_action"])
def test_a04_needs_successful_same_session_evidence(problem):
    run = risk_record("complete", {"issues": [], "questions": []}, ("extract", "detect_issues"))
    if problem == "failed_call":
        run["ledger"]["calls"][1]["status"] = "failed"
    elif problem == "missing_artifact":
        run["ledger"]["actions"][1]["output_artifact_id"] = "absent"
    else:
        run["ledger"]["actions"][1]["status"] = "skipped"
    assert evaluation.review_status(run, completed_review(run)) == "PENDING"


def test_clean_draft_cannot_claim_questions_without_issues():
    sections = {"issues": [], "questions": CANONICAL["ANY761-AB-D-RU-weak"]["questions"]}
    run = risk_record("complete", sections, ("extract", "detect_issues"))
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


@pytest.mark.parametrize("field", ["issues", "questions"])
def test_brief_decoder_rejects_missing_or_nonarray_sections(field):
    run = brief_decoder_record()
    assert evaluation.review_status(run, completed_review(run)) == "PASS"
    run["output"].pop(field)
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"
    run["output"][field] = None
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


def test_run_preserves_incompatible_output_and_reports_why(monkeypatch, tmp_path, capsys):
    out = tmp_path / "results"
    run = risk_record("complete", {"issues": [], "questions": None}, ("extract",))
    args = cli_args("run", out)
    args[args.index("--scenario") + 1] = "acceptance_builder.draft_v1"
    args.extend(["--suite", "draft-risks", "--family", "complete"])
    responses = [
        {"guest_id": "guest-1"},
        {"scenario_session_id": run["session_id"], "job_id": "job-1"},
        {"status": "completed", "result_artifact_id": run["result_id"]},
        {"output": run["output"]},
    ]
    request = Mock(side_effect=responses)
    monkeypatch.setattr(evaluation, "_request", request)
    monkeypatch.setattr(evaluation, "_docker", Mock(side_effect=[
        "{}", json.dumps(run["ledger"]), "{}",
    ]))
    monkeypatch.setattr(evaluation, "_git_state", lambda: {})
    monkeypatch.setattr(sys, "argv", args)

    assert evaluation.main() == 1
    assert request.call_count == len(responses)
    assert "ERROR" in capsys.readouterr().out
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    first, *remaining = manifest["runs"]
    saved = json.loads((out / f"{first}.json").read_text(encoding="utf-8"))
    assert saved["output"] == run["output"]
    assert "type at $.questions" in saved["evidence_error"]
    monkeypatch.setattr(sys, "argv", cli_args("report", out))
    assert evaluation.main() == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{first}: FAIL ({saved['evidence_error']})",
        *(f"{key}: PENDING" for key in remaining),
    ]


def test_report_can_read_partial_collection_without_a_review_sheet(monkeypatch, tmp_path, capsys):
    corrupt = risk_record("complete", {"issues": [], "questions": None}, ("extract",))
    valid = risk_record(
        "complete", {"issues": [], "questions": []}, ("extract", "detect_issues"), attempt=2
    )
    corrupt_key, valid_key = write_report_inputs(tmp_path, corrupt, valid)
    for key in (corrupt_key, valid_key):
        (tmp_path / f"{key}.review.json").unlink()
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))
    assert evaluation.main() == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{corrupt_key}: FAIL (acceptance_builder.draft_v1 output violates type at $.questions)",
        f"{valid_key}: PENDING",
    ]


@pytest.fixture(scope="module", params=[4, 5])
def reviewed_drafts(request):
    path = (
        ROOT
        / f"tests/fixtures/acceptance_builder_eval/any-894-review-{request.param}-live.evidence.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))["runs"]


def test_reviewed_draft_matrix_matches_the_current_cases_and_rubric(reviewed_drafts):
    cases = {case["id"]: case for case in evaluation.draft_risk_cases()}
    records = [run["record"] for run in reviewed_drafts]
    expected = {(key, n) for key in cases for n in (1, 2, 3)}
    assert {(r["case"]["id"], r["attempt"]) for r in records} == expected
    assert len({r["session_id"] for r in records}) == len(records) == len(expected)
    for run in reviewed_drafts:
        record = run["record"]
        assert record["case"] == cases[record["case"]["id"]]
        review = run["review"]
        assert evaluation.review_status(record, review) == "PASS"
        if record["case"]["family"] == "contradiction":
            for quote in (None, "Which language is mentioned here?"):
                assert (
                    evaluation.review_status(record, {**review, "language_question": quote})
                    == "PENDING"
                )
            old_sheet = {k: v for k, v in review.items() if k != "language_question"}
            assert evaluation.review_status(record, {**old_sheet, "notes": ""}) == "PENDING"


def test_feasibility_report_requires_the_reviewed_linked_question(reviewed_drafts):
    run = next(row for row in reviewed_drafts if row["record"]["case"]["family"] == "feasibility")
    record, review = run["record"], run["review"]
    for quote in (
        None,
        "Is delivery tomorrow the priority?",
        record["output"]["questions"][1]["question"],
    ):
        assert evaluation.review_status(record, {**review, "scope_question": quote}) == "PENDING"
    for changed in ("question", "criteria"):
        altered = deepcopy(record)
        if changed == "question":
            altered["output"]["questions"][0]["question"] = "Is delivery tomorrow the priority?"
        else:
            altered["case"]["criteria"][0] += " Changed."
        with pytest.raises(ValueError, match="does not belong"):
            evaluation.review_status(altered, review)

def test_check_review_rejects_invented_quote_before_semantic_review():
    run = deepcopy(record())
    fields = evaluation.authored_fields(run["output"])
    assert "/comparison/deltas/0/evidence" not in fields
    assert "/comparison/deltas/0/explanation" in fields
    run["output"]["comparison"]["deltas"][0]["evidence"] = "Invented source excerpt."
    assert "not a verbatim source excerpt" in evaluation.output_contract_error(run)
    assert evaluation.review_status(run, completed_review(run)) == "FAIL"


@pytest.mark.parametrize(
    ("quote", "valid"),
    [("\u200b", False), ("\ufeff", False), ("PDF\u200b\ufeff", True)],
)
def test_check_review_enforces_authored_verbatim_evidence(quote, valid):
    run = deepcopy(record())
    run["case"]["input"]["brief_text"] += f" {quote}."
    run["output"]["comparison"]["deltas"][0]["evidence"] = quote
    assert (evaluation.output_contract_error(run) is None) == valid
    assert evaluation.review_status(run, completed_review(run)) == ("PASS" if valid else "FAIL")


def test_coverage_suite_preserves_semantic_review_controls():
    cases = json.loads(evaluation.SUITE_PATHS["acceptance-coverage"].read_text(encoding="utf-8"))["cases"]
    assert len(cases) == 12
    case = next(case for case in cases if case["id"] == "ANY613-DENTAL-RU-DRAFT")
    run = ab_record("ANY761-AB-D-RU-basic")
    run["case"] = case
    values = run["output"]["extracted"]["values"]
    values["acceptance_criteria"] = [
        "Пациент может выбрать услугу и удобное время для записи.",
        "Администратор подтверждает запись.",
        "Бот отправляет напоминания.",
        "Бот не даёт медицинские рекомендации.",
    ]
    values.pop("assumptions", None)
    run["output"]["extracted"]["missing_fields"] = ["assumptions"]
    run["output"]["extracted"].get("confidence", {}).pop("assumptions", None)
    run["output"]["issues"] = []
    run["output"]["questions"] = []
    # These are explicit reviewer decisions, not a keyword-based semantic grader.
    for deliverable, false_criteria in (
        ("Telegram-бот для записи в стоматологию.", (0, 1)),
        ("Бот для записи с желаемой синхронизацией расписания.", (1,)),
        ("Бот с желаемой синхронизацией через выбранный Google Calendar.", (1,)),
        ("Бот для записи; желательна синхронизация, система пока не определена.", ()),
    ):
        values["deliverables"] = [deliverable]
        review = completed_review(run)
        for index in false_criteria:
            review["criteria"][case["criteria"][index]] = False
        assert evaluation.review_status(run, review) == ("FAIL" if false_criteria else "PASS")


@pytest.mark.parametrize(
    ("version", "schema_hash", "new_snapshot", "expected"),
    [
        ("current", "ce14623df715d4d33b6030aad11afe202d0075180ec0c84728e7be5c233a6b30", False, 0),
        ("current", "d23b68014abb4dc4bf3abf6a43ad1602337a71857ce22a696cc66277ce0fb44e", False, 0),
        ("current", "unknown", False, 1),
        ("current", "ce14623df715d4d33b6030aad11afe202d0075180ec0c84728e7be5c233a6b30", True, 1),
        ("verbatim-check-v1", "ce14623df715d4d33b6030aad11afe202d0075180ec0c84728e7be5c233a6b30", False, 1),
        ("verbatim-check-v2", "ce14623df715d4d33b6030aad11afe202d0075180ec0c84728e7be5c233a6b30", False, 1),
    ],
)
def test_versioned_check_replay_uses_recorded_schema_provenance(
    version, schema_hash, new_snapshot, expected, monkeypatch, tmp_path, capsys
):
    run = deepcopy(record())
    hashes = {evaluation._CHECK_SCHEMA_PATH: schema_hash}
    if new_snapshot:
        hashes["configs/kernel/schemas/compare_classify_output.schema.json"] = "new"
    run.update(attempt=1, snapshot={"source_sha256": hashes})
    if version == "verbatim-check-v2":
        run["evidence_contract"] = version
    for delta in run["output"]["comparison"]["deltas"]:
        delta["evidence"] = delta.pop("explanation")
    key = run["case"]["id"] + "--1"
    evaluation.write_json(tmp_path / "manifest.json", {
        "cases": [run["case"]], "runs": [key], "snapshot": run["snapshot"], "evidence_contract": version
    })
    evaluation.write_json(tmp_path / (key + ".json"), run)
    # Old reviewers evaluated explanatory evidence, not a separate explanation field.
    review = evaluation.review_template(run, contract=evaluation.EvidenceContract.EXPLANATORY_CHECK_V1)
    review["reviewer"] = "archive-reviewer"
    review["fields"] = dict.fromkeys(review["fields"], True)
    review["criteria"] = dict.fromkeys(review["criteria"], True)
    evaluation.write_json(tmp_path / (key + ".review.json"), review)
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))
    assert evaluation.main() == expected
    assert ("PASS" if expected == 0 else "FAIL") in capsys.readouterr().out


def test_strict_check_review_requires_each_quote_relevance_decision():
    run = deepcopy(record())
    # Exact source membership alone does not establish whether this supports any criterion.
    irrelevant = run["case"]["input"]["brief_text"][0]
    for delta in run["output"]["comparison"]["deltas"]:
        delta["evidence"] = irrelevant
    assert evaluation.output_contract_error(run) is None
    review = completed_review(run)
    keys = [f"/comparison/deltas/{index}/evidence" for index in range(4)]
    assert list(review["quote_relevance"]) == keys
    assert not set(keys) & review["fields"].keys()
    for key in keys:
        review["quote_relevance"][key] = None
        assert evaluation.review_status(run, review) == "PENDING"
        review["quote_relevance"][key] = False
        assert evaluation.review_status(run, review) == "FAIL"
        review["quote_relevance"][key] = True
    assert evaluation.review_status(run, review) == "PASS"
    del review["quote_relevance"][keys[0]]
    with pytest.raises(ValueError, match="quote_relevance"):
        evaluation.review_status(run, review)
    del review["quote_relevance"]
    with pytest.raises(ValueError, match="quote_relevance"):
        evaluation.review_status(run, review)


@pytest.mark.parametrize("version", ["current", "verbatim-check-v1", "verbatim-check-v2"])
def test_strict_check_report_versions_preserve_old_review_keys(version, monkeypatch, tmp_path, capsys):
    run = deepcopy(record())
    run.update(attempt=1, snapshot={})
    if version == "verbatim-check-v2":
        run["evidence_contract"] = version
    key = run["case"]["id"] + "--1"
    evaluation.write_json(tmp_path / "manifest.json", {
        "cases": [run["case"]], "runs": [key], "snapshot": run["snapshot"],
        "evidence_contract": version,
    })
    evaluation.write_json(tmp_path / (key + ".json"), run)
    contract = evaluation.EvidenceContract.VERBATIM_CHECK_V1
    review = evaluation.review_template(run, contract=contract)
    review["reviewer"] = "archive-reviewer"
    for group in evaluation.review_decision_groups(run, contract=contract):
        review[group] = dict.fromkeys(review[group], True)
    assert "quote_relevance" not in review
    evaluation.write_json(tmp_path / (key + ".review.json"), review)
    monkeypatch.setattr(sys, "argv", cli_args("report", tmp_path))
    if version == "verbatim-check-v2":
        with pytest.raises(ValueError, match="quote_relevance"):
            evaluation.main()
        path = tmp_path / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["evidence_contract"] = "verbatim-check-v1"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ValueError, match="run differs"):
            evaluation.main()
    else:
        assert evaluation.main() == 0
        assert f"{key}: PASS" in capsys.readouterr().out


@pytest.mark.parametrize(
    "suite",
    [
        "acceptance-coverage", evaluation.VERDICT_SUITE, evaluation.DEFAULT_SUITE,
        evaluation.CLARIFICATION_SUITE,
    ],
)
@pytest.mark.parametrize("error_field", ["error", "evidence_error"])
def test_complete_matrix_keeps_failed_and_later_attempts(
    suite, error_field, monkeypatch, tmp_path, capsys
):
    clarifications = suite == evaluation.CLARIFICATION_SUITE
    if clarifications:
        cases = json.loads(evaluation.SUITE_PATHS[suite].read_text(encoding="utf-8"))["cases"]
        assert {case["id"] for case in cases} == {
            f"{family}-{language}"
            for family in ("open-coordination", "over-cap", "resolved-coordination")
            for language in ("ru", "en", "es")
        }
        repeats = 3
    else:
        case = deepcopy(record()["case"])
        cases = [case, {**case, "id": "second-case"}]
        fixture = tmp_path / "cases.json"
        fixture.write_text(json.dumps({"cases": cases}), encoding="utf-8")
        monkeypatch.setitem(evaluation.SUITE_PATHS, suite, fixture)
        repeats = 2
    monkeypatch.setattr(evaluation, "_docker", Mock(return_value="{}"))
    monkeypatch.setattr(evaluation, "_git_state", lambda: {})
    run_calls = []

    def collect(args, case, attempt, snapshot):
        assert args.capture_terminal_status is clarifications
        run = (
            projected_brief_decoder_record(language=case["expected_language"])
            if clarifications else deepcopy(record())
        )
        if clarifications:
            run["output"]["brief_text"] = case["input"]["brief_text"]
        run.update(case=case, attempt=attempt, snapshot=snapshot, evidence_error=None)
        run_calls.append((case["id"], attempt))
        if len(run_calls) == 1:
            run[error_field] = "failed attempt"
        return run

    monkeypatch.setattr(evaluation, "collect", collect)
    out = tmp_path / "results"
    args = cli_args("run", out) + ["--suite", suite]
    args[args.index("--repeats") + 1] = str(repeats)
    if clarifications:
        args[args.index("--scenario") + 1] = evaluation.BRIEF_DECODER
    if suite == evaluation.DEFAULT_SUITE:
        args.append("--continue-on-error")
    monkeypatch.setattr(sys, "argv", args)
    assert evaluation.main() == 1
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["collection_policy"] == "complete-matrix"
    planned = [(case["id"], attempt) for attempt in range(1, repeats + 1) for case in cases]
    assert run_calls == planned
    assert manifest["runs"] == [f"{case_id}--{attempt}" for case_id, attempt in planned]
    assert len(manifest["runs"]) == (27 if clarifications else 4)
    for index, key in enumerate(manifest["runs"]):
        saved = json.loads((out / f"{key}.json").read_text(encoding="utf-8"))
        assert saved[error_field] == ("failed attempt" if index == 0 else None)
        # Only completed successful generations have meaningful review decisions.
        if index:
            (out / f"{key}.review.json").write_text(
                json.dumps(completed_review(saved)), encoding="utf-8"
            )
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", cli_args("report", out))
    assert evaluation.main() == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{key}: {'FAIL' if index == 0 else 'PASS'}"
        for index, key in enumerate(manifest["runs"])
    ]


@pytest.mark.parametrize(
    ("status", "fetch_fails", "expected_status", "error"),
    [
        ("completed", False, "completed", None),
        ("completed", True, "completed", "OSError: result offline"),
        ("failed", False, "failed", "RuntimeError: session ended: failed"),
        ("cancelled", False, "cancelled", "RuntimeError: session ended: cancelled"),
        ("expired", False, "expired", "RuntimeError: session ended: expired"),
        ("running", False, None, "TimeoutError: workflow timed out"),
        (None, False, None, "OSError: start offline"),
    ],
)
def test_clarification_collection_records_only_observed_terminal_status(
    monkeypatch, status, fetch_fails, expected_status, error
):
    result = projected_brief_decoder_record()
    args = SimpleNamespace(
        api_url="http://localhost:8000", timeout=1, project="test", capture_terminal_status=True
    )
    start = {"scenario_session_id": "session-1", "job_id": "job-1"}
    responses = [{"guest_id": "guest-1"}, start if status else OSError("start offline")]
    if status:
        responses.append({"status": status, "result_artifact_id": "result-1"})
    if status == "completed":
        responses.append(OSError("result offline") if fetch_fails else result)
    request = Mock(side_effect=responses)
    monkeypatch.setattr(evaluation, "_request", request)
    monkeypatch.setattr(evaluation, "_docker", Mock(side_effect=[json.dumps(result["ledger"]), "{}"]))
    monkeypatch.setattr(evaluation.time, "monotonic", Mock(side_effect=[0, 0, 2, 2]))
    monkeypatch.setattr(evaluation.time, "sleep", Mock())

    run = evaluation.collect(args, result["case"], 1, {})

    assert request.call_count == len(responses)
    assert run["terminal_status"] == expected_status
    assert run["error"] == error
    assert run["evidence_error"] is None
    assert run["output"] == (result["output"] if error is None else None)
    assert run["ledger"] == (result["ledger"] if status else None)
