from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import SchemaError
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema

from anytoolai_platform_core.artifacts.canonical import (
    CanonicalArtifactError,
    CanonicalWorkflowResult,
    resolve_canonical_workflow_result,
)
from anytoolai_platform_core.artifacts.repository import ArtifactRepository
from anytoolai_platform_core.common.literal_source import (
    LITERAL_SOURCE_PREFIX as _LITERAL_SOURCE_PREFIX,
)
from anytoolai_platform_core.common.literal_source import (
    parse_strict_literal_json as _parse_strict_literal_json,
)
from anytoolai_platform_core.config.registry import ConfigRegistry
from anytoolai_platform_core.handoffs.models import HandoffDefinition, HandoffRecord
from anytoolai_platform_core.results.validation import contains_forbidden_key
from anytoolai_platform_core.scenarios.models import ScenarioSessionStatus
from anytoolai_platform_core.scenarios.repository import ScenarioSessionRepository
from anytoolai_platform_core.structured_output.schemas import normalize_schema_mapping
from anytoolai_platform_core.workflows.repository import JobRepository

PREVIEW_MAX_DEPTH = 4
PREVIEW_MAX_ITEMS = 20
PREVIEW_MAX_STRING_LENGTH = 512
PREVIEW_MAX_BYTES = 8192
TRUNCATED = "[TRUNCATED]"


class HandoffPayloadError(ValueError):
    pass


class HandoffTargetSchemaError(HandoffPayloadError):
    pass


@dataclass(frozen=True)
class BuiltHandoffPayload:
    source_session: Any
    source_job: Any
    context_payload: dict[str, Any]
    preview_payload: dict[str, Any]


class HandoffPayloadBuilder:
    def __init__(
        self,
        *,
        config_registry: ConfigRegistry,
        session_repository: ScenarioSessionRepository,
        job_repository: JobRepository,
        artifact_repository: ArtifactRepository,
    ) -> None:
        self._registry = config_registry
        self._sessions = session_repository
        self._jobs = job_repository
        self._artifacts = artifact_repository

    def build(
        self,
        *,
        definition: HandoffDefinition,
        tenant_id: str,
        region: str,
        source_scenario_session_id: str,
        source_artifact_id: str,
    ) -> BuiltHandoffPayload:
        source_session = self._sessions.get_in_scope(
            source_scenario_session_id,
            tenant_id=tenant_id,
            region=region,
        )
        if source_session is None:
            raise HandoffPayloadError("source scenario session not found")
        if (
            source_session.product_id != definition.source_product_id
            or source_session.scenario_id != definition.source_scenario_id
            or source_session.status is not ScenarioSessionStatus.completed
        ):
            raise HandoffPayloadError("source scenario session is not ready for this handoff")
        source_job = self._jobs.get_latest_for_scenario_session(source_session.id)
        if source_job is None or source_job.result_artifact_id != source_artifact_id:
            raise HandoffPayloadError("source workflow result is not ready for handoff")
        artifact = self._artifacts.get(source_artifact_id)
        try:
            canonical = resolve_canonical_workflow_result(
                artifact=artifact,
                job=source_job,
                config_registry=self._registry,
            )
        except CanonicalArtifactError as exc:
            raise HandoffPayloadError(
                "source artifact is not a canonical workflow result"
            ) from exc
        normalized_artifact = canonical.normalized_output
        context_payload = _apply_mapping(
            definition.context_mapping, normalized_artifact, allow_literal=True
        )
        # The persisted snapshot retains the original mapping and its size budget.
        preview_payload = _public_preview(definition, canonical, for_storage=True)
        target_scenario = self._registry.get_scenario(definition.target_scenario_id)
        if target_scenario is None:
            raise HandoffPayloadError("target scenario is unavailable")
        target_workflow = self._registry.get_workflow(target_scenario.workflow_id)
        if target_workflow is None:
            raise HandoffPayloadError("target workflow is unavailable")
        target_schema = self._registry.get_schema(target_workflow.input_schema_ref)
        if target_schema is None:
            raise HandoffPayloadError("target workflow input schema is unavailable")
        try:
            normalized_schema = normalize_schema_mapping(target_schema.schema)
            assert normalized_schema is not None
            validate_json_schema(instance=context_payload, schema=normalized_schema)
        except JsonSchemaValidationError as exc:
            raise HandoffPayloadError(
                "mapped handoff context is invalid for target workflow"
            ) from exc
        except SchemaError as exc:
            raise HandoffTargetSchemaError(
                "target workflow input schema is invalid"
            ) from exc
        return BuiltHandoffPayload(
            source_session=source_session,
            source_job=source_job,
            context_payload=context_payload,
            preview_payload=preview_payload,
        )

    def preview_for_record(self, record: HandoffRecord) -> dict[str, Any]:
        scenario = self._registry.get_scenario(record.source_scenario_id)
        definition = self._registry.get_handoff(record.handoff_definition_id)
        has_projection = (
            scenario is not None and scenario.workflow_id in self._registry.result_projectors
        )
        if not has_projection and not (definition and definition.preview_readiness):
            if contains_forbidden_key(record.preview_payload):
                return {}
            return dict(record.preview_payload)

        if scenario is None:
            return {}
        job = self._jobs.get(record.source_job_id)
        if (
            definition is None
            or definition.source_product_id != record.source_product_id
            or definition.source_scenario_id != record.source_scenario_id
            or definition.target_product_id != record.target_product_id
            or definition.target_scenario_id != record.target_scenario_id
            or definition.target_frontend_id != record.target_frontend_id
            or job is None
            or job.workflow_id != scenario.workflow_id
            or job.product_id != record.source_product_id
            or job.scenario_session_id != record.source_scenario_session_id
        ):
            return {}
        artifact = self._artifacts.get_in_scope(
            record.source_artifact_id, tenant_id=record.tenant_id, region=record.region
        )
        try:
            canonical = resolve_canonical_workflow_result(
                artifact=artifact, job=job, config_registry=self._registry
            )
            return _public_preview(definition, canonical)
        except (CanonicalArtifactError, HandoffPayloadError):
            # A saved preview may predate projection. It must not be used as a fallback verdict.
            return {}


