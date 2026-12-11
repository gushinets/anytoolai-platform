from __future__ import annotations

import asyncio
import inspect
from collections.abc import Mapping
from dataclasses import dataclass, replace
from time import perf_counter
from typing import Any

from sqlalchemy.orm import Session

from anytoolai_platform_core.common.errors import PlatformError
from anytoolai_platform_core.common.time import utc_now
from anytoolai_platform_core.events.emitter import EventEmitter
from anytoolai_platform_core.events.repository import EventLogRepository
from anytoolai_platform_core.providers.adapters.base import ProviderAdapter
from anytoolai_platform_core.providers.gateway.errors import (
    ProviderCallEventError,
    ProviderCallLedgerError,
    ProviderGatewayExecutionError,
    ProviderLedgerErrorCode,
)
from anytoolai_platform_core.providers.gateway.events import (
    emit_provider_failed,
    emit_provider_started,
    emit_provider_succeeded,
    event_context_from_resolved_request,
)
from anytoolai_platform_core.providers.gateway.metadata import build_provider_call_metadata
from anytoolai_platform_core.providers.gateway.recovery import (
    clear_session_cancellation,
    clear_session_ledger_error,
    clear_session_provider_event_error,
    emit_recovered_provider_events,
    record_session_cancellation,
    record_session_ledger_error,
    record_session_provider_event_error,
    recover_provider_call_events_after_rollback,
    recover_provider_call_row_after_rollback,
)
from anytoolai_platform_core.providers.models import (
    ProviderCallRecord,
    ProviderCallStatus,
    ProviderPolicy,
    ProviderRequest,
    ProviderResponse,
    ResolvedProviderRequest,
)
from anytoolai_platform_core.providers.policies import ProviderPolicyResolver
from anytoolai_platform_core.providers.repository import (
    DurableProviderCallLedger,
    ProviderCallRepository,
)
from anytoolai_platform_core.storage.transactions import (
    RollbackRecoveryPhase,
    mark_session_rollback_only,
    register_rollback_recovery_callback,
)

_GENERIC_PROVIDER_FAILURE_MESSAGE = "Provider request failed."
_PROVIDER_TIMEOUT_MESSAGE = "Provider request timed out."
_PROVIDER_CANCELLED_MESSAGE = "Provider request cancelled."


@dataclass
class ProviderCallBudget:
    """Tracks physical provider calls spent across an entire action.

    ``ProviderGateway`` owns one of these per ``action_run_id`` (see
    ``ProviderGateway._call_budgets``) and reuses it across every ``request()``
    call made for that action - e.g. across PydanticAI semantic validation
    retries - so ``max_physical_provider_calls_per_action`` is enforced against
    the true action-wide total rather than being reset on each semantic attempt.
    Callers never construct or pass this themselves.
    """

    physical_call_count: int = 0


@dataclass
class _GatewayAttemptState:
    repository: Any | None
    durable_ledger: DurableProviderCallLedger | None
    should_persist: bool
    recovery_session: Session | None
    call_budget: ProviderCallBudget


