"""HTTP admission through the real worker/ActionRunner boundary."""

from __future__ import annotations

import asyncio
import json
from http import HTTPStatus
from pathlib import Path

import pytest
from anytoolai_platform_actions.structured_llm.executor import StructuredLlmActionExecutor
from anytoolai_platform_core.atom_lab.repository import AtomLabRunRepository
from anytoolai_platform_core.providers.models import ProviderCallStatus, ProviderResponse
from anytoolai_platform_core.storage.transactions import transaction_boundary
from anytoolai_platform_worker.composition import build_worker
from test_atom_lab_history import _get
from test_atom_lab_runs import INPUTS, _factory, _payload, _post
from test_atom_lab_runs import app as app  # noqa: PLC0414 -- shared fixture

REPO_ROOT = Path(__file__).resolve().parents[3]
ACCEPTANCE_CASES = json.loads(
    (REPO_ROOT / "tests" / "fixtures" / "atom_lab_acceptance_cases.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("atom_id", INPUTS)
def test_submitted_payload_equals_snapshot_and_action_runner_input(app, monkeypatch, atom_id):
    """Catches HTTP/snapshot/workflow defaults changing omitted/null/false/zero inputs."""
    submitted = _payload(atom_id)
    response = _post(app, submitted)
    assert response.status_code == HTTPStatus.ACCEPTED, response.text
    run_id = response.json()["run_id"]
    factory = _factory(app)
    with transaction_boundary(factory) as session:
        record = AtomLabRunRepository(session).get(run_id)
        assert record is not None
        assert record.input_payload == submitted["input"]

    observed = []

    async def stop_before_external_provider(_executor, request, *, session):
        observed.append(dict(request.input_payload))
        raise RuntimeError("test stops after real ActionRunner input validation")

    monkeypatch.setattr(StructuredLlmActionExecutor, "execute", stop_before_external_provider)
    worker = build_worker(
        session_factory=factory,
        config_registry=app.state.runtime.config_registry,
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None and processed.id == response.json()["job_id"]
    assert observed == [submitted["input"]]
    with transaction_boundary(factory) as session:
        stored = AtomLabRunRepository(session).get(run_id)
        assert stored is not None and stored.input_payload == submitted["input"]


@pytest.mark.parametrize("acceptance_case", ACCEPTANCE_CASES, ids=lambda case: case["atom_id"])
def test_browser_acceptance_payload_equals_snapshot_and_action_runner_input(
    app, monkeypatch, acceptance_case,
):
    """Bridges the shared browser Form-mode payloads through durable execution unchanged."""
    submitted = {
        **_payload(acceptance_case["atom_id"]),
        "input": acceptance_case["input"],
    }
    response = _post(app, submitted)
    assert response.status_code == HTTPStatus.ACCEPTED, response.text
    run_id = response.json()["run_id"]
    factory = _factory(app)
    with transaction_boundary(factory) as session:
        record = AtomLabRunRepository(session).get(run_id)
        assert record is not None
        assert record.input_payload == acceptance_case["input"]

    observed = []

    async def stop_before_external_provider(_executor, request, *, session):
        observed.append(dict(request.input_payload))
        raise RuntimeError("test stops after real ActionRunner input validation")

    monkeypatch.setattr(StructuredLlmActionExecutor, "execute", stop_before_external_provider)
    worker = build_worker(
        session_factory=factory,
        config_registry=app.state.runtime.config_registry,
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()

    assert processed is not None and processed.id == response.json()["job_id"]
    assert observed == [acceptance_case["input"]]
    with transaction_boundary(factory) as session:
        stored = AtomLabRunRepository(session).get(run_id)
        assert stored is not None
        assert stored.input_payload == acceptance_case["input"]


class _FinalAnswerAdapter:
    def __init__(self, output):
        self.output = output
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ProviderResponse(
            provider_policy_ref=request.provider_policy_ref,
            provider=request.provider,
            model=request.model,
            output_text=self.output,
            status=ProviderCallStatus.succeeded,
        )


@pytest.mark.parametrize("success", [True, False])
def test_http_worker_terminal_history_and_idempotent_replay(app, success):
    """Catches terminal response drift or retries admitting another terminal execution."""
    expected = {
        "values": {"date": "2026-09-30"}, "missing_fields": [], "confidence": {"date": 0.9},
    }
    submitted = _payload()
    accepted = _post(app, submitted)
    assert accepted.status_code == HTTPStatus.ACCEPTED
    run_id = accepted.json()["run_id"]
    adapter = _FinalAnswerAdapter(json.dumps(expected) if success else "invalid final answer")
    worker = build_worker(
        session_factory=_factory(app), config_registry=app.state.runtime.config_registry,
        provider_adapters={"litellm": adapter},
    )
    try:
        asyncio.run(worker.process_next_job())
        detail = _get(app, "/" + run_id)
        replay = _post(app, submitted)
        assert asyncio.run(worker.process_next_job()) is None
    finally:
        worker.dispose()
    assert detail.status_code == HTTPStatus.OK
    expected_status = "succeeded" if success else "failed"
    assert detail.json()["status"] == expected_status
    assert detail.json()["snapshot"]["input"] == submitted["input"]
    assert replay.status_code == HTTPStatus.ACCEPTED
    assert replay.json() == {**accepted.json(), "status": expected_status}
    assert _get(app, "/" + run_id).json() == detail.json()
    assert _get(app, "/" + run_id, access=None).status_code == HTTPStatus.UNAUTHORIZED
    assert len(_get(app).json()["items"]) == 1
    assert adapter.requests
    assert all(request.model == submitted["model_id"] for request in adapter.requests)
    assert all(
        request.reasoning_effort.value == submitted["reasoning_effort"]
        for request in adapter.requests
    )
    expected_prompt = (
        submitted["prompt"]
        + "\n\nInput payload:\n"
        + json.dumps(submitted["input"], sort_keys=True, ensure_ascii=False)
    )
    assert all(request.prompt == expected_prompt for request in adapter.requests)
    if success:
        assert detail.json()["result"] == expected
        assert detail.json()["diagnostics"]["succeeded_first_attempt"] is True
    else:
        assert detail.json()["result"] is None
        debug, = detail.json()["diagnostics"]["debug_artifacts"]
        assert debug["raw_output_text"] == "invalid final answer"
        assert debug["truncated"] is False


@pytest.mark.parametrize("exclusive", [False, True])
@pytest.mark.parametrize("language", [None, "en"])
def test_a04_generic_language_selection_does_not_implicitly_exclude_taxonomy_groups(
    app, exclusive, language,
):
    input_payload = {
        "source_text": "Please create a website for a small local business.",
        "context": "I develop websites for small local shops.",
        "taxonomy": ["missing_task_description", "experience_gap"],
    }
    if exclusive:
        input_payload["notice_categories"] = ["missing_task_description"]
    if language:
        input_payload["description_language"] = language
    output = {"issues": [
        {"category": "missing_task_description", "description": "Please describe the task in more detail.", "severity": "high"},
        {"category": "experience_gap", "description": "No relevant work experience is described.", "severity": "medium"},
    ]}
    response = _post(app, _payload("A04", input=input_payload))
    assert response.status_code == HTTPStatus.ACCEPTED, response.text
    adapter = _FinalAnswerAdapter(json.dumps(output))
    worker = build_worker(
        session_factory=_factory(app), config_registry=app.state.runtime.config_registry,
        provider_adapters={"litellm": adapter},
    )
    try:
        asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    detail = _get(app, "/" + response.json()["run_id"])
    assert detail.status_code == HTTPStatus.OK
    assert detail.json()["status"] == ("failed" if exclusive else "succeeded")
    assert adapter.requests
    assert all(request.call_purpose == "generation" for request in adapter.requests)


@pytest.mark.parametrize(
    "category", ["missing_task_description", "ordinary", None, [], {}, 12, True],
)
@pytest.mark.parametrize("source", ["Please review the requirements for this project.", "website"])
def test_a06_notice_recovery_requires_string_category(app, category, source):
    input_payload = {
        "context": {
            "task_text": source,
            "freelancer_positioning": "I develop websites for small local shops.",
        },
        "objective": "Write a proposal or missing-input notice.",
        "constraints": {
            "language_source_field": "task_text",
            "language_recovery": {
                "claim_categories": ["missing_task_description"],
                "source_field": "freelancer_positioning",
            },
            "claims_to_avoid": [{"description": "Avoid unconfirmed claims", "category": category}],
        },
    }
    response = _post(app, _payload("A06", input=input_payload))
    allowed = source != "website" or category == "missing_task_description"
    expected = HTTPStatus.ACCEPTED if allowed else HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.status_code == expected, response.text


@pytest.mark.parametrize("use_product_prompt", [False, True])
def test_generic_a06_keeps_model_authored_html(app, use_product_prompt):
    submitted = _payload("A06", input={
        "context": {"notes": "Пожалуйста, запросите согласованную предоплату до начала проекта."},
        "objective": "Составить сообщение.",
        "constraints": {"format": "html", "language": "ru", "language_source_field": "notes"},
    })
    if use_product_prompt:
        ref = "client_update_writer.prepaid_request_compose_persuasive_text.v1"
        product_prompt = app.state.runtime.config_registry.get_prompt(ref)
        submitted.update(prompt_source_ref=ref, prompt=product_prompt.content)
    accepted = _post(app, submitted)
    assert accepted.status_code == HTTPStatus.ACCEPTED, accepted.text
    output = {"text": (
        '<p aria-live="polite" aria-hidden="false" spellcheck="false" align="center" '
        'style="color: red; grid-template-areas: \'header header\' \'aside main\'; '
        'grid-template: \'header header\' auto \'aside main\' 1fr / auto 1fr; '
        'grid-template-columns: [main-start] 1fr [main-end]; grid-column: main-start / main-end; '
        'font-feature-settings: \'liga\' 1;">'
        'Пожалуйста, подтвердите согласованные условия оплаты перед началом проекта.</p>'
    )}
    adapter = _FinalAnswerAdapter(json.dumps(output))
    worker = build_worker(
        session_factory=_factory(app), config_registry=app.state.runtime.config_registry,
        provider_adapters={"litellm": adapter},
    )
    try:
        asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    detail = _get(app, "/" + accepted.json()["run_id"]).json()
    assert detail["status"] == "succeeded"
    assert detail["result"] == output
    request, = adapter.requests
    prompt_input = json.loads(request.prompt.rsplit("\n\nInput payload:\n", 1)[1])
    assert prompt_input["constraints"]["format"] == "html"