def _public_preview(
    definition: HandoffDefinition, canonical: CanonicalWorkflowResult, *, for_storage: bool = False
) -> dict[str, Any]:
    preview = _apply_mapping(
        definition.preview_mapping, canonical.normalized_output, allow_literal=False
    )
    if definition.preview_readiness:
        presentation = canonical.presentation
        if not isinstance(presentation, Mapping):
            raise HandoffPayloadError("invalid public readiness presentation")
        language = presentation.get("analysis_language")
        ready = presentation.get("ready")
        if (
            "presentation" in preview
            or contains_forbidden_key(presentation)
            or type(ready) is not bool
            or "analysis_language" not in presentation
            or (language is not None and (
                not isinstance(language, str)
                or len(language) > PREVIEW_MAX_STRING_LENGTH
                or not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", language)
            ))
        ):
            raise HandoffPayloadError("invalid public readiness presentation")
        if not for_storage:
            preview["presentation"] = {"ready": ready, "analysis_language": language}
    return _safe_preview(preview)


def _apply_mapping(
    mapping: Mapping[str, str],
    artifact: Mapping[str, Any],
    *,
    allow_literal: bool,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for target_path, source_path in mapping.items():
        if source_path.startswith(_LITERAL_SOURCE_PREFIX):
            if not allow_literal:
                raise HandoffPayloadError(
                    f"handoff literal source paths are not allowed here: {source_path}"
                )
            try:
                value = _parse_strict_literal_json(source_path[len(_LITERAL_SOURCE_PREFIX) :])
            except json.JSONDecodeError as exc:
                raise HandoffPayloadError(
                    f"handoff literal source path is not valid JSON: {source_path}"
                ) from exc
        else:
            parts = source_path.split(".")
            if parts[:2] != ["artifact", "content_json"]:
                raise HandoffPayloadError(
                    f"unsupported handoff source path: {source_path}"
                )
            current: Any = artifact
            for segment in parts[2:]:
                if not isinstance(current, Mapping) or segment not in current:
                    raise HandoffPayloadError(
                        f"handoff source path could not be resolved: {source_path}"
                    )
                current = current[segment]
            value = current
        _set_path(result, target_path, value)
    return result


def _set_path(target: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    if any(not part for part in parts):
        raise HandoffPayloadError(f"invalid handoff target path: {path}")
    current = target
    for part in parts[:-1]:
        child = current.setdefault(part, {})
        if not isinstance(child, dict):
            raise HandoffPayloadError(f"handoff target path collision: {path}")
        current = child
    current[parts[-1]] = value


def _safe_preview(value: dict[str, Any]) -> dict[str, Any]:
    sanitized = _sanitize_preview_value(value, depth=0)
    assert isinstance(sanitized, dict)
    encoded = json.dumps(sanitized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > PREVIEW_MAX_BYTES:
        return {"summary": TRUNCATED}
    if contains_forbidden_key(sanitized):
        raise HandoffPayloadError("handoff preview contains internal fields")
    return sanitized


def _sanitize_preview_value(value: Any, *, depth: int) -> Any:
    if depth >= PREVIEW_MAX_DEPTH:
        return TRUNCATED
    if value is None or isinstance(value, (bool, int, float)):
        return "[UNSUPPORTED]" if isinstance(value, float) and not math.isfinite(value) else value
    if isinstance(value, str):
        return (
            value
            if len(value) <= PREVIEW_MAX_STRING_LENGTH
            else value[:PREVIEW_MAX_STRING_LENGTH] + TRUNCATED
        )
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize_preview_value(item, depth=depth + 1)
            for key, item in list(value.items())[:PREVIEW_MAX_ITEMS]
        }
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_preview_value(item, depth=depth + 1)
            for item in list(value)[:PREVIEW_MAX_ITEMS]
        ]
    return "[UNSUPPORTED]"
