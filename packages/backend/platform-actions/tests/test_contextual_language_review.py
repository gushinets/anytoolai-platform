"""Contrastive contracts for contextual decisions, independent of the detector vocabulary."""

import json
import unicodedata

import pytest
from anytoolai_platform_actions.structured_llm.contextual_review import (
    ContextualReviewRequired,
    DisputedLiteral,
    LiteralSourceSpan,
    require_affirmative_review,
)
from anytoolai_platform_actions.structured_llm.cross_validation import (
    DetectIssuesByTaxonomyCrossValidator,
)
from anytoolai_platform_actions.structured_llm.cross_validation._language import (
    _grounded_human_spans,
    _mask_embedded_quotes,
    notice_only,
    persuasive_language,
    require_language,
    source_language,
)
from anytoolai_platform_actions.structured_llm.cross_validation.persuasive_text import (
    _require_result_language,
)
from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError


@pytest.mark.parametrize("literal", ["WCAG 2.2 AA", "PCI DSS 4.0", "A11Y", "B2B", "PAGA 2.2 YA"])
@pytest.mark.parametrize("separator", [": ", "; ", "\n"])
def test_disputed_grounded_literal_is_not_accepted_without_contextual_confirmation(
    literal, separator
):
    text = (
        "Please confirm the agreed details and the requested standard" + separator + literal + "."
    )
    with pytest.raises(ContextualReviewRequired) as exc:
        require_language(text, "en", field="text", sources=(f"Use {literal} in the document.",))
    assert [item.fragment for item in exc.value.literals] == [literal]
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_language(
            text, "en", field="text", sources=("The requested standards are documented.",)
        )
    assert not isinstance(exc.value, ContextualReviewRequired)


@pytest.mark.parametrize("source_form", ["NFC", "NFD"])
@pytest.mark.parametrize("output_form", ["NFC", "NFD"])
@pytest.mark.parametrize("role", ["Client name: {name}.", "{name}, confirm the agreed details."])
def test_canonical_human_identity_does_not_modify_raw_output(source_form, output_form, role):
    source = unicodedata.normalize(source_form, role.format(name="François"))
    text = unicodedata.normalize(
        output_form, "Hello François,\nPlease confirm the payment currency."
    )
    require_language(text, "en", field="text", sources=(source,))
    with pytest.raises(StructuredOutputValidationError):
        require_language(
            text.replace("François", "Françoise").replace("François", "Françoise"),
            "en",
            field="text",
            sources=(source,),
        )


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        '{"decisions":[]}',
        '{"decisions":[{"id":0,"role":"uncertain"}]}',
        '{"decisions":[{"id":0,"role":"authored_text"}]}',
        '{"decisions":[{"id":0,"role":"authored_text","role":"neutral_data"}]}',
        '{"decisions":[{"id":true,"role":"neutral_data"}]}',
        '{"decisions":[{"id":0.0,"role":"neutral_data"}]}',
        '{"decisions":[{"id":[],"role":"neutral_data"}]}',
        '{"decisions":[{"id":{},"role":"neutral_data"}]}',
        '{"decisions":[{"id":1,"role":"neutral_data"}]}',
        '{"decisions":[{"id":0,"role":[]}]}',
        '{"decisions":[{"id":0,"role":{}}]}',
        '{"decisions":[{"id":0,"role":["neutral_data"]}]}',
        '{"decisions":[{"id":0,"role":{"value":"neutral_data"}}]}',
        '{"decisions":[{"id":0,"role":null}]}',
        '{"decisions":[{"id":0,"role":true}]}',
        '{"decisions":[{"id":0,"role":1}]}',
        '{"decisions":[{"id":0,"role":"neutral_data","extra":0}]}',
        '{"decisions":[{"id":0,"role":"neutral_data"}],"decisions":[]}',
        '{"decisions":[{"id":0,"role":"neutral_data"},{"id":0,"role":"neutral_data"}]}',
    ],
)
def test_contextual_verdict_requires_strict_complete_positive_proof(raw):
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_affirmative_review(raw, 1)
    assert exc.value.reason == "contextual_language_review_not_confirmed"


