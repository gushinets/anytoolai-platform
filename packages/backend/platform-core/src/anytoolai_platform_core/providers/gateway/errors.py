from __future__ import annotations

from enum import StrEnum

from anytoolai_platform_core.common.errors import PlatformError
from anytoolai_platform_core.providers.models import ResolvedProviderRequest


class ProviderLedgerErrorCode(StrEnum):
    start_failed = "provider_ledger_start_failed"
    finish_failed = "provider_ledger_finish_failed"


_LEDGER_ERROR_MESSAGES: dict[ProviderLedgerErrorCode, str] = {
    ProviderLedgerErrorCode.start_failed: (
        "Failed to record provider attempt start before dispatch."
    ),
    ProviderLedgerErrorCode.finish_failed: (
        "Failed to record provider attempt outcome."
    ),
}

_LEDGER_CLOSURE_FAILURE_KINDS: dict[ProviderLedgerErrorCode, str] = {
    ProviderLedgerErrorCode.start_failed: "not_dispatched",
    ProviderLedgerErrorCode.finish_failed: "outcome_unknown",
}

_LEDGER_CLOSURE_MESSAGES: dict[ProviderLedgerErrorCode, str] = {
    ProviderLedgerErrorCode.start_failed: (
        "Provider attempt start failed to commit; dispatch never began."
    ),
    ProviderLedgerErrorCode.finish_failed: (
        "Provider attempt outcome could not be durably recorded."
    ),
}


class ProviderCallLedgerError(PlatformError):
    """Raised when an independent durable provider-call ledger write fails."""

    def __init__(
        self,
        *,
        error_code: ProviderLedgerErrorCode,
        provider_call_id: str,
        message: str | None = None,
    ) -> None:
        resolved_code = ProviderLedgerErrorCode(error_code)
        resolved_message = message or _LEDGER_ERROR_MESSAGES[resolved_code]
        super().__init__(resolved_code.value, resolved_message)
        self.error_code = resolved_code
        self.provider_call_id = provider_call_id

    @property
    def closure_failure_kind(self) -> str:
        return _LEDGER_CLOSURE_FAILURE_KINDS[self.error_code]

    @property
    def closure_error_message_safe(self) -> str:
        return _LEDGER_CLOSURE_MESSAGES[self.error_code]


class ProviderCallEventError(PlatformError):
    """Raised when emitting a terminal provider event fails after persisting the outcome."""

    def __init__(
        self,
        *,
        provider_call_id: str,
        message: str | None = None,
    ) -> None:
        super().__init__(
            "provider_event_emit_failed",
            message or "Failed to record provider attempt terminal event.",
        )
        self.provider_call_id = provider_call_id


class ProviderGatewayExecutionError(RuntimeError):
    def __init__(
        self,
        *,
        provider_policy_ref: str,
        provider: str,
        model: str,
        error_code: str,
        error_type: str,
        message: str,
        resolved_request: ResolvedProviderRequest | None = None,
        failure_kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.provider_policy_ref = provider_policy_ref
        self.provider = provider
        self.model = model
        self.error_code = error_code
        self.error_type = error_type
        self.message = message
        self.resolved_request = resolved_request
        self.failure_kind = failure_kind