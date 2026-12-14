from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from anytoolai_platform_core.common.errors import PlatformError

LANGUAGE_SOURCE_UNRESOLVED = "language_source_unresolved"


class ActionInputValidationError(PlatformError):
    """A caller-correctable action input error, not a generation retry."""

    def __init__(
        self, message: str = "Action input validation failed.", *,
        code: str = "action_input_validation_failed",
    ) -> None:
        super().__init__(code, message)


class LanguageSourceUnresolvedError(ActionInputValidationError):
    """The input needs a language choice or more context, not a provider retry."""

    def __init__(self, field: str) -> None:
        super().__init__(
            "Choose a language or provide more context.", code=LANGUAGE_SOURCE_UNRESOLVED,
        )
        self.reason = f"{LANGUAGE_SOURCE_UNRESOLVED}:{field}"


class ActionInputValidator(Protocol):
    """Validates an action's input payload before any provider call is made.

    Registered per action_type on `ActionRunner`, runs after static JSON Schema
    validation and before the executor is invoked, so a failure here never
    consumes a provider call or a semantic retry. Reserved for semantic input
    defects the static schema cannot express (for example uniqueness across a
    dynamic array), not for anything an LLM could resolve by retrying.
    """

    def validate(self, *, input_payload: Mapping[str, Any]) -> None: ...