def test_contextual_verdict_covers_every_id():
    decision = {"id": 0, "role": "neutral_data"}
    with pytest.raises(StructuredOutputValidationError):
        require_affirmative_review(json.dumps({"decisions": [decision]}), 2)
    require_affirmative_review(json.dumps({"decisions": [decision, {**decision, "id": 1}]}), 2)


@pytest.mark.parametrize(
    "opt_in", [{}, {"description_language": "en"}, {"description_language_from_context": True}]
)
@pytest.mark.parametrize("exclusive", [False, True])
def test_generic_taxonomy_groups_are_independent_of_language_policy(opt_in, exclusive):
    payload = {
        "source_text": "Please create a new website for our local business.",
        "context": "I build websites for local businesses.",
        "taxonomy": ["missing_task_description", "experience_gap"],
        **opt_in,
    }
    if exclusive:
        payload["notice_categories"] = ["missing_task_description"]
    issues = [
        {
            "category": "missing_task_description",
            "description": "Please describe the task in more detail.",
        },
        {"category": "experience_gap", "description": "No previous design experience is stated."},
    ]
    validator = DetectIssuesByTaxonomyCrossValidator()
    if exclusive:
        with pytest.raises(
            StructuredOutputValidationError, match="Structured output validation failed"
        ):
            validator.validate(input_payload=payload, output={"issues": issues})
    else:
        validator.validate(input_payload=payload, output={"issues": issues})


def test_legacy_a06_category_recovery_does_not_assume_product_notice_semantics():
    constraints = {
        "language_source_field": "notes",
        "language_recovery": {
            "claim_category": "missing_task_description",
            "source_field": "profile",
        },
        "claims_to_avoid": [{"category": "missing_task_description"}],
    }
    with pytest.raises(LanguageSourceUnresolvedError):
        persuasive_language(
            {"notes": "website", "profile": "Please contact me about your project."}, constraints
        )
    assert (
        persuasive_language(
            {"notes": "asdf", "profile": "Please contact me about your project."}, constraints
        )
        == "en"
    )


def test_pending_review_does_not_hide_later_hard_error():
    validator = DetectIssuesByTaxonomyCrossValidator()
    payload = {
        "source_text": "Please review the requested standard WCAG 2.2 AA.",
        "context": "I develop websites for small local businesses.",
        "description_language": "en",
    }
    issues = [
        {
            "category": "gap",
            "description": "No certification is stated for the requested standard: WCAG 2.2 AA.",
        },
        {"category": "gap", "description": "No se indica experiencia en diseño de páginas web."},
    ]
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(input_payload=payload, output={"issues": issues})
    assert not isinstance(exc.value, ContextualReviewRequired)


def test_pending_review_identifies_each_occurrence_and_requires_other_authored_text():
    text = (
        "Please confirm the requested details: WCAG 2.2 AA. "
        "Please review the standard: WCAG 2.2 AA."
    )
    with pytest.raises(ContextualReviewRequired) as exc:
        require_language(text, "en", field="text", sources=("The standard is WCAG 2.2 AA.",))
    first, second = exc.value.literals
    assert first.span_start != second.span_start
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_language("WCAG 2.2 AA.", "en", field="text", sources=("WCAG 2.2 AA.",))
    assert not isinstance(exc.value, ContextualReviewRequired)


def test_a_whole_field_cannot_borrow_authored_confirmation_from_another_field():
    text = "Add a task description."
    items = []
    for field in ("issues[0].description", "issues[1].description"):
        with pytest.raises(ContextualReviewRequired) as exc:
            require_language(text, "en", field=field, sources=(text,))
        (literal,) = exc.value.literals
        assert literal.fragment == text.rstrip(".")
        assert literal.requires_authored_evidence
        assert literal.source_spans
        items.append(literal)

    decisions = [{"id": index, "role": "expected_language"} for index in range(2)]
    require_affirmative_review(json.dumps({"decisions": decisions}), items)
    decisions[1]["role"] = "neutral_data"
    with pytest.raises(StructuredOutputValidationError):
        require_affirmative_review(json.dumps({"decisions": decisions}), items)