class ProviderGateway:
    def __init__(
        self,
        adapters: Mapping[str, ProviderAdapter],
        policy_resolver: ProviderPolicyResolver | None = None,
        provider_call_repository: Any | None = None,
        event_emitter: EventEmitter | None = None,
        *,
        durable_ledger: DurableProviderCallLedger | None = None,
    ) -> None:
        if provider_call_repository is not None and durable_ledger is not None:
            raise ValueError(
                "ProviderGateway accepts either provider_call_repository or durable_ledger, "
                "not both"
            )
        self._adapters = dict(adapters)
        self._policy_resolver = policy_resolver
        self._provider_call_repository = provider_call_repository
        self._durable_ledger = durable_ledger
        self._event_emitter = event_emitter
        # Keyed by action_run_id so every request() call for the same action -
        # including PydanticAI semantic validation retries, which each call
        # request() again - shares one physical-call budget. A ProviderGateway
        # is built fresh per job/workflow run (see composition.py), so this
        # dict only grows by that job's action count and is discarded with the
        # gateway once the job finishes.
        self._call_budgets: dict[str, ProviderCallBudget] = {}

    async def request(
        self,
        request: ProviderRequest,
        *,
        session: Session | None = None,
    ) -> ProviderResponse:
        if self._policy_resolver is None:
            raise TypeError(
                "ProviderGateway.request() requires a policy_resolver configured on the gateway"
            )

        repository = (
            None
            if self._durable_ledger is not None
            else self._resolve_provider_call_repository(session)
        )
        recovery_session = (
            session
            if session is not None
            else self._session_from_event_emitter()
            if self._durable_ledger is not None
            else None
        )
        clear_session_ledger_error(recovery_session)
        clear_session_provider_event_error(recovery_session)
        clear_session_cancellation(recovery_session)
        call_budget = self._call_budgets.setdefault(request.action_run_id, ProviderCallBudget())
        gateway_state = _GatewayAttemptState(
            repository=repository,
            durable_ledger=self._durable_ledger,
            should_persist=self._should_persist_provider_call(request),
            recovery_session=recovery_session,
            call_budget=call_budget,
        )
        initial_policy = request.policy_override or self._policy_resolver.resolve(
            request.provider_policy_ref
        )
        if initial_policy.provider_policy_ref != request.provider_policy_ref:
            raise ValueError("run-local provider policy ref does not match the request")
        return await self._execute_policy_chain(
            request=request,
            policy=initial_policy,
            fallback_from_policy_ref=None,
            visited_policy_refs=set(),
            gateway_state=gateway_state,
        )

    async def _execute_policy_chain(
        self,
        *,
        request: ProviderRequest,
        policy: ProviderPolicy,
        fallback_from_policy_ref: str | None,
        visited_policy_refs: set[str],
        gateway_state: _GatewayAttemptState,
    ) -> ProviderResponse:
        if policy.provider_policy_ref in visited_policy_refs:
            raise ProviderGatewayExecutionError(
                provider_policy_ref=policy.provider_policy_ref,
                provider=policy.provider,
                model=policy.model,
                error_code="provider_policy_cycle",
                error_type="ProviderPolicyCycleError",
                message=(
                    f"provider policy fallback cycle detected for {policy.provider_policy_ref}"
                ),
                failure_kind="policy_cycle",
            )

        resolved_request = self._resolved_request_from_policy(
            request=request,
            policy=policy,
            fallback_from_policy_ref=fallback_from_policy_ref,
        )
        try:
            return await self._execute_transport_attempts(
                resolved_request,
                gateway_state=gateway_state,
            )
        except ProviderGatewayExecutionError as exc:
            error = exc
        except (asyncio.CancelledError, ProviderCallLedgerError, ProviderCallEventError):
            raise
        except Exception as exc:  # pragma: no cover - defensive wrapper
            error = ProviderGatewayExecutionError(
                provider_policy_ref=policy.provider_policy_ref,
                provider=policy.provider,
                model=policy.model,
                error_code=self._safe_error_code(exc),
                error_type=type(exc).__name__,
                message=self._safe_error_message(exc),
                resolved_request=resolved_request,
                failure_kind="gateway",
            )

        if policy.fallback_policy is not None:
            fallback_policy = self._policy_resolver.resolve(policy.fallback_policy)
            next_visited = set(visited_policy_refs)
            next_visited.add(policy.provider_policy_ref)
            return await self._execute_policy_chain(
                request=request,
                policy=fallback_policy,
                fallback_from_policy_ref=policy.provider_policy_ref,
                visited_policy_refs=next_visited,
                gateway_state=gateway_state,
            )

        raise error

    async def _execute_transport_attempts(
        self,
        request: ResolvedProviderRequest,
        *,
        gateway_state: _GatewayAttemptState,
    ) -> ProviderResponse:
        last_error: ProviderGatewayExecutionError | None = None
        max_attempts = max(request.retry_policy.transport.max_attempts, 1)
        for transport_attempt_index in range(1, max_attempts + 1):
            if (
                gateway_state.call_budget.physical_call_count
                >= request.retry_policy.hard_limits.max_physical_provider_calls_per_action
            ):
                raise ProviderGatewayExecutionError(
                    provider_policy_ref=request.provider_policy_ref,
                    provider=request.provider,
                    model=request.model,
                    error_code="provider_physical_call_limit_exceeded",
                    error_type="ProviderPhysicalCallLimitExceeded",
                    message="provider physical call limit exceeded",
                    resolved_request=request,
                    failure_kind="hard_limit",
                )

            physical_call_index = gateway_state.call_budget.physical_call_count + 1
            gateway_state.call_budget.physical_call_count = physical_call_index
            attempt_request = replace(
                request,
                transport_attempt_index=transport_attempt_index,
                physical_call_index=physical_call_index,
            )
            provider_call = ProviderCallRecord(
                tenant_id=attempt_request.tenant_id,
                region=attempt_request.region,
                product_id=attempt_request.product_id,
                frontend_id=attempt_request.frontend_id,
                scenario_session_id=attempt_request.scenario_session_id,
                job_id=attempt_request.job_id,
                action_run_id=attempt_request.action_run_id,
                workflow_id=attempt_request.workflow_id,
                workflow_version=attempt_request.workflow_version,
                step_id=attempt_request.step_id,
                action_type=attempt_request.action_type,
                action_config_id=attempt_request.action_config_id,
                provider_policy_ref=attempt_request.provider_policy_ref,
                provider=attempt_request.provider,
                model=attempt_request.model,
                gateway_backend=attempt_request.provider,
                gateway_model=attempt_request.model,
                semantic_attempt_index=attempt_request.semantic_attempt_index,
                transport_attempt_index=attempt_request.transport_attempt_index,
                physical_call_index=attempt_request.physical_call_index,
                status=ProviderCallStatus.running,
                started_at=utc_now(),
                pydantic_run_id=attempt_request.pydantic_run_id,
                metadata=build_provider_call_metadata(attempt_request),
            )
            context = event_context_from_resolved_request(attempt_request)
            stored, recovery_state = self._start_provider_call_attempt(
                provider_call=provider_call,
                context=context,
                gateway_state=gateway_state,
            )

            started = perf_counter()
            succeeded_response, error = await self._dispatch_adapter_attempt(
                attempt_request=attempt_request,
                started=started,
                stored=stored,
                provider_call=provider_call,
                context=context,
                recovery_state=recovery_state,
                gateway_state=gateway_state,
            )

            if succeeded_response is not None:
                updated = self._update_provider_call_success(
                    stored=stored,
                    provider_call=provider_call,
                    request=attempt_request,
                    response=succeeded_response,
                    recovery_state=recovery_state,
                    gateway_state=gateway_state,
                )
                self._emit_terminal_provider_event(
                    context=context,
                    provider_call=provider_call,
                    updated=updated,
                    gateway_state=gateway_state,
                    response=succeeded_response,
                    raise_on_error=True,
                )
                return succeeded_response

            assert error is not None
            latency_ms = self._latency_ms(started)
            updated = self._update_provider_call_failure(
                stored=stored,
                provider_call=provider_call,
                request=attempt_request,
                recovery_state=recovery_state,
                gateway_state=gateway_state,
                error=error,
                latency_ms=latency_ms,
            )
            self._emit_terminal_provider_event(
                context=context,
                provider_call=provider_call,
                updated=updated,
                gateway_state=gateway_state,
                error=error,
                raise_on_error=True,
            )
            last_error = error
            if transport_attempt_index == max_attempts:
                raise error

        if last_error is None:  # pragma: no cover - defensive
            raise RuntimeError("transport loop exhausted without a provider error")
        raise last_error

    def _start_provider_call_attempt(
        self,
        *,
        provider_call: ProviderCallRecord,
        context: Any,
        gateway_state: _GatewayAttemptState,
    ) -> tuple[ProviderCallRecord | None, dict[str, ProviderCallRecord] | None]:
        emit_provider_started(
            self._event_emitter,
            context,
            provider_call=provider_call,
        )
        if not gateway_state.should_persist:
            return None, None
        if gateway_state.durable_ledger is not None:
            self._register_provider_call_event_recovery(
                session=gateway_state.recovery_session,
                provider_call_id=provider_call.id,
                emit_events=self._event_emitter is not None,
            )
            try:
                stored = gateway_state.durable_ledger.create(provider_call)
            except Exception as exc:
                ledger_error = ProviderCallLedgerError(
                    error_code=ProviderLedgerErrorCode.start_failed,
                    provider_call_id=provider_call.id,
                )
                record_session_ledger_error(gateway_state.recovery_session, ledger_error)
                # `emit_provider_started()` may already have flushed `provider.request_started`
                # into the caller transaction. Mark the caller session rollback-only so catching
                # `ProviderCallLedgerError` inside `transaction_boundary()` cannot commit an
                # orphaned start event when durable start persistence fails.
                mark_session_rollback_only(
                    self._caller_transactional_session(gateway_state),
                    ledger_error,
                )
                raise ledger_error from exc
            return stored, None

        try:
            stored = gateway_state.repository.create(provider_call)
        except Exception as exc:
            ledger_error = ProviderCallLedgerError(
                error_code=ProviderLedgerErrorCode.start_failed,
                provider_call_id=provider_call.id,
            )
            record_session_ledger_error(gateway_state.recovery_session, ledger_error)
            # `emit_provider_started()` may already have flushed `provider.request_started`
            # into a still-usable caller transaction (e.g. SQLite statement abort). Fail
            # closed at commit and bypass fallback instead of committing an orphaned event.
            mark_session_rollback_only(
                self._caller_transactional_session(gateway_state),
                ledger_error,
            )
            raise ledger_error from exc
        recovery_state = {"record": stored}
        self._register_provider_call_recovery(
            session=gateway_state.recovery_session,
            recovery_state=recovery_state,
            emit_events=self._event_emitter is not None,
        )
        return stored, recovery_state

    async def _dispatch_adapter_attempt(
        self,
        *,
        attempt_request: ResolvedProviderRequest,
        started: float,
        stored: ProviderCallRecord | None,
        provider_call: ProviderCallRecord,
        context: Any,
        recovery_state: dict[str, ProviderCallRecord] | None,
        gateway_state: _GatewayAttemptState,
    ) -> tuple[ProviderResponse | None, ProviderGatewayExecutionError | None]:
        try:
            adapter = self._adapters[attempt_request.provider]
            raw_response = await asyncio.wait_for(
                self._invoke_adapter(adapter, attempt_request),
                timeout=attempt_request.timeout_seconds,
            )
            response = self._normalize_internal_response(raw_response)
            response = replace(
                response,
                latency_ms=response.latency_ms or self._latency_ms(started),
                pydantic_run_id=attempt_request.pydantic_run_id or response.pydantic_run_id,
            )
            if self._is_success_status(response.status):
                return response, None
            return None, ProviderGatewayExecutionError(
                provider_policy_ref=attempt_request.provider_policy_ref,
                provider=response.provider,
                model=response.model,
                error_code=self._response_error_code(response),
                error_type=response.error_type or type(response).__name__,
                message=self._safe_response_error_message(response),
                resolved_request=attempt_request,
                failure_kind=response.failure_kind
                or self._failure_kind_for_status(response.status),
            )
        except asyncio.CancelledError as cancelled_exc:
            record_session_cancellation(gateway_state.recovery_session, cancelled_exc)
            latency_ms = self._latency_ms(started)
            cancelled_error = ProviderGatewayExecutionError(
                provider_policy_ref=attempt_request.provider_policy_ref,
                provider=attempt_request.provider,
                model=attempt_request.model,
                error_code="provider_request_cancelled",
                error_type="CancelledError",
                message=_PROVIDER_CANCELLED_MESSAGE,
                resolved_request=attempt_request,
                failure_kind="cancelled",
            )
            try:
                updated = self._update_provider_call_failure(
                    stored=stored,
                    provider_call=provider_call,
                    request=attempt_request,
                    recovery_state=recovery_state,
                    gateway_state=gateway_state,
                    error=cancelled_error,
                    latency_ms=latency_ms,
                )
            except ProviderCallLedgerError as ledger_error:
                # `record_session_ledger_error()` already recorded `ledger_error` on
                # `recovery_session` (and in caller mode retained the canceled snapshot
                # for rollback recovery and marked the caller session rollback-only).
                # Re-raise the original cancellation chained from `ledger_error` so
                # rollback and handler cancellation recovery preserve both cancellation
                # intent and the specific ledger failure code.
                raise cancelled_exc from ledger_error
            # Preserve asyncio.CancelledError so rollback / cancellation recovery
            # marks the job canceled and replays the missing provider event.
            self._emit_terminal_provider_event(
                context=context,
                provider_call=provider_call,
                updated=updated,
                gateway_state=gateway_state,
                error=cancelled_error,
                raise_on_error=False,
            )
            raise
        except TimeoutError:
            return None, ProviderGatewayExecutionError(
                provider_policy_ref=attempt_request.provider_policy_ref,
                provider=attempt_request.provider,
                model=attempt_request.model,
                error_code="provider_request_timed_out",
                error_type="TimeoutError",
                message=_PROVIDER_TIMEOUT_MESSAGE,
                resolved_request=attempt_request,
                failure_kind="timeout",
            )
        except ProviderGatewayExecutionError as exc:  # pragma: no cover - defensive seam
            return None, self._sanitize_provider_gateway_error(
                exc,
                resolved_request=attempt_request,
                failure_kind="transport",
            )
        except Exception as exc:  # pragma: no cover - exercised by tests via adapters
            return None, ProviderGatewayExecutionError(
                provider_policy_ref=attempt_request.provider_policy_ref,
                provider=attempt_request.provider,
                model=attempt_request.model,
                error_code=self._safe_error_code(exc),
                error_type=type(exc).__name__,
                message=self._safe_error_message(exc),
                resolved_request=attempt_request,
                failure_kind="transport",
            )

    def _persist_terminal_provider_call_record(
        self,
        *,
        target: ProviderCallRecord,
        recovery_state: dict[str, ProviderCallRecord] | None,
        gateway_state: _GatewayAttemptState,
    ) -> ProviderCallRecord:
        if gateway_state.durable_ledger is not None:
            try:
                return gateway_state.durable_ledger.finish(target)
            except Exception as exc:
                ledger_error = ProviderCallLedgerError(
                    error_code=ProviderLedgerErrorCode.finish_failed,
                    provider_call_id=target.id,
                )
                record_session_ledger_error(gateway_state.recovery_session, ledger_error)
                mark_session_rollback_only(
                    self._caller_transactional_session(gateway_state),
                    ledger_error,
                )
                raise ledger_error from exc
        try:
            updated = gateway_state.repository.update(target)
        except Exception as exc:
            # Retain the observed terminal snapshot for registered rollback recovery so
            # rollback persists the observed outcome instead of the initial `running` row,
            # and mark the caller session rollback-only so catching the error inside a
            # still-usable transaction (e.g. SQLite statement abort) cannot commit a
            # stranded `running` row.
            self._update_recovery_state(recovery_state, target)
            ledger_error = ProviderCallLedgerError(
                error_code=ProviderLedgerErrorCode.finish_failed,
                provider_call_id=target.id,
            )
            record_session_ledger_error(gateway_state.recovery_session, ledger_error)
            mark_session_rollback_only(
                self._caller_transactional_session(gateway_state),
                ledger_error,
            )
            raise ledger_error from exc
        self._update_recovery_state(recovery_state, updated)
        return updated

    def _emit_terminal_provider_event(
        self,
        *,
        context: Any,
        provider_call: ProviderCallRecord,
        updated: ProviderCallRecord | None,
        gateway_state: _GatewayAttemptState,
        raise_on_error: bool,
        response: ProviderResponse | None = None,
        error: ProviderGatewayExecutionError | None = None,
    ) -> None:
        if (response is None) == (error is None):
            raise ValueError(
                "_emit_terminal_provider_event requires exactly one of response or error"
            )
        try:
            if response is not None:
                emit_provider_succeeded(
                    self._event_emitter,
                    context,
                    provider_call=provider_call,
                    response=response,
                )
            elif error is not None:
                emit_provider_failed(
                    self._event_emitter,
                    context,
                    provider_call=provider_call,
                    error=error,
                )
            return
        except Exception as emit_exc:
            event_error = ProviderCallEventError(provider_call_id=provider_call.id)
            if self._event_emitter is not None:
                # In both caller-transactional and durable modes, a direct caller may
                # catch ProviderCallEventError or CancelledError inside a still-usable
                # transaction and commit without triggering rollback recovery. Attempt
                # an idempotent in-session repair from the terminal row; if repair
                # cannot complete, taint the caller session rollback-only so commit
                # fails closed instead of committing an incomplete row/event pair.
                event_log_repository = self._caller_event_log_repository(gateway_state)
                repaired = False
                repair_error: Exception = emit_exc
                if updated is not None and event_log_repository is not None:
                    try:
                        emit_recovered_provider_events(event_log_repository, updated)
                        repaired = True
                    except Exception as exc:
                        repair_error = exc
                if not repaired:
                    event_error.__cause__ = repair_error
                    mark_session_rollback_only(
                        self._caller_transactional_session(
                            gateway_state,
                            event_log_repository=event_log_repository,
                        ),
                        event_error,
                    )
            if raise_on_error:
                record_session_provider_event_error(
                    gateway_state.recovery_session,
                    event_error,
                )
                raise event_error from emit_exc

    def _update_provider_call_success(
        self,
        *,
        stored: ProviderCallRecord | None,
        provider_call: ProviderCallRecord,
        request: ResolvedProviderRequest,
        response: ProviderResponse,
        recovery_state: dict[str, ProviderCallRecord] | None,
        gateway_state: _GatewayAttemptState,
    ) -> ProviderCallRecord | None:
        if not gateway_state.should_persist or stored is None:
            return None
        target = replace(
            stored,
            provider=response.provider,
            model=response.model,
            status=response.status,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            total_tokens=response.usage.total_tokens,
            latency_ms=response.latency_ms,
            estimated_cost=response.estimated_cost,
            failure_kind=response.failure_kind,
            http_status=response.http_status,
            pydantic_run_id=response.pydantic_run_id,
            litellm_response_id=response.litellm_response_id,
            completed_at=utc_now(),
            metadata=build_provider_call_metadata(
                request,
                response=response,
            ),
        )
        return self._persist_terminal_provider_call_record(
            target=target,
            recovery_state=recovery_state,
            gateway_state=gateway_state,
        )

    def _build_failed_provider_call_record(
        self,
        *,
        stored: ProviderCallRecord,
        request: ResolvedProviderRequest,
        error: ProviderGatewayExecutionError,
        latency_ms: int,
    ) -> ProviderCallRecord:
        return replace(
            stored,
            status=(
                ProviderCallStatus.timed_out
                if error.error_code == "provider_request_timed_out"
                else ProviderCallStatus.failed
            ),
            latency_ms=latency_ms,
            error_code=error.error_code,
            error_message_safe=error.message,
            failure_kind=error.failure_kind,
            pydantic_run_id=request.pydantic_run_id,
            completed_at=utc_now(),
            metadata=build_provider_call_metadata(
                request,
                error_type=error.error_type,
                error_code=error.error_code,
                error_message_safe=error.message,
                failure_kind=error.failure_kind,
            ),
        )

    def _update_provider_call_failure(
        self,
        *,
        stored: ProviderCallRecord | None,
        provider_call: ProviderCallRecord,
        request: ResolvedProviderRequest,
        recovery_state: dict[str, ProviderCallRecord] | None,
        gateway_state: _GatewayAttemptState,
        error: ProviderGatewayExecutionError,
        latency_ms: int,
    ) -> ProviderCallRecord | None:
        if not gateway_state.should_persist or stored is None:
            return None
        target = self._build_failed_provider_call_record(
            stored=stored,
            request=request,
            error=error,
            latency_ms=latency_ms,
        )
        return self._persist_terminal_provider_call_record(
            target=target,
            recovery_state=recovery_state,
            gateway_state=gateway_state,
        )

    def _resolved_request_from_policy(
        self,
        *,
        request: ProviderRequest,
        policy: ProviderPolicy,
        fallback_from_policy_ref: str | None,
    ) -> ResolvedProviderRequest:
        return ResolvedProviderRequest(
            provider_policy_ref=policy.provider_policy_ref,
            provider=policy.provider,
            model=policy.model,
            temperature=policy.temperature,
            timeout_seconds=policy.timeout_seconds,
            retry_policy=policy.retry_policy,
            structured_output_mode=policy.structured_output_mode,
            tenant_id=request.tenant_id,
            region=request.region,
            product_id=request.product_id,
            frontend_id=request.frontend_id,
            scenario_session_id=request.scenario_session_id,
            job_id=request.job_id,
            workflow_id=request.workflow_id,
            workflow_version=request.workflow_version,
            step_id=request.step_id,
            action_run_id=request.action_run_id,
            action_type=request.action_type,
            action_config_id=request.action_config_id,
            prompt=request.prompt,
            prompt_ref=request.prompt_ref,
            response_schema=request.response_schema,
            messages=request.messages,
            metadata=request.metadata,
            fixture_key=request.fixture_key,
            request_id=request.request_id,
            correlation_id=request.correlation_id,
            semantic_attempt_index=request.semantic_attempt_index,
            pydantic_run_id=request.pydantic_run_id,
            fallback_from_policy_ref=fallback_from_policy_ref,
            model_addressing=request.model_addressing,
            reasoning_effort=request.reasoning_effort,
            call_purpose=request.call_purpose,
        )

    async def _invoke_adapter(
        self,
        adapter: ProviderAdapter,
        request: ResolvedProviderRequest,
    ) -> Any:
        result = adapter.complete(request)
        if inspect.isawaitable(result):
            return await result
        return result

    def _resolve_provider_call_repository(
        self,
        session: Session | None,
    ) -> Any:
        if self._provider_call_repository is not None:
            return self._provider_call_repository
        if session is None:
            raise TypeError(
                "ProviderGateway.request() requires a session when "
                "provider_call_repository is not injected"
            )
        return ProviderCallRepository(session)

    def _caller_event_log_repository(
        self,
        gateway_state: _GatewayAttemptState,
    ) -> EventLogRepository | None:
        candidate_repository = getattr(self._event_emitter, "_repository", None)
        if isinstance(candidate_repository, EventLogRepository):
            return candidate_repository
        caller_session = self._caller_transactional_session(gateway_state)
        if caller_session is not None:
            return EventLogRepository(caller_session)
        return None

    def _session_from_event_emitter(self) -> Session | None:
        emitter_repository = getattr(self._event_emitter, "_repository", None)
        for candidate in (
            getattr(emitter_repository, "_session", None),
            getattr(emitter_repository, "session", None),
        ):
            if isinstance(candidate, Session):
                return candidate
        return None

    def _caller_transactional_session(
        self,
        gateway_state: _GatewayAttemptState,
        *,
        event_log_repository: EventLogRepository | None = None,
    ) -> Session | None:
        emitter_repository = getattr(self._event_emitter, "_repository", None)
        for candidate in (
            gateway_state.recovery_session,
            getattr(gateway_state.repository, "_session", None),
            getattr(gateway_state.repository, "session", None),
            getattr(event_log_repository, "_session", None),
            getattr(event_log_repository, "session", None),
            getattr(emitter_repository, "_session", None),
            getattr(emitter_repository, "session", None),
        ):
            if isinstance(candidate, Session):
                return candidate
        return None

    def _register_provider_call_recovery(
        self,
        *,
        session: Session | None,
        recovery_state: dict[str, ProviderCallRecord],
        emit_events: bool,
    ) -> None:
        if session is None:
            return
        register_rollback_recovery_callback(
            session,
            lambda recovery_session_factory: recover_provider_call_row_after_rollback(
                recovery_session_factory,
                recovery_state["record"],
            ),
            phase=RollbackRecoveryPhase.provider_rows,
        )
        self._register_provider_call_event_recovery(
            session=session,
            provider_call_id=recovery_state["record"].id,
            emit_events=emit_events,
        )

    def _register_provider_call_event_recovery(
        self,
        *,
        session: Session | None,
        provider_call_id: str,
        emit_events: bool,
    ) -> None:
        if session is None or not emit_events:
            return
        register_rollback_recovery_callback(
            session,
            lambda recovery_session_factory: recover_provider_call_events_after_rollback(
                recovery_session_factory,
                provider_call_id,
            ),
            phase=RollbackRecoveryPhase.provider_events,
        )

    @staticmethod
    def _update_recovery_state(
        recovery_state: dict[str, ProviderCallRecord] | None,
        updated_record: ProviderCallRecord | None,
    ) -> None:
        if recovery_state is None or updated_record is None:
            return
        recovery_state["record"] = updated_record

    def _should_persist_provider_call(self, request: ProviderRequest) -> bool:
        return self._has_required_dimension(request.tenant_id) and self._has_required_dimension(
            request.region
        )

    def _has_required_dimension(self, value: str | None) -> bool:
        return isinstance(value, str) and value.strip() != ""

    def _latency_ms(self, started: float) -> int:
        return max(int((perf_counter() - started) * 1000), 0)

    def _safe_error_code(self, error: Exception) -> str:
        if isinstance(error, PlatformError):
            return error.code
        if isinstance(error, TimeoutError):
            return "provider_request_timed_out"
        return "provider_request_failed"

    def _safe_error_message(self, error: Exception) -> str:
        return self._safe_message_for_code(self._safe_error_code(error))

    def _safe_response_error_message(self, response: ProviderResponse) -> str:
        return self._safe_message_for_code(self._response_error_code(response))

    def _safe_message_for_code(self, error_code: str) -> str:
        if error_code == "provider_request_timed_out":
            return _PROVIDER_TIMEOUT_MESSAGE
        if error_code == "provider_request_cancelled":
            return _PROVIDER_CANCELLED_MESSAGE
        return _GENERIC_PROVIDER_FAILURE_MESSAGE

    def _sanitize_provider_gateway_error(
        self,
        error: ProviderGatewayExecutionError,
        *,
        resolved_request: ResolvedProviderRequest | None = None,
        failure_kind: str | None = None,
    ) -> ProviderGatewayExecutionError:
        return ProviderGatewayExecutionError(
            provider_policy_ref=error.provider_policy_ref,
            provider=error.provider,
            model=error.model,
            error_code=error.error_code,
            error_type=error.error_type,
            message=self._safe_message_for_code(error.error_code),
            resolved_request=error.resolved_request or resolved_request,
            failure_kind=error.failure_kind or failure_kind,
        )

    def _is_success_status(self, status: ProviderCallStatus) -> bool:
        return status is ProviderCallStatus.succeeded

    def _response_error_code(self, response: ProviderResponse) -> str:
        if response.error_code:
            return response.error_code
        if response.status is ProviderCallStatus.timed_out:
            return "provider_request_timed_out"
        return "provider_request_failed"

    def _failure_kind_for_status(self, status: ProviderCallStatus) -> str:
        if status is ProviderCallStatus.timed_out:
            return "timeout"
        return "response_failure"

    def _normalize_internal_response(
        self,
        response: Any,
    ) -> ProviderResponse:
        if isinstance(response, ProviderResponse):
            return response
        raise TypeError(
            f"provider adapter returned an unsupported response type: {type(response).__name__}"
        )
