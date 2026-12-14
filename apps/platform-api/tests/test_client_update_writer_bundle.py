"""ANY-413 quick-check-covered evidence for the client_update_writer product bundle.

Three kinds of proof, all DB-free except the last (which uses the SQLite runtime harness, not
Postgres, so it stays inside quick-check's "not slow" pytest subset -- see
apps/platform-api/tests/test_demo_api.py for the same SQLite pattern):

1. The product loads through anytoolai_platform_api.bootstrap.build_runtime()'s real default
   bundle set (FreelancerSuiteBundle -- no test-only fixture bundle involved), proving the
   composition boundary actually wires client_update_writer in, mirrors
   apps/platform-api/tests/test_bundle_composition.py's approach for the ANY-32 loader itself.
2. Each mode's product-owned input schema rejects malformed input (missing required field,
   invalid tone enum), and the shared compose_reply output schema rejects a malformed output --
   proving schemas are non-permissive, not just present.
3. An end-to-end scenario-start + worker step-run happy path for *all three* modes using the fake
   provider, asserting the produced artifact matches the deterministic fixture -- PrepaidRequest's
   single compose_persuasive_text step runs for real here too, not just at the config/schema
   level, so a wiring regression (a broken mapping, a dropped step) actually fails a test instead
   of only showing up at runtime.
"""

from __future__ import annotations

import asyncio
import json
import unicodedata
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import sqlalchemy as sa
from anytoolai_platform_api.bootstrap import build_runtime
from anytoolai_platform_actions.structured_llm.contextual_review import (
    ContextualReviewRequired,
    require_affirmative_review,
)
from anytoolai_platform_actions.structured_llm.cross_validation import PersuasiveTextCrossValidator
from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from anytoolai_platform_core.providers.adapters.fake import FakeProviderAdapter
from anytoolai_platform_core.providers.models import (
    CONTEXTUAL_REVIEW_PURPOSE,
    ProviderResponse,
    ResolvedProviderRequest,
)
from anytoolai_platform_core.scenarios.checkpoints import RESULT_READY_CHECKPOINT_ID
from anytoolai_platform_core.storage.db import (
    event_log_table,
    guest_quota_usage_table,
    jobs_table,
    scenario_sessions_table,
)
from anytoolai_platform_core.storage.transactions import SessionFactory, transaction_boundary
from anytoolai_platform_core.structured_output.errors import StructuredOutputValidationError
from anytoolai_platform_core.structured_output.schemas import normalize_schema_mapping
from anytoolai_platform_core.workflows.mappings import resolve_step_input
from anytoolai_platform_core.workflows.models import JobStatus
from anytoolai_platform_worker.composition import build_worker
from test_atom_runtime_matrix import _EXPECTED_EVENT_TYPES

from tests.db_support import read_execution_rows

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_ROOT = REPO_ROOT / "configs" / "kernel"
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "provider" / "fake_provider_outputs"
GUEST_ID = "guest_client_update_writer"
REQUEST_ID = "req_client_update_writer_test"

# action.started/action.succeeded, the two event types whose ordering (per action_run_id) proves
# real step-by-step interleaving rather than just "two rows of each type exist somewhere" --
# mirrors test_composite_workflow_matrix.py's own constant of the same name/shape.
_ACTION_EVENT_TYPES = ("action.started", "action.succeeded")


_MODE_WORKFLOWS = {
    "update": (
        "client_update_writer.update_v1",
        "client_update_writer.update_input_v1",
        ("text.compose_reply",),
    ),
    "prepaid_request": (
        "client_update_writer.prepaid_request_v1",
        "client_update_writer.prepaid_request_input_v1",
        ("text.compose_persuasive_text",),
    ),
    "reply_draft": (
        "client_update_writer.reply_draft_v1",
        "client_update_writer.reply_draft_input_v1",
        ("text.compose_reply",),
    ),
}

# Full (step_id, action_type, action_config_id) triples per mode, in declared workflow order --
# code review finding: the existing per-mode evidence only correlated job_id -> processed job and
# scenario_session_id -> result artifact; it never proved that action_run/provider_call/artifact/
# event rows for a run are correctly linked to each other and to the run's own identifiers,
# each step needing its own correctly-linked action_run + provider_call.
_MODE_EXPECTED_STEPS = {
    "update": (("compose_reply", "text.compose_reply", "client_update_writer.update_compose_reply_v1"),),
    "reply_draft": (
        ("compose_reply", "text.compose_reply", "client_update_writer.reply_draft_compose_reply_v1"),
    ),
    "prepaid_request": (
        (
            "compose_persuasive_text",
            "text.compose_persuasive_text",
            "client_update_writer.prepaid_request_compose_persuasive_text_v1",
        ),
    ),
}


def test_client_update_writer_loads_through_the_real_default_bundle_set() -> None:
    result = build_runtime(config_root=CONFIG_ROOT)

    assert "freelancer_suite" in result.loaded_bundles
    assert "client_update_writer" in result.config_registry.products

    product = result.config_registry.products["client_update_writer"]
    assert set(product.scenarios) == {
        "client_update_writer.update_v1",
        "client_update_writer.prepaid_request_v1",
        "client_update_writer.reply_draft_v1",
    }

    for mode, (workflow_id, input_schema_ref, expected_action_types) in _MODE_WORKFLOWS.items():
        scenario = result.config_registry.get_scenario(workflow_id)
        assert scenario is not None, mode
        assert scenario.workflow_id == workflow_id

        workflow = result.config_registry.get_workflow(workflow_id)
        assert workflow is not None, mode
        assert workflow.input_schema_ref == input_schema_ref
        assert workflow.output_schema_ref == "kernel.schemas.compose_reply_output_v1"

        # Exact per-step action_type sequence, not membership -- a step wired to the wrong atom
        # (e.g. compose_reply instead of compose_persuasive_text) must fail here.
        actual_action_types = tuple(
            result.config_registry.get_action_configuration(step.action_config_id).action_type
            for step in workflow.steps
        )
        assert actual_action_types == expected_action_types, mode


