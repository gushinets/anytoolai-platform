from __future__ import annotations

import json
import time
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from anytoolai_platform_actions.structured_llm.contextual_review import (
    ContextualReviewRequired,
    require_affirmative_review,
)
from anytoolai_platform_actions.structured_llm.cross_validation import (
    CompareAndClassifyCrossValidator,
    CompareAndClassifyInputValidator,
    ComposeReplyCrossValidator,
    DetectIssuesByTaxonomyCrossValidator,
    ExtractStructuredFieldsCrossValidator,
    ExtractStructuredFieldsInputValidator,
    GapRewritesCrossValidator,
    GenerateClarifyingQuestionsCrossValidator,
    ScoreMultidimensionalAxesCrossValidator,
    ScoreMultidimensionalAxesInputValidator,
    SynthesizeAngleCrossValidator,
    PersuasiveTextCrossValidator,
    PersuasiveTextInputValidator,
    ScoreMatchByRubricCrossValidator,
    ScoreMatchByRubricInputValidator,
    SynthesizeAngleCrossValidator,
)
from anytoolai_platform_actions.structured_llm.cross_validation._language import (
    _language_evidence,
    persuasive_language,
    require_language,
    source_language,
)
from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.actions.runner import ActionInputValidationError
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError


# TestPersuasiveTextCrossValidator (A06) and TestComposeReplyCrossValidator (A07) apply the
# identical ANY-502 plain_text-with-lists policy to their `text` field, so these cases are
# pinned once instead of duplicated byte-for-byte across both classes.
_PLAIN_TEXT_LIST_ACCEPT_CASES: list[tuple[dict, dict]] = [
    ({}, {"text": "1. First\n2. Second"}),
    ({}, {"text": "1) First\n2) Second"}),
    ({}, {"text": "- First\n- Second"}),
    ({}, {"text": "* First\n* Second"}),
    ({}, {"text": "+ First\n+ Second"}),
    ({}, {"text": "Intro paragraph.\n\nSecond paragraph."}),
    # Nested lists are allowed too (round-3 review) — the Linear-decided policy allows
    # "ordered/unordered list markers" without a flat/nesting-depth restriction.
    ({}, {"text": "- Parent\n  - Child"}),
]

_PLAIN_TEXT_LIST_REJECT_CASES: list[tuple[dict, dict]] = [
    # A blockquote is still disallowed markup for plain_text.
    ({}, {"text": "> quote"}),
    # A list item with disallowed nested markup must still fail — allowing list structure
    # doesn't allow markup inside a list item.
    ({}, {"text": "- **Important item**"}),
    # Empty list items ("-", "1)") carry no meaningful content, not a real list.
    ({}, {"text": "-\n-\n-"}),
    ({}, {"text": "1.\n2.\n3."}),
    # GFM task-list checkboxes are checkbox formatting, not a plain list marker — the prompt
    # only allows "ordered/unordered list markers".
    ({}, {"text": "- [ ] Send the invoice\n- [x] Follow up next week"}),
    # A bare checkbox with no task text at all (checkbox is the item's entire content, not
    # just a prefix) must reject too — round-2 review found this false negative.
    ({}, {"text": "- [ ]"}),
    ({}, {"text": "- [x]"}),
    ({}, {"text": "1. [ ]\n2. real item"}),
    # Disallowed markup nested inside a sub-list item must still fail — nesting is allowed,
    # markup inside any item (top-level or nested) is not.
    ({}, {"text": "- Parent\n  - **Child**"}),
    # Inline code (a distinct `code_inline` token from fenced code's `fence`/`code_block`)
    # must reject too — an explicit ANY-502 regression requirement, not covered by the
    # existing fenced-code case.
    ({}, {"text": "Please send the `invoice` today."}),
]


# Code review finding (me #17): whether `text` shows the reader anything depends on the format
# it's rendered as, so these are (format, text) pairs -- A06 and A07 share the identical
# `_has_visible_text` policy and differ only in the constraint key (`format` vs
# `output_format`), so the cases are pinned once and expanded per validator below.
_HTML_DOCUMENT_WITH_TITLE = (
    "<html><head><title>Client update</title></head><body>%s</body></html>"
)

_VISIBLE_TEXT_ACCEPT_CASES: list[tuple[str | None, str]] = [
    # plain_text (or omitted) is copied to the client literally, never entity-decoded: these
    # are six/five/nine visible characters, e.g. a reply answering "which entity is a
    # non-breaking space?".
    ("plain_text", "&nbsp;"),
    ("plain_text", "&#32;"),
    ("plain_text", "&NewLine;"),
    (None, "&nbsp;"),
    # Non-rendered elements next to real message text don't make the message blank.
    ("html", "<style>p { color: red; }</style><p>Ready.</p>"),
    # An escaped tag is literal visible text, not markup to strip.
    ("html", "<p>&lt;p&gt;</p>"),
    # Indented code block and a list of inline-code items are visible markdown content.
    ("markdown", "    npm run build"),
    ("markdown", "- `npm ci`\n- `npm run build`"),
    # Code review finding (me #18): a document title next to a real body, a skipped element
    # next to real text, an escaped literal `<title>`, and an omitted (optional) `</head>`
    # must all stay accepted once title/template content is excluded.
    ("html", _HTML_DOCUMENT_WITH_TITLE % "<p>Ready.</p>"),
    ("markdown", _HTML_DOCUMENT_WITH_TITLE % "<p>Ready.</p>"),
    ("html", "<template>Hidden draft</template><p>Ready.</p>"),
    ("html", "<p>&lt;title&gt;Client update&lt;/title&gt;</p>"),
    ("html", "<head><title>Client update</title><body><p>Ready.</p>"),
    # Code review finding (me #19): html-format tag detection went through the Markdown
    # parser, which reads 4 spaces / a tab as an indented code block -- ordinarily-indented
    # HTML showed no tag at all and was rejected as "missing markup".
    ("html", "    <p>Ready.</p>"),
    ("html", "\t<p>Ready.</p>"),
    ("html", "<div>\n        <p>Ready.</p>\n        <p>Delivered.</p>\n</div>"),
    # `</rp>` is optional in valid HTML and HTMLParser never synthesizes implicit closes, so
    # `rp` must not be tracked as a skipped element (it hid everything after it).
    ("html", "<ruby><rp>(<rt>Ready<rp>)</ruby><p>Delivered.</p>"),
    ("html", "<ruby><rp>(</rp><rt>Ready</rt><rp>)</rp></ruby><p>Delivered.</p>"),
    # A trailing slash really self-closes inside SVG/MathML, and void elements are untouched.
    ("html", "<svg><title/></svg><p>Ready.</p>"),
    ("html", "<p>Ready.<br/></p>"),
    # Code review finding (me #20): real content at an SVG/MathML HTML integration point is
    # still visible, and a non-HTML `annotation-xml` encoding keeps foreign self-closing.
    ("html", "<svg><foreignObject><p>Ready.</p></foreignObject></svg>"),
    ("html", '<math><annotation-xml encoding="text/html"><p>Ready.</p></annotation-xml></math>'),
    (
        "html",
        '<math><annotation-xml encoding="application/mathml+xml"><template/>Shown</annotation-xml></math>',
    ),
    # Ruby base text and annotation stay visible with `rp` skipped again.
    ("html", "<ruby>漢<rp>(<rt>kan<rp>)</ruby>"),
]

_VISIBLE_TEXT_REJECT_CASES: list[tuple[str | None, str]] = [
    ("plain_text", "\u200b\u200d"),
    ("html", "<p>&#8203;</p>"),
    ("markdown", "**\u3164**"),
    # A browser never renders script/style/template content as text -- a real tag is
    # present (so the html-format check alone passes) but the client would see nothing.
    ("html", "<style>p { color: red; }</style>"),
    ("html", "<script>console.log(1)</script>"),
    ("html", "<template>Hidden template text.</template>"),
    ("html", "<template><p>Hidden template text.</p></template>"),
    ("html", "<style>p { color: red; }</style><p>&nbsp;</p>"),
    # markdown renders entities and passes raw HTML through, so the same blanks apply.
    ("markdown", "&nbsp;"),
    ("markdown", "<p>&nbsp;</p>"),
    ("markdown", "<style>p { color: red; }</style>"),
    # A genuinely empty code block is still empty.
    ("markdown", "```\n\n```"),
    # Code review finding (me #18): `<title>` is document metadata, not the client message --
    # a well-formed document with a filled title and an empty/blank body shows nothing.
    ("html", _HTML_DOCUMENT_WITH_TITLE % ""),
    ("html", _HTML_DOCUMENT_WITH_TITLE % "<p>&nbsp;</p>"),
    ("markdown", _HTML_DOCUMENT_WITH_TITLE % ""),
    ("html", "<datalist><option>Hidden option</option></datalist>"),
    # HTMLParser doesn't pair end tags with start tags: a stray `</style>` must not end the
    # enclosing `<template>`'s skipped region, nor may an inner same-name element's end tag.
    ("html", "<template></style>Hidden draft</template>"),
    ("html", "<template><template>Inner</template>Hidden draft</template>"),
    # Code review finding (me #19): HTML ignores a trailing slash on its own elements, so
    # `<template/>` stays open in a browser -- HTMLParser's default start+end would expose
    # the hidden text.
    ("html", "<template/>Hidden draft"),
    ("html", "<script/>Hidden draft"),
    ("html", "<style/>Hidden draft"),
    ("html", "<template><ruby><rp>(<rt>Ready<rp>)</ruby></template>"),
    # Code review finding (me #20): `rp` is fallback parentheses a browser never shows -- a
    # reply made only of them is blank, with explicit or omitted `</rp>`.
    ("html", "<ruby><rp>(</rp><rp>)</rp></ruby>"),
    ("html", "<ruby><rp>(<rp>)</ruby>"),
    ("markdown", "<ruby><rp>(</rp><rp>)</rp></ruby>"),
    # Inside SVG/MathML, children of an HTML integration point are parsed as HTML again, so
    # `<template/>` there is *not* self-closed and its text stays hidden.
    ("html", "<svg><foreignObject><template/>Hidden draft</foreignObject></svg>"),
    ("html", "<svg><desc><template/>Hidden draft</desc></svg>"),
    (
        "html",
        '<math><annotation-xml encoding="text/html"><template/>Hidden draft</annotation-xml></math>',
    ),
    (
        "html",
        '<math><annotation-xml encoding="APPLICATION/XHTML+XML"><template/>Hidden draft</annotation-xml></math>',
    ),
    ("html", "<math><mtext><template/>Hidden draft</mtext></math>"),
]


def _visible_text_cases(cases: list[tuple[str | None, str]], format_key: str) -> list[tuple[dict, dict]]:
    return [
        ({"constraints": {format_key: text_format}} if text_format else {}, {"text": text})
        for text_format, text in cases
    ]


def _field(name: str, field_type: str, *, required: bool) -> dict:
    return {
        "name": name,
        "type": field_type,
        "description": f"{name} field",
        "required": required,
    }


class TestExtractStructuredFieldsInputValidator:
    def setup_method(self) -> None:
        self.validator = ExtractStructuredFieldsInputValidator()

    def test_accepts_unique_field_names(self) -> None:
        self.validator.validate(
            input_payload={
                "fields": [
                    _field("deadline", "string", required=True),
                    _field("budget", "number", required=False),
                ],
            }
        )

    def test_rejects_duplicate_field_names_even_with_different_types(self) -> None:
        with pytest.raises(ActionInputValidationError):
            self.validator.validate(
                input_payload={
                    "fields": [
                        _field("deadline", "string", required=True),
                        _field("deadline", "number", required=False),
                    ],
                }
            )

    def test_ignores_non_list_fields_payload(self) -> None:
        self.validator.validate(input_payload={"fields": "not-a-list"})


class TestExtractStructuredFieldsCrossValidator:
    def setup_method(self) -> None:
        self.validator = ExtractStructuredFieldsCrossValidator()

    def test_accepts_matching_typed_values(self) -> None:
        self.validator.validate(
            input_payload={
                "fields": [
                    _field("deadline", "string", required=True),
                    _field("budget", "number", required=False),
                ],
            },
            output={
                "values": {"deadline": "next Friday", "budget": 500},
                "missing_fields": [],
            },
        )

    def test_accepts_partial_result_with_missing_fields_reported(self) -> None:
        self.validator.validate(
            input_payload={
                "fields": [
                    _field("deadline", "string", required=True),
                    _field("budget", "number", required=False),
                ],
                "strict": False,
            },
            output={
                "values": {"deadline": "next Friday"},
                "missing_fields": ["budget"],
            },
        )

    def test_rejects_unknown_field_type_instead_of_skipping_the_check(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "timestamp", required=False)]},
                output={"values": {"deadline": "anything at all"}, "missing_fields": []},
            )

    def test_rejects_unknown_field_type_even_when_reported_in_missing_fields(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "timestamp", required=False)]},
                output={"values": {}, "missing_fields": ["deadline"]},
            )

    def test_rejects_duplicate_entries_in_missing_fields(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "string", required=False)]},
                output={"values": {}, "missing_fields": ["deadline", "deadline"]},
            )

    def test_rejects_type_mismatch(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("budget", "number", required=False)]},
                output={"values": {"budget": "not a number"}, "missing_fields": []},
            )

    def test_rejects_non_finite_number_from_exponent_overflow(self) -> None:
        # json.loads("1e309") overflows to float("inf") via ordinary float parsing, not the
        # NaN/Infinity/-Infinity literal tokens parse_strict_json's parse_constant intercepts, so
        # this must be caught by the field type check itself, not by JSON parsing.
        overflowed = json.loads("1e309")
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("budget", "number", required=False)]},
                output={"values": {"budget": overflowed}, "missing_fields": []},
            )

    def test_accepts_large_but_finite_number(self) -> None:
        self.validator.validate(
            input_payload={"fields": [_field("budget", "number", required=False)]},
            output={"values": {"budget": 1e100}, "missing_fields": []},
        )

    def test_accepts_valid_iso_date(self) -> None:
        self.validator.validate(
            input_payload={"fields": [_field("deadline", "date", required=False)]},
            output={"values": {"deadline": "2026-08-07"}, "missing_fields": []},
        )

    @pytest.mark.parametrize(
        "value",
        [
            "banana",
            "2026-13-40",
            "08/07/2026",
            "2026-8-7",
            "next Friday",
        ],
    )
    def test_rejects_non_iso_date_values(self, value: str) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "date", required=False)]},
                output={"values": {"deadline": value}, "missing_fields": []},
            )

    def test_rejects_value_for_unrequested_field(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "string", required=True)]},
                output={
                    "values": {"deadline": "Friday", "extra": "unexpected"},
                    "missing_fields": [],
                },
            )

    def test_rejects_field_marked_both_present_and_missing(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "string", required=True)]},
                output={
                    "values": {"deadline": "Friday"},
                    "missing_fields": ["deadline"],
                },
            )

    def test_strict_true_requires_all_required_fields_present(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={
                    "fields": [_field("deadline", "string", required=True)],
                    "strict": True,
                },
                output={"values": {}, "missing_fields": ["deadline"]},
            )

    def test_strict_false_allows_missing_required_fields(self) -> None:
        self.validator.validate(
            input_payload={
                "fields": [_field("deadline", "string", required=True)],
                "strict": False,
            },
            output={"values": {}, "missing_fields": ["deadline"]},
        )

    def test_rejects_requested_field_missing_from_both_values_and_missing_fields(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={
                    "fields": [
                        _field("deadline", "string", required=True),
                        _field("budget", "number", required=False),
                    ],
                },
                output={"values": {"deadline": "Friday"}, "missing_fields": []},
            )

    def test_rejects_confidence_for_field_absent_from_values(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "string", required=True)]},
                output={
                    "values": {},
                    "missing_fields": ["deadline"],
                    "confidence": {"deadline": 0.9},
                },
            )

    def test_accepts_confidence_only_for_populated_fields(self) -> None:
        self.validator.validate(
            input_payload={"fields": [_field("deadline", "string", required=True)]},
            output={
                "values": {"deadline": "Friday"},
                "missing_fields": [],
                "confidence": {"deadline": 0.9},
            },
        )

    def test_rejects_duplicate_field_names_in_input(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={
                    "fields": [
                        _field("deadline", "string", required=True),
                        _field("deadline", "string", required=False),
                    ],
                },
                output={"values": {"deadline": "Friday"}, "missing_fields": []},
            )

    def test_array_of_strings_type_check(self) -> None:
        self.validator.validate(
            input_payload={"fields": [_field("deliverables", "array_of_strings", required=False)]},
            output={"values": {"deliverables": ["logo", "site"]}, "missing_fields": []},
        )
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("deliverables", "array_of_strings", required=False)]},
                output={"values": {"deliverables": "not a list"}, "missing_fields": []},
            )

    def test_truncates_rejected_unrequested_field_name_in_error_reason(self) -> None:
        overlong_name = "x" * 500
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload={"fields": [_field("deadline", "string", required=True)]},
                output={
                    "values": {"deadline": "Friday", overlong_name: "anything"},
                    "missing_fields": [],
                },
            )
        assert len(exc_info.value.reason) < len(overlong_name)
        assert exc_info.value.reason.endswith("...")

    def test_integer_type_accepts_integer_valued_float(self) -> None:
        # json.loads('{"budget": 500.0}') decodes to a Python float; that must still satisfy
        # an "integer" field type, not be rejected as a type mismatch.
        self.validator.validate(
            input_payload={"fields": [_field("budget", "integer", required=False)]},
            output={"values": {"budget": 500.0}, "missing_fields": []},
        )
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("budget", "integer", required=False)]},
                output={"values": {"budget": 500.5}, "missing_fields": []},
            )
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"fields": [_field("budget", "integer", required=False)]},
                output={"values": {"budget": True}, "missing_fields": []},
            )


