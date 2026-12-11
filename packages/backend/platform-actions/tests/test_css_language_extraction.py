"""Unit tests for CSS Syntax Level 3 tokenization, fail-closed extraction, and greeting checks."""

from __future__ import annotations

import json
from functools import partial
from html.parser import HTMLParser

import pytest
from anytoolai_platform_actions.structured_llm.contextual_review import ContextualReviewRequired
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
    prepare_paragraphs_and_lists,
)
from anytoolai_platform_core.structured_output.errors import (
    StructuredOutputSchemaMismatchError,
    StructuredOutputValidationError,
)
from anytoolai_platform_core.structured_output.validator import validate_structured_output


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
        'grid-template-areas: "header header" "aside main";',
        'grid-template-areas: "header..main" "header..main";',
        "grid-template-columns: [main-start] repeat(2, minmax(0, 1fr)) [main-end];",
        "grid-column: main-start / main-end; grid-row-end: span 2 article;",
        "grid-column: var(--first, main-start) / var(--last, span 2); grid-row: calc(2);",
        "grid-area: 1 / article / -1 / span footer; grid-column-start: auto;",
        'grid-template: [top] "header header" auto "aside main" minmax(0, 1fr) / auto 1fr;',
        'grid: "header header" auto "aside main" 1fr / auto 1fr;',
        r'font-feature-settings: "\6c iga" 1, "kern" ON, "ss01";',
        'font-variation-settings: "wght" 700, "slnt" -0.5; font-language-override: "SRB";',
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
        ('grid-template-areas: "header aside" "header";', "header aside"),
        ('grid-template-areas: "header header" "header main";', "header main"),
        ('grid-template: "Por favor confirme el pago" 1fr / 1fr;', "Por favor confirme el pago"),
        ('grid: "header" 1fr / "Please confirm";', "Please confirm"),
        ('grid-column: main-start / Please confirm;', "Please confirm"),
        ('grid-area: 1 / 2 / 3 / 4 / unexpected;', "unexpected"),
        ('font-feature-settings: "Please confirm" 1;', "Please confirm"),
        ('font-feature-settings: "liga" -1;', "liga"),
        ('font-feature-settings: "liga" on,;', "liga"),
        ('font-variation-settings: "wght" on;', "wght"),
        ('font-language-override: "SRB", "ENG";', "SRB"),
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
        (
            "@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } } "
            "p { animation: fadeIn 1s ease-in-out; }"
        ),
        (
            "@-webkit-keyframes slideUp { from { opacity: 0; } to { opacity: 1; } } "
            "p { -webkit-animation: slideUp 0.5s linear; animation-name: slideUp; }"
        ),
        (
            "@font-face { font-family: BrandSans; "
            "src: url('https://example.com/brand.woff2') format('woff2'); } "
            "p { font-family: BrandSans, sans-serif; }"
        ),
        (
            '@font-face { font-family: "BrandSans"; '
            'src: local("BrandSans"), url("https://example.com/b.woff2"); } '
            "p { font: 600 14px/1.5 BrandSans, serif; }"
        ),
        (
            '@font-face { font-family: "Brand Sans"; '
            'src: url("https://example.com/font.woff2"); } '
            'p { font-family: "Brand Sans", sans-serif; }'
        ),
        (
            "@font-face { font-family: Brand Sans; "
            'src: url("https://example.com/font.woff2") format("woff2"); } '
            "p { font-family: Brand Sans, sans-serif; }"
        ),
        (
            '@font-face { font-family: "Brand Sans"; '
            'src: local("Brand Sans"), local(Brand Sans), url("https://example.com/font.woff2"); } '
            'p { font: 600 14px/1.5 Brand Sans, serif; '
            'font-family: var(--brand-font, "Brand Sans", sans-serif); }'
        ),
        (
            '@font-face { font-family: "Source Serif Custom 4"; '
            'src: url("https://example.com/s4.woff2"); } '
            'p { font-family: "Source Serif Custom 4", serif; }'
        ),
        (
            ".shell { container-name: sidebar; container-type: inline-size; } "
            "@container sidebar (min-width: 400px) { p { color: red; } }"
        ),
        (
            ".shell { container: card / inline-size; } "
            "@container card (min-width: 24rem) { p { margin: 0; } }"
        ),
        "@layer reset, base.typography; @layer base { p { color: red; } }",
        (
            "ol { counter-reset: section 0; } "
            "li { counter-increment: section; counter-set: section 2; }"
        ),
        "@scope (.card) to (.footer) { p { color: red; } }",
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
        ("p { animation: Please confirm the payment; }", "Please confirm the payment"),
        ("p { animation: fadeIn 1s ease-in-out; }", "fadeIn 1s ease-in-out"),
        (
            "@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } } p { color: fadeIn; }",
            "fadeIn",
        ),
        ("@layer Please confirm the payment;", "Please confirm the payment"),
        ("@layer Please confirm the payment { p { color: red; } }", "Please confirm the payment"),
        (".shell { container-name: Please confirm the payment; }", "Please confirm the payment"),
        ("ol { counter-reset: Please confirm the payment; }", "Please confirm the payment"),
        ("li { counter-increment: Please confirm; }", "Please confirm"),
        ('@font-face { font-family: "Please confirm the payment"; }', "Please confirm the payment"),
        (
            '@font-face { font-family: "Please confirm the payment"; '
            'src: local("Please confirm the payment"); }',
            "Please confirm the payment",
        ),
        (
            '@font-face { font-family: "Please confirm the payment."; '
            'src: url("https://example.com/f.woff2"); }',
            "Please confirm the payment.",
        ),
        (
            '@font-face { font-family: "Пожалуйста подтвердите"; '
            'src: url("https://example.com/f.woff2"); }',
            "Пожалуйста подтвердите",
        ),
        ('p { font-family: "Brand Sans", sans-serif; }', "Brand Sans"),
        ("p { font-family: Brand Sans, sans-serif; }", "Brand Sans"),
        (
            '@font-face { font-family: "Brand Sans"; src: url("https://example.com/f.woff2"); } '
            'p { color: "Brand Sans"; }',
            "Brand Sans",
        ),
        ("@unknown Please confirm the payment { color: red; }", "Please confirm the payment"),
        ("p { animation: Please confirm 1s; }", "Please confirm 1s"),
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