@pytest.mark.parametrize(
    ("schema_ref", "valid_input", "invalid_input"),
    [
        (
            "client_update_writer.update_input_v1",
            {"progress_notes": "Homepage is done.", "tone": "warm"},
            {"tone": "warm"},  # missing required progress_notes
        ),
        (
            "client_update_writer.update_input_v1",
            {"progress_notes": "Homepage is done.", "tone": "warm"},
            {"progress_notes": "Homepage is done.", "tone": "furious"},  # invalid enum
        ),
        (
            "client_update_writer.reply_draft_input_v1",
            {
                "client_message": "When will this ship?",
                "reply_goal": "Give a concrete date.",
                "tone": "neutral",
            },
            {"client_message": "When will this ship?", "tone": "neutral"},  # missing reply_goal
        ),
        (
            "client_update_writer.prepaid_request_input_v1",
            {
                "billing_context": {"notes": "Phase 2 kickoff.", "amount": "$500"},
                "tone": "firm",
            },
            {"tone": "firm"},  # missing required billing_context
        ),
        (
            "client_update_writer.prepaid_request_input_v1",
            {
                "billing_context": {"notes": "Phase 2 kickoff.", "amount": "$500"},
                "tone": "firm",
            },
            {
                "billing_context": {"notes": "Phase 2 kickoff."},  # missing required amount
                "tone": "firm",
            },
        ),
    ],
    ids=[
        "update_missing_progress_notes",
        "update_invalid_tone_enum",
        "reply_draft_missing_reply_goal",
        "prepaid_request_missing_billing_context",
        "prepaid_request_billing_context_missing_amount",
    ],
)
def test_mode_input_schemas_are_non_permissive(
    schema_ref: str,
    valid_input: dict[str, Any],
    invalid_input: dict[str, Any],
) -> None:
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    schema_definition = registry.get_schema(schema_ref)
    assert schema_definition is not None, schema_ref

    schema = normalize_schema_mapping(schema_definition.schema)
    jsonschema.validate(valid_input, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(invalid_input, schema)


def test_compose_reply_output_schema_rejects_malformed_output() -> None:
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    schema_definition = registry.get_schema("kernel.schemas.compose_reply_output_v1")
    assert schema_definition is not None
    schema = normalize_schema_mapping(schema_definition.schema)

    jsonschema.validate({"text": "Thanks for the update."}, schema)
    with pytest.raises(jsonschema.ValidationError):
        # Missing the required `text` field.
        jsonschema.validate({"call_to_action": "Reply by Friday."}, schema)
    with pytest.raises(jsonschema.ValidationError):
        # Unknown field -- additionalProperties: false.
        jsonschema.validate(
            {"text": "Thanks for the update.", "unexpected_field": "nope"},
            schema,
        )


# `session_factory`/`platform_api_app_factory`/`request_platform_api` (SQLite-backed) come from
# apps/platform-api/tests/conftest.py, shared with test_demo_api.py and test_proposal_ai_bundle.py.


@pytest.fixture
def app(platform_api_app_factory):
    return platform_api_app_factory(guest_id=GUEST_ID)


_MODE_HAPPY_PATH_CASES = {
    "update": (
        {
            "progress_notes": (
                "Homepage redesign is done and ready for review by Friday. Checkout flow work "
                "is in progress, no blockers so far."
            ),
            "tone": "warm",
        },
        {
            "text": (
                "Quick update: the homepage redesign is done and ready for review by Friday. "
                "Checkout flow work is in progress, no blockers so far.\n\n"
                "Let me know if you'd like any changes to the homepage."
            ),
        },
    ),
    "reply_draft": (
        {
            "client_message": "When will this ship?",
            "reply_goal": (
                "State that the revised delivery date is next Wednesday, which covers both the "
                "copy edits and the final review pass."
            ),
            "tone": "neutral",
        },
        {
            "text": (
                "Thanks for the question about the timeline. The revised delivery date is next "
                "Wednesday, which covers both the copy edits and the final review pass."
            ),
        },
    ),
    "prepaid_request": (
        {
            "billing_context": {
                "notes": "The approved design phase wraps up this week; phase 2 (development) starts next.",
                "amount": "$500",
                "due_date": "Friday",
            },
            "tone": "firm",
            "constraints": {"language": "en", "max_length": 500, "output_format": "plain_text"},
        },
        {
            "text": (
                "With the approved design phase wrapping up this week and phase 2 "
                "(development) starting next, could you send the $500 prepayment for phase 2 "
                "by Friday? Please let me know once it has been sent."
            ),
        },
    ),
}


@pytest.mark.parametrize(
    ("mode", "start_input", "expected_output"),
    [(mode, *case) for mode, case in _MODE_HAPPY_PATH_CASES.items()],
    ids=_MODE_HAPPY_PATH_CASES.keys(),
)
def test_mode_happy_path_produces_the_deterministic_fixture_result(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
    mode: str,
    start_input: dict[str, Any],
    expected_output: dict[str, Any],
) -> None:
    # scenario_id and workflow_id are the same string by this product's own design (one
    # scenario per mode, 1:1 with its workflow) -- reusing _MODE_WORKFLOWS here instead of a
    # second literal keeps that id defined in exactly one place.
    scenario_id = _MODE_WORKFLOWS[mode][0]
    started = asyncio.run(
        request_platform_api(
            app,
            "POST",
            f"/v1/products/client_update_writer/scenarios/{scenario_id}/start",
            json={
                "frontend_id": "web_mirror",
                "guest_id": GUEST_ID,
                "input": start_input,
            },
            request_id=REQUEST_ID,
        )
    ).json()

    queued = asyncio.run(request_platform_api(
        app, "GET", f"/v1/scenario-sessions/{started['scenario_session_id']}",
        request_id=REQUEST_ID,
    ))
    assert queued.status_code == HTTPStatus.OK
    assert queued.json()["scenario_id"] == scenario_id
    assert queued.json()["status"] == "started"
    assert queued.json()["result_artifact_id"] is None

    worker = build_worker(
        session_factory=session_factory,
        config_root=CONFIG_ROOT,
        provider_adapters={"fake": FakeProviderAdapter(FIXTURE_ROOT)},
    )
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()

    assert processed is not None
    assert processed.id == started["job_id"]
    assert processed.status is JobStatus.succeeded, (
        processed.error_code,
        processed.error_message_safe,
    )
    assert processed.result_artifact_id is not None

    session_response = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/scenario-sessions/{started['scenario_session_id']}",
            request_id=REQUEST_ID,
        )
    )
    assert session_response.status_code == HTTPStatus.OK
    session_body = session_response.json()
    assert session_body["scenario_id"] == scenario_id
    assert session_body["status"] == "completed"
    assert session_body["current_checkpoint_id"] == RESULT_READY_CHECKPOINT_ID
    assert session_body["allowed_next_actions"] == ["copy_result"]
    assert session_body["result_artifact_id"] == processed.result_artifact_id

    result_response = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/results/{processed.result_artifact_id}",
            request_id=REQUEST_ID,
        )
    )
    assert result_response.status_code == HTTPStatus.OK
    result_body = result_response.json()
    assert result_body["schema_ref"] == "kernel.schemas.compose_reply_output_v1"
    assert result_body["output"] == expected_output

    # Code review finding: prove session/job/action/provider/artifact/event correlation across the
    # real pipeline, not just that the final output matches.
    with transaction_boundary(session_factory) as session:
        action_runs, provider_calls, artifacts, events = read_execution_rows(
            session, job_id=started["job_id"], scenario_session_id=started["scenario_session_id"],
        )

    # Step order: the action_runs row sequence matches the workflow's declared step order exactly
    # -- for PrepaidRequest, this is what actually distinguishes "both steps really ran, in order"
    # from "the job merely succeeded".
    actual_steps = tuple((run["step_id"], run["action_type"], run["action_config_id"]) for run in action_runs)
    assert actual_steps == _MODE_EXPECTED_STEPS[mode]

    # scenario_session_id correlation: every action_run/provider_call/artifact row for this job
    # carries this run's scenario_session_id, not just job_id.
    for label, rows in (("action_runs", action_runs), ("provider_calls", provider_calls), ("artifacts", artifacts)):
        for row in rows:
            assert row["scenario_session_id"] == started["scenario_session_id"], label

    # Provider-call correlation: exactly one provider_calls row per action_run -- proves
    # each step made its own provider call, not one call shared/skipped.
    provider_calls_by_action_run: dict[str, list[dict[str, Any]]] = {}
    for call in provider_calls:
        provider_calls_by_action_run.setdefault(call["action_run_id"], []).append(call)
    for run in action_runs:
        assert len(provider_calls_by_action_run.get(run["id"], [])) == 1
        assert provider_calls_by_action_run[run["id"]][0]["job_id"] == started["job_id"]

    # Artifact lineage: every step has its own output artifact, and the job's canonical result
    # artifact is a separate row (action_run_id is None), never reusing a step's own artifact id.
    step_output_artifact_ids = {run["id"]: run["output_artifact_id"] for run in action_runs}
    for artifact_id in step_output_artifact_ids.values():
        assert artifact_id is not None
        assert any(artifact["id"] == artifact_id for artifact in artifacts)
    result_artifact = next(artifact for artifact in artifacts if artifact["id"] == processed.result_artifact_id)
    assert result_artifact["action_run_id"] is None
    assert processed.result_artifact_id not in step_output_artifact_ids.values()

    # Event coverage, plus per-step action.started/action.succeeded ordering: flattens those two
    # event types into one trace ordered by timestamp and resolves each row to its step via
    # action_run_id, proving real interleaving (started, succeeded, started, ...)
    # rather than each event type's own sub-sequence independently matching step order.
    event_types = {event_row["event_type"] for event_row in events}
    assert _EXPECTED_EVENT_TYPES.issubset(event_types)
    for event_row in events:
        if event_row["job_id"] is not None:
            assert event_row["job_id"] == started["job_id"]

    step_id_by_action_run_id = {run["id"]: run["step_id"] for run in action_runs}
    expected_step_order = [step_id for step_id, _action_type, _config_id in _MODE_EXPECTED_STEPS[mode]]
    expected_trace = [
        (step_id, event_type) for step_id in expected_step_order for event_type in _ACTION_EVENT_TYPES
    ]
    actual_trace = [
        (step_id_by_action_run_id[row["action_run_id"]], row["event_type"])
        for row in events
        if row["event_type"] in _ACTION_EVENT_TYPES
    ]
    assert actual_trace == expected_trace

    # Code review finding (xhigh #5): nothing structurally guarantees amount/due_date survive a
    # future prompt/fixture edit -- several earlier rounds each caught one way they'd been
    # dropped or altered. Assert directly against this test's own `start_input`, independent of
    # `expected_output`'s hardcoded string, so a future edit that updates the fixture and
    # `expected_output` together but drops a fact still fails here.
    if mode == "prepaid_request":
        billing_context = start_input["billing_context"]
        assert billing_context["amount"] in result_body["output"]["text"]
        assert billing_context["due_date"] in result_body["output"]["text"]

    # Code review finding (me #13): the happy path stopped at asserting `copy_result` is
    # *allowed* -- it never actually called the next-action endpoint or checked that the
    # activation event this product's own contract promises actually gets recorded.
    next_action_response = asyncio.run(
        request_platform_api(
            app,
            "POST",
            f"/v1/scenario-sessions/{started['scenario_session_id']}/next-actions/copy_result",
            json={"checkpoint_id": RESULT_READY_CHECKPOINT_ID},
            request_id=REQUEST_ID,
        )
    )
    assert next_action_response.status_code == HTTPStatus.OK

    with transaction_boundary(session_factory) as session:
        event_row = session.execute(
            sa.select(event_log_table).where(
                event_log_table.c.event_type == "client.next_action_clicked"
            )
        ).mappings().one()

    assert event_row["scenario_session_id"] == started["scenario_session_id"]
    assert event_row["job_id"] == started["job_id"]
    assert event_row["properties"] == {
        "checkpoint_id": RESULT_READY_CHECKPOINT_ID,
        "next_action_id": "copy_result",
    }