class TestDetectIssuesByTaxonomyCrossValidator:
    def setup_method(self) -> None:
        self.validator = DetectIssuesByTaxonomyCrossValidator()

    @pytest.mark.parametrize(
        "taxonomy", [{"taxonomy": ["timeline", "scope"]}, {}, {"taxonomy": []}]
    )
    def test_accepts_issue_without_evidence(self, taxonomy: dict[str, list[str]]) -> None:
        self.validator.validate(
            input_payload={"source_text": "text", **taxonomy},
            output={"issues": [{"category": "timeline", "description": "d", "severity": "high"}]},
        )

    def test_rejects_category_outside_taxonomy(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"source_text": "text", "taxonomy": ["timeline"]},
                output={"issues": [{"category": "scope", "description": "d", "severity": "high"}]},
            )

    def test_allows_free_form_category_when_taxonomy_omitted(self) -> None:
        self.validator.validate(
            input_payload={"source_text": "text"},
            output={"issues": [{"category": "anything", "description": "d", "severity": "low"}]},
        )

    def test_allows_empty_issues_list(self) -> None:
        self.validator.validate(
            input_payload={"source_text": "text", "taxonomy": ["timeline"]},
            output={"issues": []},
        )

    def test_truncates_rejected_category_in_error_reason(self) -> None:
        overlong_category = "x" * 500
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload={"source_text": "text", "taxonomy": ["timeline"]},
                output={
                    "issues": [
                        {"category": overlong_category, "description": "d", "severity": "low"}
                    ]
                },
            )
        assert len(exc_info.value.reason) < len(overlong_category)
        assert exc_info.value.reason.endswith("...")

    @pytest.mark.parametrize("taxonomy", [{"taxonomy": ["scope"]}, {}, {"taxonomy": []}])
    @pytest.mark.parametrize("evidence", ["The domain is missing", "We have a domain"])
    def test_rejects_invented_evidence(self, taxonomy: dict[str, list[str]], evidence: str) -> None:
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload={"source_text": "The domain is available.", **taxonomy},
                output={
                    "issues": [
                        {
                            "category": "scope",
                            "description": "d",
                            "severity": "low",
                            "evidence": evidence,
                        }
                    ]
                },
            )
        assert exc_info.value.reason == "issue_evidence_must_be_contiguous_source_excerpt"

    @pytest.mark.parametrize(
        ("source", "evidence"),
        [
            ("The domain is available.", "domain"),
            ("The domain is available.", "THE DOMAIN IS AVAILABLE"),
            ("The domain\t\n is\u00a0available.", "The domain is available"),
            ("«A» “B” „C” ‘D’ ‚E’ ‹F›", '"A" "B" "C" \'D\' \'E\' \'F\''),
            ("Access... pending.", "Access... pending"),
            ("Access… pending.", "Access… pending"),
            ("El diseño está pendiente.", "DISEÑO ESTÁ"),
            ("Дата не согласована.", "дата не согласована"),
        ],
    )
    def test_accepts_normalized_excerpt_without_mutating_output(
        self, source: str, evidence: str
    ) -> None:
        issue = {"category": "scope", "description": "d", "severity": "low", "evidence": evidence}
        output = {"issues": [issue.copy()]}
        self.validator.validate(input_payload={"source_text": source}, output=output)
        assert output == {"issues": [issue]}

    @pytest.mark.parametrize(
        "evidence",
        [
            " ",
            "\t\n\u00a0",
            "\u200b",
            None,
            42,
            '"The domain is available."',
            "Context only",
            "The domain... Access is pending.",
            "The domain… Access is pending.",
            "The domain is available!",
            "diseno",
        ],
    )
    def test_rejects_invalid_excerpt_even_after_valid_issue(self, evidence: object) -> None:
        issue = {"category": "scope", "description": "d", "severity": "low"}
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload={
                    "source_text": "The domain is available. Access is pending. diseño \u200b",
                    "context": "Context only",
                },
                output={
                    "issues": [
                        {**issue, "evidence": "Access is pending."},
                        {**issue, "evidence": evidence},
                    ]
                },
            )
        assert exc_info.value.reason == "issue_evidence_must_be_contiguous_source_excerpt"


class TestSynthesizeAngleCrossValidator:
    def setup_method(self) -> None:
        self.validator = SynthesizeAngleCrossValidator()

    def test_allows_open_synthesis_when_options_omitted(self) -> None:
        self.validator.validate(
            input_payload={},
            output={"angle": "Anything the model chooses", "rationale": "r"},
        )

    def test_allows_open_synthesis_when_options_empty(self) -> None:
        self.validator.validate(
            input_payload={"options": []},
            output={"angle": "Anything the model chooses", "rationale": "r"},
        )

    def test_accepts_angle_within_options(self) -> None:
        self.validator.validate(
            input_payload={"options": ["Lead with urgency", "Lead with value"]},
            output={"angle": "Lead with urgency", "rationale": "r"},
        )

    def test_rejects_angle_outside_options(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"options": ["Lead with urgency", "Lead with value"]},
                output={"angle": "Something else entirely", "rationale": "r"},
            )

    def test_accepts_secondary_angle_within_options(self) -> None:
        self.validator.validate(
            input_payload={"options": ["Lead with urgency", "Lead with value"]},
            output={
                "angle": "Lead with urgency",
                "rationale": "r",
                "secondary_angle": "Lead with value",
            },
        )

    def test_rejects_secondary_angle_outside_options(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"options": ["Lead with urgency", "Lead with value"]},
                output={
                    "angle": "Lead with urgency",
                    "rationale": "r",
                    "secondary_angle": "Something else entirely",
                },
            )

    def test_ignores_missing_secondary_angle_when_options_supplied(self) -> None:
        self.validator.validate(
            input_payload={"options": ["Lead with urgency"]},
            output={"angle": "Lead with urgency", "rationale": "r"},
        )

    def test_truncates_rejected_angle_in_error_reason(self) -> None:
        overlong_angle = "x" * 500
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload={"options": ["Lead with urgency"]},
                output={"angle": overlong_angle, "rationale": "r"},
            )
        assert len(exc_info.value.reason) < len(overlong_angle)
        assert exc_info.value.reason.endswith("...")


class TestCompareAndClassifyInputValidator:
    def setup_method(self) -> None:
        self.validator = CompareAndClassifyInputValidator()

    def test_accepts_unique_criteria_ids(self) -> None:
        self.validator.validate(
            input_payload={
                "criteria": [
                    {"id": "tone", "description": "d"},
                    {"id": "coverage", "description": "d"},
                ]
            }
        )

    def test_rejects_duplicate_criteria_ids(self) -> None:
        with pytest.raises(ActionInputValidationError):
            self.validator.validate(
                input_payload={
                    "criteria": [
                        {"id": "tone", "description": "d1"},
                        {"id": "tone", "description": "d2"},
                    ]
                }
            )

    @pytest.mark.parametrize("strict", [False, True])
    @pytest.mark.parametrize(
        ("subject", "reference", "has_source"),
        [
            ("\u200b", "\ufeff", False),
            ("\u200b", "PDF\ufeff", True),
            ("PDF\u200b", "\ufeff", True),
        ],
    )
    def test_requires_possible_authored_quote_only_in_strict_mode(
        self, strict, subject, reference, has_source
    ) -> None:
        payload = {
            "subject_text": subject,
            "reference_text": reference,
            "require_verbatim_evidence": strict,
            "criteria": [{"id": "tone", "description": "d"}],
        }
        if strict and not has_source:
            with pytest.raises(ActionInputValidationError, match="authored source text"):
                self.validator.validate(input_payload=payload)
        else:
            self.validator.validate(input_payload=payload)

    def test_ignores_non_list_criteria_payload(self) -> None:
        self.validator.validate(input_payload={"criteria": "not-a-list"})


class TestCompareAndClassifyCrossValidator:
    def setup_method(self) -> None:
        self.validator = CompareAndClassifyCrossValidator()
        self.input_payload = {
            "categories": ["meets_bar", "below_bar"],
            "criteria": [
                {"id": "tone", "description": "d"},
                {"id": "coverage", "description": "d"},
            ],
        }

    def _deltas(self, *statuses: tuple[str, str]) -> list[dict]:
        return [
            {"criterion_id": criterion_id, "status": status, "evidence": "e"}
            for criterion_id, status in statuses
        ]

    def test_accepts_verdict_in_categories_and_full_delta_coverage(self) -> None:
        self.validator.validate(
            input_payload=self.input_payload,
            output={
                "verdict": "meets_bar",
                "confidence": 0.9,
                "deltas": self._deltas(("tone", "match"), ("coverage", "partial")),
                "rationale": "r",
            },
        )

    @pytest.mark.parametrize("status", ["match", "partial", "mismatch"])
    @pytest.mark.parametrize(
        ("quote", "explanation", "valid"),
        [
            ('PDF "listo"\nготово', "Confirmed.", True),
            ("привет", "No requirement.", True),
            ("  PDF", "Confirmed.", True),
            ("PDF listo", "Changed quote.", False),
            ("PDF \nготово", "Joined fragments.", False),
            ("готовопривет", "Crosses sources.", False),
            ("  ", "Blank.", False),
            ("pdf", "Wrong case.", False),
            ("привет", None, False),
            ("привет", "\u200b", False),
        ],
    )
    def test_verbatim_evidence(self, status, quote, explanation, valid) -> None:
        payload = {
            **self.input_payload,
            "subject_text": '  PDF "listo"\nготово',
            "reference_text": "привет",
            "require_verbatim_evidence": True,
        }
        deltas = self._deltas(("tone", status), ("coverage", status))
        for delta in deltas:
            delta["evidence"] = quote
            if explanation is not None:
                delta["explanation"] = explanation
        output = {"verdict": "meets_bar", "deltas": deltas}
        if valid:
            self.validator.validate(input_payload=payload, output=output)
        else:
            with pytest.raises(StructuredOutputValidationError):
                self.validator.validate(input_payload=payload, output=output)

    def test_verbatim_evidence_requires_authored_text(self) -> None:
        fixture = (
            Path(__file__).resolve().parents[4]
            / "tests/fixtures/acceptance_builder_eval/authored_text.json"
        )
        vectors = json.loads(fixture.read_text(encoding="utf-8"))
        for kind, samples in vectors.items():
            for sample in samples:
                payload = {
                    **self.input_payload,
                    "subject_text": f"Start{sample}End",
                    "reference_text": "Reference",
                    "require_verbatim_evidence": True,
                }
                deltas = self._deltas(("tone", "match"), ("coverage", "partial"))
                for delta in deltas:
                    delta.update(evidence=sample, explanation="Confirmed.")
                output = {"verdict": "meets_bar", "deltas": deltas}
                if kind == "text":
                    self.validator.validate(input_payload=payload, output=output)
                else:
                    with pytest.raises(StructuredOutputValidationError):
                        self.validator.validate(input_payload=payload, output=output)

    @pytest.mark.parametrize("flag", [{}, {"require_verbatim_evidence": False}])
    def test_legacy_evidence_disallows_explanation(self, flag) -> None:
        payload = {**self.input_payload, **flag}
        deltas = self._deltas(("tone", "match"), ("coverage", "partial"))
        output = {"verdict": "meets_bar", "deltas": deltas}
        self.validator.validate(input_payload=payload, output=output)
        deltas[0]["explanation"] = "Unexpected explanation."
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(input_payload=payload, output=output)

    def test_rejects_verdict_outside_categories(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload=self.input_payload,
                output={
                    "verdict": "not_a_category",
                    "confidence": 0.9,
                    "deltas": self._deltas(("tone", "match"), ("coverage", "partial")),
                    "rationale": "r",
                },
            )

    def test_rejects_delta_criterion_id_not_in_criteria(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload=self.input_payload,
                output={
                    "verdict": "meets_bar",
                    "confidence": 0.9,
                    "deltas": self._deltas(("tone", "match"), ("unknown", "match")),
                    "rationale": "r",
                },
            )

    def test_rejects_duplicate_delta_criterion_id(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload=self.input_payload,
                output={
                    "verdict": "meets_bar",
                    "confidence": 0.9,
                    "deltas": self._deltas(("tone", "match"), ("tone", "mismatch")),
                    "rationale": "r",
                },
            )

    def test_rejects_deltas_missing_a_criterion(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload=self.input_payload,
                output={
                    "verdict": "meets_bar",
                    "confidence": 0.9,
                    "deltas": self._deltas(("tone", "match")),
                    "rationale": "r",
                },
            )

    def test_truncates_rejected_verdict_in_error_reason(self) -> None:
        overlong_verdict = "x" * 500
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload=self.input_payload,
                output={
                    "verdict": overlong_verdict,
                    "confidence": 0.9,
                    "deltas": self._deltas(("tone", "match"), ("coverage", "partial")),
                    "rationale": "r",
                },
            )
        assert len(exc_info.value.reason) < len(overlong_verdict)
        assert exc_info.value.reason.endswith("...")

    def test_skips_deltas_validation_when_input_criteria_is_not_a_list(self) -> None:
        """Malformed input.criteria (schema-conformant callers never send this) must not get
        misattributed to output.deltas as a model defect - mirrors the early-return pattern
        ExtractStructuredFieldsCrossValidator uses for malformed input.fields."""
        self.validator.validate(
            input_payload={"categories": ["meets_bar", "below_bar"], "criteria": "not-a-list"},
            output={
                "verdict": "meets_bar",
                "confidence": 0.9,
                "deltas": self._deltas(("tone", "match")),
                "rationale": "r",
            },
        )