@pytest.mark.parametrize(("text", "expected"), [
    ("Bom dia.", "en"), ("No experience.", "es"), ("Bon courage.", "en"),
])
def test_a_lone_foreign_phrase_needs_positive_whole_field_evidence(text, expected):
    with pytest.raises(StructuredOutputValidationError) as error:
        require_language(text, expected, field="text", sources=(text,))
    assert type(error.value) is StructuredOutputValidationError


@pytest.mark.parametrize(("text", "language", "sources", "fragments"), [
    ("I can develop the integration with Node.js and HubSpot CRM, then deliver PDF/PPTX files.",
     "en", (), ["then deliver PDF/PPTX files"]),
    ("Payment is 1,500.50 EUR (50% of the agreed total); the balance is due after delivery.",
     "en", (), ["Payment is 1,500.50 EUR"]),
    ("Hola, Elena: Por favor, abona el anticipo de 15 000 RUB; "
     "los datos de pago estarán en una factura aparte.",
     "es", ("Client name: Elena.",), ["abona el anticipo de 15 000 RUB"]),
    ("Здравствуйте! Уточните, пожалуйста, в какой валюте указана сумма 10. "
     "Буду ждать вашего подтверждения в ответе.", "ru", (), ["Уточните"]),
    ("I will review keyboard use, focus, labels and contrast against WCAG 2.2 AA; "
     "the report will include reproduction steps.", "en", (), ["focus"]),
    ("I will document limitations, risks, and exclusions.",
     "en", (), ["I will document limitations", "risks", "and exclusions"]),
])
def test_ambiguous_native_clauses_preserve_terms_and_accept_affirmative_review(
    text, language, sources, fragments,
):
    with pytest.raises(ContextualReviewRequired) as exc:
        require_language(text, language, field="text", sources=sources)
    items = exc.value.literals
    assert [item.fragment for item in items] == fragments
    assert all(item.review_kind == "short_fragment" for item in items)
    decisions = [{"id": index, "role": "expected_language"} for index in range(len(items))]
    require_affirmative_review(json.dumps({"decisions": decisions}), items)


@pytest.mark.parametrize("source_form", ["NFC", "NFD"])
@pytest.mark.parametrize("evidence_form", ["NFC", "NFD"])
def test_a04_excerpt_accepts_raw_substrings_and_canonical_human_equivalence(
    source_form, evidence_form
):
    validator = DetectIssuesByTaxonomyCrossValidator()
    source = unicodedata.normalize(source_form, "Client name: François.")
    evidence = unicodedata.normalize(evidence_form, "François")
    issue = {"category": "gap", "description": "No role described.", "evidence": evidence}
    validator.validate(input_payload={"source_text": source}, output={"issues": [issue]})
    url = unicodedata.normalize(source_form, "https://example.com/François")
    wrong_url = unicodedata.normalize(evidence_form, url)
    if url != wrong_url:
        with pytest.raises(StructuredOutputValidationError):
            validator.validate(
                input_payload={"source_text": url},
                output={"issues": [{**issue, "evidence": wrong_url}]},
            )
    # An exact excerpt of a longer URL is evidence, not a claim that both
    # complete opaque tokens have the same identity.
    validator.validate(
        input_payload={"source_text": url + "?version=2"},
        output={"issues": [{**issue, "evidence": url}]},
    )


def test_later_ungrounded_clause_rejects_a_candidate_instead_of_sending_a_review():
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_language(
            "Please confirm the requested standard: WCAG 2.2 AA. Muchas gracias.",
            "en",
            field="text",
            sources=("The requested standard is WCAG 2.2 AA.",),
        )
    assert not isinstance(exc.value, ContextualReviewRequired)