class _WeakInputProviderAdapter(FakeProviderAdapter):
    """Forces every provider call in a worker run to resolve `<action_config_id>.weak_input`
    instead of the happy-path `<action_config_id>` fixture. FakeProviderAdapter only ever falls
    back to a call's own action_config_id, so nothing else proves a checked-in `.weak_input.json`
    fixture is actually reachable through the real pipeline (it could be schema-valid but
    unreachable, or simply wrong, while every other test still passed). Test-only -- no
    product/platform runtime change; generalizes apps/platform-api/tests/test_proposal_ai_bundle.py's
    single-fixed-key `_FixedFixtureProviderAdapter` to a multi-step workflow, where each step needs
    its own weak fixture rather than one shared key."""

    async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
        return await super().complete(
            replace(request, fixture_key=f"{request.action_config_id}.weak_input")
        )


_MODE_WEAK_INPUT_CASES = {
    "update": (
        {"progress_notes": "Still working on it.", "tone": "neutral"},
        "client_update_writer.update_compose_reply_v1",
    ),
    "reply_draft": (
        {
            "client_message": "Any update?",
            "reply_goal": "Acknowledge and say more soon.",
            "tone": "neutral",
        },
        "client_update_writer.reply_draft_compose_reply_v1",
    ),
    "prepaid_request": (
        {
            "billing_context": {"notes": "Work is ongoing.", "amount": "the agreed amount"},
            "tone": "neutral", "constraints": {"language": "en"},
        },
        "client_update_writer.prepaid_request_compose_persuasive_text_v1",
    ),
}


@pytest.mark.parametrize(
    ("mode", "start_input", "final_action_config_id"),
    [(mode, *case) for mode, case in _MODE_WEAK_INPUT_CASES.items()],
    ids=_MODE_WEAK_INPUT_CASES.keys(),
)
def test_weak_input_fixture_is_reachable_end_to_end(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
    mode: str,
    start_input: dict[str, Any],
    final_action_config_id: str,
) -> None:
    scenario_id = _MODE_WORKFLOWS[mode][0]
    expected_output = json.loads(
        (FIXTURE_ROOT / f"{final_action_config_id}.weak_input.json").read_text(encoding="utf-8")
    )["response_json"]

    started = asyncio.run(
        request_platform_api(
            app,
            "POST",
            f"/v1/products/client_update_writer/scenarios/{scenario_id}/start",
            json={
                "frontend_id": "web_mirror",
                "guest_id": GUEST_ID,
                "input": start_input,
            },
            request_id=REQUEST_ID,
        )
    ).json()

    worker = build_worker(
        session_factory=session_factory,
        config_root=CONFIG_ROOT,
        provider_adapters={"fake": _WeakInputProviderAdapter(FIXTURE_ROOT)},
    )
    processed = asyncio.run(worker.process_next_job())
    worker.dispose()

    assert processed is not None
    assert processed.status is JobStatus.succeeded, (
        processed.error_code,
        processed.error_message_safe,
    )
    assert processed.result_artifact_id is not None

    result_response = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/results/{processed.result_artifact_id}",
            request_id=REQUEST_ID,
        )
    )
    assert result_response.status_code == HTTPStatus.OK
    result_body = result_response.json()
    assert result_body["schema_ref"] == "kernel.schemas.compose_reply_output_v1"
    assert result_body["output"] == expected_output


def test_prepaid_request_step_receives_the_whole_billing_context() -> None:
    result = build_runtime(config_root=CONFIG_ROOT)
    workflow = result.config_registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    (step,) = workflow.steps
    billing = {"notes": "Kickoff.", "amount": "$500", "due_date": "Friday"}

    resolved = resolve_step_input(
        input_mapping=step.input_mapping,
        scenario_input={"billing_context": billing, "tone": "firm"},
        step_outputs={},
        context={},
    )

    assert resolved["context"] == billing