class TestComposeReplyCrossValidator:
    def setup_method(self) -> None:
        self.validator = ComposeReplyCrossValidator()

    def test_scheduling_request_respects_output_layout(self) -> None:
        separate_action = {
            "text": "Thanks for your interest in a call.",
            "call_to_action": "Choose a time at https://example.com/schedule.",
        }
        single_text = {"text": "Choose a time at https://example.com/schedule."}

        self.validator.validate(input_payload={}, output=separate_action)
        self.validator.validate(input_payload={}, output=single_text)
        self.validator.validate(input_payload={"output_layout": "single_text"}, output=single_text)
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"output_layout": "single_text"}, output=separate_action
            )

    @pytest.mark.parametrize(
        ("input_payload", "output"),
        [
            ({}, {"text": "Plain reply."}),
            ({"constraints": {"max_length": 20}}, {"text": "Short reply."}),
            (
                {"constraints": {"max_length": True}},
                {"text": "This reply is longer than one character."},
            ),
            ({"constraints": {"output_format": "plain_text"}}, {"text": "Plain reply."}),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "Reply with <b>markup</b>."},
            ),
            (
                {"constraints": {"output_format": "markdown"}},
                {"text": "**Bold** reply with *markdown* markers."},
            ),
            # An unpaired asterisk is common casual usage (multiplication, footnotes), not
            # markdown emphasis.
            ({}, {"text": "5 * 3 is 15, not * asterisk footnote."}),
            # Unspaced arithmetic/dimension expressions aren't markdown italic either, even
            # though CommonMark's real intraword-emphasis rule for `*` would otherwise flag
            # them - numeric, variable, and symbolic alike.
            ({}, {"text": "2*3*4"}),
            ({}, {"text": "Use 2*4*8 packing."}),
            ({}, {"text": "a*b*c"}),
            ({}, {"text": "L*W*H"}),
            ({}, {"text": "2*x*4"}),
            # Unicode-aware: non-ASCII alphanumeric flanking (Cyrillic, Greek, CJK) must be
            # excluded too, not only ASCII letters/digits.
            ({}, {"text": "Д*Ш*В"}),
            ({}, {"text": "α*β*γ"}),
            ({}, {"text": "宽*高*深"}),
            # A base letter followed by a combining diacritic (NFD form) must still count as
            # flanking material, not only precomposed (NFC) letters.
            ({}, {"text": unicodedata.normalize("NFD", "café*2*")}),
            # Scripts with no precomposed base+mark form at all (Hebrew niqud, Arabic tashkil,
            # Devanagari matras, ...) - not just NFD-decomposable Latin - must flank correctly
            # too. A single combining mark (niqud) between the base letter and `*`:
            ({}, {"text": "בָ*2*3"}),
            # Two stacked combining marks (niqud + shin dot) - the walk-back must skip past
            # both, not stop at the first one, to reach the alphanumeric base letter.
            ({}, {"text": "בָׁ*2*3"}),
            ({}, {"text": "Plain reply.", "call_to_action": "Book a call."}),
            # Any real HTML5 element tag - not just a fixed set of "common" tag names -
            # satisfies "html", via a real tokenizer rather than a name allowlist.
            (
                {"constraints": {"output_format": "html"}},
                {"text": "Use the <kbd>Enter</kbd> key."},
            ),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "Reply with <script>alert(1)</script>."},
            ),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "Custom <x-card>widget</x-card>."},
            ),
            # markdown-it-py lumps a same-line comment and a following real tag into one
            # html_block token when there's no blank line between them - the real tag must
            # still be found even though it isn't at the start of that token's content.
            (
                {"constraints": {"output_format": "html"}},
                {"text": "<!-- note --><p>Real reply.</p>"},
            ),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "<!DOCTYPE html><html>Real reply.</html>"},
            ),
            # plain_text allows ordered/unordered list markers (ANY-502) — a live model
            # naturally reaches for lists on multi-item asks.
            *_PLAIN_TEXT_LIST_ACCEPT_CASES,
            # Code review finding (me #15): _visible_text_content ignored code_inline/fence
            # content entirely, so a schema-valid markdown reply that's *entirely* code (a
            # legitimate answer to "what's the build command?") was wrongly treated as blank.
            ({"constraints": {"output_format": "markdown"}}, {"text": "`npm run build`"}),
            (
                {"constraints": {"output_format": "markdown"}},
                {"text": "```\nnpm run build\n```"},
            ),
            (
                # plain_text keeps its own separate, stricter no-markup rule for
                # call_to_action (unrelated to this blank-content fix) -- markdown format
                # isn't subject to that rule, so it isolates the blank-content check alone.
                {"constraints": {"output_format": "markdown"}},
                {"text": "Plain reply.", "call_to_action": "`npm run build`"},
            ),
            # HTML entities must decode before the blank check -- "&amp;" is real visible
            # content ("&"), not whitespace.
            ({"constraints": {"output_format": "html"}}, {"text": "<p>&amp;</p>"}),
            *_visible_text_cases(_VISIBLE_TEXT_ACCEPT_CASES, "output_format"),
        ],
    )
    def test_accepts(self, input_payload: dict, output: dict) -> None:
        self.validator.validate(input_payload=input_payload, output=output)

    @pytest.mark.parametrize(
        ("input_payload", "output"),
        [
            ({"constraints": {"max_length": 5}}, {"text": "This reply is too long."}),
            (
                {"constraints": {"output_format": "plain_text"}},
                {"text": "Reply with <b>markup</b>."},
            ),
            ({"constraints": {}}, {"text": "Reply with <b>markup</b>."}),
            ({}, {"text": "Reply with <b>markup</b>."}),
            # A lone closing tag is still markup.
            ({}, {"text": "Thanks for your patience.</p>"}),
            ({"constraints": {"output_format": "html"}}, {"text": "Plain reply."}),
            # Markdown syntax is markup too, not just HTML tags.
            ({}, {"text": "Reply with **bold** text."}),
            ({}, {"text": "See [details](https://example.com)."}),
            ({}, {"text": "# Heading\nBody."}),
            ({}, {"text": "The *actual* deadline is Friday."}),
            # A combining mark attached to punctuation right before `*` must not itself count
            # as alphanumeric-flanking material - real emphasis here must still be detected.
            ({}, {"text": "Wait!́*urgent* now"}),
            ({}, {"text": "Plain reply.", "call_to_action": "**Book** a call."}),
            # GFM constructs beyond core CommonMark: tables, strikethrough.
            ({}, {"text": "| a | b |\n|---|---|\n| 1 | 2 |"}),
            ({}, {"text": "This is ~~struck~~ text."}),
            # A fenced code block is markup too.
            ({}, {"text": "```\ncode block\n```"}),
            # A real but non-formatting tag (e.g. <kbd>) is markup too.
            ({}, {"text": "Use the <kbd>Enter</kbd> key."}),
            # <email@domain> is CommonMark autolink syntax, not just plain bracketed text.
            ({}, {"text": "Reach me at <user@example.com>."}),
            # A real HTML tokenizer treats any well-formed "<word>" as a (possibly unknown)
            # tag, same as a browser would - unlike a hand-maintained name allowlist, it
            # doesn't special-case ordinary words that happen to be in brackets.
            ({}, {"text": "Please confirm <Tuesday> works for the call."}),
            # SVG/MathML integration points, custom elements, comments, and doctypes are all
            # real HTML5 constructs a name allowlist can never fully enumerate.
            ({}, {"text": "Reply with <svg>content</svg>."}),
            ({}, {"text": "Use <math>x</math> notation."}),
            ({}, {"text": "Custom <x-card>widget</x-card>."}),
            ({}, {"text": "Note: <!-- internal comment -->."}),
            ({}, {"text": "<!DOCTYPE html>"}),
            # Markdown alone doesn't satisfy "html" — it must contain a real tag.
            (
                {"constraints": {"output_format": "html"}},
                {"text": "Reply with **bold** text."},
            ),
            # A comment/doctype/CDATA is a real HTML5 construct but renders nothing, so it
            # doesn't satisfy "html" formatting on its own — only an actual element tag does.
            (
                {"constraints": {"output_format": "html"}},
                {"text": "<!-- internal comment -->"},
            ),
            ({"constraints": {"output_format": "html"}}, {"text": "<!DOCTYPE html>"}),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "<![CDATA[ some data ]]>"},
            ),
            # Leading whitespace before a comment-only block must not be mistaken for a
            # missing "<!"/"<?" prefix - it's still just a comment, no real tag.
            (
                {"constraints": {"output_format": "html"}},
                {"text": "  <!-- internal comment -->"},
            ),
            *_PLAIN_TEXT_LIST_REJECT_CASES,
            # text and call_to_action diverge now (ANY-502): list syntax is allowed in text
            # but call_to_action keeps the stricter no-markup contract unchanged.
            ({}, {"text": "Plain reply.", "call_to_action": "- Book a call"}),
            ({}, None),
            ({}, {"text": 123}),
            # Code review finding (P2): `minLength: 1` on the output schema accepts a
            # whitespace-only string, and a real HTML tag with nothing inside it -- neither
            # is a usable client-facing message.
            ({}, {"text": "   "}),
            ({}, {"text": "\n\t"}),
            ({"constraints": {"output_format": "html"}}, {"text": "<p></p>"}),
            ({"constraints": {"output_format": "html"}}, {"text": "<p>  </p>"}),
            ({}, {"text": "Plain reply.", "call_to_action": "   "}),
            # Code review finding (me #15): a raw HTML block's content is never
            # parser-decoded, so an unescaped character reference like "&nbsp;" survived the
            # tag-strip as a literal, non-whitespace string and wrongly counted as content.
            ({"constraints": {"output_format": "html"}}, {"text": "<p>&nbsp;</p>"}),
            ({"constraints": {"output_format": "html"}}, {"text": "<div>&nbsp;</div>"}),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "<p>&#32;&#x09;&#10;</p>"},
            ),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "Plain reply.", "call_to_action": "<p>&nbsp;</p>"},
            ),
            *_visible_text_cases(_VISIBLE_TEXT_REJECT_CASES, "output_format"),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "<p>Reply.</p>", "call_to_action": "<style>p { color: red; }</style>"},
            ),
            (
                {"constraints": {"output_format": "html"}},
                {"text": "<p>Reply.</p>", "call_to_action": "<template/>Hidden draft"},
            ),
        ],
    )
    def test_rejects(self, input_payload: dict, output: dict | None) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(input_payload=input_payload, output=output)


_ISSUES = [
    {"category": "timeline", "description": "d0", "severity": "high"},
    {"category": "scope", "description": "d1", "severity": "medium"},
    {"category": "budget", "description": "d2", "severity": "low"},
]


def _question(*, priority: str, source_issue_index: int) -> dict:
    return {
        "question": "q",
        "rationale": "r",
        "priority": priority,
        "category": "timeline",
        "source_issue_index": source_issue_index,
    }


