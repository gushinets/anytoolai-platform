from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from anytoolai_platform_core.artifacts.canonical import CanonicalWorkflowResult
from anytoolai_platform_core.artifacts.models import ArtifactRecord, ArtifactStatus
from anytoolai_platform_core.bootstrap.registry import build_config_registry
from anytoolai_platform_core.handoffs.payloads import (
    HandoffPayloadBuilder,
    HandoffPayloadError,
    _public_preview,
)
from anytoolai_platform_core.scenarios.models import ScenarioSessionStatus
from anytoolai_platform_core.workflows.models import JobRecord, JobStatus

ROOT = Path(__file__).resolve().parents[5]


@pytest.fixture
def definition():
    return build_config_registry(ROOT / "configs/kernel").handoffs[
        "kernel_demo_source_to_target_v1"
    ]


def _canonical(presentation):
    canonical = Mock(spec=CanonicalWorkflowResult)
    canonical.normalized_output = {
        "values": {"deadline": "Confirmed"},
        "missing_fields": ["budget"],
    }
    canonical.presentation = presentation
    return canonical


def test_projector_fields_are_private_until_route_opts_in(definition):
    result = _canonical({"ready": False, "analysis_language": "de-DE", "internal_note": "private"})
    plain = _public_preview(definition, result)
    assert "presentation" not in plain
    assert _public_preview(replace(definition, preview_readiness=True), result) == {
        **plain,
        "presentation": {"ready": False, "analysis_language": "de-DE"},
    }


@pytest.mark.parametrize(
    "presentation",
    [
        {},
        [],
        {"ready": True},
        {"ready": 1, "analysis_language": "en"},
        {"ready": False, "analysis_language": {"model": "private"}},
        {"ready": False, "analysis_language": "invalid language"},
        {"ready": False, "analysis_language": "en" + "-abc" * 140},
        {"ready": False, "analysis_language": None, "extra": [{"rawProvider": "private"}]},
        {"ready": False, "analysis_language": "ru", "extra": ({"model": "private"},)},
    ],
)
def test_opted_in_presentation_rejects_invalid_or_internal_metadata(definition, presentation):
    with pytest.raises(HandoffPayloadError):
        _public_preview(replace(definition, preview_readiness=True), _canonical(presentation))


def test_nullable_language_supports_legacy_results(definition):
    result = _canonical({"ready": True, "analysis_language": None})
    assert _public_preview(replace(definition, preview_readiness=True), result)["presentation"] == {
        "ready": True, "analysis_language": None,
    }


def test_mapped_preview_also_enforces_public_field_safety(definition):
    route = replace(definition, preview_mapping={"model": "artifact.content_json.values.deadline"})
    with pytest.raises(HandoffPayloadError, match="internal fields"):
        _public_preview(route, _canonical({}))


@pytest.mark.parametrize(
    ("opt_in", "extra", "rejected"),
    [(False, {"rawProvider": "private"}, False),
     (True, {"internal_note": "private"}, False),
     (True, {"rawProvider": "private"}, True)],
)
def test_create_and_read_share_the_public_contract(definition, opt_in, extra, rejected):
    registry = build_config_registry(ROOT / "configs/kernel")
    scenario = registry.scenarios[definition.source_scenario_id]
    workflow = registry.workflows[scenario.workflow_id]
    scope = dict(
        tenant_id="anytoolai", region="default", product_id=definition.source_product_id,
        frontend_id="kernel_demo_ce", scenario_session_id="source-session",
    )
    job = JobRecord(
        **scope, workflow_id=workflow.workflow_id, workflow_version=workflow.version,
        status=JobStatus.succeeded, result_artifact_id="source-artifact",
    )
    schema = registry.schemas[workflow.output_schema_ref]
    artifact = ArtifactRecord(
        **scope, id=job.result_artifact_id, job_id=job.id, artifact_type="structured_output",
        status=ArtifactStatus.stored,
        content_json=_canonical({}).normalized_output,
        metadata={
            "artifact_role": "workflow_result", "workflow_id": workflow.workflow_id,
            "workflow_version": workflow.version, "schema_ref": schema.schema_ref,
            "schema_version": schema.version,
        },
    )
    route = replace(definition, preview_readiness=opt_in)
    presentation = {"ready": False, "analysis_language": None, **extra}
    registry = replace(
        registry, handoffs={**registry.handoffs, route.handoff_id: route},
        result_projectors={workflow.workflow_id: lambda output, _: (output, presentation)},
    )
    source = SimpleNamespace(
        id=job.scenario_session_id, product_id=job.product_id,
        scenario_id=scenario.scenario_id, status=ScenarioSessionStatus.completed,
    )
    jobs, artifacts, sessions = Mock(), Mock(), Mock()
    jobs.get.return_value = jobs.get_latest_for_scenario_session.return_value = job
    artifacts.get.return_value = artifacts.get_in_scope.return_value = artifact
    sessions.get_in_scope.return_value = source
    builder = HandoffPayloadBuilder(
        config_registry=registry, job_repository=jobs, artifact_repository=artifacts,
        session_repository=sessions,
    )
    record = SimpleNamespace(
        handoff_definition_id=route.handoff_id, source_scenario_id=source.scenario_id,
        source_product_id=source.product_id, source_scenario_session_id=source.id,
        source_job_id=job.id, source_artifact_id=artifact.id, tenant_id=job.tenant_id,
        region=job.region, target_product_id=route.target_product_id,
        target_scenario_id=route.target_scenario_id, target_frontend_id=route.target_frontend_id,
        preview_payload={"summary": "stale snapshot"},
    )
    args = dict(
        definition=route, tenant_id=job.tenant_id, region=job.region,
        source_scenario_session_id=source.id, source_artifact_id=artifact.id,
    )
    if rejected:
        with pytest.raises(HandoffPayloadError):
            builder.build(**args)
        assert builder.preview_for_record(record) == {}
    else:
        snapshot = builder.build(**args).preview_payload
        assert snapshot == artifact.content_json
        expected = {**snapshot}
        if opt_in:
            expected["presentation"] = {"ready": False, "analysis_language": None}
        assert builder.preview_for_record(record) == expected


def test_readiness_does_not_consume_persisted_preview_size_budget(definition):
    route = replace(definition, preview_readiness=True)
    result = _canonical({"ready": True, "analysis_language": "en"})
    result.normalized_output = {"values": ["x" * 505] * 16, "missing_fields": []}
    assert _public_preview(route, result, for_storage=True) == result.normalized_output
    assert _public_preview(route, result) == {"summary": "[TRUNCATED]"}


@pytest.mark.parametrize("snapshot", [{"summary": "legacy"}, {"nested": [{"model": "private"}]}])
def test_legacy_snapshot_is_still_checked_for_internal_fields(snapshot):
    registry = Mock()
    registry.get_scenario.return_value = registry.get_handoff.return_value = None
    builder = HandoffPayloadBuilder(
        config_registry=registry, job_repository=Mock(), artifact_repository=Mock(),
        session_repository=Mock(),
    )
    record = SimpleNamespace(
        source_scenario_id="scenario", handoff_definition_id="route", preview_payload=snapshot,
    )
    assert builder.preview_for_record(record) == (snapshot if "summary" in snapshot else {})
