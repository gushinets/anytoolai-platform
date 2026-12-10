"""Unit tests for CSS Syntax Level 3 tokenization, fail-closed extraction, and greeting checks."""

from __future__ import annotations

from html.parser import HTMLParser

import pytest
from anytoolai_platform_actions.structured_llm.cross_validation._css import (
    style_attribute_language_parts,
    stylesheet_language_parts,
)
from anytoolai_platform_actions.structured_llm.cross_validation._language import (
    _ADDRESS_GREETINGS,
    require_language,
)
from anytoolai_platform_actions.structured_llm.cross_validation._markup import (
    _HtmlLanguageExtractor,
    _is_markup_metadata,
    _language_views,
)
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError


@pytest.mark.parametrize(
    "style",
    [
        "color: red;",
        "color: #112233;",
        "color: rgb(0, 0, 0);",
        "color: rgb(0 0 0 / 50%);",
        "color: rgba(0, 0, 0, 0.85); background-color: hsl(210deg, 50%, 98%);",
        "font-family: Arial, sans-serif;",
        "font-family: 'Times New Roman';",
        "font-family: 'Times New Roman', \"Segoe UI\", Arial, sans-serif;",
        "font: italic 600 14px/1.5 'Times New Roman', serif;",
        "margin:0 auto; padding:12px 24px;",
        "margin: 0 0 10px;",
        "width: calc(100% - 24px); max-width: min(600px, 90vw);",
        "background: linear-gradient(135deg, #fff 0%, #eee 100%);",
        'background-image: url("https://example.com/bg.png");',
        "background-image: url(https://example.com/bg.png);",
        "grid-template-columns: repeat(2, minmax(0, 1fr));",
        "display: flex !important; -webkit-text-size-adjust: 100%;",
        "color: var(--brand-color, #111827); font-family: var(--font-body, 'Times New Roman');",
        "--accent: #112233; --gap: 12px; --bg: rgb(0, 0, 0);",
        "transition: opacity 0.2s ease-in-out;",
        "list-style-type: disc; list-style: none;",
        'content: "";',
        "content: none;",
        "   ",
    ],
)
def test_structural_inline_css_yields_no_authored_parts(style: str) -> None:
    assert style_attribute_language_parts(style, is_markup_metadata=_is_markup_metadata) == ()


@pytest.mark.parametrize(
    ("style", "expected_substring"),
    [
        ("content: 'Please confirm the payment';", "Please confirm the payment"),
        ('content: "Por favor confirme el pago.";', "Por favor confirme el pago."),
        (r'content: "\50 lease confirm the payment";', "Please confirm the payment"),
        ('content: "Please confirm\\\n the payment";', "Please confirm the payment"),
        (
            'content: url("https://example.com/icon.png") / "Please confirm the payment";',
            "Please confirm the payment",
        ),
        (
            'content: attr(data-note, "Please confirm the payment");',
            "Please confirm the payment",
        ),
        (
            "font-family: 'Times New Roman'; content: 'Please confirm the payment';",
            "Please confirm the payment",
        ),
        ("font-family: 'Please confirm the payment';", "Please confirm the payment"),
        ("font-family: Please confirm the payment;", "Please confirm the payment"),
        (
            "font-family: var(--font-body, 'Please confirm the payment');",
            "Please confirm the payment",
        ),
        ('list-style-type: "Por favor confirme el pago";', "Por favor confirme el pago"),
        (r"list-style-type: Por\ favor\ confirme\ el\ pago;", "Por favor confirme el pago"),
        ('quotes: "Por favor" "pago";', "Por favor"),
        ('--note: "Please confirm the payment";', "Please confirm the payment"),
        ("--note: Please confirm the payment;", "Please confirm the payment"),
        ('unknown-prop: "Please confirm the payment";', "Please confirm the payment"),
        ("unknown-prop: Please confirm the payment;", "Please confirm the payment"),
        ("color: Please confirm the payment;", "Please confirm the payment"),
        ("color: #PleaseConfirm;", "PleaseConfirm"),
        ('color: var(--x, "Please confirm the payment");', "Please confirm the payment"),
        ("color: var(--x, Please confirm the payment);", "Please confirm the payment"),
        ('grid-template-areas: "Por favor confirme el pago";', "Por favor confirme el pago"),
        ('background-image: url("Please confirm the payment");', "Please confirm the payment"),
        ("/* Please confirm the payment */ color: red;", "Please confirm the payment"),
        ("color: red; /* Please confirm the payment", "Please confirm the payment"),
        ("color: red; Please confirm the payment.", "Please confirm the payment."),
        ("Please confirm the payment: 100 EUR", "Please confirm the payment: 100 EUR"),
        ("note: Please confirm the payment.", "Please confirm the payment."),
        ("color: Пожалуйста подтвердите оплату;", "Пожалуйста подтвердите оплату"),
        ("font-family: 'Times New Roman", "Times New Roman"),
        (
            r'content: "\50 lease confirm the payment"; font-family: "unclosed',
            "Please confirm the payment",
        ),
    ],
)
def test_authored_or_malformed_inline_css_is_retained(style: str, expected_substring: str) -> None:
    parts = style_attribute_language_parts(style, is_markup_metadata=_is_markup_metadata)
    assert any(expected_substring in part for part in parts), parts