class TestGenerateClarifyingQuestionsCrossValidator:
    def setup_method(self) -> None:
        self.validator = GenerateClarifyingQuestionsCrossValidator()

    def test_accepts_empty_questions_when_no_issue_is_actionable(self) -> None:
        self.validator.validate(input_payload={"issues": _ISSUES}, output={"questions": []})

    def test_accepts_in_bounds_deterministically_ordered_questions(self) -> None:
        self.validator.validate(
            input_payload={"issues": _ISSUES},
            output={
                "questions": [
                    _question(priority="high", source_issue_index=0),
                    _question(priority="medium", source_issue_index=1),
                    _question(priority="medium", source_issue_index=2),
                    _question(priority="low", source_issue_index=1),
                ]
            },
        )

    def test_accepts_up_to_max_questions_default_of_five(self) -> None:
        self.validator.validate(
            input_payload={"issues": _ISSUES * 2},
            output={
                "questions": [
                    _question(priority="high", source_issue_index=i) for i in range(5)
                ]
            },
        )

    def test_rejects_source_issue_index_out_of_bounds(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": _ISSUES},
                output={"questions": [_question(priority="high", source_issue_index=3)]},
            )

    def test_rejects_negative_source_issue_index(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": _ISSUES},
                output={"questions": [_question(priority="high", source_issue_index=-1)]},
            )

    def test_rejects_questions_when_no_issues_supplied(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": []},
                output={"questions": [_question(priority="high", source_issue_index=0)]},
            )

    def test_rejects_questions_exceeding_default_max_questions(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": _ISSUES * 2},
                output={
                    "questions": [
                        _question(priority="high", source_issue_index=i) for i in range(6)
                    ]
                },
            )

    def test_rejects_questions_exceeding_explicit_max_questions(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": _ISSUES, "max_questions": 2},
                output={
                    "questions": [
                        _question(priority="high", source_issue_index=0),
                        _question(priority="medium", source_issue_index=1),
                        _question(priority="low", source_issue_index=2),
                    ]
                },
            )

    def test_rejects_questions_out_of_priority_order(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": _ISSUES},
                output={
                    "questions": [
                        _question(priority="medium", source_issue_index=0),
                        _question(priority="high", source_issue_index=1),
                    ]
                },
            )

    def test_rejects_questions_out_of_source_order_within_same_priority(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": _ISSUES},
                output={
                    "questions": [
                        _question(priority="high", source_issue_index=2),
                        _question(priority="high", source_issue_index=0),
                    ]
                },
            )

    def test_rejects_unknown_priority(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"issues": _ISSUES},
                output={"questions": [_question(priority="urgent", source_issue_index=0)]},
            )

    def test_rejects_missing_output(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(input_payload={"issues": _ISSUES}, output=None)

    def test_rejects_malformed_questions(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(input_payload={"issues": _ISSUES}, output={"questions": "nope"})


def _rewrite(text: str) -> dict:
    return {"text": text, "explanation": "e", "change_made": "c"}


class TestGapRewritesCrossValidator:
    def setup_method(self) -> None:
        self.validator = GapRewritesCrossValidator()

    def test_accepts_matching_count_and_distinct_rewrites(self) -> None:
        self.validator.validate(
            input_payload={"n": 2},
            output={
                "rewrites": [_rewrite("Alpha version."), _rewrite("Beta version.")],
                "best_pick": 1,
            },
        )

    def test_defaults_requested_count_to_three_when_n_omitted(self) -> None:
        self.validator.validate(
            input_payload={},
            output={
                "rewrites": [_rewrite("Alpha"), _rewrite("Beta"), _rewrite("Gamma")],
                "best_pick": 0,
            },
        )
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={},
                output={"rewrites": [_rewrite("Alpha"), _rewrite("Beta")], "best_pick": 0},
            )

    def test_rejects_rewrite_count_below_requested_n(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"n": 3},
                output={
                    "rewrites": [_rewrite("Alpha"), _rewrite("Beta")],
                    "best_pick": 0,
                },
            )

    def test_rejects_rewrite_count_above_requested_n(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"n": 1},
                output={
                    "rewrites": [_rewrite("Alpha"), _rewrite("Beta")],
                    "best_pick": 0,
                },
            )

    def test_accepts_integer_valued_float_n_from_json_schema_type_integer(self) -> None:
        # JSON Schema `type: integer` also accepts integer-valued floats (2.0), so n=2.0 must
        # be treated as n=2, not silently reset to the default.
        self.validator.validate(
            input_payload={"n": 2.0},
            output={
                "rewrites": [_rewrite("Alpha version."), _rewrite("Beta version.")],
                "best_pick": 0,
            },
        )

    def test_accepts_integer_valued_float_best_pick_from_json_decode(self) -> None:
        # json.loads('{"best_pick": 1.0}') decodes to a Python float; that must still be
        # treated as index 1, not rejected as out of bounds.
        self.validator.validate(
            input_payload={"n": 2},
            output={
                "rewrites": [_rewrite("Alpha version."), _rewrite("Beta version.")],
                "best_pick": 1.0,
            },
        )

    def test_rejects_duplicate_rewrites_differing_only_in_whitespace_and_case(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"n": 2},
                output={
                    "rewrites": [
                        _rewrite("Deliver by March 15."),
                        _rewrite("  deliver   by march 15.  "),
                    ],
                    "best_pick": 0,
                },
            )

    def test_rejects_best_pick_out_of_bounds(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"n": 1},
                output={"rewrites": [_rewrite("Alpha")], "best_pick": 1},
            )

    def test_rejects_negative_best_pick(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"n": 1},
                output={"rewrites": [_rewrite("Alpha")], "best_pick": -1},
            )

    def test_rejects_missing_output(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(input_payload={"n": 1}, output=None)


class TestPersuasiveTextCrossValidator:
    def setup_method(self) -> None:
        self.validator = PersuasiveTextCrossValidator()

    @pytest.mark.parametrize(
        ("input_payload", "output"),
        [
            ({}, {"text": "Plain persuasive text."}),
            ({"constraints": {"length": 20}}, {"text": "Short persuasion."}),
            (
                {"constraints": {"length": True}},
                {"text": "This text is longer than one character."},
            ),
            ({"constraints": {"format": "plain_text"}}, {"text": "Plain persuasive text."}),
            (
                {"constraints": {"format": "html"}},
                {"text": "Persuasive <b>markup</b>."},
            ),
            (
                {"constraints": {"format": "markdown"}},
                {"text": "**Bold** persuasion with *markdown* markers."},
            ),
            # Markdown is not required to prove itself with a decorative token — a plain
            # paragraph is valid Markdown too, same as the sibling A07 validator.
            ({"constraints": {"format": "markdown"}}, {"text": "Plain persuasive text."}),
            # Unspaced arithmetic/dimension expressions aren't markdown italic (CommonMark's
            # intraword-emphasis rule for `*` is escaped for alnum-flanked asterisks).
            ({}, {"text": "L*W*H"}),
            # An integer-valued float length (schema `type: integer` allows 10.0) is honored.
            ({"constraints": {"length": 20.0}}, {"text": "Short persuasion."}),
            # Any real HTML5 element tag - not just a fixed set of "common" tag names -
            # satisfies "html", via the same real tokenizer used by A07.
            (
                {"constraints": {"format": "html"}},
                {"text": "Use the <kbd>Enter</kbd> key."},
            ),
            (
                {"constraints": {"format": "html"}},
                {"text": "Custom <x-card>widget</x-card>."},
            ),
            # markdown-it-py lumps a same-line comment and a following real tag into one
            # html_block token when there's no blank line between them - the real tag must
            # still be found even though it isn't at the start of that token's content.
            (
                {"constraints": {"format": "html"}},
                {"text": "<!-- note --><p>Real persuasion.</p>"},
            ),
            (
                {"constraints": {"format": "html"}},
                {"text": "<!DOCTYPE html><html>Real persuasion.</html>"},
            ),
            # plain_text allows ordered/unordered list markers (ANY-502) — a live model
            # naturally reaches for lists on multi-item asks.
            *_PLAIN_TEXT_LIST_ACCEPT_CASES,
            # Code review finding (me #15): code-only markdown content and a real decoded
            # HTML entity must count as visible text, same as A07's sibling validator.
            ({"constraints": {"format": "markdown"}}, {"text": "`npm run build`"}),
            ({"constraints": {"format": "markdown"}}, {"text": "```\nnpm run build\n```"}),
            ({"constraints": {"format": "html"}}, {"text": "<p>&amp;</p>"}),
            *_visible_text_cases(_VISIBLE_TEXT_ACCEPT_CASES, "format"),
        ],
    )
    def test_accepts(self, input_payload: dict, output: dict) -> None:
        self.validator.validate(input_payload=input_payload, output=output)

    @pytest.mark.parametrize(
        ("input_payload", "output"),
        [
            ({"constraints": {"length": 5}}, {"text": "This text is too long."}),
            (
                {"constraints": {"format": "plain_text"}},
                {"text": "Persuasive <b>markup</b>."},
            ),
            ({"constraints": {}}, {"text": "Persuasive <b>markup</b>."}),
            ({}, {"text": "Persuasive <b>markup</b>."}),
            # A lone closing tag is still markup.
            ({}, {"text": "Act now.</p>"}),
            ({"constraints": {"format": "html"}}, {"text": "Plain persuasive text."}),
            # Markdown syntax is markup too, not just HTML tags.
            ({}, {"text": "Act **now** to save."}),
            ({}, {"text": "See [details](https://example.com)."}),
            ({}, {"text": "# Heading\nBody."}),
            # A well-formed "<word>" is a (possibly unknown) HTML tag to a real tokenizer.
            ({}, {"text": "Offer expires <Tuesday>."}),
            # "<email@domain>" is CommonMark autolink syntax, not just plain bracketed text.
            ({}, {"text": "Reach me at <user@example.com>."}),
            # Spaced single-asterisk emphasis is real markdown italic, unlike unspaced
            # arithmetic/dimension expressions (e.g. "L*W*H").
            ({}, {"text": "The *actual* deadline is Friday."}),
            # An integer-valued float length (10.0) must still be enforced, not silently
            # ignored because it isn't a plain int.
            ({"constraints": {"length": 5.0}}, {"text": "This text is too long."}),
            # "html" must show its own markup kind: markdown-only text doesn't satisfy it.
            ({"constraints": {"format": "html"}}, {"text": "**Act now** and save."}),
            # A comment/doctype/CDATA is a real HTML5 construct but renders nothing, so it
            # doesn't satisfy "html" formatting on its own — only an actual element tag does.
            ({"constraints": {"format": "html"}}, {"text": "<!-- internal note -->"}),
            ({"constraints": {"format": "html"}}, {"text": "<!DOCTYPE html>"}),
            ({"constraints": {"format": "html"}}, {"text": "<![CDATA[ some data ]]>"}),
            # Leading whitespace before a comment-only block must not be mistaken for a
            # missing "<!"/"<?" prefix - it's still just a comment, no real tag.
            (
                {"constraints": {"format": "html"}},
                {"text": "  <!-- internal note -->"},
            ),
            *_PLAIN_TEXT_LIST_REJECT_CASES,
            ({}, None),
            ({}, {"text": 123}),
            # Code review finding (P2): same empty/whitespace-content gap as A07's sibling
            # validator.
            ({}, {"text": "   "}),
            ({}, {"text": "\n\t"}),
            ({"constraints": {"format": "html"}}, {"text": "<p></p>"}),
            ({"constraints": {"format": "html"}}, {"text": "<p>  </p>"}),
            # Code review finding (me #15): same character-reference-decoding gap as A07's
            # sibling validator -- "&nbsp;" survives a raw tag-strip as a literal string.
            ({"constraints": {"format": "html"}}, {"text": "<p>&nbsp;</p>"}),
            ({"constraints": {"format": "html"}}, {"text": "<div>&nbsp;</div>"}),
            ({"constraints": {"format": "html"}}, {"text": "<p>&#32;&#x09;&#10;</p>"}),
            *_visible_text_cases(_VISIBLE_TEXT_REJECT_CASES, "format"),
        ],
    )
    def test_rejects(self, input_payload: dict, output: dict | None) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(input_payload=input_payload, output=output)


class TestPersuasiveTextProductConstraints:
    """ANY-656: forbidden_patterns, plain_text_lists and numbers_must_appear_in_context."""

    def setup_method(self) -> None:
        self.validator = PersuasiveTextCrossValidator()

    @pytest.mark.parametrize(
        ("constraints", "context", "text"),
        [
            ({"forbidden_patterns": [r"\[[^\]]*\]", "your name"]}, {}, "Hello, I can start today."),
            ({"plain_text_lists": "forbidden"}, {}, "First paragraph.\n\nSecond paragraph."),
            ({"plain_text_lists": "allowed"}, {}, "- one\n- two"),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Build 5 pages for 3 200 EUR", "freelancer_positioning": "4 years"},
                "I have 4 years of experience and can build 5 pages for 3,200 EUR.",
            ),
            ({"numbers_must_appear_in_context": True}, {}, "No digits at all."),
            # numbers are compared by value: "2024-05-01" covers "May 1" and "05/01" covers "5/1"
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Deadline 2024-05-01"},
                "I can deliver by May 1.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Due 05/01"},
                "Due 5/1 works for me.",
            ),
            # a decimal is one number, a dotted date is three, and a name with a digit is no number
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "About 1.5 hours a day, n8n flows"},
                "I can give 1.5 hours a day and build n8n flows.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Due 10.5.2024"},
                "I can deliver by May 5, 2024, or on the 10th.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Due 10.05.2024"},
                "I can deliver by May 5, 2024.",
            ),
            # a European amount is one number too
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget €1.234,50"},
                "My price is €1234.50, that is €1,234.50.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget 12.500,00"},
                "12500 is fine.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Price 1.500 EUR"},
                "1500 EUR is fine.",
            ),
            # an explicit grouping is one number, read the same way on both sides
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget is $1,500"},
                "I can do it for $1500, or $1,500 as you wrote.",
            ),
            # a word that starts with a digit is a quantity: its unit is ignored, a k/M suffix scales it
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Keep latency under 50ms, 2h of work, 16GB RAM, 10MB uploads, 12V, 60Hz"},
                "Under 50 ms, 2 hours, 16 GB of RAM, 10 MB uploads, 12 volts and 60 Hz.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"freelancer_positioning": "My fixed fee is $20k, 1.5M rows processed"},
                "My fixed fee is $20,000 for 1,500,000 rows, or $20k as I usually say.",
            ),
            # one structural rule, not a list of formats: apostrophe groups, signs and scaled fractions
            *(
                (
                    {"numbers_must_appear_in_context": True},
                    {"freelancer_positioning": context},
                    text,
                )
                for context, text in [
                    ("My fixed fee is CHF 1'500.", "My fixed fee is CHF 1500, that is CHF 1,500."),
                    ("My fixed fee is CHF 1\u2019500.", "My fixed fee is CHF 1500."),
                    ("My fixed fee is CHF 1'500.50.", "My fixed fee is CHF 1500.50."),
                    ("My fixed fee is CHF 1\u2019500,50.", "My fixed fee is CHF 1500,50."),
                    ("I delivered +20% revenue growth and cut costs by -15%.", "I delivered 20% growth and -15% costs."),
                    ("I delivered \u221220% churn.", "I delivered -20% churn."),
                    ("Reports take 10-20% less time over 2-3 weeks.", "Reports take 10 to 20% less time over 2 or 3 weeks."),
                    ("My rate is $1.234k.", "My rate is $1,234."),
                    ("I processed .5M rows.", "I processed 500,000 rows."),
                    ("I processed 1,234,000 rows.", "I processed 1234000 rows."),
                    ("Budget \u20b91,50,000.", "Budget \u20b9150000."),
                ]
            ),
            # a scaled fraction keeps its exact value
            (
                {"numbers_must_appear_in_context": True},
                {"freelancer_positioning": "My fixed fee is $1.2345k, a call is $0.0005k a second"},
                "My fixed fee is $1,234.50, a call is $0.5 a second.",
            ),
            # a digit-leading hyphenated range keeps its upper bound
            (
                {"numbers_must_appear_in_context": True},
                {"freelancer_positioning": "I can complete a 2-to-3-week project, 3-to-5-page websites"},
                "I can complete it in 2 to 3 weeks and build websites of 3 to 5 pages.",
            ),
            ({"plain_text_lists": "forbidden"}, {}, "a) is how the quote starts, then prose."),
            ({"plain_text_lists": "forbidden"}, {}, "– Pavel, the dash line is a signature."),
            # a space-grouped amount is one magnitude, however it is restated
            (
                {"numbers_must_appear_in_context": True},
                {"freelancer_positioning": "My fixed fee is 3 200,50 EUR"},
                "My fixed fee is 3200.50 EUR, that is 3,200.5 EUR.",
            ),
            # the no-break spaces are explicit separators like the comma
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Write a 3\u202f500-word article"},
                "I can write a 3500-word article.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Write a 3\u00a0500-word article"},
                "I can write a 3500-word article.",
            ),
            # an explicit comma still groups thousands before a hyphenated unit
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Write a 3,500-word article"},
                "I can write a 3500-word article.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Write a 3500-word article"},
                "A 3,500-word article is fine.",
            ),
            # a space before a group that starts a hyphenated unit separates two numbers
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Need 3 500-word blog posts"},
                "I can write 3 posts of 500 words.",
            ),
            # a typographic hyphen is a hyphen, in a unit and in a name
            *(
                (
                    {"numbers_must_appear_in_context": True},
                    {"task_text": f"Need 3 500{hyphen}word blog posts on GPT{hyphen}4.1{hyphen}mini"},
                    f"I can write 3 posts of 500 words each with GPT{hyphen}4.1{hyphen}mini.",
                )
                for hyphen in ("\u2010", "\u2011")
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "We have 12 100 clients"},
                "I will handle 12 100 clients, that is 12,100.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget 3200 EUR"},
                "Your budget of 3,200 EUR is clear.",
            ),
            ({"numbers_must_appear_in_context": False}, {}, "Invented 999 EUR is not checked."),
        ],
    )
    def test_accepts(self, constraints: dict, context: dict, text: str) -> None:
        self.validator.validate(
            input_payload={"context": context, "constraints": constraints}, output={"text": text}
        )

    @pytest.mark.parametrize(
        ("constraints", "context", "text"),
        [
            ({"forbidden_patterns": [r"\[[^\]]*\]"]}, {}, "Hello [Client Name]."),
            ({"forbidden_patterns": ["your name"]}, {}, "Regards, Your Name"),
            ({"forbidden_patterns": ["\u2014"]}, {}, "Fast \u2014 and clean."),
            ({"plain_text_lists": "forbidden"}, {}, "- one\n- two"),
            ({"plain_text_lists": "forbidden"}, {}, "1. one\n2. two"),
            ({"plain_text_lists": "forbidden"}, {}, "• one\n• two"),
            # one visible bullet is already a list (code review round 15)
            ({"plain_text_lists": "forbidden"}, {}, "• I can build it.\n\nI have API experience."),
            ({"plain_text_lists": "forbidden"}, {}, "\u2013 one\n\u2013 two"),
            ({"plain_text_lists": "forbidden"}, {}, "a) one\nb) two"),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget 500 EUR"},
                "I can do it for 350 EUR.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"freelancer_positioning": "Make and n8n automation"},
                "Ready in 3 days.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Need 3 500-word blog posts"},
                "I can write 4 posts of 500 words.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Make and n8n automation"},
                "I have delivered 8 projects.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget €1.234,50"},
                "My price is €50.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Price 1.500 EUR"},
                "500 EUR.",
            ),
            # a scaled quantity has one magnitude
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Need 4K footage, budget $20k"},
                "I have delivered 4 projects for $20.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "About 20 hours"},
                "My fee is $20k.",
            ),
            # a word that starts with a letter is a name and offers no number
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Integrate GPT-4o"},
                "I have delivered 4 projects.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Need 4K footage"},
                "I have delivered 4 projects.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Set up 2FA and H.265 for ANY-656"},
                "2 factors, 265 streams, 656 users, 56 of them new.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Integrate GPT-4.1-mini and V2.1 of the API"},
                "I have completed 1 project.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Integrate gpt_4o, use task_id_42"},
                "I have delivered 4 projects and completed 42 more.",
            ),
            # a grouped figure never switches magnitude: 1,500 is not 1.5 and 1.5 is not 1,500
            (
                {"numbers_must_appear_in_context": True},
                {"freelancer_positioning": "I have 1.5 years of experience"},
                "I have delivered 1,500 projects.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget $1,500"},
                "My price is $1.5.",
            ),
            # the digit groups of an explicit grouping are not standalone numbers
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget is $1,500"},
                "My price is $500.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Budget is $1,234.50"},
                "My price is $234.50.",
            ),
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "About 1.5 hours a day"},
                "I can give 5 hours a day.",
            ),
            # a space before a group that starts a hyphenated unit separates two numbers, never 3500
            (
                {"numbers_must_appear_in_context": True},
                {"task_text": "Need 3 500-word blog posts"},
                "I have completed 3500 projects.",
            ),
            # a space-grouped number is one magnitude: none of its groups is a separate number
            *(
                (
                    {"numbers_must_appear_in_context": True},
                    {"freelancer_positioning": context},
                    text,
                )
                for context, text in [
                    ("My fixed fee is 3 200,50 EUR", "My fixed fee is 50 EUR."),
                    ("My fixed fee is 3 200,50 EUR", "My fixed fee is 200,50 EUR."),
                    ("My fixed fee is 3 200,50 EUR", "My fixed fee is 3 EUR."),
                    ("My fixed fee is 12 500.75 EUR", "My fixed fee is 75 EUR."),
                    ("My fixed fee is 12 500.75 EUR", "My fixed fee is 500.75 EUR."),
                    ("3 projects, 200 clients", "My fixed fee is 3 200 EUR."),
                    ("We have 12 100 clients", "We have 12 clients."),
                    ("My fixed fee is $1.2345k", "My fixed fee is $1,234."),
                    ("My fixed fee is CHF 1'500.", "My fixed fee is CHF 500."),
                    ("My fixed fee is CHF 1'500.", "My fixed fee is CHF 1."),
                    ("My fixed fee is CHF 1\u2019500.", "My fixed fee is CHF 500."),
                    ("My fixed fee is CHF 1'500.50.", "My fixed fee is CHF 500.50."),
                    ("My fixed fee is CHF 1\u2019500,50.", "My fixed fee is CHF 500,50."),
                    ("I delivered +20% revenue growth.", "I delivered -20% revenue growth."),
                    ("My fixed fee is +200 EUR.", "My fixed fee is -200 EUR."),
                    ("My fixed fee is -200 EUR.", "My fixed fee is 200 EUR."),
                    ("My rate is $1.234k.", "My rate is $1,234,000."),
                    ("I processed .5M rows.", "I processed 5,000,000 rows."),
                    ("Budget \u20b91,50,000.", "Budget \u20b950."),
                    ("I can complete a 2-to-3-week project", "I can complete it in 2 to 4 weeks."),
                ]
            ),
            *(
                (
                    {"numbers_must_appear_in_context": True},
                    {"task_text": f"Need 3 500{hyphen}word blog posts"},
                    "I can write 3,500 posts.",
                )
                for hyphen in ("\u2010", "\u2011")
            ),
        ],
    )
    def test_rejects(self, constraints: dict, context: dict, text: str) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"context": context, "constraints": constraints},
                output={"text": text},
            )


