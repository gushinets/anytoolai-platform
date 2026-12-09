from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.common.authored_text import has_authored_text

from ._language import (
    MISSING_INPUT_CATEGORIES,
    missing_input_only,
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


def _normalize_excerpt(text: str) -> str:
    return " ".join(text.translate(_QUOTE_TRANSLATION).casefold().split())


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
        source_text = _normalize_excerpt(input_payload["source_text"])
        issues = output.get("issues")
        if not isinstance(issues, list):
            raise _cross_validation_error("malformed_issue_detection_output")
        explicit_language = input_payload.get("description_language")
        check_language = input_payload.get("description_language_from_context") or explicit_language
        profile = input_payload.get("context", "")
        task = input_payload["source_text"]
        language = None
        if check_language:
            # Missing-input notices are internal recovery, never ordinary experience gaps.
            notice_only = missing_input_only(issues)
            language = source_language(
                profile, field="context", allow_unresolved=notice_only,
                explicit=explicit_language,
            )
            if not notice_only and language is None:
                raise LanguageSourceUnresolvedError("context")
            if not notice_only and any(
                isinstance(issue, Mapping) and issue.get("category") in MISSING_INPUT_CATEGORIES
                for issue in issues
            ):
                raise _cross_validation_error("mixed_missing_input_and_ordinary_issues")
            if language is None:
                language = source_language(task, field="source_text", allow_unresolved=True) or "en"
        for index, issue in enumerate(issues):
            if not isinstance(issue, Mapping):
                raise _cross_validation_error("malformed_issue_entry")
            category = issue.get("category")
            if allowed_categories is not None and category not in allowed_categories:
                raise _cross_validation_error(
                    f"category_not_in_taxonomy:{_truncated_repr(category)}"
                )
            if language is not None:
                description = issue.get("description")
                if not isinstance(description, str):
                    raise _cross_validation_error("malformed_issue_description")
                require_language(
                    description, language,
                    field=f"issues[{index}].description", sources=(task, profile),
                )
            if "evidence" not in issue:
                continue
            evidence = issue["evidence"]
            if (
                not isinstance(evidence, str)
                or not has_authored_text(evidence)
                or _normalize_excerpt(evidence) not in source_text
            ):
                raise _cross_validation_error("issue_evidence_must_be_contiguous_source_excerpt")