@pytest.mark.parametrize("mode", ["update", "reply_draft"])
@pytest.mark.parametrize("single_text", [False, True], ids=["legacy", "single-text"])
def test_reply_layout_preserves_api_length_contract(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
    tmp_path: Path,
    mode: str,
    single_text: bool,
) -> None:
    legacy_max_length = 50
    url = "https://example.com/scheduling/homepage-review/choose-a-time"
    action = f"Please schedule the review at {url}"
    assert len(url) > legacy_max_length
    notes = f"The homepage is ready. {action}"
    start_input = (
        {"progress_notes": notes}
        if mode == "update"
        else {"client_message": "Is the homepage ready?", "reply_goal": notes}
    )
    start_input.update(
        tone="neutral", constraints={"max_length": 200 if single_text else legacy_max_length}
    )
    expected_output = {"text": "The homepage is ready."}
    if single_text:
        start_input["output_layout"] = "single_text"
        expected_output["text"] += f" {action}"
    else:
        expected_output["call_to_action"] = action

    (tmp_path / f"client_update_writer.{mode}_compose_reply_v1.json").write_text(
        json.dumps(
            {
                "response_json": expected_output,
                "input_tokens": 20,
                "output_tokens": 20,
                "latency_ms": 1,
                "estimated_cost": 0,
            }
        ),
        encoding="utf-8",
    )
    response = asyncio.run(
        request_platform_api(
            app,
            "POST",
            f"/v1/products/client_update_writer/scenarios/client_update_writer.{mode}_v1/start",
            json={"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": start_input},
            request_id=REQUEST_ID,
        )
    )
    assert response.status_code == HTTPStatus.OK, response.text

    worker = build_worker(
        session_factory=session_factory,
        config_root=CONFIG_ROOT,
        provider_adapters={"fake": FakeProviderAdapter(tmp_path)},
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()

    assert processed is not None
    assert processed.status is JobStatus.succeeded, processed.error_code
    result = asyncio.run(
        request_platform_api(
            app,
            "GET",
            f"/v1/results/{processed.result_artifact_id}",
            request_id=REQUEST_ID,
        )
    )
    assert result.status_code == HTTPStatus.OK
    assert result.json()["output"] == expected_output


def test_prepaid_request_start_rejects_schema_invalid_input_before_any_job_or_quota(
    app: Any,
    request_platform_api,
    session_factory: SessionFactory,
) -> None:
    # Code review finding: the input JSON Schema used to be checked only in the worker, so a
    # payload the UI did not catch (amount/due_date over the 40-char cap) was accepted by
    # /start, consumed quota, and then failed as workflow_input_validation_failed with no
    # result. start_session() now validates against the workflow's input schema first.
    response = asyncio.run(
        request_platform_api(
            app,
            "POST",
            "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
            json={
                "frontend_id": "web_mirror",
                "guest_id": GUEST_ID,
                "input": {
                    "billing_context": {
                        "notes": "Phase 2",
                        "amount": "USD " + "1" * 37,
                        "due_date": "d" * 41,
                    },
                    "tone": "firm",
                },
            },
            request_id=REQUEST_ID,
        )
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error"]["code"] == "scenario_input_invalid"
    with transaction_boundary(session_factory) as session:
        for table in (scenario_sessions_table, jobs_table, guest_quota_usage_table):
            assert session.execute(sa.select(sa.func.count()).select_from(table)).scalar_one() == 0



@pytest.mark.parametrize(
    ("notes", "locale", "explicit", "expected", "wrong"),
    [
        ("Please request the agreed deposit before starting the project.", "ru", None,
         "Please confirm the payment currency.", "Por favor, confirme la moneda del pago."),
        ("Please request the deposit.", "ru", "en",
         "Please confirm the payment currency.", "Уточните валюту платежа."),
        ("Пожалуйста, пришлите счёт.", "en", "ru",
         "Уточните валюту платежа.", "Please confirm the payment currency."),
        ("Por favor, envía la factura.", "en", "es",
         "¿En qué moneda debo solicitar el pago?", "Please confirm the payment currency."),
        ("Necesito un anticipo para empezar el proyecto de diseño.", "en", None,
         "¿En qué moneda debo solicitar el pago?", "Please confirm the payment currency."),
        ("asdf ;;;; 12345 !!!", "ru", None,
         "Уточните валюту платежа.", "Please confirm the payment currency."),
        ("15 000 eur", "ru", None,
         "Пожалуйста, внесите предоплату в размере 15 000 EUR.",
         "Veuillez verser un acompte de 15 000 EUR."),
        ("15 000 rub", "ru", None,
         "Пожалуйста, внесите предоплату в размере 15 000 RUB.",
         "Please pay the deposit of 15 000 RUB."),
        *[
            (f"15 000 {code}", "ru", None,
             f"Пожалуйста, внесите предоплату в размере 15 000 {code}.",
             f"Please pay the deposit of 15 000 {code}.")
            for code in ("NZD", "HKD", "TRY", "SGD", "ZAR", "IDR", "ILS", "SAR")
        ],
        *[
            (f"{label} François. Please request the agreed deposit before starting the project.", "ru", None,
             ("Please confirm the payment currency." if label == "Name:"
              else greeting + "\n\nPlease confirm the payment currency."),
             (greeting + "\n\nPlease confirm the payment currency." if label == "Name:"
              else "Bonjour François,\n\nPlease confirm the payment currency."))
            for label in ("Name:", "Client name:")
            for greeting in ("Hello François,", "Hello, François,")
        ],
        ("Client: Muchas Gracias. Please confirm the payment currency.", "ru", "en",
         "Please confirm the payment currency.", "Muchas Gracias. Please confirm the payment currency."),
        ("Please request the deposit.", "ru", "es-MX",
         "¿En qué moneda debo solicitar el pago?", "Please confirm the payment currency."),
        ("asdf", None, None, "Please confirm the payment currency.", "Уточните валюту платежа."),
    ],
)
def test_prepaid_real_mapping_enforces_language(notes, locale, explicit, expected, wrong) -> None:
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    scenario_input = {"billing_context": {"notes": notes, "amount": "10"}, "tone": "neutral"}
    if locale is not None:
        scenario_input["ui_locale"] = locale
    if explicit is not None:
        scenario_input["constraints"] = {"language": explicit}
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping, scenario_input=scenario_input,
        step_outputs={}, context={},
    )
    assert payload["context"] == scenario_input["billing_context"]
    assert payload["constraints"].get("language") == explicit
    validator = PersuasiveTextCrossValidator()
    validator.validate(input_payload=payload, output={"text": expected})
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload=payload, output={"text": wrong})


def test_prepaid_historical_spanish_outputs_are_rejected() -> None:
    suite = json.loads(
        (REPO_ROOT / "tests/fixtures/client_update_writer_eval/dev_771_language.json").read_text(
            encoding="utf-8",
        )
    )
    case = suite["cases"][0]
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping,
        scenario_input={"billing_context": case["billing_context"], "tone": case["tone"]},
        step_outputs={}, context={},
    )
    for text in case["historical_wrong_outputs"]:
        with pytest.raises(StructuredOutputValidationError) as exc:
            PersuasiveTextCrossValidator().validate(input_payload=payload, output={"text": text})
        assert "language_mismatch:text:expected_en" in exc.value.reason



@pytest.mark.parametrize("notes", [
    "Client: Necesito un anticipo para empezar el proyecto. Amount: 100 EUR.",
    "Total agreed payment amount: 100 EUR; Client: Necesito un anticipo para empezar el proyecto.",
    "Client: Necesito un anticipo para empezar el proyecto de diseño, por favor: 100 EUR. Deadline: Friday.",
])
def test_prepaid_real_mapping_preserves_speaker_language_with_metadata(notes: str) -> None:
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping,
        scenario_input={
            "billing_context": {"notes": notes, "amount": "100 EUR"},
            "tone": "neutral", "ui_locale": "ru",
        },
        step_outputs={}, context={},
    )
    validator = PersuasiveTextCrossValidator()
    validator.validate(
        input_payload=payload,
        output={"text": "Por favor, abona el anticipo para empezar el proyecto."},
    )
    with pytest.raises(StructuredOutputValidationError) as exc:
        validator.validate(
            input_payload=payload,
            output={"text": "Please pay the deposit before the project starts."},
        )
    assert "language_mismatch:text:expected_es" in exc.value.reason



