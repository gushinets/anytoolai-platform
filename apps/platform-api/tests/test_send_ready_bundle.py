"""Deterministic ANY-230 proof through the default API and worker composition."""

from __future__ import annotations

import asyncio
import json
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from anytoolai_platform_api.bootstrap import build_runtime
from anytoolai_platform_core.storage.db import event_log_table, provider_calls_table
from anytoolai_platform_core.storage.transactions import transaction_boundary
from anytoolai_platform_core.workflows.models import JobStatus
from anytoolai_platform_worker.composition import build_worker

from tests.support.fake_provider_recording import RecordingProviderAdapter

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/fixtures/provider/fake_provider_outputs"
GUEST = "guest_send_ready"
DIAGNOSE = "send_ready.diagnose_v1"
REWRITE = "send_ready.rewrite_v1"
DETECT = "send_ready.detect_v1"
SCORE = "send_ready.score_v1"
DRAFT = "You ignored my message.\nPlease confirm."
WEAK_DRAFT = "Can you help?"
AXES = ["clarity", "tone", "actionability"]


def response(key: str, suffix: str = "") -> dict[str, Any]:
    return json.loads((FIXTURES / f"{key}{suffix}.json").read_text(encoding="utf-8"))[
        "response_json"
    ]


def test_registered_in_default_runtime(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    registry = build_runtime(database_url="").config_registry
    product = registry.products["send_ready"]
    assert set(product.scenarios) == {DIAGNOSE, REWRITE}
    assert product.quota_policy_ref is None
    assert not product.commercial_admission_enabled
    for scenario, steps, action_types in [
        (
            DIAGNOSE,
            [DETECT, SCORE],
            ["text.detect_issues_by_taxonomy", "text.score_multidimensional_axes"],
        ),
        (REWRITE, [REWRITE], ["text.generate_gap_rewrites"]),
    ]:
        workflow = registry.get_workflow(scenario)
        assert [step.action_config_id for step in workflow.steps] == steps
        assert [registry.get_action_configuration(key).action_type for key in steps] == action_types


@pytest.fixture
def app(platform_api_app_factory):
    return platform_api_app_factory(guest_id=GUEST)


@pytest.fixture
def send_request(app, request_platform_api):
    def send(method, path, **kwargs):
        return asyncio.run(
            request_platform_api(app, method, path, request_id="req_send_ready", **kwargs)
        )

    return send


def start(send, scenario, payload):
    return send(
        "POST",
        f"/v1/products/send_ready/scenarios/{scenario}/start",
        json={"frontend_id": "web_mirror", "guest_id": GUEST, "input": payload},
    )


def process(session_factory, adapter):
    worker = build_worker(session_factory=session_factory, provider_adapters={"fake": adapter})
    try:
        return asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()


def ledger_count(session_factory, job_id=None):
    query = sa.select(sa.func.count()).select_from(provider_calls_table)
    if job_id is not None:
        query = query.where(provider_calls_table.c.job_id == job_id)
    with transaction_boundary(session_factory) as session:
        return session.execute(query).scalar_one()


def run_to_result(send, session_factory, adapter, scenario, payload, next_action, schema):
    started = start(send, scenario, payload)
    assert started.is_success, started.text
    started = started.json()
    job = process(session_factory, adapter)
    assert job.id == started["job_id"]
    assert job.status == JobStatus.succeeded, (job.error_code, job.error_message_safe)
    state = send("GET", f"/v1/scenario-sessions/{started['scenario_session_id']}").json()
    assert state["status"] == "completed"
    assert state["current_checkpoint_id"] == "result_ready"
    assert state["allowed_next_actions"] == [next_action]
    result = send("GET", f"/v1/results/{job.result_artifact_id}")
    assert result.status_code == HTTPStatus.OK, result.text
    body = result.json()
    assert body["schema_ref"] == schema
    assert body["schema_version"] == 1
    return started, job.result_artifact_id, body["output"]


@pytest.mark.parametrize(
    ("draft", "suffix", "selection"),
    [
        (DRAFT, "", 1),
        (WEAK_DRAFT, ".weak_input", 0),
    ],
)
def test_two_explicit_starts(send_request, session_factory, draft, suffix, selection):
    adapter = RecordingProviderAdapter(
        FIXTURES, variants={key: suffix for key in (DETECT, SCORE, REWRITE)} if suffix else None
    )
    diagnosis, diagnosis_artifact, output = run_to_result(
        send_request,
        session_factory,
        adapter,
        DIAGNOSE,
        {"source_text": draft},
        "select_gap",
        "send_ready.diagnose_output_v1",
    )
    assert output == {
        "source_text": draft,
        "issues": response(DETECT, suffix)["issues"],
        "assessment": response(SCORE, suffix),
    }
    assert [call.action_config_id for call in adapter.calls] == [DETECT, SCORE]
    assert adapter.input_payload(0) == {"source_text": draft, "taxonomy": AXES}
    scoring = adapter.input_payload(1)
    assert scoring["text"] == draft
    assert [axis["id"] for axis in scoring["axes"]] == AXES
    assert ledger_count(session_factory, diagnosis["job_id"]) == len((DETECT, SCORE))
    acknowledged = send_request(
        "POST",
        f"/v1/scenario-sessions/{diagnosis['scenario_session_id']}/next-actions/select_gap",
        json={"checkpoint_id": "result_ready"},
    )
    assert acknowledged.status_code == HTTPStatus.OK
    assert process(session_factory, adapter) is None
    assert len(adapter.calls) == len((DETECT, SCORE))

    gap = output["issues"][selection]["description"]
    rewrite, rewrite_artifact, rewritten = run_to_result(
        send_request,
        session_factory,
        adapter,
        REWRITE,
        {"source_text": output["source_text"], "selected_gap": gap},
        "copy_result",
        "send_ready.rewrite_output_v1",
    )
    assert diagnosis["scenario_session_id"] != rewrite["scenario_session_id"]
    assert diagnosis["job_id"] != rewrite["job_id"]
    assert diagnosis_artifact != rewrite_artifact
    assert rewritten == {"selected_gap": gap, **response(REWRITE, suffix)}
    assert [call.action_config_id for call in adapter.calls] == [DETECT, SCORE, REWRITE]
    assert adapter.input_payload(2) == {
        "source_text": draft,
        "gap": gap,
        "n": 3,
        "style": "conservative",
    }
    assert ledger_count(session_factory, rewrite["job_id"]) == 1
    assert process(session_factory, adapter) is None
    copied = send_request(
        "POST",
        f"/v1/scenario-sessions/{rewrite['scenario_session_id']}/next-actions/copy_result",
        json={"checkpoint_id": "result_ready"},
    )
    assert copied.status_code == HTTPStatus.OK
    with transaction_boundary(session_factory) as session:
        event = (
            session.execute(
                sa.select(event_log_table).where(
                    event_log_table.c.event_type == "client.next_action_clicked",
                    event_log_table.c.scenario_session_id == rewrite["scenario_session_id"],
                )
            )
            .mappings()
            .one()
        )
    assert event["properties"] == {"checkpoint_id": "result_ready", "next_action_id": "copy_result"}


@pytest.mark.parametrize(
    ("scenario", "payload"),
    [
        (DIAGNOSE, {}),
        (DIAGNOSE, {"source_text": ""}),
        (DIAGNOSE, {"source_text": " \n\u200b"}),
        (DIAGNOSE, {"source_text": "x" * 4001}),
        (DIAGNOSE, {"source_text": DRAFT, "extra": True}),
        (REWRITE, {"source_text": DRAFT}),
        (REWRITE, {"source_text": "", "selected_gap": "gap"}),
        (REWRITE, {"source_text": DRAFT, "selected_gap": " "}),
        (REWRITE, {"source_text": DRAFT, "selected_gap": "\u200b"}),
        (REWRITE, {"source_text": DRAFT, "selected_gap": 3}),
        (REWRITE, {"source_text": DRAFT, "selected_gap": []}),
        (REWRITE, {"source_text": DRAFT, "selected_gap": {}}),
        (REWRITE, {"source_text": DRAFT, "selected_gap": "gap", "n": 1}),
    ],
)
def test_invalid_starts(send_request, session_factory, scenario, payload):
    invalid = start(send_request, scenario, payload)
    assert invalid.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, invalid.text
    assert invalid.json()["error"]["code"] == "scenario_input_invalid"
    adapter = RecordingProviderAdapter(FIXTURES)
    assert process(session_factory, adapter) is None
    assert adapter.calls == []
    assert ledger_count(session_factory) == 0


@pytest.mark.parametrize("bad", ["duplicate", "best_pick", "invisible"])
def test_invalid_provider_rewrite_has_no_canonical_result(
    send_request, session_factory, tmp_path, bad
):
    malformed = response(REWRITE)
    if bad == "duplicate":
        malformed["rewrites"][1]["text"] = malformed["rewrites"][0]["text"]
    elif bad == "best_pick":
        malformed["best_pick"] = 3
    else:
        malformed["rewrites"][1]["explanation"] = "\u200b"
    (tmp_path / f"{REWRITE}.json").write_text(
        json.dumps({"response_json": malformed}), encoding="utf-8"
    )
    started = start(
        send_request, REWRITE, {"source_text": DRAFT, "selected_gap": "Clarify request"}
    )
    assert started.is_success, started.text
    adapter = RecordingProviderAdapter(tmp_path)
    job = process(session_factory, adapter)
    assert job.status == JobStatus.failed
    assert job.error_code == (
        "workflow_output_validation_failed"
        if bad == "invisible"
        else "structured_output_validation_failed"
    )
    assert ledger_count(session_factory, job.id) == 1
    assert job.result_artifact_id is None
    state = send_request(
        "GET", f"/v1/scenario-sessions/{started.json()['scenario_session_id']}"
    ).json()
    assert state["result_artifact_id"] is None