def test_html_cross_block_css_declared_symbols_are_shared_with_inline_style() -> None:
    shared = (
        "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }</style>"
        '<p style="animation: fadeIn 1s ease-in-out;">'
        "Пожалуйста подтвердите согласованные условия оплаты.</p>"
    )
    views = _language_views(shared, "html")
    assert all("fadeIn" not in view for view in views), views
    for view in views:
        require_language(view, "ru", field="text")

    undeclared = (
        '<p style="animation: fadeIn 1s ease-in-out;">'
        "Пожалуйста подтвердите согласованные условия оплаты.</p>"
    )
    undeclared_views = _language_views(undeclared, "html")
    assert any("fadeIn 1s ease-in-out" in view for view in undeclared_views), undeclared_views

    wrong_role = (
        "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }</style>"
        '<p style="color: fadeIn;">Пожалуйста подтвердите согласованные условия оплаты.</p>'
    )
    wrong_role_views = _language_views(wrong_role, "html")
    assert any("fadeIn" in view for view in wrong_role_views), wrong_role_views

    shared_font = (
        '<style>@font-face { font-family: "Brand Sans"; '
        'src: url("https://example.com/font.woff2"); }</style>'
        "<p style=\"font-family: 'Brand Sans', sans-serif;\">"
        "Пожалуйста подтвердите согласованные условия оплаты.</p>"
    )
    font_views = _language_views(shared_font, "html")
    assert all("Brand Sans" not in view for view in font_views), font_views
    for view in font_views:
        require_language(view, "ru", field="text")

    undeclared_font = (
        "<p style=\"font-family: 'Brand Sans', sans-serif;\">"
        "Пожалуйста подтвердите согласованные условия оплаты.</p>"
    )
    undeclared_font_views = _language_views(undeclared_font, "html")
    assert any("Brand Sans" in view for view in undeclared_font_views), undeclared_font_views