@pytest.mark.parametrize("locale", ["km-KH", "kn-IN", "zz"])
def test_prepaid_rejects_unsupported_locale_before_job_or_quota(
    app: Any, request_platform_api, session_factory: SessionFactory, locale: str,
) -> None:
    response = asyncio.run(request_platform_api(
        app, "POST", "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
        json={"frontend_id": "web_mirror", "guest_id": GUEST_ID,
              "input": {"billing_context": {"notes": "Please request the deposit.", "amount": "100 EUR"},
                        "tone": "neutral", "constraints": {"language": locale}}},
        request_id=REQUEST_ID,
    ))
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error"]["code"] == "scenario_input_invalid"
    with transaction_boundary(session_factory) as session:
        for table in (scenario_sessions_table, jobs_table, guest_quota_usage_table):
            assert session.execute(sa.select(sa.func.count()).select_from(table)).scalar_one() == 0



def test_product_locale_contract_matches_installed_primary_detector() -> None:
    from itertools import product
    from string import ascii_lowercase

    from jsonschema import Draft202012Validator
    from lingua import Language

    from anytoolai_platform_actions.structured_llm.cross_validation._language import (
        is_supported_language,
    )

    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    proposal = normalize_schema_mapping(registry.get_schema("proposal_ai.generate_input_v1").schema)
    prepaid = normalize_schema_mapping(registry.get_schema("client_update_writer.prepaid_request_input_v1").schema)
    issue = normalize_schema_mapping(
        registry.get_schema("kernel.schemas.issue_detection_input_v1").schema
    )
    validators = [
        Draft202012Validator(proposal["properties"]["language"]),
        Draft202012Validator(proposal["properties"]["profile_language"]),
        Draft202012Validator(prepaid["properties"]["constraints"]["properties"]["language"]),
        Draft202012Validator(issue["properties"]["description_language"]),
    ]
    supported = {lang.iso_code_639_1.name.lower() for lang in Language.all()} | {"no"}
    assert set(prepaid["properties"]["ui_locale"]["enum"]) <= supported
    for letters in product(ascii_lowercase, repeat=2):
        code = "".join(letters)
        for locale in (code, code + "-US"):
            expected = code in supported
            assert is_supported_language(locale) == expected
            for validator in validators:
                assert validator.is_valid(locale) == expected, locale
        for validator in validators:
            assert not validator.is_valid(code + "\n")



@pytest.mark.parametrize("separator", [". ", ", ", "; "])
def test_prepaid_mapped_speaker_conflict_never_selects_longest_language(separator):
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    notes = ("Client: Necesito un anticipo para empezar el proyecto de diseño" + separator
             + "Client: Please request the agreed deposit before starting the project.")
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping,
        scenario_input={"billing_context": {"notes": notes, "amount": "100 EUR"},
                        "tone": "neutral", "ui_locale": "ru"},
        step_outputs={}, context={},
    )
    validator = PersuasiveTextCrossValidator()
    for text in ("Please confirm the payment currency.", "Por favor, confirma la moneda del pago."):
        with pytest.raises(LanguageSourceUnresolvedError) as exc:
            validator.validate(input_payload=payload, output={"text": text})
        assert "language_source_unresolved:notes" in exc.value.reason
    # An explicit user-selected output language resolves ambiguity as before.
    payload["constraints"]["language"] = "es"
    validator.validate(input_payload=payload,
                       output={"text": "Por favor, confirma la moneda del pago."})



@pytest.mark.parametrize(("notes", "locale", "override", "expected", "wrong"), [
    ("Client name: Elena. Amount: 100 EUR.", "ru", None,
     "Пожалуйста, внесите предоплату в размере 100 EUR.", "Please pay the deposit of 100 EUR."),
    ("Amount: 100 EUR.", "ru", None,
     "Пожалуйста, внесите предоплату в размере 100 EUR.", "Please pay the deposit of 100 EUR."),
    ("Client name: Elena. 100 EUR.", None, None,
     "Please pay the deposit of 100 EUR.", "Пожалуйста, внесите предоплату в размере 100 EUR."),
    ("Client name: Elena. Amount: 100 EUR.", "ru", "es-MX",
     "Por favor, abona el anticipo de 100 EUR.", "Please pay the deposit of 100 EUR."),
    ("Client: Necesito un anticipo para empezar el proyecto de diseño. Amount: 100 EUR.", "ru", None,
     "Por favor, abona el anticipo de 100 EUR.", "Please pay the deposit of 100 EUR."),
    ("Client: Elena. Amount: 100 EUR.", "ru", "es",
     "Por favor, abona el anticipo de 100 EUR.", "Please pay the deposit of 100 EUR."),
])
def test_prepaid_mapped_metadata_source_and_override(notes, locale, override, expected, wrong):
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    inputs = {"billing_context": {"notes": notes, "amount": "100 EUR"}, "tone": "neutral"}
    if locale is not None:
        inputs["ui_locale"] = locale
    if override:
        inputs["constraints"] = {"language": override}
    payload = resolve_step_input(input_mapping=workflow.steps[0].input_mapping,
                                 scenario_input=inputs, step_outputs={}, context={})
    validator = PersuasiveTextCrossValidator()
    if expected == "Por favor, abona el anticipo de 100 EUR.":
        with pytest.raises(ContextualReviewRequired) as pending:
            validator.validate(input_payload=payload, output={"text": expected})
        item, = pending.value.literals
        assert (item.expected, item.fragment) == ("es", "abona el anticipo de 100 EUR")
    else:
        validator.validate(input_payload=payload, output={"text": expected})
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload=payload, output={"text": wrong})


@pytest.mark.parametrize("notes", [
    "Client: Elena. Amount: 100 EUR.",
    "Client: website. Amount: 100 EUR.",
    "Client name: Elena. Amount: 100 EUR. website",
])
def test_prepaid_mapped_ambiguous_source_does_not_use_fallback(notes):
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping,
        scenario_input={"billing_context": {"notes": notes, "amount": "100 EUR"},
                        "tone": "neutral", "ui_locale": "ru"},
        step_outputs={}, context={},
    )
    with pytest.raises(LanguageSourceUnresolvedError) as exc:
        PersuasiveTextCrossValidator().validate(
            input_payload=payload, output={"text": "Пожалуйста, внесите предоплату."},
        )
    assert "language_source_unresolved:notes" in exc.value.reason



@pytest.mark.parametrize(("notes", "locale", "text"), [
    ("Client name: Elena. Amount: 100 EUR.", "ru",
     "Здравствуйте, Elena!\n\nПожалуйста, внесите предоплату в размере 100 EUR."),
    ("Please request payment for the agreed presentation in PDF/PPTX.", "en",
     "Please confirm the payment for the agreed presentation: PDF/PPTX."),
    ("Please request the agreed deposit and include this payment link: https://paypal.me/Anna.",
     "en",
     "Please make your payment using this link: https://paypal.me/Anna."),
])
def test_prepaid_neutral_language_evidence_reaches_result(
    app: Any, request_platform_api, session_factory: SessionFactory, tmp_path: Path,
    notes: str, locale: str, text: str,
) -> None:
    expected = {"text": text}
    (tmp_path / "client_update_writer.prepaid_request_compose_persuasive_text_v1.json").write_text(
        json.dumps({"response_json": expected, "input_tokens": 20, "output_tokens": 20,
                    "latency_ms": 1, "estimated_cost": 0}), encoding="utf-8",
    )
    response = asyncio.run(request_platform_api(
        app, "POST", "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
        json={"frontend_id": "web_mirror", "guest_id": GUEST_ID,
              "input": {"billing_context": {"notes": notes,
                                            "amount": "100 EUR"},
                        "tone": "neutral", "ui_locale": locale}},
        request_id=REQUEST_ID,
    ))
    assert response.status_code == HTTPStatus.OK, response.text
    worker = build_worker(session_factory=session_factory, config_root=CONFIG_ROOT,
                          provider_adapters={"fake": FakeProviderAdapter(tmp_path)})
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None
    assert processed.status is JobStatus.succeeded, processed.error_code
    result = asyncio.run(request_platform_api(
        app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id=REQUEST_ID,
    ))
    assert result.status_code == HTTPStatus.OK
    assert result.json()["output"] == expected



