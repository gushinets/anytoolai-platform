"""Neutral data is distinct from authored language at every validation span."""

import pytest
from anytoolai_platform_actions.structured_llm.cross_validation._language import (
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