def test_custom_grid_placement_and_counter_only_exclude_corresponding_css_roles() -> None:
    body = "Пожалуйста подтвердите согласованные условия оплаты."
    html = (
        "<style>@media print { .total { grid-area: total; } }</style>"
        '<div style=\'grid-template-areas: "total total" "aside main"; counter-reset: item;\'>'
        f'<p style=\'content: counter(item, decimal) ". " !important;\'>{body}</p></div>'
    )
    views = _language_views(html, "html")
    assert all("total" not in view and "item" not in view and "important" not in view
               for view in views)
    for view in views:
        require_language(view, "ru", field="text")
    html = html.replace('". "', r'"\50 lease confirm the payment"')
    assert any("Please confirm the payment" in view for view in _language_views(html, "html"))


@pytest.mark.parametrize(("name", "value", "metadata"), [
    ("aria-live", "polite", True), ("aria-hidden", "true", True),
    ("spellcheck", "FALSE", True), ("align", "center", True),
    ("aria-pressed", "mixed", True), ("disabled", "disabled", True),
    ("aria-label", "polite", False), ("title", "center", False),
    ("aria-live", "center", False), ("aria-hidden", "Please confirm", False),
    ("disabled", "Please confirm", False), ("aria-description", "true", False),
])
def test_html_attributes_and_css_selectors_share_value_roles(name, value, metadata) -> None:
    html = f'<p {name}="{value}">Текст</p>'
    style = f'[{name}="{value}"] {{ color: red; }}'
    assert (value not in " ".join(_language_views(html, "html"))) == metadata
    parts = stylesheet_language_parts(style, is_markup_metadata=_is_markup_metadata)
    assert (value not in " ".join(parts)) == metadata


@pytest.mark.parametrize(("value", "authored"), [
    ("BuTToN switch doc-pageheader graphics-symbol", ""),
    ("Por favor confirme el pago", "Por favor confirme el pago"),
    ("note Por favor confirme el pago status", "Por favor confirme el pago"),
    ("command widget doc-unknown", "command widget doc-unknown"),
    ("nota кнопку", "nota кнопку"),
    ("note\u00a0status", "note\u00a0status"),
])
def test_role_tokens_in_html_and_css_keep_only_authored_text(value, authored):
    body = "Текст"
    html = f'<span role="{value}">{body}</span>'
    assert set(_language_views(html, "html")) == {body, (body + "\n" + authored).strip()}
    style = f'[role="{value}"] {{ color: red; }}'
    assert stylesheet_language_parts(style, is_markup_metadata=_is_markup_metadata) == (
        (authored,) if authored else ()
    )


@pytest.mark.parametrize("word", ["Hoi", "Hej", "Merhaba", "Danke", "merci"])
@pytest.mark.parametrize(
    "template",
    [
        "{word}:\n\n{body}",
        "{word}. {body}",
        "{word}, {body}",
        "{body}; {word}.",
        "{body}, {word}.",
        "{body} — {word}.",
        "{body} ({word}).",
        "{prefix}, {word}, {suffix}",
        '{body}; "{word}".',
    ],
)
def test_unconfirmed_short_foreign_clauses_route_to_short_fragment_review(
    word: str, template: str
) -> None:
    body = "Please confirm the payment currency before starting the project"
    prefix = "Please confirm the payment currency"
    suffix = "before Friday."
    text = template.format(word=word, body=body, prefix=prefix, suffix=suffix)
    with pytest.raises(ContextualReviewRequired) as exc:
        require_language(text, "en", field="text")
    assert exc.value.reason.startswith("language_mismatch:text:expected_en;")
    (literal,) = exc.value.literals
    assert literal.review_kind == "short_fragment"
    assert literal.fragment == word
    assert literal.sources == ()
    assert literal.source_spans == ()
    assert literal.text[literal.raw_span_start : literal.raw_span_end] == word
    assert literal.evidence_text[literal.span_start : literal.span_end] == word