@pytest.mark.parametrize(("notes", "amount", "language", "correct", "wrong"), [
    ("Предоплата за презентацию, клиент Елена.", "15 000 RUB", "ru",
     "Елена, пожалуйста, внесите предоплату за презентацию в размере 15 000 RUB.",
     "Елена, ве молам платете аванс за презентацијата во износ од 15 000 RUB."),
    ("Предоплата за презентацию.", "15 000 RUB", "ru",
     "Пожалуйста, внесите предоплату за презентацию в размере 15 000 RUB.",
     "Ве молам платете аванс за презентацијата во износ од 15 000 RUB."),
    ("Предоплата за дизайн сайта.", "15 000 RUB", "ru",
     "Пожалуйста, внесите предоплату в размере 15 000 RUB.",
     "Моля, платете авансово сумата от 15 000 RUB."),
    ("Request deposit.", "500 USD", "en",
     "Please pay the 500 USD deposit.", "Per favore, versa il deposito di 500 USD."),
    ("Перенесите сайт на Shopify", "100 EUR", "ru",
     "Пожалуйста, внесите предоплату в размере 100 EUR.",
     "Моля, внесете авансово плащане за прехвърлянето на сайта."),
    ("Crea sitio en Shopify", "100 EUR", "es",
     "Por favor, abona el anticipo para empezar el proyecto.",
     "Please pay the deposit before we create the site."),
    ("Design store for mobile", "100 EUR", "en",
     "Please pay the deposit before we design the mobile store.",
     "Betal venligst et depositum, inden vi designer butikken."),
])
def test_prepaid_uncertain_short_source_never_publishes_wrong_language(
    notes, amount, language, correct, wrong,
):
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping,
        scenario_input={"billing_context": {"notes": notes, "amount": amount},
                        "tone": "warm", "ui_locale": language},
        step_outputs={}, context={},
    )
    validator = PersuasiveTextCrossValidator()
    for text in (correct, wrong):
        with pytest.raises(LanguageSourceUnresolvedError) as exc:
            validator.validate(input_payload=payload, output={"text": text})
        assert "language_source_unresolved:notes" in exc.value.reason
    payload["constraints"]["language"] = language
    if correct.startswith("Елена,"):
        with pytest.raises(ContextualReviewRequired) as exc:
            validator.validate(input_payload=payload, output={"text": correct})
        (name,) = exc.value.literals
        assert name.fragment == "Елена" and name.source_spans
        require_affirmative_review('{"decisions":[{"id":0,"role":"neutral_data"}]}', [name])
    else:
        validator.validate(input_payload=payload, output={"text": correct})
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload=payload, output={"text": wrong})


@pytest.mark.parametrize(("notes", "valid", "invalid"), [
    ("Client: Muchas Gracias. Please confirm the payment currency before issuing the invoice.",
     "Please confirm the payment currency.", "Hello Muchas Gracias,\n\nPlease confirm the payment currency."),
    ("François, we are starting the design of your presentation.",
     "Hello François,\n\nPlease confirm the payment currency.",
     "Bonjour François,\n\nPlease confirm the payment currency."),
])
def test_prepaid_mapped_source_identity_not_generated_greeting(notes, valid, invalid):
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping,
        scenario_input={"billing_context": {"notes": notes, "amount": "100 EUR"}, "tone": "warm"},
        step_outputs={}, context={},
    )
    validator = PersuasiveTextCrossValidator()
    validator.validate(input_payload=payload, output={"text": valid})
    with pytest.raises(StructuredOutputValidationError):
        validator.validate(input_payload=payload, output={"text": invalid})


@pytest.mark.parametrize("notes_form", ["NFC", "NFD"])
@pytest.mark.parametrize("fact_form", ["NFC", "NFD"])
def test_prepaid_metadata_mapping_preserves_canonical_duplicate_and_raw_context(
    notes_form, fact_form,
):
    registry = build_runtime(config_root=CONFIG_ROOT).config_registry
    workflow = registry.get_workflow("client_update_writer.prepaid_request_v1")
    assert workflow is not None
    billing = {
        "notes": unicodedata.normalize(notes_form, "Due date: miércoles. Amount: 100 EUR."),
        "due_date": unicodedata.normalize(fact_form, "miércoles"),
        "amount": "100 EUR",
    }
    payload = resolve_step_input(
        input_mapping=workflow.steps[0].input_mapping,
        scenario_input={"billing_context": billing, "ui_locale": "ru", "tone": "neutral"},
        step_outputs={}, context={},
    )
    assert payload["context"] == billing
    assert payload["constraints"]["language_source_metadata_fields"] == ["amount", "due_date"]
    PersuasiveTextCrossValidator().validate(
        input_payload=payload, output={"text": "Пожалуйста, уточните условия предоплаты."},
    )


