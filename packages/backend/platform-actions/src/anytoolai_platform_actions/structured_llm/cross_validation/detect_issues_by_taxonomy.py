from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from anytoolai_platform_core.common.authored_text import has_authored_text

from ._language import require_language, source_language
from ._shared import (
    _cross_validation_error,
    _optional_membership_set,
    _require_output,
    _truncated_repr,
)

_MISSING_INPUT_CATEGORIES = ("missing_task_description", "missing_profile_information")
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
        check_language = bool(issues) and (
            input_payload.get("description_language_from_context") or explicit_language
        )
        profile = input_payload.get("context", "")
        # Missing-input notices are internal recovery, never ordinary experience gaps.
        missing_input_only = check_language and all(
            isinstance(issue, Mapping) and issue.get("category") in _MISSING_INPUT_CATEGORIES
            for issue in issues
        )
        profile_language = (
            source_language(
                profile, field="context", allow_unresolved=missing_input_only,
                explicit=explicit_language,
            )
            if check_language
            else None
        )
        for index, issue in enumerate(issues):
            if not isinstance(issue, Mapping):
                raise _cross_validation_error("malformed_issue_entry")
            category = issue.get("category")
            if allowed_categories is not None and category not in allowed_categories:
                raise _cross_validation_error(
                    f"category_not_in_taxonomy:{_truncated_repr(category)}"
                )
            if check_language:
                description = issue.get("description")
                if not isinstance(description, str):
                    raise _cross_validation_error("malformed_issue_description")
                task = input_payload["source_text"]
                language = profile_language
                if language is None and category in _MISSING_INPUT_CATEGORIES:
                    language = source_language(task, field="source_text") or "en"
                if language is None:
                    raise _cross_validation_error("language_source_unresolved:context")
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