@pytest.mark.parametrize(
    "stylesheet",
    [
        (
            "p { font-family: 'Times New Roman', Arial, sans-serif; "
            "margin: 0 auto; padding: 12px 24px; color: rgb(0, 0, 0); }"
        ),
        "@media (max-width: 600px) { .card { padding: 12px 24px; color: rgb(0, 0, 0); } }",
        "@supports (display: grid) { .box { display: grid; gap: 12px; } }",
        (
            "@font-face { font-family: 'Times New Roman'; "
            "src: local('Times New Roman'), url('https://example.com/t.woff2') format('woff2'); "
            "unicode-range: U+0025-00FF, U+4??; }"
        ),
        "@keyframes fade { from { opacity: 0; } 50% { opacity: 0.5; } to { opacity: 1; } }",
        '@charset "UTF-8"; @import "https://example.com/base.css" screen;',
        'p[lang="en"], a[href="https://example.com"] { color: red; }',
        'p:lang("en") { color: red; }',
        '@property --accent { syntax: "<color>"; inherits: false; initial-value: #112233; }',
    ],
)
def test_structural_stylesheet_yields_no_authored_parts(stylesheet: str) -> None:
    assert stylesheet_language_parts(stylesheet, is_markup_metadata=_is_markup_metadata) == ()


@pytest.mark.parametrize(
    ("stylesheet", "expected_substring"),
    [
        ('p::after { content: "Please confirm the payment"; }', "Please confirm the payment"),
        (
            '@media (max-width: 600px) { p::after { content: "Please confirm the payment"; } }',
            "Please confirm the payment",
        ),
        (r'p::after { content: "\50 lease confirm the payment"; }', "Please confirm the payment"),
        (
            r"@counter-style note { system: cyclic; symbols: x; "
            r"suffix: Por\ favor\ confirme\ el\ pago; }",
            "Por favor confirme el pago",
        ),
        (
            '@counter-style note { system: cyclic; symbols: x; '
            'suffix: "Por favor confirme el pago"; }',
            "Por favor confirme el pago",
        ),
        (
            r"@counter-style note { system: cyclic; symbols: Por\ favor\ confirme\ el\ pago; }",
            "Por favor confirme el pago",
        ),
        ("p { --note: Please confirm the payment; }", "Please confirm the payment"),
        ("p { note: Please confirm the payment; }", "Please confirm the payment"),
        (r"Por\ favor\ confirme\ el\ pago { color: red; }", "Por favor confirme el pago"),
        (r".Por\ favor\ confirme\ el\ pago { color: red; }", "Por favor confirme el pago"),
        (
            "@supports (note: Please confirm the payment) { p { color: red; } }",
            "Please confirm the payment",
        ),
        ("/* Please confirm the payment */ p { color: red; }", "Please confirm the payment"),
        ('p[title="Please confirm the payment"] { color: red; }', "Please confirm the payment"),
        ('p:lang("Please confirm the payment") { color: red; }', "Please confirm the payment"),
        ("Please confirm the payment.", "Please confirm the payment."),
        ("@unknown { Please confirm the payment. }", "Please confirm the payment."),
    ],
)
def test_authored_or_malformed_stylesheet_is_retained(
    stylesheet: str, expected_substring: str
) -> None:
    parts = stylesheet_language_parts(stylesheet, is_markup_metadata=_is_markup_metadata)
    assert any(expected_substring in part for part in parts), parts