@pytest.mark.parametrize(
    ("language", "format", "text", "expected"),
    [
        ("ru", "html", "Пожалуйста подтвердите условия оплаты.",
         "<p>Пожалуйста подтвердите условия оплаты.</p>"),
        ("es", "markdown", "Por favor confirme las condiciones de pago.",
         "Por favor confirme las condiciones de pago."),
        ("en", "html",
         "Please confirm the payment terms.\n\n- Deposit of 100 EUR\n- Balance due Friday",
         "<p>Please confirm the payment terms.</p>\n<ul>\n<li>Deposit of 100 EUR</li>\n"
         "<li>Balance due Friday</li>\n</ul>"),
        ("es", "plain_text", "Por favor, abona el anticipo de 100 EUR.",
         "Por favor, abona el anticipo de 100 EUR."),
        ("es", "html", "Please confirm the agreed deposit before starting the project.", None),
        ("en", "html", "<p>Please confirm the payment currency.</p>", None),
        (
            "en", "html",
            '<p lang="en" class="message primary" id="payment-request">'
            "Please confirm the payment terms agreed for the project.</p>",
            None,
        ),
        (
            "ru", "html",
            '<p lang="ru" style="font-weight: bold; color: red;" data-testid="payment-message">'
            "<strong>Пожалуйста подтвердите согласованные условия оплаты.</strong></p>",
            None,
        ),
        (
            "es", "html",
            '<p class="message">Por favor confirme las condiciones acordadas del pago.</p>',
            None,
        ),
        (
            "es", "html",
            '<p style="color: red; content: &quot;Por favor confirme el pago.&quot;;">'
            "Por favor confirme las condiciones acordadas del pago.</p>",
            None,
        ),
        (
            "es", "markdown",
            '<p lang="es" class="message">'
            "Por favor confirme las condiciones acordadas del pago.</p>",
            None,
        ),
        ("es", "markdown", "**Por favor confirme las condiciones acordadas del pago.**", None),
        (
            "en", "html",
            '<p title="Please confirm the agreed payment terms.">'
            "Please confirm the payment currency.</p>"
            "<!-- Please confirm the agreed terms before we begin. -->",
            None,
        ),
        (
            "ru", "markdown",
            "Пожалуйста подтвердите согласованные условия оплаты.\n\n"
            '[ref]: https://example.com "Пожалуйста подтвердите условия оплаты."',
            None,
        ),
        (
            "ru", "markdown",
            "Пожалуйста подтвердите согласованные условия оплаты.\n\n"
            "![`Пожалуйста подтвердите условия оплаты.`](https://example.com/icon.png)",
            None,
        ),
        (
            "en", "html",
            "<p>Please confirm the payment currency.</p>"
            "<!-- Por favor, confirme la moneda del pago. -->",
            None,
        ),
        (
            "en", "html",
            '<p title="Por favor confirme la moneda del pago.">'
            "Please confirm the payment currency.</p>",
            None,
        ),
        (
            "en", "html",
            '<p aria-label="Por favor confirme la moneda del pago.">'
            "Please confirm the payment currency.</p>",
            None,
        ),
        (
            "en", "html",
            '<p data-note="Por favor confirme la moneda del pago.">'
            "Please confirm the payment currency.</p>",
            None,
        ),
        (
            "en", "html",
            '<p style="content: &quot;Por favor confirme la moneda del pago.&quot;;">'
            "Please confirm the payment currency.</p>",
            None,
        ),
        (
            "en", "html",
            '<p lang="Por favor confirme la moneda del pago.">'
            "Please confirm the payment currency.</p>",
            None,
        ),
        (
            "en", "html",
            '<p>Please confirm the payment currency.</p>'
            '<img src="https://example.com/icon.png" alt="Por favor confirme la moneda del pago.">',
            None,
        ),
        (
            "en", "html",
            "<p>Please confirm the payment currency.</p>"
            "<template>Por favor, confirme la moneda del pago.</template>",
            None,
        ),
        (
            "en", "markdown",
            "Please confirm the payment currency.\n\n"
            '[ref]: https://example.com "Por favor confirme la moneda del pago."',
            None,
        ),
        (
            "en", "markdown",
            "Please confirm the payment currency.\n\n"
            '[ref]: https://example.com "Please confirm the currency."\n'
            '[ref]: https://example.com "Por favor confirme la moneda del pago."',
            None,
        ),
        (
            "en", "markdown",
            "Please confirm the payment currency.\n\n"
            '<p lang="en" title="Por favor confirme la moneda del pago.">'
            "Please confirm the agreed payment terms.</p>",
            None,
        ),
        (
            "en", "markdown",
            "Please confirm the payment currency.\n\n"
            "```text Por favor confirme la moneda del pago.\n100 EUR\n```",
            None,
        ),
        (
            "en", "markdown",
            "Please confirm the payment currency.\n\n"
            "[Please confirm the agreed terms](https://example.com "
            '"Por favor confirme la moneda del pago.")',
            None,
        ),
        (
            "en", "markdown",
            "Please confirm the payment currency.\n\n"
            "![`Por favor confirme la moneda del pago.`](https://example.com/icon.png)",
            None,
        ),
        (
            "en", "markdown",
            "Please confirm the payment currency.\n\n"
            "![Please confirm the "
            '[terms](https://example.com "Por favor confirme la moneda del pago.")]'
            "(https://example.com/icon.png)",
            None,
        ),
        (
            "en", "html",
            "<p>Please confirm the payment currency.</p><!-- "
            + "".join(f"&#{ord(char)};" if char.isalpha() else char
                      for char in "Por favor confirme la moneda del pago.")
            + " -->",
            None,
        ),
        (
            "en", "html",
            "<p>Please confirm the payment currency.</p><p>"
            + "".join(f"&#{ord(char)};" if char.isalpha() else char
                      for char in "Por favor confirme la moneda del pago.")
            + "</p>",
            None,
        ),
        (
            "en", "html",
            '<p style="color: rgb(0, 0, 0);">'
            "Please confirm the payment terms agreed for the project.</p>",
            None,
        ),
        (
            "ru", "html",
            '<p style="font-family: Arial, sans-serif; margin:0 auto; padding:12px 24px;">'
            "Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "ru", "html",
            "<p style=\"font-family: 'Times New Roman';\">"
            "Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "es", "html",
            "<p style=\"margin: 0 0 10px; font-family: 'Times New Roman', serif;\">"
            "Por favor confirme las condiciones acordadas del pago.</p>",
            None,
        ),
        (
            "ru", "html",
            "<style>p { font-family: 'Times New Roman', Arial, sans-serif; "
            "color: rgb(0, 0, 0); }</style>"
            "<p>Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "ru", "html",
            "<p style=\"font-family: 'Times New Roman'; content: 'Please confirm the payment';\">"
            "Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "es", "html",
            "<p style=\"content: 'Please confirm the payment';\">"
            "Por favor confirme las condiciones acordadas del pago.</p>",
            None,
        ),
        (
            "ru", "html",
            '<style>p::after { content: "Please confirm the payment"; }</style>'
            "<p>Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "en", "html",
            '<p style="/* Por favor confirme la moneda del pago. */ color: rgb(0, 0, 0);">'
            "Please confirm the payment terms agreed for the project.</p>",
            None,
        ),
        (
            "en", "html",
            r'''<p style="content: '\50 or favor confirme la moneda del pago.';">'''
            "Please confirm the payment terms agreed for the project.</p>",
            None,
        ),
        (
            "ru", "html",
            '<p style="--note: Please confirm the payment;">'
            "Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "ru", "markdown",
            '<p style="note: Please confirm the payment;">'
            "Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "en", "html",
            r"<style>@counter-style note { system: cyclic; symbols: x; "
            r"suffix: Por\ favor\ confirme\ el\ pago; }</style>"
            "<p>Please confirm the payment terms agreed for the project.</p>",
            None,
        ),
        (
            "en", "markdown",
            '<style>@counter-style note { system: cyclic; symbols: x; '
            'suffix: "Por favor confirme el pago"; }</style>'
            "Please confirm the payment terms agreed for the project.",
            None,
        ),
        (
            "ru", "html",
            "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } } "
            "p { animation: fadeIn 1s ease-in-out; }</style>"
            "<p>Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "ru", "html",
            "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } }</style>"
            '<p style="animation: fadeIn 1s ease-in-out;">'
            "Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "ru", "markdown",
            "<style>@keyframes fadeIn { from { opacity: 0; } to { opacity: 1; } } "
            "p { animation: fadeIn 1s ease-in-out; }</style>\n\n"
            "Пожалуйста подтвердите согласованные условия оплаты.",
            None,
        ),
        (
            "ru", "html",
            '<style>@font-face { font-family: "Brand Sans"; '
            'src: url("https://example.com/font.woff2"); } '
            'p { font-family: "Brand Sans", sans-serif; }</style>'
            "<p>Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "en", "html",
            '<style>@font-face { font-family: "Brand Sans"; '
            'src: url("https://example.com/font.woff2"); } '
            'p { font-family: "Brand Sans", sans-serif; }</style>'
            "<p>Please confirm the payment terms agreed for the project.</p>",
            None,
        ),
        (
            "ru", "html",
            "<style>@font-face { font-family: Brand Sans; "
            'src: url("https://example.com/font.woff2"); }</style>'
            "<p style=\"font-family: 'Brand Sans', sans-serif;\">"
            "Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "ru", "html",
            '<style>@font-face { font-family: "Please confirm the payment"; }</style>'
            "<p>Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "ru", "html",
            "<style>p { animation: Please confirm the payment; }</style>"
            "<p>Пожалуйста подтвердите согласованные условия оплаты.</p>",
            None,
        ),
        (
            "en", "plain_text",
            "Hola. Please send the agreed deposit before work begins.",
            None,
        ),
        (
            "en", "plain_text",
            "Hoi:\n\nPlease send the agreed deposit before work begins.",
            None,
        ),
        (
            "en", "plain_text",
            "Hej. Please send the agreed deposit before work begins.",
            None,
        ),
        (
            "en", "plain_text",
            "Merhaba:\n\nPlease send the agreed deposit before work begins.",
            None,
        ),
        (
            "en", "plain_text",
            "Please confirm the payment currency; merci.",
            None,
        ),
        (
            "en", "plain_text",
            "Please confirm the payment currency, Danke, before Friday.",
            None,
        ),
        (
            "en", "plain_text",
            "Please confirm the payment currency — Danke.",
            None,
        ),
    ],
)
def test_prepaid_publishes_only_backend_formatted_paragraphs_and_lists(
    app, request_platform_api, session_factory, tmp_path, language, format, text, expected,
):
    payload = {
        "billing_context": {
            "notes": "Please request the agreed deposit before starting the project.",
            "amount": "100 EUR",
        },
        "tone": "neutral",
        "constraints": {"language": language, "output_format": format},
    }
    _assert_prepaid_workflow_delivery(app, request_platform_api, session_factory, tmp_path,
                                      payload, text, expected)