def test_opaque_grounding_cannot_combine_context_of_one_occurrence_with_another():
    first = "https://example.com/François"
    second = unicodedata.normalize("NFD", first)
    source = f"First portal: {first}. Second portal: {second}."
    validator = DetectIssuesByTaxonomyCrossValidator()
    issue = {
        "category": "gap",
        "description": "A portal is not supported.",
        "evidence": f"First portal: {second}",
    }
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload={"source_text": source}, output={"issues": [issue]})
    validator.validate(
        input_payload={"source_text": source},
        output={"issues": [{**issue, "evidence": f"First portal: {first}"}]},
    )


@pytest.mark.parametrize("source_form", ["NFC", "NFD"])
@pytest.mark.parametrize("output_form", ["NFC", "NFD"])
def test_disputed_human_spans_keep_exact_raw_occurrences(source_form, output_form):
    name = "Café Français"
    source_name = unicodedata.normalize(source_form, name)
    output_name = unicodedata.normalize(output_form, name)
    source = f"The requested organization is {source_name}. Contact {source_name} before starting."
    text = (
        f"Please confirm the requested organization: {output_name}. "
        f"Please contact the organization: {output_name}."
    )
    with pytest.raises(ContextualReviewRequired) as exc:
        require_language(text, "en", field="text", sources=(source,))
    first, second = exc.value.literals
    assert first.raw_span_start != second.raw_span_start
    for item in (first, second):
        assert item.fragment == name
        assert item.text[item.raw_span_start : item.raw_span_end] == output_name
        first_source, second_source = item.source_spans
        assert first_source.raw_start != second_source.raw_start
        for span in (first_source, second_source):
            assert item.sources[span.source_index][span.raw_start : span.raw_end] == source_name


@pytest.mark.parametrize(
    "raw",
    [
        "https://example.com/Café",
        "https://example.com/Cafe\u0301",
        "Caféville",
        "Jean-Café",
        "Café\u0327",
        "Cafe",
    ],
)
def test_human_literal_cannot_ground_partial_opaque_or_different_token(raw):
    assert list(_grounded_human_spans(raw, "Café")) == []


@pytest.mark.parametrize("source_form", ["NFC", "NFD"])
@pytest.mark.parametrize("output_form", ["NFC", "NFD"])
@pytest.mark.parametrize(
    ("value", "opaque"),
    [
        ("Café Français", False),
        ("https://example.com/Café", True),
    ],
)
def test_embedded_quote_grounding_keeps_human_and_opaque_identity_distinct(
    source_form,
    output_form,
    value,
    opaque,
):
    source = unicodedata.normalize(source_form, value)
    output = unicodedata.normalize(output_form, value)
    text = f'The requested reference is "{output}" for this project.'
    grounded = list(text)
    unembedded = _mask_embedded_quotes(text, (source,), "en", grounded)
    allowed = not opaque or source_form == output_form
    expected_spans = [] if allowed else [(text.index('"') + 1, text.rindex('"'))]
    assert unembedded == expected_spans
    assert (output not in "".join(grounded)) == allowed


@pytest.mark.parametrize(
    ("language", "body", "anchor", "foreign"),
    [
        (
            "en",
            "Please confirm the agreed terms before starting the project.",
            "The client wrote",
            "Por favor confirme los detalles del pago antes de comenzar el proyecto.",
        ),
        (
            "es",
            "Por favor confirme las condiciones acordadas antes de comenzar el proyecto.",
            "El cliente escribió",
            "Please confirm the agreed terms before starting the project.",
        ),
        (
            "ru",
            "Пожалуйста подтвердите согласованные условия оплаты перед началом проекта.",
            "Вот что написал клиент",
            "Please confirm the agreed terms before starting the project.",
        ),
    ],
)
def test_quote_role_preserves_expected_language_but_does_not_hide_foreign_paragraphs(
    language,
    body,
    anchor,
    foreign,
):
    source = f"{body} {foreign}"
    require_language(f'{anchor}: "{foreign}" {body}', language, field="text", sources=(source,))
    require_language(f'{body}\n\n"{body}"', language, field="text", sources=(source,))
    for text in (f'{body}\n\n"{foreign}"', f'"{foreign} " {body}'):
        with pytest.raises(StructuredOutputValidationError) as exc:
            require_language(text, language, field="text", sources=(source,))
        assert type(exc.value) is StructuredOutputValidationError
        assert exc.value.reason.startswith("language_mismatch:")


