from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from typing import Any

from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.common.authored_text import has_authored_text

from ..contextual_review import ContextualReviewRequired, DisputedLiteral
from ._language import (
    notice_only,
    opaque_spans,
    opaque_values,
    require_language,
    source_language,
)
from ._shared import (
    _cross_validation_error,
    _optional_membership_set,
    _require_output,
    _truncated_repr,
)

_QUOTE_TRANSLATION = str.maketrans("“”„«»‘’‚‹›", '"' * 5 + "'" * 5)


def _normalize_excerpt(text: str, opaque: Mapping[str, str]) -> str:
    parts = []
    start = 0
    for left, right, value in opaque_spans(text):
        parts.append(text[start:left])
        parts.append(opaque[value])
        start = right
    parts.append(text[start:])
    normalized = unicodedata.normalize("NFC", "".join(parts))
    return " ".join(normalized.translate(_QUOTE_TRANSLATION).casefold().split())


def _grounded_excerpt(evidence: str, source: str) -> bool:
    # A verbatim excerpt need not identify a complete data token.
    if evidence in source:
        return True
    # Assign one collision-free comparison character per exact raw data
    # token; human excerpt matching cannot cross/change an opaque token.
    values = opaque_values(source) | opaque_values(evidence)
    used = set(unicodedata.normalize("NFC", source + evidence).casefold())
    symbols = (chr(code) for code in range(0xF0000, 0xFFFFE) if chr(code) not in used)
    opaque = {}
    for value in values:
        marker = next(symbols, None)
        if marker is None:
            return False
        opaque[value] = marker
    return _normalize_excerpt(evidence, opaque) in _normalize_excerpt(source, opaque)


def _validate_issue_entries(
    issues: list[Any], allowed_categories: set[str] | None, source_text: str, *,
    check_language: bool,
) -> None:
    # Validate repairable model output before drawing conclusions about
    # immutable user input. Even invalid ordinary categories can retry.
    for issue in issues:
        if not isinstance(issue, Mapping):
            raise _cross_validation_error("malformed_issue_entry")
        category = issue.get("category")
        if not isinstance(category, str):
            raise _cross_validation_error("malformed_issue_category")
        if allowed_categories is not None and category not in allowed_categories:
            raise _cross_validation_error(
                f"category_not_in_taxonomy:{_truncated_repr(category)}"
            )
        if check_language and not isinstance(issue.get("description"), str):
            raise _cross_validation_error("malformed_issue_description")
        if "evidence" in issue:
            evidence = issue["evidence"]
            if (
                not isinstance(evidence, str)
                or not has_authored_text(evidence)
                or not _grounded_excerpt(evidence, source_text)
            ):
                raise _cross_validation_error(
                    "issue_evidence_must_be_contiguous_source_excerpt"
                )


class DetectIssuesByTaxonomyCrossValidator:
    """Validates A04 issue categories and grounds supplied evidence in the source text."""

    def validate(
        self,
        *,
        input_payload: Mapping[str, Any],
        output: Mapping[str, Any] | None,
    ) -> None:
        output = _require_output(output)
        allowed_categories = _optional_membership_set(input_payload.get("taxonomy"))
        source_text = input_payload["source_text"]
        issues = output.get("issues")
        if not isinstance(issues, list):
            raise _cross_validation_error("malformed_issue_detection_output")
        explicit_language = input_payload.get("description_language")
        check_language = input_payload.get("description_language_from_context") or explicit_language
        profile = input_payload.get("context", "")
        task = input_payload["source_text"]
        _validate_issue_entries(
            issues, allowed_categories, source_text, check_language=bool(check_language),
        )

        notice_categories = input_payload.get("notice_categories", [])
        recovery = notice_only(issues, notice_categories)
        if not recovery and any(issue["category"] in notice_categories for issue in issues):
            raise _cross_validation_error("mixed_missing_input_and_ordinary_issues")
        if not check_language:
            return
        language = source_language(
            profile, field="context", allow_unresolved=recovery,
            explicit=explicit_language,
        )
        if language is None:
            if not recovery:
                raise LanguageSourceUnresolvedError("context")
            language = source_language(task, field="source_text", allow_unresolved=True) or "en"
        pending: list[DisputedLiteral] = []
        for index, issue in enumerate(issues):
            try:
                require_language(
                    issue["description"], language,
                    field=f"issues[{index}].description", sources=(task, profile),
                )
            except ContextualReviewRequired as exc:
                pending.extend(exc.literals)
        if pending:
            raise ContextualReviewRequired(
                "language_mismatch:issues:contextual_review", tuple(pending),
            )
