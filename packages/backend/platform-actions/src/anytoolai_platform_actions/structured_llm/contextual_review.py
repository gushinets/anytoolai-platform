"""A local validation conflict that requires a bounded, independent data-role decision."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError

ReviewKind = Literal["grounded_literal", "short_fragment"]


@dataclass(frozen=True)
class LiteralSourceSpan:
    source_index: int
    raw_start: int
    raw_end: int


@dataclass(frozen=True)
class DisputedLiteral:
    field: str
    expected: str
    text: str
    fragment: str
    sources: tuple[str, ...]
    evidence_text: str
    span_start: int
    span_end: int
    raw_span_start: int
    raw_span_end: int
    source_spans: tuple[LiteralSourceSpan, ...]
    review_kind: ReviewKind = "grounded_literal"
    requires_authored_evidence: bool = False


class ContextualReviewRequired(StructuredOutputValidationError):
    def __init__(self, reason: str, literals: tuple[DisputedLiteral, ...]) -> None:
        super().__init__(reason=reason, error_type="ContextualReviewRequired")
        self.literals = literals


REVIEW_FIXTURE_KEY = "language_literal_review.uncertain"
MAX_REVIEW_ITEMS = 32
MAX_REVIEW_CHARS = 100_000


def review_input(literals: tuple[DisputedLiteral, ...]) -> str:
    payload = json.dumps(
        {"items": [{"id": index, **asdict(item)} for index, item in enumerate(literals)]},
        ensure_ascii=False,
    )
    if not literals or len(literals) > MAX_REVIEW_ITEMS or len(payload) > MAX_REVIEW_CHARS:
        raise review_rejected()
    return payload


def review_rejected() -> StructuredOutputValidationError:
    return StructuredOutputValidationError(
        reason="contextual_language_review_not_confirmed",
        error_type="ContextualLanguageReviewError",
    )


def _allowed_roles(expected: int | Sequence[DisputedLiteral]) -> tuple[frozenset[str], ...]:
    if isinstance(expected, int):
        return (frozenset(("neutral_data",)),) * expected
    return tuple(
        (
            frozenset(("expected_language", "neutral_data"))
            if item.sources and item.source_spans
            else frozenset(("expected_language",))
        )
        if item.review_kind == "short_fragment"
        else frozenset(("neutral_data",))
        for item in expected
    )


def require_affirmative_review(raw: str, expected: int | Sequence[DisputedLiteral]) -> None:
    # Never normalize duplicate keys, coerce IDs, or accept partial decisions.
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate reviewer key")
            result[key] = value
        return result

    allowed_roles = _allowed_roles(expected)
    count = len(allowed_roles)
    if not isinstance(raw, str) or len(raw) > MAX_REVIEW_CHARS:
        raise review_rejected()
    try:
        result = json.loads(raw, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise review_rejected() from exc
    if not isinstance(result, dict) or set(result) != {"decisions"}:
        raise review_rejected()
    decisions = result["decisions"]
    if not isinstance(decisions, list) or len(decisions) != count:
        raise review_rejected()
    ids = set()
    # Some fields have no independently confirmed authored text outside the
    # disputed fragments. At least one fragment in each must prove its language.
    missing_authored = set() if isinstance(expected, int) else {
        (item.field, item.text, item.expected)
        for item in expected if item.requires_authored_evidence
    }
    for decision in decisions:
        if (
            not isinstance(decision, dict)
            or set(decision) != {"id", "role"}
            or type(decision["id"]) is not int
            or not (0 <= decision["id"] < count)
            or type(decision["role"]) is not str
            or decision["role"] not in allowed_roles[decision["id"]]
            or decision["id"] in ids
        ):
            raise review_rejected()
        ids.add(decision["id"])
        if not isinstance(expected, int) and decision["role"] == "expected_language":
            item = expected[decision["id"]]
            missing_authored.discard((item.field, item.text, item.expected))
    if ids != set(range(count)) or missing_authored:
        raise review_rejected()
