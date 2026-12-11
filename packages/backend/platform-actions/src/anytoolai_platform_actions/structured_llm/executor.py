from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from anytoolai_platform_actions.structured_llm.contextual_review import (
    REVIEW_FIXTURE_KEY,
    ContextualReviewRequired,
    DisputedLiteral,
    require_affirmative_review,
    review_input,
    review_rejected,
)
from anytoolai_platform_actions.structured_llm.cross_validation._markup import (
    prepare_paragraphs_and_lists,
)
from anytoolai_platform_actions.structured_llm.pydanticai_runner import (
    PydanticAIStructuredRunner,
    PydanticAIValidationExhaustedError,
)
from anytoolai_platform_core.actions.executor import (
    ActionExecutorRequest,
    ActionExecutorResponse,
    ProviderCallInfo,
)
from anytoolai_platform_core.actions.output_validation import ActionOutputCrossValidator
from anytoolai_platform_core.artifacts.service import ArtifactService
from anytoolai_platform_core.common.metadata import metadata_str
from anytoolai_platform_core.config.contextual_review import resolve_contextual_review
from anytoolai_platform_core.config.registry import (
    ConfigRegistry,
    PromptDefinition,
    SchemaDefinition,
)
from anytoolai_platform_core.providers.gateway import ProviderGateway
from anytoolai_platform_core.providers.models import (
    CONTEXTUAL_REVIEW_PURPOSE,
    ProviderModelAddressing,
    ProviderPolicy,
    ProviderRequest,
    ProviderResponse,
)
from anytoolai_platform_core.providers.repository import ProviderCallRepository
from anytoolai_platform_core.structured_output.errors import (
    StructuredOutputError,
    StructuredOutputValidationError,
    to_safe_validation_error,
)
from anytoolai_platform_core.structured_output.schemas import publication_schema
from anytoolai_platform_core.structured_output.service import (
    StructuredOutputFinalizer,
    StructuredOutputPersistenceContext,
)
from anytoolai_platform_core.structured_output.validator import (
    PrepareOutput,
    validate_structured_output,
)
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class StructuredLlmActionRequest(ActionExecutorRequest):
    fixture_key: str | None = None
    request_id: str | None = None
    correlation_id: str | None = None


