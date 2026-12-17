import { createInMemoryAsyncStorage } from "@anytoolai/ce-kit";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createProductRunEventTracker } from "../src/products/runtime/productRunEventTracking";
import { errorResponse, jsonResponse, makeClientCapturingRequests } from "./fixtures/platformResponses";

const CLIENT_EVENTS_ROUTE = "POST /v1/client-events";

function clientEventReceiptResponse() {
  // The shape the client's own parser accepts (the backend answers with both fields).
  return jsonResponse(200, { event_id: "event_1", event_type: "web.result_viewed" });
}

type ClientEventRequestBody = {
  event_id: string;
  event_type: string;
  product_id: string;
  frontend_id: string;
  web_session_id: string;
  guest_id?: string;
  scenario_session_id?: string;
  properties?: Record<string, unknown>;
};

function parseBody(call: { init: RequestInit }): ClientEventRequestBody {
  return JSON.parse(call.init.body as string) as ClientEventRequestBody;
}

function clientEventCalls<C extends { key: string }>(calls: C[]): C[] {
  return calls.filter((call) => call.key === CLIENT_EVENTS_ROUTE);
}

describe("createProductRunEventTracker", () => {
  // The result-viewed once-per-session guard lives in this tab's sessionStorage.
  beforeEach(() => window.sessionStorage.clear());

  it("tracks product_viewed/form_started/form_submitted as their web.* counterparts, forwarding the guest id ProductRunPage already resolved", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [CLIENT_EVENTS_ROUTE]: [clientEventReceiptResponse(), clientEventReceiptResponse(), clientEventReceiptResponse()],
    });
    const onEvent = createProductRunEventTracker(client, "proposal_ai", createInMemoryAsyncStorage());

    onEvent({ type: "product_viewed", guestId: "guest_from_product_run_page" });
    onEvent({ type: "form_started", guestId: "guest_from_product_run_page" });
    onEvent({ type: "form_submitted", guestId: "guest_from_product_run_page" });
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(3));

    // No identity resolution of its own anywhere in this module -- only the client-events POSTs.
    expect(calls.some((call) => call.key !== CLIENT_EVENTS_ROUTE)).toBe(false);

    const bodies = clientEventCalls(calls).map(parseBody);
    expect(bodies.map((body) => body.event_type)).toEqual(["web.product_viewed", "web.form_started", "web.form_submitted"]);
    for (const body of bodies) {
      expect(body.product_id).toBe("proposal_ai");
      expect(body.frontend_id).toBe("web_mirror");
      expect(typeof body.web_session_id).toBe("string");
      expect(body.guest_id).toBe("guest_from_product_run_page");
    }
  });

  it("tracks scenario_completed as web.result_viewed, carrying the scenario session id and guest id", async () => {
    const { client, calls } = makeClientCapturingRequests({ [CLIENT_EVENTS_ROUTE]: [clientEventReceiptResponse()] });
    const onEvent = createProductRunEventTracker(client, "proposal_ai", createInMemoryAsyncStorage());

    onEvent({ type: "scenario_completed", scenarioSessionId: "session_1", guestId: "guest_1", resultViewed: true });
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(1));

    const body = parseBody(clientEventCalls(calls)[0]!);
    expect(body.event_type).toBe("web.result_viewed");
    expect(body.scenario_session_id).toBe("session_1");
    expect(body.guest_id).toBe("guest_1");
  });

  it("reports web.result_viewed once per session, so a reload of a restored result does not count again", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [CLIENT_EVENTS_ROUTE]: [clientEventReceiptResponse(), clientEventReceiptResponse()],
    });
    const onEvent = createProductRunEventTracker(client, "acceptance_builder", createInMemoryAsyncStorage());

    onEvent({ type: "scenario_completed", scenarioSessionId: "session_9", guestId: "guest_1", resultViewed: true });
    onEvent({ type: "scenario_completed", scenarioSessionId: "session_9", guestId: "guest_1", resultViewed: true });
    onEvent({ type: "scenario_completed", scenarioSessionId: "session_10", guestId: "guest_1", resultViewed: true });
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(2));
    expect(clientEventCalls(calls).map((call) => parseBody(call).scenario_session_id)).toEqual(["session_9", "session_10"]);
  });

  it("retries with the SAME event id after an attempt the backend did not acknowledge (its response may have been lost), and stops once accepted", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [CLIENT_EVENTS_ROUTE]: [
        errorResponse(503, "unavailable"), // e.g. a lost/failed response: the backend may or may not have committed it
        clientEventReceiptResponse(),
        clientEventReceiptResponse(),
      ],
    });
    const onEvent = createProductRunEventTracker(client, "acceptance_builder", createInMemoryAsyncStorage());
    const completed = { type: "scenario_completed", scenarioSessionId: "session_7", guestId: undefined, resultViewed: true } as const;

    onEvent(completed);
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(1));
    await vi.waitFor(() => expect(JSON.parse(window.sessionStorage.getItem("anytoolai.result_viewed.session_7")!)).toMatchObject({ accepted: false }));

    onEvent(completed); // a reload of the same result in this tab
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(2));
    const [first, second] = clientEventCalls(calls).map(parseBody);
    // Same logical event, same id: if the first attempt did commit, the backend dedupes instead of adding a row.
    expect(second!.event_id).toBe(first!.event_id);
    expect(second!.guest_id).toBeUndefined();
    await vi.waitFor(() => expect(JSON.parse(window.sessionStorage.getItem("anytoolai.result_viewed.session_7")!)).toMatchObject({ accepted: true }));

    onEvent(completed); // accepted: never again
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(clientEventCalls(calls)).toHaveLength(2);
  });

  it("retries under the web session id of the first attempt, even when a reload without localStorage minted another", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [CLIENT_EVENTS_ROUTE]: [errorResponse(503, "unavailable"), clientEventReceiptResponse()],
    });
    const completed = { type: "scenario_completed", scenarioSessionId: "session_8", guestId: undefined, resultViewed: true } as const;

    // First load: its own (in-memory) web session id; the attempt is not acknowledged.
    createProductRunEventTracker(client, "acceptance_builder", createInMemoryAsyncStorage())(completed);
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(1));
    await vi.waitFor(() => expect(JSON.parse(window.sessionStorage.getItem("anytoolai.result_viewed.session_8")!)).toMatchObject({ accepted: false }));

    // Reload: sessionStorage survived, the in-memory storage did not, so a NEW web session id is minted.
    createProductRunEventTracker(client, "acceptance_builder", createInMemoryAsyncStorage())(completed);
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(2));
    const [first, second] = clientEventCalls(calls).map(parseBody);
    expect(second!.event_id).toBe(first!.event_id);
    // The backend compares the whole event for a reused id (the web session id is part of it): same one, or 409.
    expect(second!.web_session_id).toBe(first!.web_session_id);
  });

  it("treats an id conflict as recorded: the backend already holds an event under our own id, so it is not retried forever", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [CLIENT_EVENTS_ROUTE]: [errorResponse(409, "client_event_id_conflict")],
    });
    const onEvent = createProductRunEventTracker(client, "acceptance_builder", createInMemoryAsyncStorage());
    const completed = { type: "scenario_completed", scenarioSessionId: "session_9", guestId: undefined, resultViewed: true } as const;

    onEvent(completed);
    await vi.waitFor(() => expect(JSON.parse(window.sessionStorage.getItem("anytoolai.result_viewed.session_9")!)).toMatchObject({ accepted: true }));

    onEvent(completed); // a reload: nothing more to send
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(clientEventCalls(calls)).toHaveLength(1);
  });

  it("does not track web.result_viewed for a completed run the product does not count as viewed", async () => {
    const { client, calls } = makeClientCapturingRequests({ [CLIENT_EVENTS_ROUTE]: [clientEventReceiptResponse()] });
    const onEvent = createProductRunEventTracker(client, "brief_decoder", createInMemoryAsyncStorage());

    onEvent({ type: "scenario_completed", scenarioSessionId: "session_1", guestId: "guest_1", resultViewed: false });
    onEvent({ type: "form_started", guestId: "guest_1" });
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(1));

    expect(clientEventCalls(calls).map((call) => parseBody(call).event_type)).toEqual(["web.form_started"]);
  });

  it("reuses the same web_session_id across calls", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [CLIENT_EVENTS_ROUTE]: [clientEventReceiptResponse(), clientEventReceiptResponse()],
    });
    const onEvent = createProductRunEventTracker(client, "proposal_ai", createInMemoryAsyncStorage());

    onEvent({ type: "product_viewed", guestId: "guest_1" });
    onEvent({ type: "form_started", guestId: "guest_1" });
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(2));

    const [first, second] = clientEventCalls(calls).map(parseBody);
    expect(first!.web_session_id).toBe(second!.web_session_id);
  });

  it("never sends copy_activated -- the backend already records next_action_clicked for it", async () => {
    const { client, calls } = makeClientCapturingRequests({});
    const onEvent = createProductRunEventTracker(client, "proposal_ai", createInMemoryAsyncStorage());

    onEvent({ type: "copy_activated", scenarioSessionId: "session_1", guestId: "guest_1" });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(clientEventCalls(calls)).toHaveLength(0);
  });

  it("never throws or carries prompt/result text when the backend rejects the event", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [CLIENT_EVENTS_ROUTE]: [errorResponse(400, "client_event_property_invalid")],
    });
    const onEvent = createProductRunEventTracker(client, "proposal_ai", createInMemoryAsyncStorage());

    expect(() => onEvent({ type: "form_started", guestId: "guest_1" })).not.toThrow();
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(1));

    const body = parseBody(clientEventCalls(calls)[0]!);
    expect(Object.keys(body)).not.toContain("properties");
  });

  it("passes through an undefined guest id exactly as ProductRunPage resolved it, for product_viewed included", async () => {
    const { client, calls } = makeClientCapturingRequests({ [CLIENT_EVENTS_ROUTE]: [clientEventReceiptResponse()] });
    const onEvent = createProductRunEventTracker(client, "proposal_ai", createInMemoryAsyncStorage());

    onEvent({ type: "product_viewed", guestId: undefined });
    await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(1));

    const body = parseBody(clientEventCalls(calls)[0]!);
    expect(body.guest_id).toBeUndefined();
  });
});

