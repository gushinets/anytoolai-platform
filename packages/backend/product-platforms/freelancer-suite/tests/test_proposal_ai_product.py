"""ANY-227 (B02a) product-level evidence for ProposalAI's raw config, kept free of any
`anytoolai_platform_core` import (ATAI007/ATAI008 forbid product-platforms code -- including its
own tests -- from depending on platform-core internals; only the composition boundaries may).
Everything here is plain YAML/JSON parsing over the checked-in product directory and fixtures."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import re2

REPO_ROOT = Path(__file__).resolve().parents[5]
PRODUCT_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "anytoolai_freelancer_suite"
    / "products"
    / "proposal_ai"
)
# Shared, kernel-level directory (same one kernel_demo uses) -- see Design decision 5 in the
# exec plan: a product-local fixture directory can't be resolved by build_worker()'s *bare*
# default provider-adapter composition without either violating the "no adapter imports outside
# providers/adapters or providers/gateway" architecture gate or changing Platform Core, and
# ANY-227 forbids the latter outright.
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "provider" / "fake_provider_outputs"


def _load_test_support_module() -> Any:
    # Dynamic-load by explicit path, same pattern this file already used for
    # validate_architecture.py -- code review finding: _load_validate_architecture_module(),
    # FORBIDDEN_PROVIDER_TERMS, and _load_yaml() were each duplicated verbatim in
    # test_client_update_writer_product.py; both now load this one shared module instead.
    path = Path(__file__).resolve().parent / "_test_support.py"
    spec = importlib.util.spec_from_file_location("freelancer_suite_test_support", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_test_support = _load_test_support_module()
FORBIDDEN_PROVIDER_TERMS = _test_support.FORBIDDEN_PROVIDER_TERMS


def _load_yaml(name: str) -> dict:
    return _test_support.load_yaml(PRODUCT_DIR, name)


def _load_prompt(name: str) -> str:
    return (PRODUCT_DIR / name).read_text(encoding="utf-8")


def test_action_type_sequence_is_gap_detection_then_compose_persuasive_text() -> None:
    action_configs = _load_yaml("action_configs.yaml")["action_configs"]
    assert [config["action_type"] for config in action_configs] == [
        "text.detect_issues_by_taxonomy",
        "text.compose_persuasive_text",
    ]

    workflow = _load_yaml("workflows.yaml")["workflows"][0]
    action_config_by_id = {config["action_config_id"]: config for config in action_configs}
    step_action_types = [
        action_config_by_id[step["action_config_id"]]["action_type"]
        for step in workflow["steps"]
    ]
    assert step_action_types == ["text.detect_issues_by_taxonomy", "text.compose_persuasive_text"]


def test_prompt_refs_resolve_to_existing_templates() -> None:
    prompts = {entry["prompt_ref"]: entry for entry in _load_yaml("prompts.yaml")["prompts"]}
    for config in _load_yaml("action_configs.yaml")["action_configs"]:
        entry = prompts[config["prompt_ref"]]
        assert (PRODUCT_DIR / entry["template_path"]).is_file()
    assert prompts["proposal_ai.compose_persuasive_text.v1"]["version"] == 1


def test_product_contains_no_forbidden_provider_sdk_or_model_string_tokens() -> None:
    for path in PRODUCT_DIR.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8").lower()
        for term in FORBIDDEN_PROVIDER_TERMS:
            assert term not in text, f"forbidden provider term {term!r} found in {path}"


def test_quota_policy_ref_resolves_to_the_declared_lifetime_product_quota() -> None:
    product = _load_yaml("product.yaml")
    quotas = _load_yaml("quotas.yaml")["quota_policies"]

    assert product["quota_policy_ref"] == "proposal_ai.guest_quota_v1"
    (policy,) = [
        policy for policy in quotas if policy["quota_policy_id"] == "proposal_ai.guest_quota_v1"
    ]
    assert policy["unit"] == "scenario_run"
    assert policy["period"] == "lifetime"
    assert policy["dimension"] == "product"
    assert policy["limit_count"] == 10


def test_renderer_contract_pins_the_copy_ready_text_and_the_informational_gaps() -> None:
    """The renderer contract is cross-checked against workflows.yaml, scenarios.yaml and the
    output schema so it cannot silently drift from the actual output."""
    contract = _load_yaml("renderer_contract.yaml")["renderer_contract"]
    workflow = _load_yaml("workflows.yaml")["workflows"][0]
    scenario = _load_yaml("scenarios.yaml")["scenarios"][0]
    output_schema = json.loads(
        (PRODUCT_DIR / "schemas" / "generate_output.schema.json").read_text(encoding="utf-8")
    )

    assert contract["scenario_id"] == scenario["scenario_id"]
    assert contract["output_schema_ref"] == workflow["output_schema_ref"]
    assert contract["output_schema_ref"] == "proposal_ai.generate_output_v1"
    assert contract["canonical_field"] == "text"
    assert [part["field"] for part in contract["parts"]] == ["text", "gaps"]
    assert {part["field"] for part in contract["parts"]} == set(output_schema["properties"])
    assert contract["next_action"] in scenario["allowed_next_actions"]
    assert set(contract["excluded_fields"]) >= {"angle", "rationale", "model", "provider"}


def test_workflow_input_mapping_uses_only_generic_mapping_dsl_syntax() -> None:
    """No mapping-DSL change: the whole `context` maps in one entry (the DSL rejects a dotted
    `context.*` input target, so gaps travel as `constraints.claims_to_avoid`), tone/language stay
    optional via the existing `?` prefix, and the post-checks are config literals."""
    detect, compose = _load_yaml("workflows.yaml")["workflows"][0]["steps"]

    assert detect["input_mapping"]["source_text"] == "scenario.input.task_text"
    assert detect["input_mapping"]["context"] == "scenario.input.freelancer_positioning"
    assert json.loads(detect["input_mapping"]["taxonomy"].removeprefix("literal:")) == [
        "experience_gap", "missing_task_description", "missing_profile_information"
    ]
    assert detect["output_mapping"] == {"context.workflow_output.gaps": "steps.detect_gaps.output.issues"}

    mapping = compose["input_mapping"]
    assert mapping["context"] == "scenario.input"
    assert mapping["constraints.tone"] == "?scenario.input.tone"
    assert mapping["constraints.language"] == "?scenario.input.language"
    assert mapping["constraints.claims_to_avoid"] == "steps.detect_gaps.output.issues"
    assert mapping["constraints.format"] == 'literal:"plain_text"'
    assert mapping["constraints.length"] == "literal:1800"
    assert mapping["constraints.plain_text_lists"] == 'literal:"forbidden"'
    assert mapping["constraints.numbers_must_appear_in_context"] == "literal:true"
    assert mapping["objective"].startswith("literal:")
    assert compose["output_mapping"] == {
        "context.workflow_output.text": "steps.compose_persuasive_text.output.text"
    }


def _forbidden_patterns() -> list[str]:
    compose = _load_yaml("workflows.yaml")["workflows"][0]["steps"][1]
    raw = compose["input_mapping"]["constraints.forbidden_patterns"]
    return json.loads(raw.removeprefix("literal:"))


def _matches(pattern: str, text: str, *, ignore_case: bool = True) -> bool:
    """Runs a forbidden pattern on the engine A06 runs it on (RE2), not on stdlib `re`."""
    options = re2.Options()
    options.case_sensitive = not ignore_case
    return re2.compile(pattern, options).search(text) is not None


@pytest.mark.parametrize(
    "bad_text",
    [
        "Hello [Client Name], I can help.",
        "Hello {{name}}, I can help.",
        "Hello {client_name}, I can build this workflow.",
        "\u0417\u0434\u0440\u0430\u0432\u0441\u0442\u0432\u0443\u0439\u0442\u0435, {\u0418\u043c\u044f}!",
        "Hello <client_name>, I can help.",
        "Hello <client.name>, I can help.",
        "Hello <client/email>, I can help.",
        "Hello <client:name>, I can help.",
        "Hello <Client Name>, I can help.",
        # Any <...> span that starts with a letter is a placeholder, whatever surrounds or fills
        # it (code review rounds 15-18). Fail closed: a comparison written with brackets around
        # words costs one retry, a missed placeholder ships an unsendable proposal.
        "Hello <Имя или фамилия>, I can help.",
        "Hello <client and/or company>, I can help.",
        "I can implement the condition x<y && a>b.",
        "I can implement x<y and a> 10.",
        "Hello<client_name>, I can help.",
        "Dear<client.name>, I can help.",
        "Hi<client/email>, I can help.",
        "Hello<client_name>world, I can help.",
        "Hi<client.email>there, I can help.",
        "Best regards, Your Name",
        "Based on the information I'm working from here, I can help.",
        "I can't truthfully claim HubSpot experience.",
    ],
)
def test_forbidden_patterns_catch_placeholders_and_meta_phrases(bad_text: str) -> None:
    assert any(_matches(pattern, bad_text) for pattern in _forbidden_patterns())


@pytest.mark.parametrize(
    "fine_text",
    [
        "As an AI automation engineer I build Telegram bots.",
        "Based on the information in your brief, I would start with the API.",
        "I build AI agents and describe the information flow first.",
        "I will follow your namespace conventions.",
        "Budget < 500 and timeline > 2 weeks works for me.",
        "I keep latency <50ms and uptime >99% on every integration.",
    ],
)
def test_ordinary_phrases_are_not_meta_commentary(fine_text: str) -> None:
    assert not any(_matches(pattern, fine_text) for pattern in _forbidden_patterns())


@pytest.mark.parametrize(
    "bad_text",
    [
        "As an AI language model, I cannot promise this.",
        "As an AI, I can only use what is written here.",
        "Based on the information I have, I fit.",
        "Based on the information I\u2019m working from here, I fit.",
    ],
)
def test_first_person_ai_meta_commentary_is_caught(bad_text: str) -> None:
    assert any(_matches(pattern, bad_text) for pattern in _forbidden_patterns())


def test_a_long_dash_is_a_style_rule_not_a_validation_failure() -> None:
    """A run failed twice in a row over an em dash in a Russian text; the prompt keeps the rule,
    the eval script counts it, the validator no longer rejects it."""
    assert not any(
        _matches(pattern, "Fast \u2014 and clean. Fast \u2013 too.", ignore_case=False)
        for pattern in _forbidden_patterns()
    )


@pytest.mark.parametrize(
    "fixture_name",
    ["proposal_ai.compose_persuasive_text_v1", "proposal_ai.compose_persuasive_text_v1.weak_input"],
)
def test_compose_fixtures_pass_the_workflow_forbidden_patterns(fixture_name: str) -> None:
    text = json.loads((FIXTURE_ROOT / f"{fixture_name}.json").read_text(encoding="utf-8"))[
        "response_json"
    ]["text"]
    for pattern in _forbidden_patterns():
        assert not _matches(pattern, text), pattern


@pytest.mark.parametrize(
    "fixture_name",
    [
        "proposal_ai.detect_experience_gaps_v1",
        "proposal_ai.detect_experience_gaps_v1.with_gaps",
    ],
)
def test_gap_fixtures_only_use_the_experience_gap_taxonomy(fixture_name: str) -> None:
    issues = json.loads((FIXTURE_ROOT / f"{fixture_name}.json").read_text(encoding="utf-8"))[
        "response_json"
    ]["issues"]
    assert {issue["category"] for issue in issues} <= {"experience_gap"}


def test_generate_output_schema_requires_text_and_gaps() -> None:
    schema = json.loads(
        (PRODUCT_DIR / "schemas" / "generate_output.schema.json").read_text(encoding="utf-8")
    )
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"text", "gaps"}
    jsonschema.validate({"text": "Hi", "gaps": []}, schema)
    jsonschema.validate(
        {"text": "Hi", "gaps": [{"category": "experience_gap", "description": "d", "severity": "low"}]},
        schema,
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"text": "Hi"}, schema)


def test_prompt_uses_task_language_by_default_and_preserves_explicit_override() -> None:
    prompt = " ".join(_load_prompt("prompts/compose_persuasive_text.v1.md").split())

    assert "constraints.language" in prompt
    assert "language of `context.task_text`" in prompt
    assert "Unresolved short authored text requires an explicit language or more context" in prompt
    assert "constraints.language_recovery.language" in prompt
    assert "never decides the language" in prompt
    assert "Except for the missing-input-only recovery above" in prompt


def test_prompt_v2_pins_the_quality_rules_from_the_qa_report() -> None:
    prompt = " ".join(_load_prompt("prompts/compose_persuasive_text.v1.md").split())

    for fragment in (
        "Never rename, generalize",  # D-01
        "constraints.claims_to_avoid",  # D-15
        "No placeholders",  # D-03
        "must not retell the client's task",  # D-05
        "No headings",  # D-06
        "No long dashes",  # D-06
        "A Russian positioning does not make an English order a Russian one",  # D-02
        "Do not list the whole profile",  # no padding with unrelated cases
        "Answer with one JSON object that has the single field `text`",  # no bare-text replies
        "similar project",  # D-08
        "`warm`:",  # D-07
        "`neutral`:",
        "`firm`:",
        "tie the text to a grammatical gender",  # D-13
        "Scope and conditions from the order",  # Q-001
        "Do not offer, describe as your work or imply anything",  # Q-001 exclusions
        "the number of revision rounds, what is paid separately",  # Q-001 limits
        "a limit of the freelancer's experience stays under \"Facts\"",  # Q-001 vs experience gaps
        "never \"if available\" or \"if applicable\"",  # Q-001 start condition
        "Do not drop a deliverable the client names",  # Q-001 named items
        "outrank the word target",  # Q-001 vs length
    ):
        assert fragment in prompt, fragment



def test_prompt_requires_a_greeting_and_an_unambiguous_client_name() -> None:
    """ANY-845 / БАГ-003PR: every tone greets only an unambiguously named client."""
    prompt = " ".join(_load_prompt("prompts/compose_persuasive_text.v1.md").split())

    for fragment in (
        "Start with a greeting line of its own",
        "The greeting is required in every tone",
        "ends with punctuation",
        "then an empty line",
        "Greeting and the client's name:",
        "Never use a name from `context.freelancer_positioning`",
        "or a name the freelancer gives as their own",
        "Never use the name of a third party",
        "a company, brand or product",
        "greet without a name",
        "Preserve the client's identity and the name components the input gives",
        "normalize an explicitly inflected name only when its nominative is unambiguous",
        '"Заказ от Анны Ивановой" becomes "Здравствуйте, Анна Иванова!"',
        "If the nominative is ambiguous, greet without a name",
        "Otherwise keep the supplied spelling",
        "Never use a time-of-day greeting",
        "Having no name does not change the tone",
        "Copy the selected formula exactly",
        "| RU | warm | Здравствуйте, Анна! | Здравствуйте! |",
        "| RU | neutral | Здравствуйте, Анна. | Здравствуйте. |",
        "| RU | firm | Анна, здравствуйте. | Здравствуйте. |",
        "| EN | warm | Hi Anna, | Hi, |",
        "| EN | neutral | Hello Anna, | Hello, |",
        "| EN | firm | Hello Anna, | Hello, |",
        "| ES | warm | Hola, Ana: | Hola: |",
        "| ES | neutral | Hola, Ana: | Hola: |",
        "| ES | firm | Hola, Ana: | Hola: |",
        "These formulas are fixed per tone",
        "the greeting is not courtesy filler and stays",
        'except the greeting line required in "Structure"',
        "Vary your opening (not the greeting)",
    ):
        assert fragment in prompt, fragment
    assert "no greeting by name" not in prompt
    assert "Write the name exactly as the input gives it" not in prompt


def test_terms_have_one_prioritized_rule() -> None:
    """ANY-631 code reviews #1 and #2: the status of a client term was defined in five places that
    contradicted each other after every fix. One "Terms" section now decides it, first rule wins."""
    prompt = " ".join(_load_prompt("prompts/compose_persuasive_text.v1.md").split())

    for fragment in (
        "This section is the only rule for terms and their values",
        "What the client asks you to deliver is scope, not a term, including its size or length",  # regression: a 45-minute handover was labelled "not agreed"
        "A term is a condition of the deal",
        "Give each term the status of the first rule below that applies",
        "1. The freelancer decides it:",  # explicit acceptance, decline or counteroffer wins
        "an accepted change replaces the earlier term",
        "a counteroffer is made with exactly the given value",
        "a declined term is refused in so many words",  # review #5: a directed decline written as "a proposal, not agreed"
        "calling it a proposal or not agreed is not a refusal",
        "Only a direction that accepts, declines or counters this very term decides it",  # review #2 regression
        "2. The order says it is agreed, confirmed or settled: restate it exactly and confirm it",
        "3. The order says it will be agreed or discussed later: keep it open",
        "4. The client asks for or offers it and it conflicts with the scope",
        "say plainly that you do not accept it, naming the term with its exact value",
        "5. Otherwise, only for a term the order never calls agreed, it is the client's proposal",  # review #5: agreed terms called "not agreed"
        "say that it is proposed, not agreed",
        "never call it proposed, requested or not agreed",
        "A statement of agreement",
        "covers every term it introduces, including the terms listed in the sentences after it",
        "never state it as accepted or as your own offer or price",  # D-04 client budget
        "Values: name an amount, rate, currency, date, deadline or duration only when the input states it",  # D-04
        "or in a direction under rule 1",  # a counteroffer the freelancer directs is an allowed value
        "never offer a replacement value that rule 1 does not give",
    ):
        assert fragment in prompt, fragment
    # the rules that used to restate term status or the value whitelist elsewhere must not come back
    for scattered in ("Price and terms:", "is never stated as accepted unless", "is not your offer", "Amounts and dates the client states"):
        assert scattered not in prompt, scattered

def test_gap_prompt_is_scoped_to_experience_gaps() -> None:
    """Ordinary parts and adjacent experience are covered; gaps preserve requirement details."""
    prompt = " ".join(_load_prompt("prompts/detect_experience_gaps.v1.md").split())
    assert "`experience_gap`" in prompt
    assert "empty `issues` array" in prompt
    for fragment in (
        "a stated minimum of experience (years, number of projects)",
        "Adjacent experience covers a requirement",
        "in another niche covers an incidental target niche, not an explicit prerequisite",
        "An explicitly mandatory tool, platform, protocol, programming language, domain, certification, skill or minimum of experience",
        "adjacent experience cannot replace it",
        "prior healthcare-industry experience is explicitly required",
        "retail experience alone does not cover that prerequisite",
        "Never report a routine part of the work",
        "a reviews or testimonials block, a schedule block",
        "report the Trustpilot API, not the reviews block",
        "every number, unit and named tool or platform from it unchanged",
        "never training, courses or another period",
    ):
        assert fragment in prompt, fragment
    for removed in ("or kind of work the client asks for", "Do not report routine steps"):
        assert removed not in prompt, removed


@pytest.mark.parametrize(
    "fixture_name",
    ["proposal_ai.compose_persuasive_text_v1", "proposal_ai.compose_persuasive_text_v1.weak_input"],
)
def test_fixtures_agree_with_the_a06_output_schema_shape(fixture_name: str) -> None:
    fixture = json.loads((FIXTURE_ROOT / f"{fixture_name}.json").read_text(encoding="utf-8"))
    output = fixture["response_json"]

    assert set(output) == {"text"}
    assert isinstance(output["text"], str)
    assert 1 <= len(output["text"]) <= 4000


def test_weak_input_fixture_is_a_distinct_bounded_draft_with_no_invented_specifics() -> None:
    happy = json.loads(
        (FIXTURE_ROOT / "proposal_ai.compose_persuasive_text_v1.json").read_text(encoding="utf-8")
    )["response_json"]["text"]
    weak = json.loads(
        (FIXTURE_ROOT / "proposal_ai.compose_persuasive_text_v1.weak_input.json").read_text(
            encoding="utf-8"
        )
    )["response_json"]["text"]

    assert weak != happy
    # No fabricated concrete numbers/dates that a vague brief could not have supplied -- digit
    # form ("4 years"), spelled-out form ("four years"), and hyphenated compound-adjective form
    # ("4-year", "three-week") all count. The happy fixture itself uses the spelled-out form, so a
    # digit-only pattern would prove nothing; a space-only separator would miss the hyphenated form
    # (code review finding, round 3).
    number_words = r"one|two|three|four|five|six|seven|eight|nine|ten|\d+"
    assert not re.search(rf"\b({number_words})[\s-]*(year|week|day)s?\b", weak, re.IGNORECASE)


# Code review finding: a year/week/day regex only catches invented *quantities* -- it cannot
# catch an invented concrete delivery commitment ("a first draft ready within the first week")
# or an invented claim about the freelancer's usual process ("here's how I typically work: a
# discovery step, a draft, then revisions"), neither of which is stated in either fixture's own
# task_text/freelancer_positioning. Denylisted here, checked against both fixtures -- the happy
# fixture is just as capable of inventing an unsupported commitment as the weak one.
INVENTED_COMMITMENT_PHRASES = (
    "first draft",
    "draft ready",
    "typically work",
    "how i work",
    "discovery step",
    "no ramp-up",
    "ramp up",
)


@pytest.mark.parametrize(
    "fixture_name",
    ["proposal_ai.compose_persuasive_text_v1", "proposal_ai.compose_persuasive_text_v1.weak_input"],
)
def test_fixtures_make_no_delivery_or_process_commitment_the_input_never_stated(
    fixture_name: str,
) -> None:
    text = json.loads((FIXTURE_ROOT / f"{fixture_name}.json").read_text(encoding="utf-8"))[
        "response_json"
    ]["text"].lower()
    for phrase in INVENTED_COMMITMENT_PHRASES:
        assert phrase not in text, f"{fixture_name} invents an unsupported commitment: {phrase!r}"


def test_language_pattern_rejects_a_trailing_newline() -> None:
    """Code review finding: Python's `re` (what jsonschema's `pattern` keyword actually runs)
    matches a trailing `$` just before a final `\\n`, so a naive `^...$` pattern silently accepts
    `"en\\n"` -- verified live against this repo's jsonschema. A bare `\\Z` anchor would close that
    gap too, but `\\Z` isn't part of ECMA-262 (the regex dialect JSON Schema's `pattern` keyword is
    defined against) and reads as a literal `Z` character under an ECMA-262 engine -- a portability
    regression the first fix introduced. `(?!\\n)$` closes the same gap with syntax that is valid,
    and means the same thing, under both engines: this pins the fix against a regression to either
    a bare `$` or back to `\\Z`."""
    schema = json.loads(
        (PRODUCT_DIR / "schemas" / "generate_input.schema.json").read_text(encoding="utf-8")
    )
    language_schema = schema["properties"]["language"]

    jsonschema.validate("en", language_schema)
    jsonschema.validate("en-US", language_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate("en\n", language_schema)


@pytest.mark.parametrize("field_name", ["task_text", "freelancer_positioning"])
def test_required_text_fields_reject_untrimmed_values(field_name: str) -> None:
    """Code review finding: ANY-227 specifies both fields as a `required trimmed string`, but
    `pattern: "\\S"` only rejects an all-whitespace value -- `"  Build a site  "` passed, and
    nothing downstream (`normalize_mapping`) strips the padding before it reaches A06. Verified
    live against this repo's jsonschema. The fixed pattern requires the first and last character
    to be non-whitespace (an internal newline, e.g. a multi-line task description, stays legal --
    only leading/trailing whitespace is rejected), with the same `(?!\\n)` guard against Python
    `re`'s trailing-newline-tolerant `$` used for `language` above."""
    schema = json.loads(
        (PRODUCT_DIR / "schemas" / "generate_input.schema.json").read_text(encoding="utf-8")
    )
    field_schema = schema["properties"][field_name]

    jsonschema.validate("Build a site", field_schema)
    jsonschema.validate("a", field_schema)
    jsonschema.validate("Build a site\nwith two pages.", field_schema)
    untrimmed_values = (
        "  Build a site",
        "Build a site  ",
        "  Build a site  ",
        " ",
        "Build a site\n",
    )
    for untrimmed in untrimmed_values:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(untrimmed, field_schema)