class TestPersuasiveTextInputValidator:
    def setup_method(self) -> None:
        self.validator = PersuasiveTextInputValidator()

    def test_accepts_missing_and_valid_patterns(self) -> None:
        self.validator.validate(input_payload={})
        self.validator.validate(input_payload={"constraints": {"forbidden_patterns": [r"\{\{"]}})

    def test_rejects_invalid_regular_expression(self) -> None:
        with pytest.raises(ActionInputValidationError):
            self.validator.validate(input_payload={"constraints": {"forbidden_patterns": ["["]}})

    def test_rejects_an_oversized_pattern_list_before_compiling_any_of_it(self) -> None:
        """Code review round 17: compiling is bounded by count and length, not by the clock."""
        self.validator.validate(input_payload={"constraints": {"forbidden_patterns": ["a"] * 32}})
        with pytest.raises(ActionInputValidationError, match="at most 32"):
            self.validator.validate(
                input_payload={"constraints": {"forbidden_patterns": ["a"] * 33}}
            )
        with pytest.raises(ActionInputValidationError, match="longer than 200"):
            self.validator.validate(
                input_payload={"constraints": {"forbidden_patterns": ["a" * 201]}}
            )

    @pytest.mark.parametrize(
        "pattern",
        [
            "a{1000000}",  # 234 MiB under a backtracking engine (code review round 20)
            "(a{1000}){1000}",
            "(?<!\\w)x",  # lookaround: not RE2 syntax
            "(a)\\1",  # backreference: not RE2 syntax
        ],
    )
    def test_rejects_a_pattern_re2_cannot_compile_before_any_provider_call(
        self, pattern: str
    ) -> None:
        with pytest.raises(ActionInputValidationError, match="invalid regular expression"):
            self.validator.validate(input_payload={"constraints": {"forbidden_patterns": [pattern]}})

    def test_a_backtracking_pattern_runs_in_linear_time_on_a_long_output(self) -> None:
        """Rounds 15-16: RE2 has no backtracking, so 32 copies on 100k characters stay instant."""
        started = time.perf_counter()
        PersuasiveTextCrossValidator().validate(
            input_payload={"constraints": {"forbidden_patterns": ["(?:a|aa)+$"] * 32}},
            output={"text": "a" * 100_000 + "!"},
        )
        assert time.perf_counter() - started < 1.0  # noqa: PLR2004

    def test_a_merge_tag_in_any_alphabet_is_matched(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            PersuasiveTextCrossValidator().validate(
                input_payload={"constraints": {"forbidden_patterns": ["%\\pL[\\pL\\pN_.]{0,39}%"]}},
                output={"text": "Hello %ИМЯ%, I can help."},
            )


def _axis(axis_id: str, **extra: object) -> dict:
    return {"id": axis_id, "description": f"{axis_id} axis", **extra}


class TestScoreMultidimensionalAxesInputValidator:
    def setup_method(self) -> None:
        self.validator = ScoreMultidimensionalAxesInputValidator()

    def test_accepts_unique_axis_ids(self) -> None:
        self.validator.validate(
            input_payload={"axes": [_axis("clarity"), _axis("structure")]}
        )

    def test_rejects_duplicate_axis_ids(self) -> None:
        with pytest.raises(ActionInputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity"), _axis("clarity")]}
            )

    def test_ignores_non_list_axes_payload(self) -> None:
        self.validator.validate(input_payload={"axes": "not-a-list"})


class TestScoreMultidimensionalAxesCrossValidator:
    def setup_method(self) -> None:
        self.validator = ScoreMultidimensionalAxesCrossValidator()

    def _score(self, axis_id: str, score: float) -> dict:
        return {"axis_id": axis_id, "score": score, "commentary": "c"}

    def test_accepts_matching_scores_with_single_dominant_and_weakest(self) -> None:
        self.validator.validate(
            input_payload={"axes": [_axis("clarity"), _axis("structure")]},
            output={
                "scores": [self._score("clarity", 8), self._score("structure", 5)],
                "dominant_axes": ["clarity"],
                "weakest_axes": ["structure"],
            },
        )

    def test_accepts_tied_dominant_axes_in_input_order(self) -> None:
        self.validator.validate(
            input_payload={"axes": [_axis("clarity"), _axis("structure"), _axis("tone")]},
            output={
                "scores": [
                    self._score("clarity", 8),
                    self._score("structure", 8),
                    self._score("tone", 3),
                ],
                "dominant_axes": ["clarity", "structure"],
                "weakest_axes": ["tone"],
            },
        )

    def test_accepts_tied_weakest_axes_in_input_order(self) -> None:
        self.validator.validate(
            input_payload={"axes": [_axis("clarity"), _axis("structure"), _axis("tone")]},
            output={
                "scores": [
                    self._score("clarity", 9),
                    self._score("structure", 3),
                    self._score("tone", 3),
                ],
                "dominant_axes": ["clarity"],
                "weakest_axes": ["structure", "tone"],
            },
        )

    def test_rejects_axis_id_not_in_axes(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity")]},
                output={
                    "scores": [self._score("unknown", 8)],
                    "dominant_axes": ["unknown"],
                    "weakest_axes": ["unknown"],
                },
            )

    def test_rejects_non_string_axis_id(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity")]},
                output={
                    "scores": [{"axis_id": ["clarity"], "score": 8, "commentary": "c"}],
                    "dominant_axes": ["clarity"],
                    "weakest_axes": ["clarity"],
                },
            )

    def test_rejects_duplicate_axis_id_in_scores(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity")]},
                output={
                    "scores": [self._score("clarity", 8), self._score("clarity", 5)],
                    "dominant_axes": ["clarity"],
                    "weakest_axes": ["clarity"],
                },
            )

    def test_rejects_axis_missing_from_scores(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity"), _axis("structure")]},
                output={
                    "scores": [self._score("clarity", 8)],
                    "dominant_axes": ["clarity"],
                    "weakest_axes": ["clarity"],
                },
            )

    def test_rejects_malformed_scores_not_list(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity")]},
                output={"scores": "nope", "dominant_axes": ["clarity"], "weakest_axes": ["clarity"]},
            )

    def test_rejects_malformed_score_entry(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity")]},
                output={"scores": ["nope"], "dominant_axes": ["clarity"], "weakest_axes": ["clarity"]},
            )

    @pytest.mark.parametrize("invalid_score", ["high", True, float("nan")])
    def test_rejects_invalid_axis_score(self, invalid_score: object) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity")]},
                output={
                    "scores": [{"axis_id": "clarity", "score": invalid_score, "commentary": "c"}],
                    "dominant_axes": ["clarity"],
                    "weakest_axes": ["clarity"],
                },
            )

    def test_rejects_dominant_axes_mismatch(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity"), _axis("structure")]},
                output={
                    "scores": [self._score("clarity", 8), self._score("structure", 5)],
                    "dominant_axes": ["structure"],
                    "weakest_axes": ["structure"],
                },
            )

    def test_rejects_dominant_axes_missing_a_tied_entry(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity"), _axis("structure")]},
                output={
                    "scores": [self._score("clarity", 8), self._score("structure", 8)],
                    "dominant_axes": ["clarity"],
                    "weakest_axes": ["clarity", "structure"],
                },
            )

    def test_rejects_dominant_axes_wrong_order(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity"), _axis("structure")]},
                output={
                    "scores": [self._score("clarity", 8), self._score("structure", 8)],
                    "dominant_axes": ["structure", "clarity"],
                    "weakest_axes": ["structure", "clarity"],
                },
            )

    def test_rejects_weakest_axes_mismatch(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"axes": [_axis("clarity"), _axis("structure")]},
                output={
                    "scores": [self._score("clarity", 8), self._score("structure", 5)],
                    "dominant_axes": ["clarity"],
                    "weakest_axes": ["clarity"],
                },
            )

    def test_ignores_when_axes_missing_from_input(self) -> None:
        self.validator.validate(
            input_payload={},
            output={"scores": [self._score("clarity", 8)], "dominant_axes": [], "weakest_axes": []},
        )

    def test_truncates_rejected_axis_id_in_error_reason(self) -> None:
        overlong_id = "x" * 500
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload={"axes": [_axis("clarity")]},
                output={
                    "scores": [self._score(overlong_id, 8)],
                    "dominant_axes": [overlong_id],
                    "weakest_axes": [overlong_id],
                },
            )
        assert len(exc_info.value.reason) < len(overlong_id)
        assert exc_info.value.reason.endswith("...")


class TestRejectDuplicateIdsSharedHelper:
    """Covers the `_reject_duplicate_ids` helper both A01 and A03 input validators share,
    through the two public validators that call it."""

    def test_extract_structured_fields_and_score_multidim_share_duplicate_rejection_behavior(
        self,
    ) -> None:
        extract_validator = ExtractStructuredFieldsInputValidator()
        score_multidim_validator = ScoreMultidimensionalAxesInputValidator()

        with pytest.raises(ActionInputValidationError):
            extract_validator.validate(
                input_payload={
                    "fields": [
                        _field("deadline", "string", required=True),
                        _field("deadline", "number", required=False),
                    ]
                }
            )
        with pytest.raises(ActionInputValidationError):
            score_multidim_validator.validate(
                input_payload={"axes": [_axis("clarity"), _axis("clarity")]}
            )


def _rubric_item(criterion_id: str, weight: float) -> dict:
    return {"id": criterion_id, "description": f"{criterion_id} criterion", "weight": weight}


class TestScoreMatchByRubricInputValidator:
    def setup_method(self) -> None:
        self.validator = ScoreMatchByRubricInputValidator()

    def test_accepts_unique_rubric_ids(self) -> None:
        self.validator.validate(
            input_payload={"rubric": [_rubric_item("tone", 1), _rubric_item("completeness", 2)]}
        )

    def test_rejects_duplicate_rubric_ids(self) -> None:
        with pytest.raises(ActionInputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1), _rubric_item("tone", 2)]}
            )

    def test_ignores_non_list_rubric_payload(self) -> None:
        self.validator.validate(input_payload={"rubric": "not-a-list"})

    def test_rejects_non_finite_rubric_weight(self) -> None:
        with pytest.raises(ActionInputValidationError):
            self.validator.validate(input_payload={"rubric": [_rubric_item("tone", float("inf"))]})


class TestScoreMatchByRubricCrossValidator:
    def setup_method(self) -> None:
        self.validator = ScoreMatchByRubricCrossValidator()

    def _output(self, aggregate_score: float) -> dict:
        return {
            "criterion_scores": [
                {"criterion_id": "tone", "score": 100, "rationale": "r"},
                {"criterion_id": "completeness", "score": 0, "rationale": "r"},
            ],
            "score": aggregate_score,
            "strengths": [],
            "gaps": [],
        }

    def test_accepts_matching_criteria_and_exact_aggregate(self) -> None:
        self.validator.validate(
            input_payload={"rubric": [_rubric_item("tone", 1), _rubric_item("completeness", 3)]},
            output=self._output(25),
        )

    def test_accepts_aggregate_within_tolerance(self) -> None:
        self.validator.validate(
            input_payload={"rubric": [_rubric_item("tone", 1), _rubric_item("completeness", 3)]},
            output=self._output(25.5),
        )

    def test_rejects_aggregate_beyond_tolerance(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={
                    "rubric": [_rubric_item("tone", 1), _rubric_item("completeness", 3)]
                },
                output=self._output(26),
            )

    def test_rejects_criterion_id_not_in_rubric(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={
                    "criterion_scores": [{"criterion_id": "unknown", "score": 80, "rationale": "r"}],
                    "score": 80,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_duplicate_criterion_id(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={
                    "criterion_scores": [
                        {"criterion_id": "tone", "score": 80, "rationale": "r"},
                        {"criterion_id": "tone", "score": 90, "rationale": "r"},
                    ],
                    "score": 85,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_rubric_criterion_missing_from_output(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1), _rubric_item("completeness", 1)]},
                output={
                    "criterion_scores": [{"criterion_id": "tone", "score": 80, "rationale": "r"}],
                    "score": 80,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_malformed_criterion_scores(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={"criterion_scores": "nope", "score": 80, "strengths": [], "gaps": []},
            )

    def test_rejects_non_mapping_criterion_score_entry(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={"criterion_scores": ["nope"], "score": 80, "strengths": [], "gaps": []},
            )

    def test_rejects_unhashable_criterion_id(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={
                    "criterion_scores": [{"criterion_id": ["tone"], "score": 80, "rationale": "r"}],
                    "score": 80,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_non_finite_criterion_score(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={
                    "criterion_scores": [
                        {"criterion_id": "tone", "score": float("nan"), "rationale": "r"}
                    ],
                    "score": 80,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_missing_aggregate_score(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={
                    "criterion_scores": [{"criterion_id": "tone", "score": 80, "rationale": "r"}],
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_zero_total_weight(self) -> None:
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 0)]},
                output={
                    "criterion_scores": [{"criterion_id": "tone", "score": 80, "rationale": "r"}],
                    "score": 80,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_ignores_when_rubric_missing_from_input(self) -> None:
        self.validator.validate(input_payload={}, output=self._output(0))

    def test_duplicate_rubric_id_weight_counted_once_in_denominator(self) -> None:
        """In production ScoreMatchByRubricInputValidator always rejects duplicate rubric
        ids before this cross-validator runs, but the cross-validator must stay correct on
        its own: a duplicate id must not inflate total_weight past what rubric_weights (the
        deduplicated numerator source) actually uses."""
        self.validator.validate(
            input_payload={
                "rubric": [_rubric_item("tone", 1), _rubric_item("tone", 3), _rubric_item("completeness", 1)]
            },
            output={
                "criterion_scores": [
                    {"criterion_id": "tone", "score": 100, "rationale": "r"},
                    {"criterion_id": "completeness", "score": 0, "rationale": "r"},
                ],
                "score": 75,
                "strengths": [],
                "gaps": [],
            },
        )

    def test_truncates_rejected_criterion_id_in_error_reason(self) -> None:
        overlong_id = "x" * 500
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", 1)]},
                output={
                    "criterion_scores": [{"criterion_id": overlong_id, "score": 80, "rationale": "r"}],
                    "score": 80,
                    "strengths": [],
                    "gaps": [],
                },
            )
        assert len(exc_info.value.reason) < len(overlong_id)
        assert exc_info.value.reason.endswith("...")


class TestScoreMatchByRubricAggregateToleranceMatchesPrompt:
    """Pins the prompt wording that `_SCORE_MATCH_AGGREGATE_TOLERANCE` (0.5) is derived
    from, so a prompt-side rounding-granularity change can't silently drift out of sync
    with the validator's tolerance (see the comment above the constant)."""

    def test_prompt_still_instructs_rounding_to_nearest_whole_number(self) -> None:
        prompt_path = (
            Path(__file__).resolve().parents[4]
            / "configs"
            / "kernel"
            / "products"
            / "kernel_demo"
            / "prompts"
            / "score_match_by_rubric.v1.md"
        )
        normalized = " ".join(prompt_path.read_text(encoding="utf-8").split())
        assert "rounded to the nearest whole number" in normalized


class TestScoreMatchByRubricCrossValidatorOverflow:
    def setup_method(self) -> None:
        self.validator = ScoreMatchByRubricCrossValidator()

    def test_rejects_when_extreme_weights_overflow_to_nan_expected_score(self) -> None:
        """Two individually-finite weights that overflow float64 once summed/multiplied
        must not silently bypass the aggregate check via `inf / inf = nan` (every
        comparison against `nan` is False in Python)."""
        huge_weight = 1.5e308
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={
                    "rubric": [
                        _rubric_item("tone", huge_weight),
                        _rubric_item("completeness", huge_weight),
                    ]
                },
                output={
                    "criterion_scores": [
                        {"criterion_id": "tone", "score": 100, "rationale": "r"},
                        {"criterion_id": "completeness", "score": 0, "rationale": "r"},
                    ],
                    "score": 0,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_single_non_finite_rubric_weight(self) -> None:
        """A weight of `inf` (e.g. from a JSON literal like `1e309` overflowing on parse)
        must not be silently dropped from rubric_weights - that would validate output
        against a rubric missing this criterion instead of rejecting the malformed input."""
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={
                    "rubric": [
                        _rubric_item("tone", float("inf")),
                        _rubric_item("completeness", 1),
                    ]
                },
                output={
                    "criterion_scores": [
                        {"criterion_id": "tone", "score": 100, "rationale": "r"},
                        {"criterion_id": "completeness", "score": 0, "rationale": "r"},
                    ],
                    "score": 50,
                    "strengths": [],
                    "gaps": [],
                },
            )

    def test_rejects_when_every_rubric_weight_is_non_finite(self) -> None:
        """If every weight overflows, rubric_weights would be empty and the old code
        returned early - skipping coverage/aggregate checks entirely instead of failing
        closed."""
        with pytest.raises(StructuredOutputValidationError):
            self.validator.validate(
                input_payload={"rubric": [_rubric_item("tone", float("inf"))]},
                output={
                    "criterion_scores": [{"criterion_id": "tone", "score": 100, "rationale": "r"}],
                    "score": 999999,
                    "strengths": [],
                    "gaps": [],
                },
            )


# ANY-630 placeholder contract, one corpus for A06 and A07 in every output format: a new case from
# a review or live output is one more row here, not one more test.
_SLOT_LABELS = [
    "Your Name",
    "your name",
    "Contact Information",
    "Client Name",
    "Client's Name",
    "Client\u2019s Name",
    "Project Name",
    "Project Description",
    "Price",
    "Project Price",
    "Deadline",
    "Insert date",
    "Your Full Name Here",
    "Your Name Here",
    "Name of your company",
    "Date and Time",
    # Blank values and separators (code review #4).
    "Price:",
    "Your Name: ____",
    "YOUR_NAME",
    "Client-Name",
    "e-mail",
    "Your Name\u200b",
    "Your Full Legal Name and Contact Information and Phone Number Here",
    "Ваше имя",
    "Имя клиента",
    "Контактные данные",
    "Укажите срок",
    "Дата оплаты",
]
_PROSE_LABELS = [
    "sic",
    "FYI",
    "Draft",
    "Here",
    "A",
    "x",
    " ",
    "1",
    "1, 2",
    "...",
    "\u2026",
    "Add-on",
    "Project X",
    "Project brief",
    "Client update",
    "Your request was received",
    "Price is fixed",
    "Deadline has moved",
    # Filled values (code review #4).
    "Price: $100",
    "Date: 2026-10-24",
    "Rate: 5%",
    "Phone: +1 (415) 555-0100",
    "Name 2",
    "Цена фиксирована",
    "Ваш запрос получен",
]


def _slot_spellings(label: str, text_format: str) -> list[str]:
    """Ways the reader still sees "[label]" in `text_format`."""
    if text_format == "markdown":
        head, _, tail = label.rpartition(" ")
        split = f"[{head} *{tail}*]" if head else f"[*{label}*]"
        spellings = [f"[{label}]", f"**[{label}]**", f"[**{label}**]", split, f"\\[{label}\\]"]
        if head:
            # Raw HTML in Markdown: hidden code marks no boundary (code review #6).
            spellings.append(f"[{head}<template><code>x</code></template> {tail}]")
        return spellings
    if text_format == "html":
        head, _, tail = label.partition(" ")
        spellings = [f"[{label}]", f"[<b>{label}</b>]", f"&#91;{label}&#93;"]
        if tail:
            # A visible line break or block boundary inside the brackets (code review #4).
            spellings += [
                f"[{head}<br>{tail}]",
                f"[{head}</p><p>{tail}]",
                # Hidden content marks no boundary (code review #6), nor does a stray end tag.
                f"[{head}<template><code>x</code></template> {tail}]",
                f"[{head}<script>x<br>y</script> {tail}]",
                f"[{head}</code> {tail}]",
            ]
        return spellings
    return [f"[{label}]"]


def _message(text_format: str, fragment: str) -> str:
    if text_format == "html":
        return f"<p>Best regards,</p><p>{fragment}</p>"
    return f"Best regards,\n\n{fragment}"


def _validate_placeholder_case(atom: str, text_format: str, text: str, **extra: Any) -> None:
    if atom == "a07":
        ComposeReplyCrossValidator().validate(
            input_payload={
                "constraints": {"output_format": text_format},
                **extra.get("payload", {}),
            },
            output={"text": text, **extra.get("output", {})},
        )
    else:
        PersuasiveTextCrossValidator().validate(
            input_payload={"constraints": {"format": text_format}, **extra.get("payload", {})},
            output={"text": text},
        )


_ATOMS = ["a06", "a07"]
_FORMATS = ["plain_text", "markdown", "html"]


class TestUnfilledPlaceholder:
    @pytest.mark.parametrize("atom", _ATOMS)
    @pytest.mark.parametrize("text_format", _FORMATS)
    @pytest.mark.parametrize("label", _SLOT_LABELS)
    def test_rejects_slot(self, atom: str, text_format: str, label: str) -> None:
        for spelling in _slot_spellings(label, text_format):
            with pytest.raises(StructuredOutputValidationError) as exc:
                _validate_placeholder_case(atom, text_format, _message(text_format, spelling))
            assert "text_contains_unfilled_placeholder" in exc.value.reason, spelling

    @pytest.mark.parametrize("atom", _ATOMS)
    @pytest.mark.parametrize("text_format", _FORMATS)
    @pytest.mark.parametrize("label", _PROSE_LABELS)
    def test_accepts_prose(self, atom: str, text_format: str, label: str) -> None:
        text = _message(text_format, f"He wrote [{label}] here.")
        _validate_placeholder_case(atom, text_format, text)

    @pytest.mark.parametrize("atom", _ATOMS)
    @pytest.mark.parametrize(
        ("text_format", "text"),
        [
            # Genuine links lose their brackets; code is not message text.
            ("markdown", "Read [Your Name](https://example.com)."),
            ("markdown", "Read [Your Name][n].\n\n[n]: https://example.com"),
            ("markdown", "Read [Your Name].\n\n[your  name]: https://example.com"),
            ("markdown", "Use `[Your Name]` as the token."),
            ("markdown", "```\n[Your Name]\n```"),
            ("html", "<p>Use <code>[Your Name]</code> as the token.</p>"),
            ("html", "<pre>[Your Name]</pre>"),
            # Visible code inside the brackets still breaks the label.
            ("html", "<p>Dear [Your <code>x</code> Name],</p>"),
            ("markdown", "Dear [Your `x` Name],"),
        ],
    )
    def test_accepts_links_and_code(self, atom: str, text_format: str, text: str) -> None:
        _validate_placeholder_case(atom, text_format, text)

    @pytest.mark.parametrize("atom", _ATOMS)
    @pytest.mark.parametrize(
        "text",
        [
            # Not a link: a definition without a destination, an undefined reference.
            "Dear [Client Name], thanks.\n\n[Client Name]:",
            "Dear [Client Name][missing], thanks.",
        ],
    )
    def test_rejects_malformed_reference(self, atom: str, text: str) -> None:
        with pytest.raises(StructuredOutputValidationError) as exc:
            _validate_placeholder_case(atom, "markdown", text)
        assert "text_contains_unfilled_placeholder" in exc.value.reason

    def test_rejects_slot_in_call_to_action(self) -> None:
        with pytest.raises(StructuredOutputValidationError) as exc:
            _validate_placeholder_case(
                "a07", "plain_text", "Fine.", output={"call_to_action": "Call [Your Name]"}
            )
        assert "call_to_action_contains_unfilled_placeholder" in exc.value.reason

    # A slot the caller's own input already carries is still unfilled (code review #1, P1).
    @pytest.mark.parametrize(
        ("atom", "payload"),
        [
            ("a06", {"context": "Sign as [Your Name]"}),
            ("a07", {"situation": "Write to [Your Name]"}),
        ],
    )
    def test_rejects_slot_present_in_input(self, atom: str, payload: dict) -> None:
        with pytest.raises(StructuredOutputValidationError) as exc:
            _validate_placeholder_case(
                atom, "plain_text", "Dear [Your Name], thanks.", payload=payload
            )
        assert "text_contains_unfilled_placeholder" in exc.value.reason


LANGUAGE_MESSAGES = {
    "en": "Please confirm the payment currency.",
    "ru": "Уточните валюту платежа.",
    "es": "Indique la moneda del pago.",
    "fr": "Veuillez préciser la devise.",
    "de": "Bitte geben Sie die Währung an.",
    "it": "Indica la valuta del pagamento.",
    "pt": "Indique a moeda do pagamento.",
    "nl": "Kunt u de valuta van de betaling bevestigen?",
    "fi": "Kerro maksun valuutta.",
    "zh": "请确认付款币种。",
}


def _validate_native_clarification(payload: dict, locale: str) -> None:
    output = {"text": LANGUAGE_MESSAGES[locale]}
    validator = PersuasiveTextCrossValidator()
    if locale != "es":
        validator.validate(input_payload=payload, output=output)
        return
    with pytest.raises(ContextualReviewRequired) as exc:
        validator.validate(input_payload=payload, output=output)
    item, = exc.value.literals
    assert (item.fragment, item.expected, item.review_kind) == (
        "Indique la moneda del pago", "es", "short_fragment",
    )
    require_affirmative_review(
        '{"decisions":[{"id":0,"role":"expected_language"}]}', exc.value.literals,
    )


@pytest.mark.parametrize("locale", LANGUAGE_MESSAGES)
def test_language_guard_accepts_short_native_clarifications(locale: str) -> None:
    text = LANGUAGE_MESSAGES[locale]
    validator = PersuasiveTextCrossValidator()
    payload = {
        "context": {"notes": text},
        "constraints": {"language_source_field": "notes", "language": locale},
    }
    _validate_native_clarification(payload, locale)
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(
            input_payload=payload,
            output={"text": LANGUAGE_MESSAGES["ru" if locale == "en" else "en"]},
        )
    assert f"expected_{locale}" in exc.value.reason


@pytest.mark.parametrize(
    ("notes", "constraints", "expected"),
    [
        ("I need the agreed deposit before starting the project", {"fallback_language": "ru"}, "en"),
        ("Necesito un anticipo para empezar el proyecto de diseño.", {"fallback_language": "en"}, "es"),
        ("asdf ;;;; 12345 !!!", {"fallback_language": "ru"}, "ru"),
        ("15 000 RUB", {}, "en"),
        ("Need deposit", {"fallback_language": "ru", "language": "es-MX"}, "es"),
        ("I develop Python APIs with FastAPI for businesses that need reliable integrations.", {}, "en"),
    ],
)
def test_language_source_precedence(notes: str, constraints: dict, expected: str) -> None:
    _validate_native_clarification(
        {
            "context": {"notes": notes},
            "constraints": {"language_source_field": "notes", **constraints},
        },
        expected,
    )


def test_unresolved_source_does_not_use_fallback() -> None:
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "context": {"notes": "Python, React, AWS, API"},
                "constraints": {"language_source_field": "notes", "fallback_language": "en"},
            },
            output={"text": LANGUAGE_MESSAGES["en"]},
        )
    assert "language_source_unresolved" in exc.value.reason


@pytest.mark.parametrize("format", ["plain_text", "html", "markdown"])
def test_language_guard_rejects_foreign_passage(format: str) -> None:
    text = "I can send the invoice with all the payment details. " + LANGUAGE_MESSAGES["es"]
    if format == "html":
        text = f"<p>{text}</p>"
    elif format == "markdown":
        text = f"**{text}**"
    with pytest.raises(StructuredOutputValidationError):
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "context": {"notes": "I need the agreed deposit before starting the project"},
                "constraints": {"language_source_field": "notes", "format": format},
            },
            output={"text": text},
        )


def test_every_gap_checked_independently_of_grounded_evidence() -> None:
    validator = DetectIssuesByTaxonomyCrossValidator()
    payload = {
        "source_text": "Must have experience with HubSpot CRM.",
        "context": "Разрабатываю сайты для малого бизнеса и местных магазинов.",
        "description_language_from_context": True,
    }
    gap = {
        "category": "experience_gap", "severity": "high",
        "description": "В профиле не указан опыт работы с HubSpot CRM.",
        "evidence": "Must have experience with HubSpot CRM",
    }
    validator.validate(input_payload=payload, output={"issues": []})
    validator.validate(input_payload=payload, output={"issues": [gap]})
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(
            input_payload=payload,
            output={"issues": [gap, {"category": "experience_gap", "severity": "high",
                                    "description": "No HubSpot experience is stated."}]},
        )
    assert "issues[1].description" in exc.value.reason


def test_missing_task_recovers_profile_language() -> None:
    payload = {
        "context": {"task": "asdf",
                    "profile": "Разрабатываю сайты для малого бизнеса и местных магазинов."},
        "constraints": {
            "language_source_field": "task",
            "language_recovery": {"claim_categories": ["missing_task_description", "missing_profile_information"], "source_field": "profile"},
            "claims_to_avoid": [{"category": "missing_task_description", "description": "Нет задачи."}],
        },
    }
    PersuasiveTextCrossValidator().validate(
        input_payload=payload, output={"text": "Пожалуйста, опишите задачу подробнее."},
    )


@pytest.mark.parametrize("tail", ["Muchas gracias.", "Merci beaucoup.", "请确认付款币种。"])
def test_language_guard_rejects_short_foreign_sentence(tail: str) -> None:
    with pytest.raises(StructuredOutputValidationError):
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "context": {"notes": "I need the agreed deposit before starting the project"},
                "constraints": {"language_source_field": "notes"},
            },
            output={"text": "Please confirm the payment currency. " + tail},
        )


