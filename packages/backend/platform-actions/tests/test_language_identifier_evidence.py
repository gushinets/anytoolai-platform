"""Neutral data is distinct from authored language at every validation span."""

import pytest
from anytoolai_platform_actions.structured_llm.cross_validation._language import (
    _without_declared_names,
    require_language,
    source_language,
)
from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError


@pytest.mark.parametrize("identifier", [
    "UX/UI", "UI/UX", "PDF/PPTX", "PDF/DOCX", "API/SDK", "HTML/CSS", "HTML/CSS/JS",
    "PDF / PPTX", "https://paypal.me/Anna", "https://paypal.me/studiodesign",
    "React/Node.js", "frontend/src/index.ts", "report.pdf",
    "https://example.com/invoice?number=42&currency=EUR", "billing@example.com",
])
@pytest.mark.parametrize("separator", [": ", "; ", "\n", " — ", ", "])
def test_structured_identifier_is_neutral_in_every_output_span(identifier, separator):
    source = f"Please include the requested identifier {identifier} in the message."
    result = f"Please confirm the requested details before we start{separator}{identifier}."
    require_language(result, "en", field="text", sources=(source,))


@pytest.mark.parametrize("identifier", ["UX/UI", "PDF/PPTX", "https://paypal.me/Anna"])
def test_identifier_only_output_does_not_prove_language(identifier):
    with pytest.raises(StructuredOutputValidationError):
        require_language(identifier, "en", field="text", sources=(identifier,))


@pytest.mark.parametrize("foreign", [
    "Muchas Gracias", "MUCHAS GRACIAS", "MUCHAS/GRACIAS", "POR/FAVOR",
    "Merci/Beaucoup", "Bitte Bestätigen",
])
@pytest.mark.parametrize("identifier", ["UX/UI", "https://paypal.me/Anna"])
def test_neutral_projection_does_not_hide_grounded_foreign_prose(foreign, identifier):
    source = f"Client wrote: {foreign}. Please include {identifier}."
    for result in (
        f"Please confirm the details: {identifier}; {foreign}.",
        f"Please confirm the details: {foreign}; {identifier}.",
        f"Please confirm the details: {identifier}.\n{foreign}.",
    ):
        with pytest.raises(StructuredOutputValidationError):
            require_language(result, "en", field="text", sources=(source,))


@pytest.mark.parametrize("source", [
    "UX/UI", "PDF/PPTX", "https://paypal.me/Anna",
    "Client: UX/UI. Amount: 100 EUR.",
    "Client: https://paypal.me/Anna. Amount: 100 EUR.",
])
def test_identifier_only_source_is_not_an_inferred_language(source):
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        source_language(source, field="notes")
    assert "language_source_unresolved:notes" in exc.value.reason