def test_unattributed_ungrounded_quote_cannot_be_exempted_by_surrounding_language():
    source = "Please confirm the agreed payment terms before beginning."
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_language(
            'The client wrote "Le solicito que pague el anticipo antes de que comience '
            'a trabajar en el proyecto." Please confirm the agreed payment terms.',
            "en",
            field="text",
            sources=(source,),
        )
    assert type(exc.value) is StructuredOutputValidationError


@pytest.mark.parametrize("source_form", ["NFC", "NFD"])
@pytest.mark.parametrize("output_form", ["NFC", "NFD"])
def test_standalone_quoted_identifier_requires_review_with_raw_provenance(
    source_form,
    output_form,
):
    source = unicodedata.normalize(source_form, "Café Français")
    name = unicodedata.normalize(output_form, "Café Français")
    text = f'Please confirm the requested organization.\n"{name}"'
    with pytest.raises(ContextualReviewRequired) as exc:
        require_language(
            text,
            "en",
            field="text",
            sources=(f"The organization is {source}.",),
        )
    (literal,) = exc.value.literals
    assert literal.fragment == "Café Français"
    assert literal.text[literal.raw_span_start : literal.raw_span_end] == name
    (span,) = literal.source_spans
    assert literal.sources[span.source_index][span.raw_start : span.raw_end] == source


@pytest.mark.parametrize(
    "separator",
    [
        "\n",
        "\r",
        "\r\n",
        "\v",
        "\f",
        "\x1c",
        "\x1d",
        "\x1e",
        "\x85",
        "\u2028",
        "\u2029",
    ],
)
def test_shared_line_breaks_separate_quote_source_and_name_roles(separator):
    positive = "Please confirm the agreed payment before starting the project"
    foreign = "Le solicito que pague el anticipo antes de que comience a trabajar en el proyecto."
    text = f'{positive}{separator}"{foreign}"'
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_language(text, "en", field="text", sources=(foreign,))
    assert type(exc.value) is StructuredOutputValidationError
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(f"{positive}{separator}Necesito anticipo.", field="notes")
    # Explicit identity provenance remains valid across every line break.
    source = f"{positive}{separator}Client name: François."
    require_language(
        f"Hello François,{separator}{positive}.",
        "en",
        field="text",
        sources=(source,),
    )


@pytest.mark.parametrize("category", [None, [], {}, 12, True, "ordinary"])
def test_notice_only_never_treats_other_json_category_types_as_recovery(category):
    notice = {"category": "notice"}
    assert notice_only([notice], ["notice"])
    assert not notice_only([notice, {"category": category}], ["notice"])
    assert not notice_only([notice, {}], ["notice"])


def test_formatted_result_pending_review_covers_both_distinct_views():
    source = "Please use the requested standard WCAG 2.2 AA."
    text = (
        '<p title="Please confirm the agreed terms.">'
        "Please confirm the requested standard: WCAG 2.2 AA.</p>"
    )
    with pytest.raises(ContextualReviewRequired) as exc:
        _require_result_language(text, "html", {"notes": source}, "en")
    assert {item.fragment for item in exc.value.literals} == {"WCAG 2.2 AA"}
    assert [item.text for item in exc.value.literals] == [
        "\nPlease confirm the requested standard: WCAG 2.2 AA.\n",
        "\nPlease confirm the requested standard: WCAG 2.2 AA.\n\nPlease confirm the agreed terms.",
    ]