def test_language_guard_allows_grounded_foreign_quote_inside_sentence() -> None:
    PersuasiveTextCrossValidator().validate(
        input_payload={
            "context": {"notes": "Please confirm the payment details. Client wrote: Necesito un anticipo."},
            "constraints": {"language_source_field": "notes", "language": "en"},
        },
        output={"text": 'The client wrote "Necesito un anticipo." Please confirm the payment currency.'},
    )


@pytest.mark.parametrize(
    ("task", "profile", "override", "expected"),
    [
        ("Please build a website for our local business.",
         "Разрабатываю сайты для бизнеса.", None, "en"),
        ("Нужно сделать сайт для нашей новой компании.",
         "I build websites for businesses.", None, "ru"),
        ("Please build a website.", "Разрабатываю сайты для бизнеса.", "es-MX", "es"),
        ("Please build a website.", "I build websites for businesses.", "fi-FI", "fi"),
    ],
)
def test_proposal_text_language_is_independent_of_profile(task, profile, override, expected) -> None:
    constraints = {"language_source_field": "task_text"}
    if override:
        constraints["language"] = override
    payload = {
        "context": {"task_text": task, "freelancer_positioning": profile},
        "constraints": constraints,
    }
    validator = PersuasiveTextCrossValidator()
    _validate_native_clarification(payload, expected)
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload=payload, output={"text": LANGUAGE_MESSAGES["ru" if expected == "en" else "en"]})


@pytest.mark.parametrize(
    ("task", "profile", "description"),
    [
        ("Please build a website for our local business.", "asdf",
         "Add information about your skills or experience."),
        ("Нужно сделать сайт для нашей новой компании.", "asdf",
         "Укажите информацию о вашем опыте."),
        ("asdf", "12345", "Add information about your skills or experience."),
    ],
)
def test_missing_profile_notice_uses_task_then_english(task, profile, description) -> None:
    DetectIssuesByTaxonomyCrossValidator().validate(
        input_payload={"source_text": task, "context": profile,
                       "notice_categories": ["missing_task_description", "missing_profile_information"],
                       "description_language_from_context": True},
        output={"issues": [{"category": "missing_profile_information", "severity": "high",
                            "description": description}]},
    )


def test_language_checks_are_opt_in() -> None:
    PersuasiveTextCrossValidator().validate(
        input_payload={"context": {"notes": "Need deposit"}, "constraints": {"language": "en"}},
        output={"text": LANGUAGE_MESSAGES["es"]},
    )
    DetectIssuesByTaxonomyCrossValidator().validate(
        input_payload={"source_text": "Please build a website.", "context": "I build websites."},
        output={"issues": [{"category": "experience_gap", "description": LANGUAGE_MESSAGES["es"],
                            "severity": "high"}]},
    )


@pytest.mark.parametrize(
    ("locale", "text", "valid"),
    [
        ("no", "Vennligst bekreft hvilken valuta du vil bruke til betalingen.", True),
        ("no-NO", "Ver venleg og stadfest kva valuta du vil nytte til betalinga.", True),
        ("nb", "Vennligst bekreft hvilken valuta du vil bruke til betalingen.", True),
        ("nn", "Ver venleg og stadfest kva valuta du vil nytte til betalinga.", True),
        ("nb", "Ver venleg og stadfest kva valuta du vil nytte til betalinga.", False),
        ("nn", "Vennligst bekreft hvilken valuta du vil bruke til betalingen.", False),
        ("no", "Please confirm the payment currency.", False),
        (
            "no",
            "Vennligst bekreft hvilken valuta du vil bruke til betalingen. "
            "Please confirm the payment currency.",
            False,
        ),
    ],
)
@pytest.mark.parametrize("source_field", ["task_text", "notes"])
@pytest.mark.parametrize("language_field", ["language", "fallback_language"])
def test_norwegian_macrolanguage_preserves_specific_variants(
    locale: str, text: str, valid: bool, source_field: str, language_field: str,
) -> None:
    payload = {
        "context": {
            source_field: "Please write a message." if language_field == "language" else "asdf",
        },
        "constraints": {"language_source_field": source_field, language_field: locale},
    }
    validator = PersuasiveTextCrossValidator()
    if valid:
        validator.validate(input_payload=payload, output={"text": text})
    else:
        with pytest.raises(StructuredOutputValidationError):
            validator.validate(input_payload=payload, output={"text": text})


@pytest.mark.parametrize(
    ("task", "description"),
    [
        ("asdf", "Please describe the client task in more detail."),
        ("Здравствуйте, надеюсь, у вас всё хорошо.", "Пожалуйста, опишите задачу клиента подробнее."),
    ],
)
def test_missing_task_notice_uses_task_language_when_profile_is_unresolved(
    task: str, description: str,
) -> None:
    validator = DetectIssuesByTaxonomyCrossValidator()
    payload = {
        "source_text": task,
        "context": "Python, React, AWS, API",
        "notice_categories": ["missing_task_description", "missing_profile_information"],
                       "description_language_from_context": True,
    }
    notice = {"category": "missing_task_description", "severity": "high", "description": description}
    validator.validate(input_payload=payload, output={"issues": [notice]})
    other = {**notice, "category": "experience_gap"}
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        validator.validate(input_payload=payload, output={"issues": [other]})
    assert "language_source_unresolved:context" in exc.value.reason
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(input_payload=payload, output={"issues": [notice, other]})
    assert exc.value.reason == "mixed_missing_input_and_ordinary_issues"
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(
            input_payload=payload,
            output={"issues": [{**notice, "description": "Por favor, describe la tarea del cliente."}]},
        )


def test_missing_task_recovery_allows_unresolved_task_only_for_notices() -> None:
    payload = {
        "context": {"task": "website", "profile": "Python, React, AWS, API"},
        "constraints": {
            "language_source_field": "task",
            "language_recovery": {"claim_categories": ["missing_task_description", "missing_profile_information"], "source_field": "profile"},
            "claims_to_avoid": [{"category": "missing_task_description", "description": "Describe the task."}],
        },
    }
    validator = PersuasiveTextCrossValidator()
    output = {"text": "Please describe the client task in more detail."}
    validator.validate(input_payload=payload, output=output)
    for claims in ([], [{"category": "experience_gap"}], [
        *payload["constraints"]["claims_to_avoid"], {"category": "experience_gap"},
    ]):
        with pytest.raises(LanguageSourceUnresolvedError, match="Choose a language"):
            validator.validate(
                input_payload={**payload, "constraints": {
                    **payload["constraints"], "claims_to_avoid": claims,
                }},
                output=output,
            )


@pytest.mark.parametrize("currency", [
    "USD", "EUR", "RUB", "GBP", "CAD", "AUD", "CHF", "JPY", "CNY", "INR",
    "BRL", "MXN", "PLN", "SEK", "NOK", "DKK", "UAH", "KZT", "AED",
    "NZD", "HKD", "TRY", "SGD", "ZAR", "IDR", "ILS", "SAR",
])
@pytest.mark.parametrize("case", [str.upper, str.lower, str.title])
@pytest.mark.parametrize("amount", ["15 000 {code}", "{code} 1,500.50", "15000{code}"])
def test_currency_only_notes_are_language_neutral(currency, case, amount) -> None:
    payload = {
        "context": {"notes": amount.format(code=case(currency))},
        "constraints": {"language_source_field": "notes", "fallback_language": "ru"},
    }
    validator = PersuasiveTextCrossValidator()
    validator.validate(input_payload=payload, output={"text": LANGUAGE_MESSAGES["ru"]})
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload=payload, output={"text": LANGUAGE_MESSAGES["en"]})


@pytest.mark.parametrize("notes", [
    "Need a deposit of 15 000 eur before starting the agreed project",
    "Need a deposit of 15 000 EUR before starting the agreed project",
    "Please rub the surface gently before applying the protective coating.",
    "Please try to confirm the agreed payment.",
    "All prices include tax and are shown in the final invoice.",
])
def test_authored_prose_with_currency_like_tokens_does_not_use_ui_fallback(notes: str) -> None:
    PersuasiveTextCrossValidator().validate(
        input_payload={
            "context": {"notes": notes},
            "constraints": {"language_source_field": "notes", "fallback_language": "ru"},
        },
        output={"text": LANGUAGE_MESSAGES["en"]},
    )