@pytest.mark.parametrize("labelled", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("separator", [". ", "; ", "\n"])
def test_conflicting_primary_passages_cannot_vote_by_length(labelled, reverse, separator):
    english = "Please request the deposit before starting the work"
    spanish = "Necesito un anticipo para empezar el proyecto"
    passages = (spanish, english) if reverse else (english, spanish)
    source = ("Client: " if labelled else "") + separator.join(passages)
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(source, field="notes")
    assert source_language(source, field="notes", explicit="en") == "en"
    assert source_language(source, field="notes", explicit="es") == "es"


@pytest.mark.parametrize("labelled", [False, True])
def test_same_language_continuation_and_short_fragment_do_not_conflict(labelled):
    source = ("Client: " if labelled else "") + (
        "Please request the deposit before starting the work. "
        "The balance is due when the project is complete. Thank you."
    )
    assert source_language(source, field="notes") == "en"


@pytest.mark.parametrize(("source", "expected"), [
    ("Request deposit", None),
    ("Crea un sitio web", None),
    ("Предоплата за презентацию", None),
    ("Solicite el anticipo", None),
    ("Please request the deposit before starting the work", "en"),
    ("Necesito un anticipo para empezar el proyecto", "es"),
    ("Пожалуйста, запросите предоплату перед началом работы над проектом", "ru"),
])
@pytest.mark.parametrize("noise", [
    "asdf qwerty zxcv asdf",
    "ФЫВА ЙЦУК ФЫВАПРОЛДЖ ЙЦУКЕНГШЩЗ",
    "USD 100 EUR 200 rub 300 qwertyuiop",
])
@pytest.mark.parametrize("prefix", ["", "Client: ", "Client name: Elena. Notes: "])
@pytest.mark.parametrize("position", ["before", "after", "middle"])
def test_positive_neutral_padding_cannot_supply_or_change_language(
    source, expected, noise, prefix, position,
):
    words = source.split(" ", 1)
    padded = {
        "before": f"{noise} {source}",
        "after": f"{source} {noise}",
        "middle": f"{words[0]} {noise} {words[1]}",
    }[position]
    text = prefix + padded
    if expected is None:
        with pytest.raises(LanguageSourceUnresolvedError):
            source_language(text, field="notes")
    else:
        assert source_language(text, field="notes") == expected


@pytest.mark.parametrize("noise", [
    "asdf qwerty zxcv", "ФЫВА ЙЦУК ФЫВАПРОЛДЖ", "100 USD 20 Eur",
])
@pytest.mark.parametrize("prefix", [
    "", "Client: ", "Client name: Elena. ", "Client name: Elena. Notes: ",
])
def test_positive_neutral_only_source_still_permits_fallback(noise, prefix):
    if prefix.endswith("Notes: "):
        # An unconfirmed label does not prove absence of authored evidence.
        with pytest.raises(LanguageSourceUnresolvedError):
            source_language(prefix + noise, field="notes")
    else:
        assert source_language(prefix + noise, field="notes") is None


@pytest.mark.parametrize("labels", [
    ("Client: ", "Notes: "),
    ("Client name: Elena. Notes: ", "Message: "),
    ("Client name: Elena. Some unknown label: ", "Other label: "),
    ("Client: ", "Message: "),
])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("separator", [". ", "; ", "\n"])
def test_labelled_authored_values_participate_in_conflict_check(labels, reverse, separator):
    passages = (
        "Please request the deposit before starting the work",
        "Necesito un anticipo para empezar el proyecto",
    )
    if reverse:
        passages = passages[::-1]
    source = labels[0] + passages[0] + separator + labels[1] + passages[1]
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(source, field="notes")
    assert source_language(source, field="notes", explicit="en") == "en"


def test_unconfirmed_typed_text_cannot_hide_a_conflict_or_supply_a_target():
    english = "Please request the deposit before starting the work."
    spanish = "Necesito un anticipo para empezar el proyecto"
    source = f"Client: {english} Due date: {spanish}."
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(source, field="notes", context_fields={"due_date": "Friday"})
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(
            f"Due date: {spanish}.", field="notes", context_fields={"due_date": "Friday"},
        )
    # Only an exact duplicate of structured data may remove independently identified text.
    assert source_language(source, field="notes", context_fields={"due_date": spanish}) == "en"


@pytest.mark.parametrize("header", ["Notes", "Notes for the client", "Description of the project"])
@pytest.mark.parametrize("anchor", ["", "Amount: 100 EUR. ", "Client name: Elena. "])
def test_possible_record_header_cannot_pad_short_authored_value(header, anchor):
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(
            f"{anchor}{header}: Crea un sitio web nuevo", field="notes",
            context_fields={"amount": "100 EUR"},
        )


@pytest.mark.parametrize("suffix", [
    "UX/UI", "100 EUR", "user flows", "WordPress", "https://paypal.me/Anna",
])
@pytest.mark.parametrize("anchor", ["", "Amount: 100 EUR. ", "Due date: Monday of next week. "])
def test_substantive_unanchored_prose_before_colon_remains_language_evidence(suffix, anchor):
    assert source_language(
        f"{anchor}Please review the site before development: {suffix}.", field="notes",
        context_fields={"amount": "100 EUR", "due_date": "Friday"},
    ) == "en"


@pytest.mark.parametrize("source", [
    "Request deposit asdf asdf asdf asdf",
    "Crea un sitio web asdf qwerty zxcv asdf",
    "Предоплата за презентацию asdf asdf asdf asdf",
    "Solicite el anticipo qwerty qwerty qwerty qwerty",
])
def test_exact_noise_padded_review_sources_require_explicit_selection(source):
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(source, field="notes")


@pytest.mark.parametrize(("source", "expected"), [
    ("Please request the agreed advance before work starts: 15000 RUB.", "en"),
    ("Necesito un anticipo para empezar el proyecto: 15000 RUB.", "es"),
    ("Пожалуйста, запросите предоплату перед началом работы над проектом: 15000 RUB.", "ru"),
    ("Please review the site before development: UX/UI.", "en"),
    ("I build websites. I work with small businesses.", "en"),
    ("Please request the agreed advance before work starts: 15000 RUB. "
     "El saldo se paga al entregar los archivos editables.", "unresolved"),
    ("Name: Elena.", "unresolved"),
    ("Request deposit.", "unresolved"),
    ("asdf 15000 RUB.", None),
])
@pytest.mark.parametrize(("metadata", "fields"), [
    ("Client name: Elena", {}),
    ("Signature: José García", {}),
    ("Signed: 张伟", {}),
    ("Amount: 15000 RUB", {"amount": "15000 RUB"}),
    ("Due date: Monday of next week", {"due_date": "Monday of next week"}),
])
@pytest.mark.parametrize("separator", [". ", "; ", ", ", "\n"])
@pytest.mark.parametrize("before", [False, True])
def test_confirmed_neutral_metadata_is_invariant(
    source, expected, metadata, fields, separator, before,
):
    items = (metadata, source) if before else (source, metadata)
    combined = separator.join(item.rstrip(".") for item in items) + "."
    if expected == "unresolved":
        with pytest.raises(LanguageSourceUnresolvedError):
            source_language(source, field="notes", context_fields=fields)
        with pytest.raises(LanguageSourceUnresolvedError):
            source_language(combined, field="notes", context_fields=fields)
    else:
        assert source_language(source, field="notes", context_fields=fields) == expected
        assert source_language(combined, field="notes", context_fields=fields) == expected


@pytest.mark.parametrize("label", [
    "Name:", "Client name:", "Signature:", "Signed:", "Project name:",
])
@pytest.mark.parametrize(("title", "language"), [
    ("Diseño de una presentación corporativa para una conferencia", "es"),
    ("Разработка корпоративной презентации для большой международной конференции", "ru"),
    ("Please review the requirements for our new website", "en"),
])
def test_substantive_values_cannot_become_identity_or_neutral_data(label, title, language):
    assert source_language(title, field="notes") == language
    assert source_language(f"{label} {title}.", field="notes") == language


@pytest.mark.parametrize("label", ["Name:", "Client name:", "Signature:", "Signed:"])
@pytest.mark.parametrize("position", ["clause", "greeting"])
def test_substantive_text_in_identity_fields_cannot_mask_foreign_output(label, position):
    title = "Diseño de una presentación corporativa para una conferencia"
    opening = title + "." if position == "clause" else "Hello " + title + ","
    output = opening + "\n\nPlease confirm the agreed payment details before starting the work."
    with pytest.raises(StructuredOutputValidationError):
        require_language(output, "en", field="text", sources=(f"{label} {title}",))


@pytest.mark.parametrize("source", [
    "Name: François.",
    "Client name: José.García.",
    "Client name: François: Please review the site.",
    "Signature: 请确认付款币种",
    "请确认付款币种, please confirm the details.",
    "Regards,\n请确认付款币种",
])
def test_ambiguous_or_partial_identity_cannot_supply_output_exemption(source):
    for value in ("François", "José", "请确认付款币种"):
        output = f"Hello {value},\n\nPlease confirm the details."
        assert _without_declared_names(output, (source,), "en") == output


@pytest.mark.parametrize("label", ["Client: ", "Notes: ", "Client name: Elena. Notes: ", ""])
@pytest.mark.parametrize("separator", [", ", ", Message: ", ": ", "; ", ". "])
@pytest.mark.parametrize("reverse", [False, True])
def test_independently_identified_clauses_cannot_hide_behind_nested_labels(
    label, separator, reverse,
):
    parts = [
        "Please request the deposit before starting the work",
        "Necesito un anticipo para empezar el proyecto",
    ]
    if reverse:
        parts.reverse()
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(label + separator.join(parts), field="notes")


@pytest.mark.parametrize("name", ["Jose\u0301 Garci\u0301a", "राम कुमार", "محمد عَلِيّ"])
@pytest.mark.parametrize("role", ["Client name:", "Signature:"])
def test_confirmed_identity_shape_preserves_unicode_combining_marks(name, role):
    source = f"{role} {name}."
    assert source_language(source, field="notes") is None
    output = f"Hello {name},\n\nPlease confirm the payment currency."
    require_language(output, "en", field="text", sources=(source,))
    assert name not in _without_declared_names(output, (source,), "en")
    assert _without_declared_names(output, (f"Name: {name}.",), "en") == output


@pytest.mark.parametrize(("declared", "rendered"), [
    ("Jose", "Jose\u0301"),
    ("García", "Jose\u0301-García"),
    ("محمد علي", "محمد عَلِيّ"),
])
def test_combining_marks_do_not_permit_partial_identity_match(declared, rendered):
    output = f"Hello {rendered},\n\nPlease confirm the payment currency."
    assert _without_declared_names(output, (f"Client name: {declared}.",), "en") == output
