"""Unit tests for CSS Syntax Level 3 tokenization and role-based language extraction."""

from __future__ import annotations

import pytest
from anytoolai_platform_actions.structured_llm.cross_validation._css import (
    style_attribute_language_parts,
    stylesheet_language_parts,
)
from anytoolai_platform_actions.structured_llm.cross_validation._markup import (
    _is_markup_metadata,
    _language_views,
)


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
        'grid-template-areas: "header header" "nav main";',
        "grid-template-columns: [main-start] repeat(2, minmax(0, 1fr)) [main-end];",
        'font-feature-settings: "liga" 1, "kern" 1; font-variation-settings: "wght" 700;',
        'font-language-override: "SRB";',
        "display: flex !important; -webkit-text-size-adjust: 100%;",
        "color: var(--brand-color, #111827); font-family: var(--font-body, 'Times New Roman');",
        'content: "";',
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
        ('list-style-type: "Por favor confirme el pago";', "Por favor confirme el pago"),
        ('quotes: "Por favor" "pago";', "Por favor"),
        ('--note: "Please confirm the payment";', "Please confirm the payment"),
        ('unknown-prop: "Please confirm the payment";', "Please confirm the payment"),
        ('color: var(--x, "Please confirm the payment");', "Please confirm the payment"),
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


def test_html_style_element_decodes_entities_and_handles_unclosed_style() -> None:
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
