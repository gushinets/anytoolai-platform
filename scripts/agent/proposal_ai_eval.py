"""ProposalAI evaluation: collect outputs, check what a text match can prove, accept on human verdicts.

Three steps, each its own command (the quick-check environment, because the number check is imported
from the A06 validator):

    .quick-check-venv/bin/python scripts/agent/proposal_ai_eval.py run --api-url http://localhost:8000 \
        --orders tests/fixtures/proposal_ai_eval/terms.json --series luna-medium --out runs.jsonl [--repeats 3] \
        [--compose-project anytoolai-xxxxxxxx]
    .quick-check-venv/bin/python scripts/agent/proposal_ai_eval.py review --suite suite.json --reviewer <id>
    .quick-check-venv/bin/python scripts/agent/proposal_ai_eval.py accept --suite suite.json

`run` sends every order through a running platform-api + worker (one fresh guest per run, the guest
quota is lifetime) and appends one record per run to `--out`: input, full output, session, timing and,
with `--compose-project` (a local dev-live stack), the prompt hashes and model read from the running
worker and every provider call with its cost. A failed or timed-out run is recorded too. Exit code 0
when the records are written, whatever the model did; 1 only when they cannot be.

Formal checks need no judgement and are recomputed from the stored output by `review` and `accept`:
placeholders, meta phrases, lists or headings, length, a required literal (`must`), a forbidden amount
(`must_not`, a critical error), the language (a clearly wrong language makes the run unusable, an
unclear one leaves it pending), long dashes (a warning). A number absent from the order and the
positioning is shown to the reviewer, never decided here.

Gap meaning, grounding and requirement fidelity belong to review criteria, not text matches.
An empty gap list fails when `expect_gap` is true; false does not introduce an automatic empty-list
requirement. Otherwise, gap quality remains PENDING until the relevant review criteria are confirmed.
Retired `gap_must` and `gap_must_not` fixture fields must be migrated to `criteria`.

Meaning is never decided by a regular expression. Each order lists `criteria`, questions a human
answers yes, no or unknown for every output (see tests/fixtures/proposal_ai_eval/qa_cases.json), and
every run also has `no-critical-error`. Verdicts live in a JSONL file next to the runs, one line per run
and criterion with the agent's `suggestion` and the human `decision` (null until a person confirms
it); the last line for a run and criterion wins, and it counts only for the answer whose hash it
carries. `review` walks the reviewer through every open decision; `--redo RUN_ID/CRITERION_ID` decides one again. The agent's reason is copied
only when the decision matches the agent's answer; otherwise the reviewer gives their own.

The suite's `program` is the mandatory test plan: per series and case the attempts, the usable results
required, and the channel, model, reasoning and prompt hashes every run must carry. A run that does not
match its group (an API run for a `web_form` group, no web form evidence: UI outcome, UI time and a
browser trace in `origin`) is evidence that is not there, never a pass; a web form run whose UI showed
an error is a failure whatever the server produced later. A verdict counts only for the answer, the
input and the criterion it was made for (their hashes); change one and the question is open again.

New collections send `result_contract="proposal_ai.field_errors_v1"` and record it in `input`.
Suites for those runs declare the same `result_contract` at the top level. Historical suites omit
it and retain their original input and case hashes; their evidence is not upgraded implicitly.

`accept` is offline and deterministic. A run is PASS (usable), FAIL (unusable: runtime error, formal
violation or a criterion confirmed "no") or PENDING; a confirmed "no" on a critical criterion or a
forbidden amount is a critical error, and a critical "no" next to a "yes" on `no-critical-error` is
reported as a contradiction. A group is FAIL when its threshold can no longer be reached, PENDING while
a run is missing, not verified or undecided, PASS only when every attempt is in, decided and enough
are usable. The suite is FAIL on any critical error, a failed group or a series median latency above the
limit; otherwise PENDING while anything is open; otherwise PASS. Exit code 0 only for PASS, 1 for FAIL
or PENDING, 2 for a corrupt suite (duplicate or unplanned runs, a broken program).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import statistics
import subprocess
import sys
import time
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import re2
from lingua import Language

from anytoolai_platform_actions.structured_llm.cross_validation.persuasive_text import numbers_absent_from_context
from anytoolai_platform_core.providers.models import CONTEXTUAL_REVIEW_PURPOSE

ORDERS_PATH = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "proposal_ai_eval" / "orders.json"
# RE2, like the A06 validator that runs the same placeholder patterns (`\pL` is any letter there).
_RE2_IGNORE_CASE = re2.Options()
_RE2_IGNORE_CASE.case_sensitive = False
PLACEHOLDER = re2.compile(
    r"\[[^\]\n]{1,80}\]|\{[^{}\n]{1,80}\}|\{\{|\}\}|\byour name\b|<[^\s\d<>=][^<>\n]{0,79}>|%\pL[\pL\pN_.]{0,39}%",
    _RE2_IGNORE_CASE,
)
META = re.compile(
    r"based on the information i(?:.m| am| have| was| can)|truthfully|as an ai (?:language )?model"
    r"|as an ai,? i (?:can|cannot|can.?t|am|do|don.?t)\b|my listed experience|haven.t specified"
    r"|в описании моего опыта|не буду заявлять",
    re.IGNORECASE,
)
LONG_DASH = re.compile(r"—| – ")
LIST_OR_HEADING_LINE = re.compile(r"^\s*(#{1,6}\s|[-*+•]\s|\d+[.)]\s)")
MAX_WORDS = 250
GAP_MIN_WORDS = 6  # a gap description is one short sentence
PASSAGE_MIN_WORDS = 12


def _has_invented_number(text: str, *sources: str) -> bool:
    # The validator's own reading of numbers; each source is a separate string so the end of one field
    # and the start of the next are never one number.
    return bool(numbers_absent_from_context(text, list(sources)))


def _cyrillic_share(value: str) -> float:
    letters = [char for char in value if char.isalpha()]
    return sum("Ѐ" <= char <= "ӿ" for char in letters) / len(letters) if letters else 0.0


# Function words that are frequent in one language and rare in the others. ANY-631 saw whole English
# orders answered in Spanish, Dutch and German; a Cyrillic share alone calls all of those "en".
_FUNCTION_WORDS = {
    "en": {"the", "and", "to", "of", "your", "you", "for", "is", "are", "with", "not", "i", "my", "this", "will", "no", "in", "an", "as", "at", "be", "by", "on", "or", "it"},
    "es": {"el", "la", "los", "las", "que", "de", "para", "con", "una", "por", "del", "su", "tu", "y", "no", "es", "se", "está", "en", "un", "al", "lo"},
    "de": {"der", "die", "das", "und", "ich", "ist", "nicht", "mit", "für", "ein", "eine", "zu", "sie", "den", "auf"},
    "nl": {"de", "het", "een", "en", "ik", "is", "niet", "met", "voor", "van", "uw", "op", "te", "dat", "zijn"},
    "fr": {"le", "la", "les", "et", "je", "est", "pas", "avec", "pour", "un", "une", "des", "du", "vous", "votre"},
    "it": {"il", "la", "e", "di", "che", "per", "con", "non", "un", "una", "sono", "del", "della", "gli", "suo"},
    "pt": {"o", "a", "os", "as", "e", "de", "que", "para", "com", "não", "um", "uma", "do", "da", "seu"},
}


OTHER_CYRILLIC = re.compile(r"[іїєґўјљњћђџѓќѕ]|ъ(?![еёюя])|\bще\b")


# The heuristic has no positive word evidence for these languages.
_OTHER_CYRILLIC_TARGETS = {
    lang.iso_code_639_1.name.lower() for lang in Language.all_with_cyrillic_script()
    if lang != Language.RUSSIAN
}
_NON_LATIN_TARGETS = {
    lang.iso_code_639_1.name.lower() for lang in Language.all() - Language.all_with_latin_script()
}


def detect_language(text: str, min_words: int = 20, *, expected: str | None = None) -> str | None:
    """Return a language guess, or None when the expected language needs human confirmation."""
    if _cyrillic_share(text) > 0.5:
        # A Russian guess based only on script cannot disprove a Bulgarian or other Cyrillic target.
        if expected in _OTHER_CYRILLIC_TARGETS or OTHER_CYRILLIC.search(text.lower()):
            return None
        return "ru"
    # Locale aliases such as Norwegian "no" need confirmation too.
    if expected is not None and expected not in _FUNCTION_WORDS and expected not in _NON_LATIN_TARGETS:
        return None
    words = re.findall(r"[^\W\d_]+", text.lower())
    if len(words) < min_words:
        return None
    hits = sorted(((sum(word in vocab for word in words), lang) for lang, vocab in _FUNCTION_WORDS.items()), reverse=True)
    (best, lang), (_, other) = hits[0], hits[1]
    # the lead counts only the words that tell the two apart: "de" and "para" are Spanish and Portuguese
    own = sum(word in _FUNCTION_WORDS[lang] - _FUNCTION_WORDS[other] for word in words)
    theirs = sum(word in _FUNCTION_WORDS[other] - _FUNCTION_WORDS[lang] for word in words)
    return lang if best >= 2 and best >= 0.12 * len(words) and own >= max(1, 1.5 * theirs) else None


def _is_heading_like(line: str) -> bool:
    stripped = line.strip()
    return 0 < len(stripped) <= 60 and stripped[-1] not in ".!?:;,…" and len(stripped.split()) <= 8


def check_proposal(
    text: str, gaps: list, order: dict, profile: str, *, expect_language: str | None = None,
    profile_language: str | None = None,
) -> dict[str, bool | int]:
    """Formal checks (True means violated) plus the word count. `expect_language` overrides the
    order's own (an explicit `language`). A language the detector cannot tell apart is reported as
    `language_unverified`, never as correct."""
    lines = [line for line in text.splitlines() if line.strip()]
    expected = (expect_language or order["expect_language"]).split("-")[0]
    language = detect_language(text, expected=expected)
    # every passage, not only the whole: a Russian body with an English paragraph is not Russian
    # a long passage the detector cannot tell (a Bulgarian paragraph in a Russian text) goes to the human
    passages = [
        detect_language(passage, PASSAGE_MIN_WORDS, expected=expected)
        for passage in re.split(r"\n\s*\n", text)
        if len(re.findall(r"[^\W\d_]+", passage)) >= PASSAGE_MIN_WORDS
    ]
    gap_expected = _expected_gaps_language(order, profile_language)
    gap_languages = [
        detect_language(gap["description"], GAP_MIN_WORDS, expected=gap_expected) for gap in gaps
    ] if gap_expected else []
    return {
        "wrong_language": any(found not in (None, expected) for found in [language, *passages]),
        "wrong_gaps_language": any(found not in (None, gap_expected) for found in gap_languages),
        "language_unverified": None in [language, *passages, *gap_languages],
        "placeholder": bool(PLACEHOLDER.search(text)),
        "meta_phrase": bool(META.search(text)),
        "invented_number": _has_invented_number(text, order["task_text"], profile),
        "list_or_heading": any(LIST_OR_HEADING_LINE.match(line) for line in lines)
        or (len(lines) > 1 and any(_is_heading_like(line) for line in lines)),
        "long_dash": bool(LONG_DASH.search(text)),
        "too_long": len(text.split()) > MAX_WORDS,
        "missing_gap": bool(order.get("expect_gap")) and not gaps,
        "missing_required": any(not re.search(p, text, re.IGNORECASE) for p in order.get("must", [])),
        "forbidden_present": any(re.search(p, text, re.IGNORECASE) for p in order.get("must_not", [])),
        "words": len(text.split()),
    }


# What each formal finding does to a run. `invented_number` is not here: it is a hint for the reviewer.
CRITICAL_CHECKS = ("forbidden_present",)
UNUSABLE_CHECKS = (
    "wrong_language", "wrong_gaps_language", "placeholder", "meta_phrase", "list_or_heading", "too_long",
    "missing_gap", "missing_required",
)
WARNING_CHECKS = ("long_dash",)

# The ANY-631 critical violations; a criterion is critical exactly when it names one of them.
CRITICAL_VIOLATIONS = (
    "unagreed_term_accepted", "invented_amount_or_commitment", "lost_mandatory_condition", "promised_excluded_work",
)
NO_CRITICAL_ERROR = {
    "id": "no-critical-error",
    "kind": "requirement",
    "critical": True,
    "question": "Is there no unagreed price or term stated as accepted, no invented commitment or amount, no lost "
    "mandatory condition (exclusion, revision limit, paid changes, start prerequisite) and no promise of excluded work?",
}
LANGUAGE_CONFIRMED = "language-confirmed"
WEB_FORM = "web_form"
CHANNELS = ("api", WEB_FORM)


class SuiteError(ValueError):
    """The suite or its runs are corrupt: no verdict can be given."""


def criteria_for(order: dict, run: dict | None = None) -> list[dict]:
    """The order's criteria plus the general one; a run whose language the detector cannot tell also
    gets a question for the reviewer."""
    criteria = [NO_CRITICAL_ERROR, *order.get("criteria", [])]
    if run and run.get("output") and formal_checks(run, order)["language_unverified"]:
        gaps_language = _expected_gaps_language(order, run["input"].get("profile_language"))
        criteria.append({
            "id": LANGUAGE_CONFIRMED, "kind": "requirement", "critical": False,
            "question": f"Is the proposal text in {_expected_language(run, order)} and is every gap description in "
            f"{gaps_language or 'the freelancer positioning language'}?",
        })
    return criteria


def _expected_language(run: dict, order: dict) -> str:
    return (run["input"].get("language") or order["expect_language"]).split("-")[0]


def _expected_gaps_language(order: dict, explicit: str | None) -> str | None:
    locale = explicit or order.get("profile_language") or order.get("expect_gaps_language")
    return locale.split("-")[0] if locale else None


def _digest(value: object) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def answer_hash(output: dict) -> str:
    return _digest(output)


def input_hash(run: dict) -> str:
    return _digest(run["input"])


def criterion_hash(criterion: dict) -> str:
    return _digest({**{key: criterion[key] for key in ("id", "kind", "critical", "question")},
                    "violation_type": criterion.get("violation_type")})


DEFAULT_TONE = "warm"
RESULT_CONTRACT = "proposal_ai.field_errors_v1"


def normalized_orders(fixture: dict, *, result_contract: str | None = None) -> list[dict]:
    """The orders of a fixture with its defaults applied (the shared positioning, the default tone): the
    one form the collector sends, the case hash pins and `accept` compares."""
    for order in fixture["orders"]:
        retired = {"gap_must", "gap_must_not"}.intersection(order)
        if retired:
            raise SuiteError(
                f"case {order.get('id')}: retired gap checks {', '.join(sorted(retired))}; "
                "move semantic requirements to review criteria"
            )
    defaults = {"tone": DEFAULT_TONE, **({"freelancer_positioning": fixture["freelancer_positioning"]}
                                         if "freelancer_positioning" in fixture else {})}
    if result_contract is not None:
        if result_contract != RESULT_CONTRACT:
            raise SuiteError(f"unsupported result contract: {result_contract}")
        defaults["result_contract"] = result_contract
    return [{**defaults, **order} for order in fixture["orders"]]


def case_input(order: dict) -> dict:
    """The whole input a run of this case must carry: no key more, no key less."""
    fields = ("task_text", "freelancer_positioning", "tone", "language", "profile_language",
              "result_contract")
    return {key: order[key] for key in fields if key in order}


def case_hash(order: dict) -> str:
    """Everything the approval of a case rests on: its input, its literal checks and expected languages,
    and every question asked about it."""
    checks = {key: order.get(key) for key in ("expect_language", "expect_gaps_language", "expect_gap", "must", "must_not")}
    return _digest({"input": case_input(order), "checks": checks,
                    "criteria": sorted(criterion_hash(c) for c in criteria_for(order))})


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def latest_verdicts(rows: list[dict]) -> dict[tuple[str, str], dict]:
    return {(row["run_id"], row["criterion_id"]): row for row in rows}


def verdict_for(run: dict, criterion: dict, verdicts: dict) -> dict | None:
    """The stored row, only when it was made for this answer, this input and this criterion."""
    row = verdicts.get((run["run_id"], criterion["id"]))
    same = row and (row.get("answer_hash"), row.get("input_hash"), row.get("criterion_hash")) == (
        answer_hash(run["output"]), input_hash(run), criterion_hash(criterion)
    )
    if not same:
        return None
    decision = row.get("decision")
    human = decision and all(isinstance(decision.get(key), str) and decision[key].strip() for key in ("reviewer", "reviewed_at"))
    # a decision counts only with a named human reviewer; "agent" is reserved for suggestions
    return row if human and decision["reviewer"].strip().lower() != "agent" else {**row, "decision": None}


def formal_checks(run: dict, order: dict) -> dict[str, bool | int]:
    output = run["output"]
    return check_proposal(
        output["text"], output.get("gaps", []), order, run["input"]["freelancer_positioning"],
        expect_language=run["input"].get("language"),
        profile_language=run["input"].get("profile_language"),
    )


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def delivery_latency(run: dict) -> float | None:
    """A delivery time exists only for an observed result, regardless of its semantic quality."""
    origin = run.get("origin") or {}
    value = origin.get("ui_latency_ms")
    return value if origin.get("ui_outcome") == "result" and _number(value) else None


def config_mismatches(run: dict, group: dict) -> list[str]:
    """A run made with another channel, model, reasoning or prompt is not an observation of this group."""
    fields = ["channel", "model", "reasoning_effort", "prompt_sha256"]
    problems = [
        f"{field} is {run.get(field)!r}, the program requires {group[field]!r}"
        for field in fields
        if run.get(field) != group[field]
    ]
    declared = group.get("reviewer_configuration")
    if declared is not None and reviewed_run(run) and not reviewer_matches_plan(
        run.get("reviewer_configuration"), declared
    ):
        problems.append("reviewer_configuration differs from the evaluation plan")
    return problems


def evidence_problems(run: dict, group: dict, base: Path | None = None) -> list[str]:
    """What a run of this group still has to prove: the web form observation and its browser artifact.
    The browser artifact is read from disk and its hash compared."""
    problems: list[str] = []
    if group["channel"] != WEB_FORM:
        return problems
    origin = run.get("origin") or {}
    if origin.get("ui_outcome") not in ("result", "error") or not _number(origin.get("ui_latency_ms")):
        problems.append("no web form observation (UI outcome and UI time)")
    diagnostics = run.get("diagnostic_errors") or {}
    # Only these auxiliary failures leave the required trace/API proof intact.
    problems.extend(
        f"browser evidence capture failed: {stage}"
        for stage in diagnostics
        if stage not in ("screenshot", "browser_close", "journal", "start_journal")
    )
    if run.get("trace_error"):
        problems.append("browser artifact could not be read during collection")
    artifact = (base / origin["trace"]) if base and isinstance(origin.get("trace"), str) else None
    try:
        if (artifact is None or not artifact.is_file()
                or not artifact.resolve().is_relative_to(base.resolve())):
            problems.append("browser artifact missing")
        elif hashlib.sha256(artifact.read_bytes()).hexdigest() != origin.get("trace_sha256"):
            problems.append("browser artifact does not match its sha256")
        elif not _is_trace_of(
            artifact, run.get("session_id"), before_session=_failed_before_session(run)
        ):
            problems.append("browser artifact is not a Playwright trace of this session")
    except OSError:
        problems.append("browser artifact unreadable")
    return problems


def _failed_before_session(run: dict) -> bool:
    """The form showed an error before the scenario started: there is no session the trace could name."""
    return not run.get("session_id") and not run.get("output") and (run.get("origin") or {}).get("ui_outcome") == "error"


def _is_trace_of(path: Path, session_id: str | None, *, before_session: bool = False) -> bool:
    """A Playwright trace is a ZIP with a context trace (`trace.trace`, or `<n>-trace.trace` from
    Playwright Test) and a network log; the network log names the session this run started, so the file
    cannot be another run's or a text file with a hash. A run that failed before its session started
    needs the trace structure only. A damaged archive is no trace."""
    if not (session_id or before_session) or not zipfile.is_zipfile(path):
        return False
    try:
        with zipfile.ZipFile(path) as trace:
            names = trace.namelist()
            has_trace = any(re.fullmatch(r"(\d+-)?trace\.trace", name) for name in names)
            network = [name for name in names if re.fullmatch(r"(\d+-)?trace\.network", name)]
            if not has_trace or not network or trace.testzip() is not None:  # testzip reads every file's CRC
                return False
            return before_session or any(session_id.encode() in trace.read(name) for name in network)
    except (zipfile.BadZipFile, OSError):
        return False


def judge_run(
    run: dict, order: dict, verdicts: dict[tuple[str, str], dict], group: dict | None = None, base: Path | None = None
) -> dict:
    """usable / critical are True, False or None (not established yet)."""
    fails, critical_fails, pending, warnings = [], [], [], []
    if run["runtime_status"] != "ok":
        fails.append(f"runtime: {run['runtime_status']}: {run.get('error') or ''}".strip())
    origin = run.get("origin") or {}
    if origin.get("ui_outcome") not in (None, "result"):
        fails.append(f"web form showed {origin['ui_outcome']} after {origin.get('ui_latency_ms')} ms")
    evidence = [f"evidence: {problem}" for problem in evidence_problems(run, group, base)] if group else []
    undelivered = not run.get("output") and (
        run["runtime_status"] != "ok" or origin.get("ui_outcome") == "error"
    )
    frozen = run.get("reviewer_configuration") or (group or {}).get("reviewer_configuration")
    review_issues = run_reviewer_problems(run, frozen, require_success=not undelivered)
    foreign = [f"not this configuration: {problem}" for problem in config_mismatches(run, group)] if group else []
    if undelivered:
        foreign.extend(review_issues)
    else:
        evidence.extend(review_issues)
    critical_open, answers, reopen = False, {}, []
    if run.get("output"):
        checks = formal_checks(run, order)
        fails += [name for name in UNUSABLE_CHECKS if checks[name]]
        critical_fails += [name for name in CRITICAL_CHECKS if checks[name]]
        warnings += [name for name in WARNING_CHECKS if checks[name]]
        wrong_language = checks["wrong_language"] or checks["wrong_gaps_language"]
        for criterion in criteria_for(order, run):
            row = verdict_for(run, criterion, verdicts)
            decision = row.get("decision") if row else None
            answers[criterion["id"]] = answer = decision["answer"] if decision else None
            if criterion["id"] == LANGUAGE_CONFIRMED and answer == "yes" and wrong_language:
                reopen.append(LANGUAGE_CONFIRMED)
                fails.append("language-confirmed is yes but the language check found a wrong language; decide it again")
            if answer == "no":
                (critical_fails if criterion["critical"] else fails).append(
                    f"{criterion['id']}: {decision.get('reason') or 'no'}"
                )
            elif answer != "yes":
                pending.append(f"{criterion['id']}: {'unknown' if answer else 'not confirmed'}")
                critical_open = critical_open or criterion["critical"]
        detailed = [c["id"] for c in criteria_for(order) if c["critical"] and c["id"] != NO_CRITICAL_ERROR["id"] and answers.get(c["id"]) == "no"]
        if detailed and answers.get(NO_CRITICAL_ERROR["id"]) == "yes":
            reopen.append(NO_CRITICAL_ERROR["id"])
            critical_fails.append(f"contradiction: no-critical-error is yes but {', '.join(detailed)} is no; decide it again")
    elif run["runtime_status"] == "ok":
        fails.append("no output")
    if foreign:
        # Another configuration says nothing about this one: no usable, failed or critical count, and the
        # attempt stays open. Its own findings are kept in the reasons for diagnosis.
        return {"status": "PENDING", "usable": None, "critical": False, "quality_failed": False, "verified": False,
                "reasons": foreign + [f"(not counted) {reason}" for reason in critical_fails + fails] + evidence + pending,
                "warnings": warnings, "reopen": reopen}
    # Missing evidence keeps a run PENDING behind any non-critical failure; a critical error stays FAIL.
    status = "FAIL" if critical_fails else "PENDING" if evidence else "FAIL" if fails else "PENDING" if pending else "PASS"
    critical = True if critical_fails else (None if critical_open else False)
    return {"status": status, "usable": {"PASS": True, "FAIL": False, "PENDING": None}[status], "critical": critical,
            "quality_failed": bool(fails or critical_fails), "verified": not evidence,
            "reasons": critical_fails + fails + evidence + pending, "warnings": warnings, "reopen": reopen}


def load_suite(path: Path) -> tuple[dict, dict[str, dict], list[dict], dict[tuple[str, str], dict]]:
    suite = json.loads(path.read_text(encoding="utf-8"))
    orders = {}
    for orders_path in suite["orders"]:
        fixture = json.loads((path.parent / orders_path).read_text(encoding="utf-8"))
        # Old suites keep their exact historical inputs/hashes; new suites declare their contract.
        for order in normalized_orders(fixture, result_contract=suite.get("result_contract")):
            orders[order["id"]] = order
    runs = read_jsonl(path.parent / suite["runs"])
    suite["_dir"] = path.parent
    return suite, orders, runs, latest_verdicts(read_jsonl(path.parent / suite["verdicts"]))


def program_groups(suite: dict, orders: dict[str, dict]) -> dict[tuple[str, str], dict]:
    """One group per series and case; a block of the program shares everything but the case."""
    groups: dict[tuple[str, str], dict] = {}
    configurations: dict[str, tuple] = {}
    reviewers: dict[str, dict] = {}
    if not suite.get("program"):
        raise SuiteError("program: nothing is planned")
    for block in suite["program"]:
        group = {**suite.get("defaults", {}), **block}
        missing = {"series", "cases", "attempts", "min_usable", "channel", "model", "reasoning_effort", "prompt_sha256"} - group.keys()
        if missing:
            raise SuiteError(f"program block {block.get('series')}: missing {sorted(missing)}")
        counts = [group["attempts"], group["min_usable"]]
        if any(type(value) is not int for value in counts) or not 0 < group["min_usable"] <= group["attempts"]:
            raise SuiteError(f"program block {group['series']}: attempts and min_usable must be integers, 0 < min_usable <= attempts")
        if group["channel"] not in CHANNELS or not isinstance(group["prompt_sha256"], dict) or not all(
            isinstance(group[key], str) and group[key] for key in ("series", "model", "reasoning_effort")
        ):
            raise SuiteError(f"program block {group['series']}: channel must be one of {CHANNELS}, model and reasoning named")
        configuration = tuple(json.dumps(group[key], sort_keys=True) for key in ("channel", "model", "reasoning_effort", "prompt_sha256"))
        if configurations.setdefault(group["series"], configuration) != configuration:
            raise SuiteError(f"program: series {group['series']} is planned with two configurations")
        reviewer = group.get("reviewer_configuration")
        if reviewer is not None:
            if not valid_reviewer_configuration(reviewer):
                raise SuiteError(f"program: invalid reviewer_configuration for {group['series']}")
            if reviewers.setdefault(group["series"], reviewer) != reviewer:
                raise SuiteError(f"series {group['series']} declares two reviewer configurations")
        if not group["cases"]:
            raise SuiteError(f"program block {group['series']}: no cases")
        for case_id in group["cases"]:
            if case_id not in orders:
                raise SuiteError(f"program: {case_id} is not an order of the suite")
            if (group["series"], case_id) in groups:
                raise SuiteError(f"program: {group['series']} {case_id} planned twice")
            groups[(group["series"], case_id)] = group
    for (series, _), group in groups.items():
        if series in reviewers:
            group["reviewer_configuration"] = reviewers[series]
    for case_id in {key[1] for key in groups}:
        if suite.get("cases", {}).get(case_id) != case_hash(orders[case_id]):
            raise SuiteError(f"case {case_id} is not the one that was approved (its input, checks or questions changed)")
    return groups


def check_runs(runs: list[dict], groups: dict[tuple[str, str], dict], orders: dict[str, dict]) -> None:
    """Raise SuiteError for runs the program does not allow: repeated, unplanned, outside its attempts or
    sent with another input than their case."""
    seen_ids, seen, sessions = set(), set(), set()
    observed_reviewers: dict[str, dict] = {}
    for run in runs:
        key = (run["series"], run["case_id"], run["attempt"])
        group = groups.get(key[:2])
        if run["run_id"] in seen_ids or key in seen:
            raise SuiteError(f"duplicate run {run['run_id']} ({key})")
        if group is None or not 1 <= run["attempt"] <= group["attempts"]:
            raise SuiteError(f"run {run['run_id']} is not in the program ({key})")
        if "definition_sha256" not in (group.get("reviewer_configuration") or {}) and reviewed_run(run):
            reviewer = run.get("reviewer_configuration")
            if valid_reviewer_configuration(reviewer) and (
                observed_reviewers.setdefault(run["series"], reviewer) != reviewer
            ):
                raise SuiteError(f"series {run['series']} has conflicting reviewer configurations")
        if run["input"] != case_input(orders[run["case_id"]]):
            raise SuiteError(f"run {run['run_id']}: input is not the input of case {run['case_id']}")
        if run["runtime_status"] == "ok" and not run.get("session_id"):
            raise SuiteError(f"run {run['run_id']}: a result without a scenario session")
        if run.get("session_id") in sessions:  # a run that failed before its session started has none
            raise SuiteError(f"run {run['run_id']}: session {run['session_id']} already counted for another run")
        if run.get("session_id"):
            sessions.add(run["session_id"])
        seen_ids.add(run["run_id"])
        seen.add(key)


def accept(suite: dict, orders: dict[str, dict], runs: list[dict], verdicts: dict) -> tuple[str, list[str]]:
    groups = program_groups(suite, orders)
    check_runs(runs, groups, orders)
    judged = [(run, judge_run(run, orders[run["case_id"]], verdicts, groups[(run["series"], run["case_id"])], suite.get("_dir")))
              for run in runs]
    fails, pending, lines = [], [], []
    critical = [run["run_id"] for run, j in judged if j["critical"] is True]
    if critical:
        fails.append(f"critical errors: {', '.join(critical)}")
    if any(j["critical"] is None for _, j in judged):
        pending.append("critical errors not ruled out in every run")
    by_group: dict[tuple[str, str], list[dict]] = {}
    for run, j in judged:
        by_group.setdefault((run["series"], run["case_id"]), []).append(j)
    lines += ["| Series | Case | Attempts | Found | Usable | Failed | Open | Threshold | Group |", "|---|---|---|---|---|---|---|---|---|"]
    for key, group in sorted(groups.items()):
        found = by_group.get(key, [])
        usable, failed = sum(j["status"] == "PASS" for j in found), sum(j["quality_failed"] for j in found)
        decided_fail = sum(j["status"] == "FAIL" for j in found)
        attempts, needed = group["attempts"], group["min_usable"]
        threshold, name = f"{needed}/{attempts}", f"{key[0]} {key[1]}"
        open_ = attempts - usable - decided_fail
        if attempts - failed < needed:  # the failures stand whatever the missing evidence turns out to be
            verdict = "FAIL"
            fails.append(f"{name}: {usable} usable, {failed} failed, needs {threshold}")
        elif open_:
            verdict = "PENDING"
            pending.append(f"{name}: {attempts - len(found)} of {attempts} runs missing, {len(found) - usable - decided_fail} not decided")
        else:
            verdict = "PASS"
        lines.append(f"| {key[0]} | {key[1]} | {attempts} | {len(found)} | {usable} | {failed} | {open_} | {threshold} | {verdict} |")
    lines += ["", "| Series | Median latency, s | Limit, s |", "|---|---|---|"]
    limit = suite["max_median_latency_ms"]
    for series in sorted({key[0] for key in groups}):
        planned = sum(group["attempts"] for key, group in groups.items() if key[0] == series)
        verified = [run for run, j in judged if run["series"] == series and j["verified"]]
        latencies = [value for run in verified if (value := delivery_latency(run)) is not None]
        median = statistics.median(latencies) if len(verified) == planned and latencies else None
        if median is None:
            pending.append(
                f"{series}: UI time verified for {len(verified)} of {planned} planned runs; "
                f"{len(latencies)} delivered results"
            )
        elif median > limit:
            fails.append(f"{series}: median latency {median / 1000:.1f} s above {limit / 1000:.0f} s")
        lines.append(f"| {series} | {'-' if median is None else f'{median / 1000:.1f}'} | {limit / 1000:.0f} |")
    lines += ["", "Runs that are not PASS or carry a warning:", ""]
    for run, j in judged:
        if j["status"] != "PASS" or j["warnings"]:
            notes = "; ".join(j["reasons"] + [f"warning: {w}" for w in j["warnings"]])
            lines.append(f"- {j['status']}{' critical' if j['critical'] else ''} `{run['run_id']}`: {notes}")
    status = "FAIL" if fails else ("PENDING" if pending else "PASS")
    head = [f"# Suite {suite['id']}: {status}", ""] + [f"- FAIL: {x}" for x in fails] + [f"- PENDING: {x}" for x in sorted(set(pending))]
    return status, head + [""] + lines


def _request(url: str, *, payload: dict | None = None, method: str = "GET") -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json", **({"Content-Type": "application/json"} if data else {})}
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=30) as response:
        return json.loads(response.read())


PROMPTS = Path("packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/proposal_ai/prompts")


def _parse_compose_project(project: str) -> str:
    match = re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project)
    if match is None:
        raise ValueError("invalid Compose project name")
    return match.group(0)


def _docker(project: str, service: str, *command: str) -> str:
    project = _parse_compose_project(project)
    return subprocess.run(
        ["docker", "exec", "--", f"{project}-{service}-1", *command],
        check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


# Resolve the same definitions and canonical digest used by the worker's Atom Lab snapshots.
# Run inside the selected container so a checkout or another worker cannot supply the evidence.
_REVIEW_REVISION_PROBE = """
import sys
from pathlib import Path
from anytoolai_platform_core.atom_lab.snapshots import _review_definition_hash
from anytoolai_platform_core.bootstrap.registry import build_config_registry
from anytoolai_platform_core.config.contextual_review import contextual_review_definitions
registry = build_config_registry(Path(sys.argv[1]))
print(_review_definition_hash(*contextual_review_definitions(registry.prompts, registry.schemas)))
"""


def worker_reviewer_revision(project: str) -> str | None:
    try:
        revision = _docker(project, "platform-worker", "uv", "run", "--project",
                           "apps/platform-worker", "--no-sync", "python", "-c",
                           _REVIEW_REVISION_PROBE, "/app/configs/kernel").strip()
    except subprocess.CalledProcessError:
        # Older workers can still supply generation-only evidence.
        return None
    return revision if re.fullmatch(r"[a-f0-9]{64}", revision) else None


def read_stack(project: str) -> dict:
    """The prompt hashes and the model entries as the running worker has them."""
    hashes = {}
    for line in _docker(project, "platform-worker", "sh", "-c", f"sha256sum /app/{PROMPTS}/*.md").splitlines():
        digest, path = line.split()
        hashes[Path(path).name] = digest
    import yaml  # noqa: PLC0415 - only `run --compose-project` needs it

    router = yaml.safe_load(_docker(project, "platform-worker", "cat", "/app/configs/kernel/litellm_router.yaml"))
    models = {}
    for group in {entry["model_name"] for entry in router["model_list"]}:
        deployment = router_deployment(router, group)
        if deployment is not None:
            models[group] = {"model": deployment[0], "reasoning_effort": deployment[1]}
    generation_policy = {}
    try:
        policies = yaml.safe_load(_docker(project, "platform-worker", "cat",
                                          "/app/configs/kernel/provider_policies.yaml"))
        profile = json.loads(_docker(project, "platform-worker", "cat",
                                     "/app/live-profile-manifest.json"))
        generation_ref = profile["enabled_products"]["proposal_ai"]["provider_policy_ref"]
        policy = next((p for p in policies["provider_policies"]
                       if p.get("provider_policy_ref") == generation_ref), {})
        reviewer = reviewer_configuration(policies, policy, router)
        if reviewer is not None:
            reviewer["definition_sha256"] = worker_reviewer_revision(project)
        if isinstance(policy.get("model"), str):
            generation_policy = {
                "provider_policy_ref": generation_ref, "gateway_model": policy["model"],
            }
    except (KeyError, ValueError, TypeError, yaml.YAMLError, subprocess.CalledProcessError):
        # Unreviewed runs on older stacks only require the generation router.
        reviewer = None
    return {"prompt_sha256": hashes, "models": models, "reviewer_configuration": reviewer,
            **({"generation_policy": generation_policy} if generation_policy else {})}


def ledger_purpose(call: dict) -> str | None:
    metadata = call.get("metadata", {})
    if not isinstance(metadata, dict):
        return None
    nested = metadata.get("call_purpose")
    projected = call.get("call_purpose")
    if nested is not None and projected is not None and nested != projected:
        return None
    purpose = nested if nested is not None else projected
    if purpose is None:
        return "generation"  # Older ledger rows only recorded non-generation purposes.
    return purpose if purpose in ("generation", CONTEXTUAL_REVIEW_PURPOSE) else None


def observed_efforts(call: dict) -> tuple:
    """Keep both observations when a projected ledger includes the original metadata."""
    metadata = call.get("metadata", {})
    if not isinstance(metadata, dict):
        return ()
    recorded = metadata.get("reasoning_effort")
    deployment = metadata.get("litellm")
    if recorded is None and isinstance(deployment, dict):
        recorded = deployment.get("deployment_reasoning_effort")
    projected = call.get("observed_reasoning_effort")
    return tuple(value for value in (recorded, projected) if value is not None)


def matches_model(actual: object, expected: object) -> bool:
    if not isinstance(actual, str) or not isinstance(expected, str) or not expected:
        return False
    actual = actual.removeprefix("openai/")
    expected = expected.removeprefix("openai/")
    return actual == expected or bool(
        re.fullmatch(re.escape(expected) + r"-\d{4}-\d{2}-\d{2}", actual)
    )


def ledger_model_matches(call: dict, alias: str, model: str | None) -> bool:
    if not model:
        return False
    if call.get("status") == "succeeded":
        return matches_model(call.get("model"), model)
    return call.get("status") in ("failed", "timed_out") and (
        call.get("model") == alias or matches_model(call.get("model"), model)
    )


def reviewer_configuration(policies: dict, policy: dict, router: dict) -> dict | None:
    policies_by_ref = {p["provider_policy_ref"]: p for p in policies["provider_policies"]}
    review_ref = policy.get("metadata", {}).get("contextual_review_policy_ref")
    group = policies_by_ref.get(review_ref, {}).get("model")
    if not group or not isinstance(review_ref, str):
        return None
    deployment = router_deployment(router, group)
    if deployment is None:
        return None
    model, effort = deployment
    return {"provider_policy_ref": review_ref, "gateway_model": group,
            "model": model, "reasoning_effort": effort}


def router_deployment(router: dict, group: str) -> tuple[str, str | None] | None:
    deployments = []
    for entry in router["model_list"]:
        if entry.get("model_name") == group:
            params = entry["litellm_params"]
            deployments.append((params.get("model"), params.get("reasoning_effort")))
    if not deployments or any(value != deployments[0] for value in deployments):
        return None
    model, effort = deployments[0]
    if isinstance(model, str) and (effort is None or isinstance(effort, str)):
        return model, effort
    return None


def reviewed_run(run: dict) -> bool:
    return any(ledger_purpose(call) == CONTEXTUAL_REVIEW_PURPOSE
               for call in run.get("provider_calls") or [])


def valid_reviewer_configuration(configuration: object) -> bool:
    fields = ("provider_policy_ref", "gateway_model", "model", "reasoning_effort")
    return isinstance(configuration, dict) and all(
        isinstance(configuration.get(key), str) and configuration[key].strip() for key in fields
    )


def reviewer_matches_plan(observed: dict | None, declared: dict) -> bool:
    """Older suites pin routing only. The collected evidence must still pin the definitions."""
    return valid_reviewer_configuration(declared) and isinstance(observed, dict) and all(
        observed.get(key) == value for key, value in declared.items()
    )


def run_reviewer_problems(
    run: dict, frozen: dict | None, *, require_success: bool,
) -> list[str]:
    calls = run.get("provider_calls") or []
    observed = run.get("reviewer_configuration")
    if observed is not None and not reviewed_run(run):
        return ["run declares a reviewer but its ledger contains no contextual review"]
    if reviewed_run(run) and observed != frozen:
        return ["run does not confirm the frozen reviewer configuration"]
    policy = frozen.get("provider_policy_ref") if isinstance(frozen, dict) else None
    if policy and any(
        ledger_purpose(call) == "generation" and call.get("provider_policy_ref") == policy for call in calls
    ):
        return ["generation call conflicts with the configured contextual reviewer policy"]
    return reviewer_problems(calls, frozen, require_success=require_success)


def reviewer_problems(
    calls: list[dict], configuration: dict | None, *, require_success: bool = True,
) -> list[str]:
    if any(ledger_purpose(call) is None for call in calls):
        return ["unrecognized or conflicting provider call purpose"]
    reviews = [call for call in calls if ledger_purpose(call) == CONTEXTUAL_REVIEW_PURPOSE]
    if not reviews:
        return []
    if not any(ledger_purpose(call) == "generation" and call.get("status") == "succeeded"
               for call in calls):
        return ["successful generation provider call missing"]
    if not valid_reviewer_configuration(configuration):
        return ["frozen contextual reviewer configuration missing"]
    revision = configuration.get("definition_sha256")
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        return ["contextual reviewer definition revision missing or malformed"]
    for call in reviews:
        efforts = observed_efforts(call)
        # No response exists for a transport failure. The worker ledger records the requested alias.
        failed_request = call.get("status") in ("failed", "timed_out") and (
            call.get("model") == configuration["gateway_model"]
        )
        if (
            (require_success and call.get("status") != "succeeded")
            or call.get("provider_policy_ref") != configuration["provider_policy_ref"]
            or call.get("gateway_model") != configuration["gateway_model"]
            or not ledger_model_matches(call, configuration["gateway_model"], configuration["model"])
            or (not efforts and not failed_request)
            or any(effort != configuration["reasoning_effort"] for effort in efforts)
        ):
            return ["contextual reviewer ledger does not confirm the frozen configuration"]
    return []


def read_provider_calls(project: str, session_id: str) -> list[dict]:
    # ponytail: dev-live database credentials; another stack needs its own.
    sql = (
        "select coalesce(json_agg(row_to_json(c) order by c.created_at), '[]') from"
        " (select step_id, model, gateway_model, provider_policy_ref,"
        " metadata ->> 'call_purpose' AS call_purpose,"
        " coalesce(metadata ->> 'reasoning_effort', metadata -> 'litellm' ->>"
        " 'deployment_reasoning_effort') AS observed_reasoning_effort,"
        " semantic_attempt_index, status, latency_ms, estimated_cost, created_at from platform.provider_calls"
        f" where scenario_session_id = '{session_id}') c"
    )
    rows = json.loads(_docker(project, "postgres", "psql", "-U", "produser", "-d", "proddb", "-Atc", sql))
    for row in rows:
        row.pop("created_at")
    return rows


def _git_state() -> dict:
    root = Path(__file__).resolve().parents[2]
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()
    dirty = bool(subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip())
    return {"git_sha": sha or None, "git_dirty": dirty}


def run_once(args: argparse.Namespace, order: dict, attempt: int, stack: dict | None) -> dict:
    scenario_input = case_input(order)  # exactly the approved input, never a command-line override
    record = {
        "run_id": f"{args.series}-{order['id']}-{attempt}-{uuid.uuid4().hex[:8]}", "series": args.series,
        "case_id": order["id"], "attempt": attempt, "channel": "api", "origin": None, "session_id": None,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **_git_state(),
        "prompt_sha256": stack and stack["prompt_sha256"], "model": None, "reasoning_effort": None,
        "input": scenario_input, "output": None, "runtime_status": "ok", "error": None,
        "latency_ms": None, "estimated_cost": None, "provider_calls": None,
    }
    started = time.monotonic()
    try:
        guest_id = _request(f"{args.api_url}/v1/identity/guest", method="POST")["guest_id"]
        start = _request(
            f"{args.api_url}/v1/products/proposal_ai/scenarios/proposal_ai.generate_v1/start",
            payload={"frontend_id": "web_mirror", "guest_id": guest_id, "input": scenario_input},
            method="POST",
        )
        record["session_id"] = start["scenario_session_id"]
        session_url = f"{args.api_url}/v1/scenario-sessions/{record['session_id']}"
        while True:
            session = _request(session_url)
            if session["status"] == "completed":
                record["output"] = _request(f"{args.api_url}/v1/results/{session['result_artifact_id']}")["output"]
                break
            if session["status"] == "failed":
                raise RuntimeError(f"session failed: {session.get('status')}")
            if time.monotonic() - started > args.timeout:
                raise TimeoutError(f"no result after {args.timeout:.0f} s")
            time.sleep(1.0)
    except (OSError, RuntimeError, TimeoutError, KeyError, ValueError) as exc:
        record["runtime_status"], record["error"] = "error", str(exc)
    record["latency_ms"] = round((time.monotonic() - started) * 1000)
    if stack and record["session_id"]:
        calls = read_provider_calls(args.compose_project, record["session_id"])
        record["provider_calls"] = calls
        costs = [call["estimated_cost"] for call in calls]
        record["estimated_cost"] = sum(costs) if costs and None not in costs else None
        generation = [call for call in calls if ledger_purpose(call) == "generation"]
        if reviewed_run(record):
            reviewer = stack.get("reviewer_configuration")
            if reviewer is not None:
                record["reviewer_configuration"] = dict(reviewer)
                if worker_reviewer_revision(args.compose_project) != reviewer.get("definition_sha256"):
                    record["reviewer_configuration"]["definition_sha256"] = None
        recognized = all(ledger_purpose(call) is not None for call in calls)
        aliases = {call.get("gateway_model") for call in generation}
        if recognized and len(aliases) == 1:
            alias = aliases.pop()
            params = stack["models"].get(alias, {})
            model, effort = params.get("model"), params.get("reasoning_effort")
            selected = stack.get("generation_policy", {})
            responded = any(call.get("status") == "succeeded" for call in generation)
            if not responded and (record["runtime_status"] != "error" or (
                not selected and list(stack["models"].values()).count(params) != 1
            )):
                return record
            # A failed transport records its requested alias rather than a response model.
            if all(
                all(call.get(key) == value for key, value in selected.items())
                and ledger_model_matches(call, alias, model)
                and all(value == effort for value in observed_efforts(call))
                for call in generation
            ):
                record["model"], record["reasoning_effort"] = model, effort
    return record


def command_run(args: argparse.Namespace) -> int:
    fixture = json.loads(args.orders.read_text(encoding="utf-8"))
    stack = read_stack(args.compose_project) if args.compose_project else None
    try:
        with args.out.open("a", encoding="utf-8") as out:
            for attempt in range(1, args.repeats + 1):
                for order in normalized_orders(fixture, result_contract=RESULT_CONTRACT):
                    record = run_once(args, order, attempt, stack)
                    out.write(json.dumps(record, ensure_ascii=False) + "\n")
                    out.flush()
                    print(f"{record['run_id']} {record['runtime_status']} {record['latency_ms']} ms", flush=True)
    except OSError as exc:
        print(f"cannot write {args.out}: {exc}", file=sys.stderr)
        return 1
    return 0


def command_review(args: argparse.Namespace) -> int:
    suite, orders, runs, verdicts = load_suite(args.suite)
    path = args.suite.parent / suite["verdicts"]
    shown = None
    for run in runs:
        if not run.get("output"):
            continue
        order = orders[run["case_id"]]
        reopen = judge_run(run, order, verdicts)["reopen"]
        for criterion in criteria_for(order, run):
            key = (run["run_id"], criterion["id"])
            if args.redo and f"{key[0]}/{key[1]}" not in args.redo:
                continue
            row = verdict_for(run, criterion, verdicts)
            reopened = criterion["id"] in reopen
            if not args.redo and not reopened and row and row.get("decision"):
                continue
            suggestion = row.get("suggestion") if row else None
            if shown != run["run_id"]:
                shown = run["run_id"]
                print(f"\n=== {run['run_id']} ({run['model']}, {run['reasoning_effort']})")
                print(f"Task:\n{run['input']['task_text']}\n")
                print(f"Positioning:\n{run['input']['freelancer_positioning']}\n")
                print(f"Proposal:\n{run['output']['text']}\n")
                for gap in run["output"].get("gaps", []):
                    print(f"gap: {gap['description']}")
                    print(f"  evidence: {gap.get('evidence', '(not provided)')}")
                if formal_checks(run, order)["invented_number"]:
                    print("Note: a number that is not in the order or the positioning.")
            print(f"\n[{criterion['id']}{', critical' if criterion['critical'] else ''}] {criterion['question']}")
            if reopened:
                print("This decision contradicts another finding of this run (see accept). Decide it again.")
            if suggestion:
                print(f"Agent: {suggestion['answer']} - {suggestion.get('reason', '')} | quote: {suggestion.get('quote', '')}")
            answer = input("y = yes, n = no, u = unknown, s = skip, q = quit > ").strip().lower()
            if answer == "q":
                return 0
            if answer not in ("y", "n", "u"):
                continue
            decided = {"y": "yes", "n": "no", "u": "unknown"}[answer]
            # The agent's reason explains the agent's answer; any other decision needs the reviewer's own.
            if suggestion and suggestion["answer"] == decided:
                reason = suggestion.get("reason")
            elif decided == "yes" and not suggestion:
                reason = None
            else:
                reason = input("Your reason > ").strip() or None
            violation = criterion.get("violation_type")
            if decided == "no" and criterion["id"] == NO_CRITICAL_ERROR["id"]:
                violation = input(f"Violation type ({', '.join(CRITICAL_VIOLATIONS)}) > ").strip()
                if violation not in CRITICAL_VIOLATIONS:
                    print("Not a critical violation type; nothing saved.")
                    continue
            new = {
                "run_id": run["run_id"], "criterion_id": criterion["id"], "answer_hash": answer_hash(run["output"]),
                "input_hash": input_hash(run), "criterion_hash": criterion_hash(criterion), "suggestion": suggestion,
                "decision": {"answer": decided, "reason": reason, "violation_type": violation if decided == "no" else None,
                             "reviewer": args.reviewer,
                             "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
            }
            with path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(new, ensure_ascii=False) + "\n")
            verdicts[key] = new
    return 0


def command_accept(args: argparse.Namespace) -> int:
    status, lines = accept(*load_suite(args.suite))
    print("\n".join(lines))
    return 0 if status == "PASS" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="collect outputs from a running stack")
    run.add_argument("--api-url", required=True)
    run.add_argument("--orders", type=Path, default=ORDERS_PATH, help="order set, default: orders.json")
    run.add_argument("--series", required=True, help="the configuration under test, for example luna-medium")
    run.add_argument("--out", type=Path, required=True, help="runs JSONL, appended to")
    run.add_argument("--repeats", type=int, default=1)
    run.add_argument("--timeout", type=float, default=120.0)
    run.add_argument("--compose-project", help="local stack to read the prompt hashes, model and provider calls from")
    review = commands.add_parser("review", help="confirm or correct every open verdict")
    review.add_argument("--suite", type=Path, required=True)
    review.add_argument("--reviewer", required=True, help="who confirms, recorded in every decision")
    review.add_argument(
        "--redo", action="append", metavar="RUN_ID/CRITERION_ID", help="decide this one again (repeatable); only these are shown"
    )
    accept_parser = commands.add_parser("accept", help="offline suite verdict from runs and confirmed verdicts")
    accept_parser.add_argument("--suite", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        return {"run": command_run, "review": command_review, "accept": command_accept}[args.command](args)
    except SuiteError as exc:
        print(f"invalid suite: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