def test_source_grounded_short_fragment_carries_source_provenance() -> None:
    source = "Client uses Figma for mockups."
    text = "Please share the files (Figma)."
    with pytest.raises(ContextualReviewRequired) as exc:
        require_language(text, "en", field="text", sources=(source,))
    (literal,) = exc.value.literals
    assert literal.review_kind == "short_fragment"
    assert literal.fragment == "Figma"
    assert literal.sources == (source,)
    assert len(literal.source_spans) == 1
    span = literal.source_spans[0]
    assert source[span.raw_start : span.raw_end] == "Figma"


def test_unconfirmed_short_fragment_alone_fails_closed_without_review() -> None:
    with pytest.raises(StructuredOutputValidationError) as exc:
        require_language("Hoi.", "en", field="text")
    assert not isinstance(exc.value, ContextualReviewRequired)
    assert exc.value.reason.startswith("language_mismatch:text:expected_en;")



def test_paragraph_list_delivery_preserves_literal_text_and_list_start() -> None:
    body = r"R&D owes 100 EUR for 2*3*4 by Friday at C:\work and uses literal &amp;."
    body += "\n\n3. Pay the deposit\n4. Confirm receipt"
    html = prepare_paragraphs_and_lists({"text": body}, text_format="html")["text"]
    assert html == (
        r"<p>R&amp;D owes 100 EUR for 2*3*4 by Friday at C:\work and uses literal &amp;amp;.</p>"
        '\n<ol start="3">\n<li>Pay the deposit</li>\n<li>Confirm receipt</li>\n</ol>'
    )
    markdown = prepare_paragraphs_and_lists({"text": body}, text_format="markdown")["text"]
    assert [view.split() for view in _language_views(markdown, "markdown")] == [
        view.split() for view in _language_views(html, "html")
    ]


@pytest.mark.parametrize(("body", "items"), [
    ("0) Zero\n3) Jump\n4) Next\n2) Back\n2) Repeat", [
        "<li>Zero</li>", '<li value="3">Jump</li>', "<li>Next</li>",
        '<li value="2">Back</li>', '<li value="2">Repeat</li>',
    ]),
    ("1. Deposit\n   - First\n     1. Fee\n     4. Tax\n   - Second\n2. Balance\n4. End", [
        "<li>Deposit", "<li>First", "<li>Fee</li>", '<li value="4">Tax</li>',
        "<li>Second</li>", "<li>Balance</li>", '<li value="4">End</li>',
    ]),
])
def test_clause_numbers_in_formatted_lists(body, items):
    output = {"text": body}
    html = prepare_paragraphs_and_lists(output, text_format="html")["text"]
    assert [line for line in html.splitlines() if line.startswith("<li")] == items
    assert prepare_paragraphs_and_lists(output, text_format="markdown") == output


def test_paragraph_list_delivery_rejects_truncated_nested_lists() -> None:
    body = "\n".join("  " * depth + "- payment" for depth in range(60))
    with pytest.raises(StructuredOutputValidationError):
        prepare_paragraphs_and_lists({"text": body}, text_format="html")


def test_html_delivery_validates_schema_limit_after_rendering() -> None:
    schema = {"type": "object", "properties": {"text": {"type": "string", "maxLength": 4000}}}
    # Each ampersand takes five characters in HTML; the paragraph tags add seven.
    body = "&" * 798 + "end"
    prepare = partial(prepare_paragraphs_and_lists, text_format="html")
    result = validate_structured_output(json.dumps({"text": body}), schema=schema,
                                        prepare_output=prepare)
    assert len(result.normalized_output["text"]) == schema["properties"]["text"]["maxLength"]
    with pytest.raises(StructuredOutputSchemaMismatchError):
        validate_structured_output(json.dumps({"text": body + "."}), schema=schema,
                                   prepare_output=prepare)