class StructuredLlmActionExecutor:
    """Generic structured-LLM executor that routes all model calls through ProviderGateway."""

    executor_id = "structured_llm"

    def __init__(
        self,
        *,
        config_registry: ConfigRegistry,
        provider_gateway: ProviderGateway,
        artifact_service: ArtifactService | None = None,
        output_cross_validators: Mapping[str, ActionOutputCrossValidator] | None = None,
    ) -> None:
        self._config_registry = config_registry
        self._provider_gateway = provider_gateway
        self._structured_runner = PydanticAIStructuredRunner()
        self._artifact_service = artifact_service
        self._output_cross_validators = dict(output_cross_validators or {})

    async def execute(
        self,
        request: ActionExecutorRequest,
        *,
        session: Session,
    ) -> ActionExecutorResponse:
        action_config = self._require_action_config(request.action_config_id)
        action_definition = self._require_action_definition(action_config.action_type)
        prompt = self._require_prompt(action_config.prompt_ref)
        run_local_settings = request.run_local_settings
        if run_local_settings is not None and (
            run_local_settings.action_type != action_config.action_type
            or run_local_settings.action_config_id != request.action_config_id
            or run_local_settings.prompt_ref != prompt.prompt_ref
        ):
            raise ValueError("run-local action settings are incompatible with the action config")
        response_schema = self._config_registry.get_schema(action_definition.output_schema_ref)
        if response_schema is not None:
            response_schema = replace(
                response_schema, schema=publication_schema(response_schema.schema)
            )
        prepare_output = None
        prompt_input = request.input_payload
        constraints = prompt_input.get("constraints")
        if (
            action_config.action_type == "text.compose_persuasive_text"
            and action_config.metadata.get("paragraphs_and_lists") is True
            and isinstance(constraints, Mapping)
            and constraints.get("format") in ("html", "markdown")
        ):
            prepare_output = partial(
                prepare_paragraphs_and_lists, text_format=constraints["format"],
            )
            # A06 already asks for copy-ready paragraphs/lists in plain_text. Only the
            # generation prompt sees this format; validation uses the original delivery limits.
            prompt_input = {**prompt_input, "constraints": {**constraints, "format": "plain_text"}}
        provider_request = ProviderRequest(
            provider_policy_ref=action_config.provider_policy_ref,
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
            action_type=action_config.action_type,
            action_config_id=request.action_config_id,
            prompt=self._render_prompt(
                prompt.content if run_local_settings is None else run_local_settings.prompt,
                prompt_input,
            ),
            prompt_ref=prompt.prompt_ref,
            response_schema=None if response_schema is None else response_schema.schema,
            metadata=request.metadata,
            fixture_key=request.fixture_key,
            request_id=request.request_id,
            correlation_id=request.correlation_id,
            policy_override=(
                None if run_local_settings is None else run_local_settings.provider_policy
            ),
            model_addressing=(
                ProviderModelAddressing.policy_alias
                if run_local_settings is None
                else ProviderModelAddressing.direct
            ),
            reasoning_effort=(
                None if run_local_settings is None else run_local_settings.reasoning_effort
            ),
        )
        provider_policy = (
            self._require_provider_policy(action_config.provider_policy_ref)
            if run_local_settings is None
            else run_local_settings.provider_policy
        )
        cross_validator = self._output_cross_validators.get(action_config.action_type)
        local_review = run_local_settings.contextual_review if run_local_settings else None
        try:
            result = await self._structured_runner.run(
                provider_request,
                request_executor=lambda retry_request: self._provider_gateway.request(
                    retry_request,
                    session=session,
                ),
                validation_max_attempts=provider_policy.retry_policy.validation.max_attempts,
                input_payload=request.input_payload,
                cross_validator=cross_validator,
                prepare_output=prepare_output,
                allow_contextual_review=(
                    local_review is not None if run_local_settings
                    else action_config.metadata.get("contextual_language_review") is True
                ),
            )
        except PydanticAIValidationExhaustedError as exc:
            return self._to_executor_response(
                self._finalize_response(
                    response=exc.last_response,
                    prepare_output=prepare_output,
                    request=request,
                    action_type=action_config.action_type,
                    response_schema=response_schema,
                    session=session,
                )
            )
        approval = None
        review_failure = None
        if result.pending_review:
            try:
                await self._review_literals(
                    provider_request, provider_policy, result.pending_review,
                    semantic_attempt_index=result.semantic_attempt_index,
                    pydantic_run_id=result.pydantic_run_id, session=session,
                    local_review=local_review,
                )
                approval = (result.structured_output, result.pending_review)
            except StructuredOutputValidationError as exc:
                review_failure = exc
        return self._to_executor_response(
            self._finalize_response(
                response=result.last_response,
                prepare_output=prepare_output,
                request=request,
                action_type=action_config.action_type,
                response_schema=response_schema,
                session=session,
                approval=approval,
                review_failure=review_failure,
            )
        )

    async def _review_literals(
        self,
        request: ProviderRequest,
        generation_policy: ProviderPolicy,
        literals: tuple[DisputedLiteral, ...],
        *,
        semantic_attempt_index: int,
        pydantic_run_id: str,
        session: Session,
        local_review: tuple[PromptDefinition, SchemaDefinition] | None,
    ) -> None:
        if local_review is not None:
            prompt, schema = local_review
            retries = generation_policy.retry_policy
            policy = replace(generation_policy, retry_policy=replace(
                retries, transport=replace(retries.transport, max_attempts=1),
                validation=replace(retries.validation, max_attempts=1),
            ))
        else:
            try:
                policy, prompt, schema = resolve_contextual_review(
                    generation_policy, self._config_registry.provider_policies,
                    self._config_registry.prompts, self._config_registry.schemas,
                )
            except ValueError as exc:
                raise review_rejected() from exc
            limits = generation_policy.retry_policy.hard_limits
            cap = limits.max_physical_provider_calls_per_action + 1
            policy = replace(policy, retry_policy=replace(
                policy.retry_policy, hard_limits=replace(
                    policy.retry_policy.hard_limits, max_physical_provider_calls_per_action=cap,
                ),
            ))
        payload = review_input(literals)
        response = await self._provider_gateway.request(
            replace(
                request,
                provider_policy_ref=policy.provider_policy_ref,
                policy_override=policy,
                prompt=f"{prompt.content}\n\nEvidence JSON:\n{payload}",
                prompt_ref=prompt.prompt_ref,
                response_schema=schema.schema,
                messages=(),
                model_addressing=(
                    request.model_addressing if local_review
                    else ProviderModelAddressing.policy_alias
                ),
                reasoning_effort=request.reasoning_effort if local_review else None,
                fixture_key=REVIEW_FIXTURE_KEY,
                semantic_attempt_index=semantic_attempt_index,
                pydantic_run_id=pydantic_run_id,
                call_purpose=CONTEXTUAL_REVIEW_PURPOSE,
            ),
            session=session,
        )
        require_affirmative_review(response.output_text, literals)

    def _require_action_config(self, action_config_id: str) -> Any:
        action_config = self._config_registry.get_action_configuration(action_config_id)
        if action_config is None:
            raise LookupError(f"action config not found: {action_config_id}")
        return action_config

    def _require_action_definition(self, action_type: str) -> Any:
        action_definition = self._config_registry.get_action_definition(action_type)
        if action_definition is None:
            raise LookupError(f"action definition not found: {action_type}")
        return action_definition

    def _require_prompt(self, prompt_ref: str) -> Any:
        prompt = self._config_registry.get_prompt(prompt_ref)
        if prompt is None:
            raise LookupError(f"prompt not found: {prompt_ref}")
        return prompt

    def _require_provider_policy(self, provider_policy_ref: str) -> Any:
        provider_policy = self._config_registry.get_provider_policy(provider_policy_ref)
        if provider_policy is None:
            raise LookupError(f"provider policy not found: {provider_policy_ref}")
        return provider_policy

    def _render_prompt(self, template: str, input_payload: Mapping[str, Any]) -> str:
        if not input_payload:
            return template
        serialized_payload = json.dumps(dict(input_payload), sort_keys=True, ensure_ascii=False)
        return f"{template}\n\nInput payload:\n{serialized_payload}"

    def _finalize_response(
        self,
        *,
        response: ProviderResponse,
        request: ActionExecutorRequest,
        action_type: str,
        response_schema: Any,
        session: Session,
        prepare_output: PrepareOutput | None = None,
        approval: tuple[Mapping[str, Any] | None, tuple[DisputedLiteral, ...]] | None = None,
        review_failure: StructuredOutputValidationError | None = None,
    ) -> ProviderResponse:
        schema_mapping = None if response_schema is None else dict(response_schema.schema)
        if schema_mapping is None:
            return response
        cross_validator = self._output_cross_validators.get(action_type)

        def _check_cross_validation(validation_result: Any) -> None:
            if review_failure is not None:
                raise review_failure
            if approval is not None and approval[0] != validation_result.normalized_output:
                raise review_rejected()
            if cross_validator is not None:
                try:
                    cross_validator.validate(
                        input_payload=request.input_payload,
                        output=validation_result.normalized_output,
                    )
                except ContextualReviewRequired as exc:
                    if approval != (validation_result.normalized_output, exc.literals):
                        raise

        if self._artifact_service is None:
            validation_result = None
            try:
                if schema_mapping is not None:
                    validation_result = validate_structured_output(
                        response.output_text,
                        schema=schema_mapping,
                        schema_ref=response_schema.schema_ref,
                        schema_version=response_schema.version,
                        prepare_output=prepare_output,
                    )
                    _check_cross_validation(validation_result)
            except StructuredOutputError as exc:
                raise to_safe_validation_error(exc) from exc
            return replace(
                response,
                structured_output=(
                    response.structured_output
                    if validation_result is None
                    else validation_result.normalized_output
                ),
            )

        finalizer = StructuredOutputFinalizer(
            artifact_service=self._artifact_service,
            provider_call_repository=ProviderCallRepository(session),
        )
        finalized = finalizer.finalize(
            response.output_text,
            persistence_context=StructuredOutputPersistenceContext(
                tenant_id=request.tenant_id,
                region=request.region,
                product_id=request.product_id,
                frontend_id=request.frontend_id,
                scenario_session_id=request.scenario_session_id,
                job_id=request.job_id,
                action_run_id=request.action_run_id,
                workflow_id=request.workflow_id,
                workflow_version=request.workflow_version,
                guest_id=request.guest_id,
                user_id=request.user_id,
                handoff_id=metadata_str(request.metadata, "handoff_id"),
                scenario_chain_id=metadata_str(request.metadata, "scenario_chain_id"),
                acquisition_source=metadata_str(request.metadata, "acquisition_source"),
                action_type=action_type,
                action_config_id=request.action_config_id,
                atom_lab_run_id=(
                    None
                    if request.run_local_settings is None
                    else request.run_local_settings.run_id
                ),
            ),
            schema=schema_mapping,
            schema_ref=None if response_schema is None else response_schema.schema_ref,
            schema_version=None if response_schema is None else response_schema.version,
            prepare_output=prepare_output,
            post_schema_validation=_check_cross_validation,
        )
        return replace(
            response,
            structured_output=finalized.validation_result.normalized_output,
            metadata={
                **dict(response.metadata),
                "structured_output_artifact_id": finalized.artifact.id,
            },
        )

    def _to_executor_response(
        self,
        response: ProviderResponse,
    ) -> ActionExecutorResponse:
        return ActionExecutorResponse(
            structured_output=response.structured_output,
            metadata=dict(response.metadata),
            provider_call=ProviderCallInfo(
                provider_policy_ref=response.provider_policy_ref,
                provider=response.provider,
                model=response.model,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                latency_ms=response.latency_ms,
                estimated_cost=response.estimated_cost,
                metadata=dict(response.metadata),
            ),
        )