it("does not infer a web event from an acknowledged action ID", async () => {
  const { client, calls } = makeClientCapturingRequests({});
  const track = createProductRunEventTracker(client, "send_ready", createInMemoryAsyncStorage());
  track({ type: "result_action_acknowledged", nextActionId: "select_gap", scenarioSessionId: "session_1", guestId: "guest_1" });
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(clientEventCalls(calls)).toHaveLength(0);
});

it("tracks a confirmed gap against its diagnosis session with identifiers only", async () => {
  const { client, calls } = makeClientCapturingRequests({
    [CLIENT_EVENTS_ROUTE]: [jsonResponse(200, { event_id: "gap_1", event_type: "web.gap_selected" })],
  });
  const track = createProductRunEventTracker(client, "send_ready", createInMemoryAsyncStorage());
  track({ type: "result_action_acknowledged", nextActionId: "select_gap", webEventType: "web.gap_selected",
    scenarioSessionId: "session_1", guestId: "guest_1" });
  await vi.waitFor(() => expect(clientEventCalls(calls)).toHaveLength(1));
  const { event_id, web_session_id, ...body } = parseBody(calls[0]);
  expect(typeof event_id).toBe("string");
  expect(typeof web_session_id).toBe("string");
  expect(body).toEqual({
    event_type: "web.gap_selected", product_id: "send_ready",
    frontend_id: "web_mirror", guest_id: "guest_1", scenario_session_id: "session_1",
  });
});