def test_formatted_result_hard_hidden_content_error_precedes_pending_reader_review():
    source = "Please use the requested standard WCAG 2.2 AA."
    encoded = "".join(
        f"&#{ord(char)};" if char.isalpha() else char
        for char in "Por favor confirme la moneda del pago."
    )
    reader = "Please confirm the requested standard: WCAG 2.2 AA."
    text = f"<p>{reader}</p><!-- {encoded} -->"
    with pytest.raises(ContextualReviewRequired):
        require_language(reader, "en", field="text", sources=(source,))
    with pytest.raises(StructuredOutputValidationError) as exc:
        _require_result_language(text, "html", {"notes": source}, "en")
    assert type(exc.value) is StructuredOutputValidationError
    assert exc.value.reason.startswith("language_mismatch:text:expected_en")


def _sample_literal(review_kind: str) -> DisputedLiteral:
    return DisputedLiteral(
        field="text",
        expected="en",
        text="Hoi:\n\nPlease confirm the agreed terms.",
        fragment="Hoi",
        sources=(),
        evidence_text="Hoi:\n\nPlease confirm the agreed terms.",
        span_start=0,
        span_end=3,
        raw_span_start=0,
        raw_span_end=3,
        source_spans=(),
        review_kind=review_kind,
    )


@pytest.mark.parametrize(
    ("review_kind", "role", "accepted"),
    [
        ("grounded_literal", "neutral_data", True),
        ("grounded_literal", "expected_language", False),
        ("grounded_literal", "authored_text", False),
        ("grounded_literal", "uncertain", False),
        ("grounded_literal", [], False),
        ("grounded_literal", {}, False),
        ("short_fragment", "expected_language", True),
        ("short_fragment", "neutral_data", False),
        ("short_fragment", "authored_text", False),
        ("short_fragment", "uncertain", False),
        ("short_fragment", [], False),
        ("short_fragment", {}, False),
    ],
)
def test_require_affirmative_review_enforces_exact_role_per_review_kind(
    review_kind: str,
    role: object,
    accepted: bool,
) -> None:
    literals = (_sample_literal(review_kind),)
    raw = json.dumps({"decisions": [{"id": 0, "role": role}]})
    if accepted:
        require_affirmative_review(raw, literals)
    else:
        with pytest.raises(StructuredOutputValidationError) as exc:
            require_affirmative_review(raw, literals)
        assert exc.value.reason == "contextual_language_review_not_confirmed"


def test_require_affirmative_review_enforces_mixed_review_kinds() -> None:
    literals = (_sample_literal("grounded_literal"), _sample_literal("short_fragment"))
    valid = json.dumps(
        {
            "decisions": [
                {"id": 0, "role": "neutral_data"},
                {"id": 1, "role": "expected_language"},
            ]
        }
    )
    require_affirmative_review(valid, literals)

    swapped = json.dumps(
        {
            "decisions": [
                {"id": 0, "role": "expected_language"},
                {"id": 1, "role": "neutral_data"},
            ]
        }
    )
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_affirmative_review(swapped, literals)
    assert exc.value.reason == "contextual_language_review_not_confirmed"


@pytest.mark.parametrize(
    ("role", "accepted"),
    [
        ("expected_language", True),
        ("neutral_data", True),
        ("authored_text", False),
        ("uncertain", False),
    ],
)
def test_require_affirmative_review_allows_neutral_data_for_source_grounded_short_fragment(
    role: str,
    accepted: bool,
) -> None:
    literal = DisputedLiteral(
        field="text",
        expected="en",
        text="Please share the files (Figma).",
        fragment="Figma",
        sources=("Client uses Figma for mockups.",),
        evidence_text="Please share the files (Figma).",
        span_start=24,
        span_end=29,
        raw_span_start=24,
        raw_span_end=29,
        source_spans=(LiteralSourceSpan(source_index=0, raw_start=12, raw_end=17),),
        review_kind="short_fragment",
    )
    raw = json.dumps({"decisions": [{"id": 0, "role": role}]})
    if accepted:
        require_affirmative_review(raw, (literal,))
    else:
        with pytest.raises(StructuredOutputValidationError) as exc:
            require_affirmative_review(raw, (literal,))
        assert exc.value.reason == "contextual_language_review_not_confirmed"