def test_generate_input_schema_matches_the_ticket_field_contract() -> None:
    schema = json.loads(
        (PRODUCT_DIR / "schemas" / "generate_input.schema.json").read_text(encoding="utf-8")
    )
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"result_contract", "task_text", "freelancer_positioning"}
    assert schema["properties"]["result_contract"] == {
        "type": "string", "const": "proposal_ai.field_errors_v1",
    }
    assert _load_yaml("schemas.yaml")["schemas"][0]["version"] == 2
    assert schema["properties"]["tone"]["enum"] == ["neutral", "warm", "firm"]
    language_schema = schema["properties"]["language"]
    jsonschema.validate("en-US", language_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate("km-KH", language_schema)
    trimmed_pattern = "^\\S([\\s\\S]*\\S)?(?!\\n)$"
    assert schema["properties"]["task_text"]["pattern"] == trimmed_pattern
    assert schema["properties"]["freelancer_positioning"]["pattern"] == trimmed_pattern


def test_input_sufficiency_contract_and_eval_matrix() -> None:
    taxonomy = json.loads(_load_yaml("workflows.yaml")["workflows"][0]["steps"][0]["input_mapping"]["taxonomy"].removeprefix("literal:"))
    detect = _load_prompt("prompts/detect_experience_gaps.v1.md")
    compose = _load_prompt("prompts/compose_persuasive_text.v1.md")
    for category in taxonomy:
        assert category in detect
        assert category in compose
    fixture = json.loads((FIXTURE_ROOT / "proposal_ai.detect_experience_gaps_v1.missing_input.json").read_text())
    assert {issue["category"] for issue in fixture["response_json"]["issues"]} == set(taxonomy) - {"experience_gap"}
    matrix = json.loads((REPO_ROOT / "tests/fixtures/proposal_ai_eval/input_sufficiency.json").read_text())
    assert len(matrix["orders"]) == 24
    assert len({case["id"] for case in matrix["orders"]}) == 24
    for language in ("ru", "en", "es"):
        cases = [case for case in matrix["orders"] if case["language"] == language]
        assert len(cases) == 8
        for case in cases:
            assert set(case["expected_categories"]) <= set(taxonomy)