@pytest.mark.parametrize("separator", [
    "; ", ";", " — ", "—", " – ", ", ", ": ", ":", " / ", "；", "，", " (", " | ", " → ",
])
@pytest.mark.parametrize("tail", [
    "Muchas gracias", "MUCHAS GRACIAS", "Necesito un anticipo", "Merci beaucoup",
    "请确认付款币种", "Gracias", "Уточните валюту платежа",
    "Bitte geben Sie die Währung an", "Indica la valuta del pagamento",
    "Indique a moeda do pagamento", "Kunt u de valuta van de betaling bevestigen",
])
def test_separated_foreign_clause_never_becomes_copyable(separator: str, tail: str) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language

    text = "Please confirm the payment currency" + separator + tail
    if separator == " (":
        text += ")"
    with pytest.raises(StructuredOutputValidationError):
        require_language(text, "en", field="text")


@pytest.mark.parametrize(
    ("text", "language", "sources"),
    [
        ("Здравствуйте! Уточните, пожалуйста, в какой валюте указана сумма 10. Буду ждать вашего подтверждения в ответе.", "ru", ()),
        ("I will review keyboard use, focus, labels and contrast against WCAG 2.2 AA; the report will include reproduction steps.", "en", ()),
        ("Please pay the deposit; I'll send payment details in a separate invoice.", "en", ()),
        ("Veuillez confirmer la devise du paiement ; les coordonnées de paiement figureront sur une facture séparée.", "fr", ()),
        ("Bitte bestätigen Sie die Währung der Zahlung; die Zahlungsdaten stehen auf einer separaten Rechnung.", "de", ()),
        ("Per favore, confermi la valuta del pagamento; i dati di pagamento saranno indicati in una fattura separata.", "it", ()),
        ("Por favor, confirme a moeda do pagamento; os dados bancários serão enviados numa fatura separada.", "pt", ()),
        ("Kunt u de valuta van de betaling bevestigen; de betalingsgegevens staan op een aparte factuur.", "nl", ()),
    ],
)
def test_same_language_clauses_and_token_joiners_are_preserved(
    text: str, language: str, sources: tuple[str, ...]
) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language

    require_language(text, language, field="text", sources=sources)


def test_gap_description_rejects_foreign_clause() -> None:
    with pytest.raises(StructuredOutputValidationError):
        DetectIssuesByTaxonomyCrossValidator().validate(
            input_payload={
                "source_text": "Please integrate our forms with HubSpot.",
                "context": "I build websites for small businesses.",
                "description_language_from_context": True,
            },
            output={"issues": [{
                "category": "experience_gap", "severity": "high",
                "description": "No HubSpot integration experience is stated; Muchas gracias",
            }]},
        )


@pytest.mark.parametrize(
    ("notes", "language"),
    [
        ("Please pay 500 nok before we start work on the project.", "en"),
        ("Please pay 500 NOK before we start work on the project.", "en"),
        ("Necesito 15000 chf de anticipo para empezar el trabajo en el proyecto.", "es"),
        ("Necesito 15000 CHF de anticipo para empezar el trabajo en el proyecto.", "es"),
        ("Necesito 15000 nok de anticipo para empezar el trabajo en el proyecto.", "es"),
        ("Necesito 15000 NOK de anticipo para empezar el trabajo en el proyecto.", "es"),
    ],
)
def test_amount_currency_casing_does_not_bias_authored_language(notes: str, language: str) -> None:
    _validate_native_clarification(
        {
            "context": {"notes": notes},
            "constraints": {"language_source_field": "notes", "fallback_language": "ru"},
        },
        language,
    )


def test_currency_only_output_is_not_authored_language() -> None:
    with pytest.raises(StructuredOutputValidationError):
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "context": {"notes": "Please confirm the payment currency."},
                "constraints": {"language_source_field": "notes", "language": "fr"},
            },
            output={"text": "15 000 eur"},
        )


@pytest.mark.parametrize("name", [
    "François", "München", "Мария", "张伟", "Café de Paris", "José García", "Søren",
    "O’Connor", "Anne-Marie",
])
@pytest.mark.parametrize("label", ["Client name:", "Name:", "Signature:", "Signed:"])
@pytest.mark.parametrize("greeting", [
    "Hello {name},\n\n", "Hello, {name},\n\n", "{name}, hello.\n\n",
    "Hello, {name}, ",
    "Hello, {name}\n\n",
])
def test_grounded_names_are_not_foreign_clauses(name: str, label: str, greeting: str) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import _without_declared_names

    source = f"{label} {name}. Please request the agreed deposit before starting the project."
    text = greeting.format(name=name) + "Please confirm the payment currency."
    if label == "Name:":
        # A generic Name may denote the project, not the person. It cannot ground a greeting.
        assert _without_declared_names(text, (source,), "en") == text
        text = "Please confirm the payment currency."
    PersuasiveTextCrossValidator().validate(
        input_payload={
            "context": {"notes": source},
            "constraints": {"language_source_field": "notes"},
        },
        output={"text": text},
    )


@pytest.mark.parametrize("text", [
    "Bonjour François,\n\nPlease confirm the payment currency.",
    "Hello François,\n\nPlease confirm the payment currency; Muchas Gracias.",
    "Hello François,\n\nPor favor, confirma la moneda del pago.",
    "Hello Françoisville,\n\nPlease confirm the payment currency.",
])
def test_declared_name_does_not_exempt_other_language_evidence(text: str) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language

    with pytest.raises(StructuredOutputValidationError):
        require_language(
            text, "en", field="text",
            sources=("Client name: François. Please request the agreed deposit before starting the project.",),
        )


@pytest.mark.parametrize("foreign_text", [
    "Muchas gracias", "MUCHAS GRACIAS", "Muchas Gracias",
    "Bitte Bestätigen", "Merci Beaucoup", "Por Favor",
])
def test_grounded_prose_is_not_treated_as_a_name_without_quotation(foreign_text: str) -> None:
    with pytest.raises(StructuredOutputValidationError):
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "context": {"notes": f"Please confirm the currency. Client wrote: {foreign_text}"},
                "constraints": {"language_source_field": "notes", "language": "en"},
            },
            output={"text": f"Please confirm the payment currency; {foreign_text}"},
        )


@pytest.mark.parametrize("notes", ["try", "all", "eur", "rub", "Mad"])
def test_bare_case_ambiguous_currency_codes_do_not_enable_fallback(notes: str) -> None:
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        PersuasiveTextCrossValidator().validate(
            input_payload={
                "context": {"notes": notes},
                "constraints": {"language_source_field": "notes", "fallback_language": "ru"},
            },
            output={"text": LANGUAGE_MESSAGES["ru"]},
        )
    assert "language_source_unresolved:notes" in exc.value.reason


def test_all_iso_4217_codes_are_neutral_in_monetary_context() -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import (
        _CURRENCIES, _language_evidence, source_language,
    )

    assert len(_CURRENCIES) == 178
    for code in _CURRENCIES:
        assert source_language(code, field="notes") is None
        for token in (code, code.lower(), code.title()):
            for amount in (f"15 000 {token}", f"{token} 1,500.50", f"15000{token}",
                           f"{token}15000", f"+$15000 {token}"):
                assert source_language(amount, field="notes") is None, amount
                assert _language_evidence(f"Please pay {amount}.") == (
                    f"Please pay {amount.replace(token, ' ' * len(token))}."
                ), amount


def test_brief_clause_does_not_use_a_detector_without_target_language() -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import (
        _brief_fragment_conflicts,
    )

    # "Ka kopo" is Tswana ("please"); the secondary detector has no Tswana model.
    assert not _brief_fragment_conflicts("Ka kopo", "tn")


@pytest.mark.parametrize("label", ["Client:", "Client name:", "Name:", "клиент —"])
@pytest.mark.parametrize("name", ["José García", "Søren", "张伟"])
def test_explicit_name_does_not_determine_source_language(label: str, name: str) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    assert source_language(f"{label} {name}. Please request the agreed deposit before starting the project.", field="notes") == "en"
    if label == "Client name:":
        assert source_language(f"{label} {name}", field="notes") is None
    else:
        with pytest.raises(LanguageSourceUnresolvedError):
            source_language(f"{label} {name}", field="notes")



@pytest.mark.parametrize("name", ["François", "José García", "张伟"])
@pytest.mark.parametrize(("language", "greeting", "body"), [
    ("ru", "Здравствуйте, {name}!", "Пожалуйста, уточните валюту платежа."),
    ("ru", "{name}, здравствуйте.", "Пожалуйста, уточните валюту платежа."),
    ("es", "Hola, {name}:", "Por favor, confirma la moneda del pago."),
])
def test_declared_names_in_other_language_greetings(name, language, greeting, body) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language

    require_language(
        greeting.format(name=name) + "\n\n" + body, language,
        field="text", sources=(f"Client name: {name}. Please confirm the currency.",),
    )


@pytest.mark.parametrize("text", [
    "Hello Françoisville,", "Hello François-Marie,", "Hello Jean-François,",
    "Hello Jean Françoisville,", "Hello XFrançois,", "Hello Françoise,",
])
def test_name_evidence_never_masks_part_of_a_larger_token(text: str) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import (
        _without_declared_names,
    )

    assert _without_declared_names(text, ("Client name: François. Please request the agreed deposit before starting the project.",), "en") == text



@pytest.mark.parametrize(("source", "expected"), [
    ("Client: Please request the agreed deposit before starting the project.", "en"),
    ("Client: Necesito un anticipo para empezar el proyecto de diseño.", "es"),
    ("клиент — Пожалуйста, уточните валюту платежа перед началом работы над проектом.", "ru"),
])
def test_client_speaker_prefix_does_not_erase_the_only_authored_request(source, expected) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    assert source_language(source, field="notes") == expected



@pytest.mark.parametrize("separator", ["; ", ", ", " — ", ".\n\n"])
@pytest.mark.parametrize("phrase", ["Muchas Gracias", "Merci Beaucoup", "Bitte Bestätigen"])
def test_client_speaker_label_does_not_exempt_foreign_body_clause(separator, phrase) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language

    with pytest.raises(StructuredOutputValidationError):
        require_language(
            "Please confirm the payment currency" + separator + phrase + ".",
            "en", field="text",
            sources=(f"Client: {phrase}. Please confirm the payment currency.",),
        )



@pytest.mark.parametrize(("speaker", "message", "language"), [
    ("Client:", "Necesito un anticipo para empezar el proyecto", "es"),
    ("Client:", "Necesito un anticipo para empezar el proyecto de diseño", "es"),
    ("Client:", "Quiero empezar", None),
    ("Client:", "Please request the agreed deposit before starting the project", "en"),
    ("Client:", "I need the agreed deposit before starting the project", "en"),
    ("клиент —", "Пожалуйста, уточните валюту платежа перед началом работы над проектом", "ru"),
    ("Client:", "Пожалуйста, уточните валюту платежа перед началом работы над проектом", "ru"),
])
@pytest.mark.parametrize("metadata", [
    "Amount: 100 EUR",
    "Total agreed payment amount: 100 EUR",
    "Amount: 100 EUR. Deadline: Friday",
    "Sum: 100 EUR; Preferred invoice date: 2026-12-01",
    "Montant total à payer: 100 EUR",
])
@pytest.mark.parametrize("separator", [". ", "; ", "\n"])
@pytest.mark.parametrize("metadata_first", [False, True])
def test_speaker_language_survives_structured_metadata(
    speaker, message, language, metadata, separator, metadata_first,
) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    fields = [f"{speaker} {message}", metadata]
    if metadata_first:
        fields.reverse()
    if language is None:
        with pytest.raises(LanguageSourceUnresolvedError) as exc:
            source_language(separator.join(fields) + ".", field="notes")
        assert "language_source_unresolved:notes" in exc.value.reason
    else:
        assert source_language(separator.join(fields) + ".", field="notes") == language


@pytest.mark.parametrize("message", [
    "Necesito un anticipo para empezar el proyecto de diseño: 100 EUR",
    "Necesito un anticipo para empezar el proyecto de diseño, por favor: 100 EUR",
    "Necesito un anticipo para empezar el proyecto de diseño, gracias: 100 EUR",
    "Hola, quiero empezar, necesito un anticipo para empezar el proyecto de diseño",
])
def test_complete_speaker_value_remains_language_evidence(message: str) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    assert source_language(f"Client: {message}. Deadline: Friday.", field="notes") == "es"


def test_ambiguous_speaker_value_does_not_inherit_metadata_language() -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        source_language("Client: website. Amount: 100 EUR.", field="notes")
    assert "language_source_unresolved:notes" in exc.value.reason


def test_unresolved_speaker_value_cannot_be_overridden_by_another_speaker() -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        source_language("Client: Quiero empezar. Client: Need deposit.", field="notes")
    assert "language_source_unresolved:notes" in exc.value.reason



def test_conflicting_textual_metadata_cannot_reverse_speaker_language() -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        source_language("Client: Quiero empezar. Date: Monday of next week.", field="notes")
    assert "language_source_unresolved:notes" in exc.value.reason



def test_ambiguous_inline_metadata_cannot_reverse_speaker_language() -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language

    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        source_language(
            "Client: Necesito un anticipo, Total agreed payment amount: 100 EUR.",
            field="notes",
        )
    assert "language_source_unresolved:notes" in exc.value.reason



@pytest.mark.parametrize("field", ["language", "fallback_language"])
@pytest.mark.parametrize("locale", ["km-KH", "kn-IN", "ml", "ne", "zz", "en\n", "EN", "en-us"])
def test_opted_in_language_validator_rejects_unsupported_locale_before_generation(field, locale):
    payload = {"constraints": {"language_source_field": "notes", field: locale}}
    with pytest.raises(ActionInputValidationError, match="unsupported"):
        PersuasiveTextInputValidator().validate(input_payload=payload)


@pytest.mark.parametrize("messages", [
    ("Necesito un anticipo para empezar el proyecto de diseño", "Please request the agreed deposit before starting the project"),
    ("Please request the agreed deposit before starting the project", "Necesito un anticipo para empezar el proyecto de diseño"),
    ("Necesito un anticipo para empezar el proyecto de diseño", "Please request the agreed deposit before starting the project", "Please confirm the currency"),
])
@pytest.mark.parametrize("separator", [". ", "; ", "\n", ", ", "；", "，"])
def test_independently_identified_speakers_must_agree(messages, separator):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        source_language(separator.join(f"Client: {message}" for message in messages), field="notes")
    assert "language_source_unresolved:notes" in exc.value.reason


@pytest.mark.parametrize("separator", [". ", "! ", "; ", "\n\n", ", "])
@pytest.mark.parametrize("opening", ["Muchas Gracias", "Please Muchas Gracias", "Muchas Gracias please"])
def test_bare_client_value_is_not_name_without_positive_greeting(opening, separator):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import _without_declared_names
    text = opening + separator + "Please confirm the payment currency."
    assert _without_declared_names(
        text, ("Client: Muchas Gracias. Please confirm the payment currency.",), "en",
    ) == text


@pytest.mark.parametrize(("task", "categories"), [
    ("Please build a website for our local business.", ["missing_profile_information"]),
    ("asdf", ["missing_task_description", "missing_profile_information"]),
    ("asdf", ["missing_profile_information", "missing_task_description"]),
])
def test_unresolved_profile_recovers_for_all_missing_input_notices(task, categories):
    messages = {
        "missing_task_description": "Please describe the client task in more detail.",
        "missing_profile_information": "Add information about your skills or experience.",
    }
    payload = {"source_text": task, "context": "website", "notice_categories": ["missing_task_description", "missing_profile_information"],
                       "description_language_from_context": True}
    issues = [{"category": category, "severity": "high", "description": messages[category]}
              for category in categories]
    validator = DetectIssuesByTaxonomyCrossValidator()
    validator.validate(input_payload=payload, output={"issues": issues})
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(
            input_payload=payload,
            output={"issues": [*issues, {"category": "experience_gap", "severity": "high",
                                        "description": "No experience is described."}]},
        )
    assert exc.value.reason == "mixed_missing_input_and_ordinary_issues"
    wrong = [{**issue, "description": "Por favor, describe tu experiencia profesional."}
             for issue in issues]
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload=payload, output={"issues": wrong})



@pytest.mark.parametrize("separator", [". ", "! ", "; ", "\n\n", ", "])
@pytest.mark.parametrize("phrase", ["Muchas Gracias", "Merci Beaucoup", "Bitte Bestätigen", "Por Favor", "NO HAY"])
def test_foreign_standalone_opening_cannot_become_copyable(separator: str, phrase: str) -> None:
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language

    with pytest.raises(StructuredOutputValidationError):
        require_language(
            phrase + separator + "Please confirm the payment currency.",
            "en", field="text", sources=(f"Client: {phrase}. Please confirm the currency.",),
        )


@pytest.mark.parametrize(("language", "greeting"), [
    ("en", "Hello"), ("en", "Hi"), ("ru", "Здравствуйте"), ("es", "Hola"),
    ("fr", "Bonjour"), ("de", "Hallo"), ("it", "Salve"), ("pt", "Olá"),
])
def test_source_address_name_exemption_requires_supported_greeting(language, greeting):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import _without_declared_names

    name = "张伟"
    text = f"{greeting}, {name}!\n\nPlease confirm the payment currency."
    evidence = _without_declared_names(text, (f"{name}, please confirm the payment currency.",), language)
    assert name not in evidence and greeting in evidence
    # A greeting in another language cannot justify masking for the target.
    other = "en" if language != "en" else "ru"
    assert _without_declared_names(text, (f"{name}, please confirm the payment currency.",), other) == text