def test_html_style_element_decodes_entities_and_handles_unclosed_style(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encoded = (
        "<style>/* &#80;&#108;&#101;&#97;&#115;&#101; confirm the payment */</style>"
        "<p>Пожалуйста подтвердите условия оплаты.</p>"
    )
    views = _language_views(encoded, "html")
    assert any("Please confirm the payment" in view for view in views)

    unclosed = (
        "<p>Пожалуйста подтвердите условия оплаты.</p>"
        "<style>/* Please confirm the payment */"
    )
    views = _language_views(unclosed, "html")
    assert any("Please confirm the payment" in view for view in views)

    # Simulate Python <= 3.12.11 HTMLParser.close() leaving unclosed cdata_elem
    # data unconsumed in `rawdata` (as observed on Windows CI).
    def _legacy_close(self: HTMLParser) -> None:
        if not self.cdata_elem:
            self.goahead(1)

    monkeypatch.setattr(HTMLParser, "close", _legacy_close)
    extractor = _HtmlLanguageExtractor()
    extractor.feed(unclosed)
    extractor.close()
    assert any("Please confirm the payment" in part for part in extractor.extra_parts)


@pytest.mark.parametrize(
    ("greeting_lang", "greeting"),
    [(lang, word) for lang, words in _ADDRESS_GREETINGS.items() for word in sorted(words)],
)
def test_standalone_foreign_greetings_are_rejected_and_native_greetings_pass(
    greeting_lang: str, greeting: str
) -> None:
    bodies = {
        "en": "I build accessible landing pages and will share the agreed layout soon.",
        "ru": "Я разрабатываю доступные лендинги и скоро пришлю согласованный макет.",
        "es": "Diseño páginas de presentación claras y enviaré la propuesta acordada pronto.",
        "fr": "Je conçois des pages claires et j'enverrai la proposition convenue bientôt.",
        "de": "Ich erstelle klare Landingpages und sende den vereinbarten Entwurf bald.",
        "it": "Realizzo pagine chiare e invierò presto la proposta concordata per il progetto.",
        "pt": "Crio páginas claras e enviarei em breve a proposta acordada para o projeto.",
    }
    title_greeting = greeting.capitalize()
    # Native greeting passes in both colon-paragraph and period-sentence forms.
    for valid in (
        f"{title_greeting}:\n\n{bodies[greeting_lang]}",
        f"{title_greeting}. {bodies[greeting_lang]}",
    ):
        require_language(valid, greeting_lang, field="text")

    # Every other UI language rejects the foreign standalone greeting.
    for other_lang, body in bodies.items():
        if other_lang == greeting_lang:
            continue
        for invalid in (f"{title_greeting}:\n\n{body}", f"{title_greeting}. {body}"):
            with pytest.raises(StructuredOutputValidationError) as exc:
                require_language(invalid, other_lang, field="text")
            assert exc.value.reason.startswith(f"language_mismatch:text:expected_{other_lang}")


def test_cross_language_native_greeting_homonyms_remain_allowed() -> None:
    require_language(
        "Hallo.\n\nIk kan uw website bouwen en het ontwerp volgens afspraak opleveren.",
        "nl",
        field="text",
    )
    require_language(
        "Hola.\n\nPuc dissenyar la pàgina del vostre negoci i lliurar la proposta aviat.",
        "ca",
        field="text",
    )
