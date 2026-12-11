from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from anytoolai_platform_core.artifacts.correlation import (
    build_artifact_correlation_metadata,
)
from anytoolai_platform_core.artifacts.models import ArtifactRecord
from anytoolai_platform_core.artifacts.service import ArtifactService
from anytoolai_platform_core.atom_lab.diagnostics import (
    ATOM_LAB_DEBUG_VERSION,
    bound_atom_lab_debug_text,
)
from anytoolai_platform_core.providers.models import ProviderCallRecord
from anytoolai_platform_core.providers.repository import ProviderCallRepository
from anytoolai_platform_core.structured_output.errors import (
    StructuredOutputError,
    StructuredOutputValidationError,
    to_safe_validation_error,
)
from anytoolai_platform_core.structured_output.validator import (
    PrepareOutput,
    StructuredOutputValidationResult,
    validate_structured_output,
)


@dataclass(frozen=True)
class StructuredOutputPersistenceContext:
    tenant_id: str
    region: str
    product_id: str
    frontend_id: str
    scenario_session_id: str
    job_id: str
    action_run_id: str
    workflow_id: str | None = None
    workflow_version: int | None = None
    guest_id: str | None = None
    user_id: str | None = None
    handoff_id: str | None = None
    scenario_chain_id: str | None = None
    acquisition_source: str | None = None
    action_type: str | None = None
    action_config_id: str | None = None
    atom_lab_run_id: str | None = None


@dataclass(frozen=True)
class StructuredOutputFinalizationResult:
    validation_result: StructuredOutputValidationResult
    artifact: ArtifactRecord


class StructuredOutputFinalizer:
    def __init__(
        self,
        *,
        artifact_service: ArtifactService,
        provider_call_repository: ProviderCallRepository | None = None,
    ) -> None:
        self._artifact_service = artifact_service
        self._provider_call_repository = provider_call_repository

    def finalize(
        self,
        raw_text: str,
        *,
        persistence_context: StructuredOutputPersistenceContext,
        schema: dict[str, object] | None,
        schema_ref: str | None = None,
        schema_version: int | None = None,
        prepare_output: PrepareOutput | None = None,
        post_schema_validation: Callable[[StructuredOutputValidationResult], None] | None = None,
    ) -> StructuredOutputFinalizationResult:
        try:
            validation_result = validate_structured_output(
                raw_text,
                schema=schema,
                schema_ref=schema_ref,
                schema_version=schema_version,
                prepare_output=prepare_output,
            )
            if post_schema_validation is not None:
                post_schema_validation(validation_result)
        except StructuredOutputError as exc:
            safe_error = to_safe_validation_error(exc)
            self.persist_debug_artifact(
                raw_text,
                persistence_context=persistence_context,
                safe_error=safe_error,
                schema_ref=schema_ref,
                schema_version=schema_version,
            )
            raise safe_error from exc
        except StructuredOutputValidationError as safe_error:
            self.persist_debug_artifact(
                raw_text,
                persistence_context=persistence_context,
                safe_error=safe_error,
                schema_ref=schema_ref,
                schema_version=schema_version,
            )
            raise

        provider_call = self._latest_provider_call(persistence_context.action_run_id)
        artifact = self._artifact_service.create_structured_output_artifact(
            tenant_id=persistence_context.tenant_id,
            region=persistence_context.region,
            product_id=persistence_context.product_id,
            frontend_id=persistence_context.frontend_id,
            scenario_session_id=persistence_context.scenario_session_id,
            job_id=persistence_context.job_id,
            action_run_id=persistence_context.action_run_id,
            content_json=validation_result.normalized_output,
            metadata=_build_structured_output_artifact_metadata(
                persistence_context=persistence_context,
                schema_ref=schema_ref,
                schema_version=schema_version,
                provider_call=provider_call,
            ),
        )
        return StructuredOutputFinalizationResult(
            validation_result=validation_result,
            artifact=artifact,
        )

    def persist_debug_artifact(
        self,
        raw_text: str,
        *,
        persistence_context: StructuredOutputPersistenceContext,
        safe_error: StructuredOutputValidationError,
        schema_ref: str | None = None,
        schema_version: int | None = None,
    ) -> ArtifactRecord:
        provider_call = self._latest_provider_call(persistence_context.action_run_id)
        lab_metadata: dict[str, object] = {}
        if persistence_context.atom_lab_run_id is not None:
            diagnostic = bound_atom_lab_debug_text(raw_text)
            raw_text = diagnostic.text
            lab_metadata = {
                "atom_lab_run_id": persistence_context.atom_lab_run_id,
                "atom_lab_debug_version": ATOM_LAB_DEBUG_VERSION,
                "truncated": diagnostic.truncated,
                "redacted": diagnostic.redacted,
            }
        return self._artifact_service.create_structured_output_debug_artifact(
            tenant_id=persistence_context.tenant_id,
            region=persistence_context.region,
            product_id=persistence_context.product_id,
            frontend_id=persistence_context.frontend_id,
            scenario_session_id=persistence_context.scenario_session_id,
            job_id=persistence_context.job_id,
            action_run_id=persistence_context.action_run_id,
            raw_output_text=raw_text,
            metadata={
                **_build_structured_output_artifact_metadata(
                    persistence_context=persistence_context,
                    schema_ref=schema_ref,
                    schema_version=schema_version,
                    provider_call=provider_call,
                ),
                "error_code": safe_error.code,
                "failure_kind": safe_error.failure_kind,
                "reason": safe_error.reason,
                "error_type": safe_error.error_type,
                **lab_metadata,
            },
        )

    def _latest_provider_call(self, action_run_id: str) -> ProviderCallRecord | None:
        if self._provider_call_repository is None:
            return None
        return self._provider_call_repository.get_latest_generation_for_action_run(action_run_id)


def _build_structured_output_artifact_metadata(
    *,
    persistence_context: StructuredOutputPersistenceContext,
    schema_ref: str | None = None,
    schema_version: int | None = None,
    provider_call: ProviderCallRecord | None = None,
) -> dict[str, object]:
    return build_artifact_correlation_metadata(
        workflow_id=persistence_context.workflow_id,
        workflow_version=persistence_context.workflow_version,
        guest_id=persistence_context.guest_id,
        user_id=persistence_context.user_id,
        scenario_chain_id=persistence_context.scenario_chain_id,
        handoff_id=persistence_context.handoff_id,
        acquisition_source=persistence_context.acquisition_source,
        action_type=persistence_context.action_type,
        action_config_id=persistence_context.action_config_id,
        schema_ref=schema_ref,
        schema_version=schema_version,
        provider_call_id=None if provider_call is None else provider_call.id,
        provider_policy_ref=(
            None if provider_call is None else provider_call.provider_policy_ref
        ),
        provider=None if provider_call is None else provider_call.provider,
        model=None if provider_call is None else provider_call.model,
        physical_call_index=(
            None if provider_call is None else provider_call.physical_call_index
        ),
        semantic_attempt_index=(
            None if provider_call is None else provider_call.semantic_attempt_index
        ),
        transport_attempt_index=(
            None if provider_call is None else provider_call.transport_attempt_index
        ),
        pydantic_run_id=None if provider_call is None else provider_call.pydantic_run_id,
        litellm_response_id=(
            None if provider_call is None else provider_call.litellm_response_id
        ),
    )