@pytest.mark.parametrize("field", ["language", "fallback_language"])
def test_locale_preflight_does_not_narrow_non_opted_in_actions(field):
    PersuasiveTextInputValidator().validate(input_payload={"constraints": {field: "km-KH"}})


@pytest.mark.parametrize("locale", ["en", "es-MX", "no", "nb-NO", "nn", "fi-FI"])
@pytest.mark.parametrize("field", ["language", "fallback_language"])
def test_locale_preflight_admits_supported_locales(locale, field):
    PersuasiveTextInputValidator().validate(input_payload={
        "context": {"notes": "asdf"},
        "constraints": {"language_source_field": "notes", field: locale},
    })



@pytest.mark.parametrize(("language", "greeting", "body"), [
    ("fr", "Bonjour", "Veuillez confirmer la devise du paiement."),
    ("de", "Hallo", "Bitte bestätigen Sie die Währung der Zahlung."),
    ("it", "Salve", "Per favore, confermi la valuta del pagamento."),
    ("pt", "Olá", "Por favor, confirme a moeda do pagamento."),
])
def test_other_ui_languages_accept_named_greeting(language, greeting, body):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language
    require_language(
        f"{greeting}, 张伟!\n\n{body}", language, field="text", sources=("张伟, please confirm the payment currency.",),
    )


@pytest.mark.parametrize("gap", [" ", "\t", "\u00a0", ", "])
def test_greeting_name_boundary_uses_unicode_whitespace(gap):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import _without_declared_names
    text = f"Hello{gap}François,\n\nPlease confirm the currency."
    assert "François" not in _without_declared_names(text, ("François, we are starting the project.",), "en")



@pytest.mark.parametrize(("messages", "expected"), [
    (("I need the agreed deposit before starting the project", "Please request the agreed deposit before starting the project"), "en"),
    (("Necesito un anticipo para empezar el proyecto de diseño", "Quiero empezar"), None),
    (("Necesito un anticipo para empezar el proyecto de diseño",
      "Quiero empezar el trabajo en el proyecto"), "es"),
])
@pytest.mark.parametrize("separator", [". ", ", ", "; ", "\n"])
def test_agreeing_speakers_remain_valid(messages, expected, separator):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language
    source = separator.join(f"Client: {message}" for message in messages)
    if expected is None:
        with pytest.raises(LanguageSourceUnresolvedError) as exc:
            source_language(source + ". Amount: 100 EUR.", field="notes")
        assert "language_source_unresolved:notes" in exc.value.reason
    else:
        assert source_language(source + ". Amount: 100 EUR.", field="notes") == expected


def test_explicit_name_provenance_remains_available_outside_ui_languages():
    from anytoolai_platform_actions.structured_llm.cross_validation._language import _without_declared_names
    text = "Hei François,\n\nVahvista maksun valuutta."
    assert "François" not in _without_declared_names(text, ("Client name: François.",), "fi")
    assert _without_declared_names(text, ("Client: François.",), "fi") == text



@pytest.mark.parametrize("greeting", ["Hi", "Hello"])
@pytest.mark.parametrize("source", [
    "Elena, we are starting the design of your presentation.",
    "For Elena at Cedar Studio. Please request the agreed deposit.",
])
def test_source_direct_address_preserves_live_named_greeting(greeting, source):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language
    require_language(
        f"{greeting} Elena,\n\nPlease confirm the payment currency.",
        "en", field="text", sources=(source,),
    )


@pytest.mark.parametrize("source", [
    "Client wrote: Muchas Gracias.",
    "Muchas Gracias, please confirm the currency.",
    "The client mentioned Elena.",
])
def test_unlabelled_source_text_does_not_ground_arbitrary_name(source):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import _without_declared_names
    for value in ("Muchas Gracias", "Elena"):
        text = f"Hello {value},\n\nPlease confirm the currency."
        assert _without_declared_names(text, (source,), "en") == text



@pytest.mark.parametrize("source", ["Elena-Marie", "XElena", "Elena's"])
def test_grounded_greeting_does_not_match_partial_source_token(source):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import _without_declared_names
    text = "Hi Elena,\n\nPlease confirm the currency."
    assert _without_declared_names(text, (f"{source}, please confirm the currency.",), "en") == text



@pytest.mark.parametrize("notes", [
    "Client name: Elena. Amount: 100 EUR.",
    "Client name: Elena. 100 EUR.",
    "Client name: Elena",
    "Amount: 100 EUR.",
    "Due date: 2026-12-08. Amount: 100 EUR.",
    "Client: 100 EUR. Amount: 100 EUR.",
])
def test_confirmed_metadata_only_notes_use_fallback(notes):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    context = {"notes": notes, "amount": "100 EUR", "due_date": "2026-12-08"}
    assert persuasive_language(context, {
        "language_source_field": "notes",
        "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru",
    }) == "ru"


@pytest.mark.parametrize("notes", [
    "Client: Elena. Amount: 100 EUR.",
    "Client name: Elena. Montant: 100 EUR.",
    "Name: 张伟; Budget: 100 eur",
    "Client: Elena",
    "Client: website. Amount: 100 EUR.",
    "Client name: Elena. website",
    "Client name: Elena. Amount: 100 EUR. website",
    "Client name: Elena. Amount: 100 EUR. try",
    "Client: Elena. Client: website. Amount: 100 EUR.",
    "Client: Elena. Date: Monday of next week.",
    "Client: website. Date: Monday of next week.",
    "Client: Jean-François. Amount: 100 EUR.",
    "Pay: 100 EUR. Amount: 100 EUR.",
    "Client: Necesito un anticipo para empezar el proyecto de diseño. Client: Please request the agreed deposit before starting the project.",
])
def test_ambiguous_source_never_inherits_metadata_or_fallback_language(notes):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        persuasive_language({"notes": notes, "amount": "100 EUR"}, {
            "language_source_field": "notes",
            "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru",
        })
    assert "language_source_unresolved:notes" in exc.value.reason


@pytest.mark.parametrize(("notes", "expected"), [
    ("Client name: Elena. Please request the agreed deposit before starting the project. Amount: 100 EUR.", "en"),
    ("Client name: Elena. Necesito un anticipo para empezar el proyecto de diseño: 100 EUR.", "es"),
    ("Client: Necesito un anticipo para empezar el proyecto de diseño. Amount: 100 EUR.", "es"),
    ("Necesito un anticipo para empezar el proyecto de diseño: 100 EUR. Amount: 100 EUR.", "es"),
    ("Amount: 100 EUR. Necesito un anticipo para empezar el proyecto de diseño: 100 EUR.", "es"),
    ("Client: Elena. Please request the agreed deposit before starting the project. Amount: 100 EUR.", "en"),
    ("Client name: Elena. Пожалуйста, запросите предоплату перед началом работы над проектом. Amount: 100 EUR.", "ru"),
])
def test_authored_source_language_survives_metadata(notes, expected):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    assert persuasive_language({"notes": notes, "amount": "100 EUR"}, {
        "language_source_field": "notes",
        "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "de",
    }) == expected



def test_exact_typed_textual_metadata_duplicate_is_not_authored_language():
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    context = {"notes": "Due date: Monday of next week. Amount: 100 EUR.",
               "due_date": "Monday of next week", "amount": "100 EUR"}
    assert persuasive_language(context, {
        "language_source_field": "notes",
        "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru",
    }) == "ru"


@pytest.mark.parametrize(("notes", "language"), [
    ("Due date: Monday of next week. Necesito un anticipo para empezar el proyecto de diseño.", "es"),
    ("Amount: 100 EUR. I need the agreed deposit before starting the project: 100 EUR.", "en"),
    ("Client name: Elena. Request: Necesito un anticipo para empezar el proyecto de diseño.", "es"),
])
def test_typed_metadata_and_record_values_keep_authored_language(notes, language):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    assert persuasive_language(
        {"notes": notes, "amount": "100 EUR", "due_date": "Monday of next week"},
        {"language_source_field": "notes",
        "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru"},
    ) == language



@pytest.mark.parametrize(("notes", "date"), [
    ("Due date: Dec. 8, 2026. Amount: 100 EUR.", "Dec. 8, 2026"),
    ("Amount: 100 EUR, due date: Friday.", "Friday"),
    ("Amount — 100 EUR; Due date — Dec. 8, 2026", "Dec. 8, 2026"),
])
def test_exact_typed_metadata_preserves_full_value_before_sentence_splitting(notes, date):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    assert persuasive_language(
        {"notes": notes, "amount": "100 EUR", "due_date": date},
        {"language_source_field": "notes",
        "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru"},
    ) == "ru"


def test_typed_duplicate_does_not_erase_linguistic_continuation():
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    assert persuasive_language(
        {"notes": "Amount: 100 EUR, necesito un anticipo para empezar el proyecto de diseño.", "amount": "100 EUR"},
        {"language_source_field": "notes",
        "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru"},
    ) == "es"



def test_metadata_only_profile_is_not_evidence_for_experience_gaps():
    payload = {"source_text": "Please build a website for our local business.",
               "context": "Name: Elena. Amount: 100 EUR.",
               "notice_categories": ["missing_task_description", "missing_profile_information"],
                       "description_language_from_context": True}
    validator = DetectIssuesByTaxonomyCrossValidator()
    notice = {"category": "missing_profile_information", "severity": "high",
              "description": "Add information about your skills or experience."}
    validator.validate(input_payload=payload, output={"issues": [notice]})
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        validator.validate(input_payload=payload, output={"issues": [
            {**notice, "category": "experience_gap"},
        ]})
    assert "language_source_unresolved:context" in exc.value.reason



@pytest.mark.parametrize("notes", [
    "Due date: Monday of next week.",
    "Due date: Monday of next week. Amount: 100 EUR.",
    "Client name: Elena. Due date: Monday of next week.",
])
def test_unconfirmed_typed_text_data_cannot_supply_or_fallback_language(notes):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        persuasive_language(
            {"notes": notes, "due_date": "Friday", "amount": "100 EUR"},
            {"language_source_field": "notes",
            "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru"},
        )
    assert "language_source_unresolved:notes" in exc.value.reason


def test_unconfirmed_typed_data_does_not_override_independent_authored_prose():
    from anytoolai_platform_actions.structured_llm.cross_validation._language import persuasive_language
    assert persuasive_language(
        {"notes": "Due date: Monday of next week. Necesito un anticipo para empezar el proyecto de diseño.",
         "due_date": "Friday", "amount": "100 EUR"},
        {"language_source_field": "notes",
        "language_source_metadata_fields": ["amount", "due_date"], "fallback_language": "ru"},
    ) == "es"



@pytest.mark.parametrize("text", [
    "Предоплата за презентацию, клиент Елена.",
    "Предоплата за презентацию.",
    "Предоплата за дизайн сайта.",
    "Request deposit.",
    "I use browser devtools.",
    "Need deposit",
    "Necesito un anticipo.",
    "Client: Need deposit. Amount: 100 EUR.",
])
def test_wrong_short_source_votes_never_choose_a_target(text):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        source_language(text, field="notes")
    assert "language_source_unresolved:notes" in exc.value.reason


@pytest.mark.parametrize("phrase", ["Muchas Gracias", "Por Favor", "Merci Beaucoup", "Bitte Bestätigen"])
def test_bare_speaker_value_cannot_become_a_name_by_generated_greeting(phrase):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language
    with pytest.raises(StructuredOutputValidationError):
        require_language(
            f"Hello {phrase},\n\nPlease confirm the payment currency.",
            "en", field="text", sources=(f"Client: {phrase}. Please confirm the payment currency.",),
        )


@pytest.mark.parametrize("source", [
    "François, we are starting the design of your presentation.",
    "For François at Cedar Studio. Please confirm the payment currency.",
    "Please confirm the payment currency.\n\nRegards,\nFrançois",
    "Please confirm the payment currency.\nSignature: François",
])
def test_positive_source_identity_preserves_foreign_name_in_target_greeting(source):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language
    require_language("Hello François,\n\nPlease confirm the payment currency.",
                     "en", field="text", sources=(source,))



@pytest.mark.parametrize(("text", "expected"), [
    ("请确认付款币种。", "zh"),
    ("プロジェクト開始前に支払い通貨と金額を確認してください。", "ja"),
    ("กรุณายืนยันสกุลเงินและจำนวนเงินก่อนเริ่มโครงการ", "th"),
])
def test_unsegmented_script_can_prove_source_language(text, expected):
    from anytoolai_platform_actions.structured_llm.cross_validation._language import source_language
    assert source_language(text, field="notes") == expected



def test_signature_role_does_not_exempt_standalone_foreign_prose():
    from anytoolai_platform_actions.structured_llm.cross_validation._language import require_language
    with pytest.raises(StructuredOutputValidationError):
        require_language(
            "Muchas Gracias. Please confirm the payment currency.",
            "en", field="text", sources=("Please confirm the currency. Signature: Muchas Gracias.",),
        )


@pytest.mark.parametrize(("profile", "resolved"), [
    ("I build websites for small local businesses.", True),
    ("I use browser devtools.", False),
    ("Name: Elena. Amount: 100 EUR.", False),
])
@pytest.mark.parametrize("explicit", [None, "en"])
@pytest.mark.parametrize("outcome", ["empty", "ordinary", "notice", "mixed"])
def test_gap_language_eligibility_is_independent_of_issue_count(profile, resolved, explicit, outcome):
    payload = {
        "source_text": "Please build a website for our local business.",
        "context": profile,
        "notice_categories": ["missing_task_description", "missing_profile_information"],
                       "description_language_from_context": True,
        **({"description_language": explicit} if explicit else {}),
    }
    gap = {"category": "experience_gap", "severity": "high",
           "description": "No experience building websites is stated."}
    notice = {"category": "missing_profile_information", "severity": "high",
              "description": "Add information about your skills or experience."}
    issues = {"empty": [], "ordinary": [gap], "notice": [notice], "mixed": [gap, notice]}[outcome]
    validator = DetectIssuesByTaxonomyCrossValidator()
    if outcome in ("empty", "ordinary") and not (resolved or explicit):
        with pytest.raises(LanguageSourceUnresolvedError):
            validator.validate(input_payload=payload, output={"issues": issues})
    elif outcome == "mixed":
        with pytest.raises(StructuredOutputValidationError) as exc:
            validator.validate(input_payload=payload, output={"issues": issues})
        assert exc.value.reason == "mixed_missing_input_and_ordinary_issues"
    else:
        validator.validate(input_payload=payload, output={"issues": issues})


@pytest.mark.parametrize("field", ["notes", "task_text", "context"])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("source", [
    "Please request the agreed payment before beginning the project. "
    "NECESITO UN ANTICIPO PARA EMPEZAR EL PROYECTO.",
    "Please request the agreed deposit before starting the project, "
    "NECESITO UN ANTICIPO PARA EMPEZAR EL PROYECTO.",
    "Please request the agreed deposit before starting the project, "
    "Necesito un anticipo para empezar el proyecto.",
    "Solicita anticipo para diseño gráfico",
    "Diseña catálogo rápido",
    "Diseñé catálogos técnicos",
    "Diseña catálogo rápido pdf ui ux api",
    "Diseña catálogo rápido ALL TRY RUB",
    "Diseña catálogo rápido ACME1 ACME2 ACME3",
    "Crea un sitio web ID1 ID2 ID3",
    "Please try to confirm the payment.",
])
def test_canonical_source_eligibility_is_independent_of_case_padding_and_marks(field, form, source):
    with pytest.raises(LanguageSourceUnresolvedError):
        source_language(unicodedata.normalize(form, source), field=field)


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_declared_metadata_is_canonical_but_undeclared_siblings_are_not_metadata(form):
    date = unicodedata.normalize(form, "miércoles")
    context = {"notes": "Due date: miércoles.", "due_date": date}
    constraints = {"language_source_field": "notes", "fallback_language": "en"}
    with pytest.raises(LanguageSourceUnresolvedError):
        persuasive_language(context, constraints)
    assert persuasive_language(context, {
        **constraints, "language_source_metadata_fields": ["due_date"],
    }) == "en"
    with pytest.raises(LanguageSourceUnresolvedError):
        persuasive_language({"task": "Tone: warm", "tone": "warm"}, {
            "language_source_field": "task",
        })


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("upper", [False, True])
def test_projected_output_retains_independent_foreign_authored_clauses(form, upper):
    foreign = "Necesito un anticipo para empezar el proyecto de diseño."
    if upper:
        foreign = foreign.upper()
    text = "Please confirm the payment currency. " + foreign
    with pytest.raises(StructuredOutputValidationError):
        require_language(unicodedata.normalize(form, text), "en", field="text")


def test_role_masks_cannot_manufacture_amount_adjacency():
    raw = 'try "example" 100'
    grounded = 'try           100'
    assert _language_evidence(raw, grounded=grounded) == grounded
    assert _language_evidence('try 100') == '    100'