@pytest.mark.parametrize("below_limit", [False, True], ids=["exact-fit", "one-over"])
def test_prepaid_html_preserves_clause_numbers_within_delivery_limit(
    app, request_platform_api, session_factory, tmp_path, below_limit,
):
    intro = "Please follow agreement clauses 1 and 3."
    deposit = "Please pay the 15 000 RUB deposit before work starts."
    balance = "Please pay the balance after we deliver the final PDF and PPTX."
    text = f"{intro}\n\n1. {deposit}\n3. {balance}"
    html = f'<p>{intro}</p>\n<ol>\n<li>{deposit}</li>\n<li value="3">{balance}</li>\n</ol>'
    limit = len(html) - 1 if below_limit else len(html)
    assert len(html.replace(' value="3"', "")) < limit
    payload = {
        "billing_context": {"notes": text, "amount": "15 000 RUB"},
        "tone": "neutral",
        "constraints": {"language": "en", "output_format": "html", "max_length": limit},
    }
    _assert_prepaid_workflow_delivery(app, request_platform_api, session_factory, tmp_path,
                                      payload, text, None if below_limit else html)


def _assert_prepaid_workflow_delivery(
    app, request_platform_api, session_factory, tmp_path, payload, text, expected,
):
    response = asyncio.run(request_platform_api(
        app, "POST",
        "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
        json={"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": payload},
        request_id=REQUEST_ID,
    ))
    assert response.status_code == HTTPStatus.OK, response.text
    fixture = tmp_path / "client_update_writer.prepaid_request_compose_persuasive_text_v1.json"
    fixture.write_text(json.dumps({
        "response_json": {"text": text}, "input_tokens": 20, "output_tokens": 20,
        "latency_ms": 1, "estimated_cost": 0,
    }, ensure_ascii=False), encoding="utf-8")
    class DeliveryAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            if request.call_purpose != CONTEXTUAL_REVIEW_PURPOSE:
                return await super().complete(request)
            items = json.loads(request.prompt.split("Evidence JSON:\n", 1)[1])["items"]
            confirmed = {("en", "Deposit of 100 EUR"), ("es", "abona el anticipo de 100 EUR")}
            decisions = [
                {"id": item["id"], "role": "expected_language"
                 if (item["expected"], item["fragment"]) in confirmed else "uncertain"}
                for item in items
            ]
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref, provider=request.provider,
                model=request.model, output_text=json.dumps({"decisions": decisions}),
            )

    worker = build_worker(
        session_factory=session_factory, config_registry=app.state.runtime.config_registry,
        provider_adapters={"fake": DeliveryAdapter(tmp_path)},
    )
    try:
        processed = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert processed is not None and processed.id == response.json()["job_id"]
    if expected is None:
        assert processed.status is JobStatus.failed
        assert processed.error_code == "structured_output_validation_failed"
        assert processed.result_artifact_id is None
        return
    assert processed.status is JobStatus.succeeded, processed.error_code
    result = asyncio.run(request_platform_api(
        app, "GET", f"/v1/results/{processed.result_artifact_id}", request_id=REQUEST_ID,
    ))
    assert result.status_code == HTTPStatus.OK
    assert result.json()["output"]["text"] == expected


@pytest.mark.parametrize("corrected", [True, False])
@pytest.mark.parametrize("delivery_format", ["html", "markdown"])
def test_prepaid_retries_length_after_backend_formatting(
    app, request_platform_api, session_factory, corrected, delivery_format,
):
    if delivery_format == "html":
        short = "Please confirm the agreed payment terms for research & development."
        long = f"{short} {short} Research & development."
        serialized = "<p>" + short.replace("&", "&amp;") + "</p>"
        serialized_long = "<p>" + long.replace("&", "&amp;") + "</p>"
    else:
        short = r"Please check C:\work\billing and confirm the agreed deposit before work starts."
        long = f"{short} {short}"
        serialized = short.replace("\\", "\\\\")
        serialized_long = long.replace("\\", "\\\\")
    limit = 160
    assert len(long) <= limit < len(serialized_long)
    response = asyncio.run(request_platform_api(
        app, "POST",
        "/v1/products/client_update_writer/scenarios/client_update_writer.prepaid_request_v1/start",
        json={"frontend_id": "web_mirror", "guest_id": GUEST_ID, "input": {
            "billing_context": {"notes": short, "amount": "100 EUR"}, "tone": "neutral",
            "constraints": {"language": "en", "output_format": delivery_format, "max_length": limit},
        }}, request_id=REQUEST_ID,
    ))
    assert response.status_code == HTTPStatus.OK, response.text
    started = response.json()

    final_attempt = 2

    class LengthAdapter(FakeProviderAdapter):
        async def complete(self, request: ResolvedProviderRequest) -> ProviderResponse:
            prompt_input = json.loads(request.prompt.rsplit("\n\nInput payload:\n", 1)[1])
            assert prompt_input["constraints"]["format"] == "plain_text"
            body = long
            if request.semantic_attempt_index == final_attempt:
                assert "text_exceeds_constraints_length" in str(request.messages)
                if corrected:
                    body = short
            return ProviderResponse(
                provider_policy_ref=request.provider_policy_ref, provider=request.provider,
                model=request.model, output_text=json.dumps({"text": body}),
            )

    registry = app.state.runtime.config_registry
    policy = registry.get_provider_policy("default_fake_provider_v1")
    retry = policy.retry_policy
    worker = build_worker(
        session_factory=session_factory,
        config_registry=replace(registry, provider_policies={
            **registry.provider_policies,
            policy.provider_policy_ref: replace(policy, retry_policy=replace(
                retry, validation=replace(retry.validation, max_attempts=2),
                hard_limits=replace(retry.hard_limits, max_physical_provider_calls_per_action=2),
            )),
        }),
        provider_adapters={"fake": LengthAdapter(FIXTURE_ROOT)},
    )
    try:
        job = asyncio.run(worker.process_next_job())
    finally:
        worker.dispose()
    assert job.id == started["job_id"]
    with transaction_boundary(session_factory) as session:
        _, calls, artifacts, _ = read_execution_rows(
            session, job_id=job.id, scenario_session_id=started["scenario_session_id"],
        )
    assert sorted(call["semantic_attempt_index"] for call in calls) == [1, 2]
    if not corrected:
        assert job.status is JobStatus.failed
        assert job.result_artifact_id is None
        return
    assert job.status is JobStatus.succeeded
    expected = {"text": serialized}
    assert [a["content_json"] for a in artifacts if a["artifact_type"] == "structured_output"] == [
        expected, expected,
    ]
    for _ in range(2):
        result = asyncio.run(request_platform_api(
            app, "GET", f"/v1/results/{job.result_artifact_id}", request_id=REQUEST_ID,
        ))
        assert result.status_code == HTTPStatus.OK
        assert result.json()["output"] == expected
