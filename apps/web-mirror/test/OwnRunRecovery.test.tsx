import { StrictMode, type ComponentType } from "react";
import { parsePaidStartRecovery, type PlatformApiClient } from "@anytoolai/ce-kit";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createPlatformApiClient } from "../src/lib/apiClient";
import { installPortalSession, requirePortalAuthorization } from "../src/lib/portalSession";
import type { ProductMessagesByLocale } from "../src/i18n";
import { ProposalAIProduct } from "../src/products/proposalAi/ProposalAIProduct";
import { PROPOSAL_AI_MESSAGES } from "../src/products/proposalAi/messages";
import { ClientUpdateWriterProduct } from "../src/products/clientUpdateWriter/ClientUpdateWriterProduct";
import { CLIENT_UPDATE_WRITER_MESSAGES } from "../src/products/clientUpdateWriter/messages";
import { chooseAttachSession, rememberAttachSession, useAttachSession, readAttachSessionId, type AttachProps } from "../src/products/runtime/attachSession";
import { productDraftKey, readProductDraft, readProductDraftScenario, saveDraftRun, saveDraftValues, saveProductDraftScenario } from "../src/products/runtime/draftStorage";
import { blockDraftReads, blockDraftRemoval, blockDraftWrites, expectNoRunRequests } from "./support/draftRecovery";
import { makeRender } from "./support/renderWithI18n";
import { type CapturedCall, type RouteQueues, errorResponse, fetchImplFor, guestIdentityResponse, idempotencyKeyOf, makeClient, makeClientWithDeferredCalls, quotaResponse,
  resultResponse, routesFor, runtimeConfigResponse, sessionResponse, startResponse } from "./fixtures/platformResponses";

const cases: Array<{
  productId: string;
  mode: string;
  Component: ComponentType<AttachProps & { client: PlatformApiClient }>;
  messages: ProductMessagesByLocale;
  fields: Array<[string | RegExp, string]>;
  primaryField: string;
  submit: string;
  rewrite: string;
  radio?: string;
  replacement: string;
  expectedValues: (text: string) => Record<string, string>;
}> = [
  { productId: "proposal_ai", mode: "generate", Component: ProposalAIProduct, messages: PROPOSAL_AI_MESSAGES,
    primaryField: "taskText",
    fields: [[/^Describe the task/, "Write a landing page hero section for a bakery."],
      [/^Your experience and strengths/, "Experienced copywriter for small businesses."]], submit: "Generate proposal", rewrite: "Regenerate proposal",
    replacement: "Write a product description for a bakery.",
    expectedValues: taskText => ({ taskText, freelancerPositioning: "", tone: "warm", language: "auto", profileLanguage: "auto" }) },
  { productId: "client_update_writer", mode: "update", Component: ClientUpdateWriterProduct, messages: CLIENT_UPDATE_WRITER_MESSAGES,
    primaryField: "progressNotes",
    fields: [["Progress notes", "Homepage redesign completed and ready for review."]], submit: "Write update", rewrite: "Rewrite update", radio: "Update",
    replacement: "New task: prepare mobile layout.",
    expectedValues: progressNotes => ({ progressNotes, tone: "neutral" }) },
  { productId: "client_update_writer", mode: "reply_draft", Component: ClientUpdateWriterProduct, messages: CLIENT_UPDATE_WRITER_MESSAGES,
    primaryField: "clientMessage",
    fields: [["Client message", "When will the design be ready?"], ["Reply goal", "Confirm Friday delivery."]],
    submit: "Write reply", rewrite: "Rewrite reply", radio: "Reply Draft", replacement: "New task: what is the invoice amount?",
    expectedValues: clientMessage => ({ clientMessage, replyGoal: "", tone: "neutral" }) },
  { productId: "client_update_writer", mode: "prepaid_request", Component: ClientUpdateWriterProduct, messages: CLIENT_UPDATE_WRITER_MESSAGES,
    primaryField: "billingNotes",
    fields: [["Billing notes", "Deposit for the first milestone."], ["Amount", "EUR 960"]],
    submit: "Write request", rewrite: "Rewrite request", radio: "Prepaid Request", replacement: "New task: second milestone.",
    expectedValues: billingNotes => ({ billingNotes, billingAmount: "", billingDueDate: "", tone: "neutral", language: "auto" }) },
];

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
});

describe.each(cases)("$productId/$mode: own run recovery", (scenario) => {
  const { productId, mode, Component } = scenario;
  const ids = { productId, scenarioId: `${productId}.${mode}_v1` };
  const r = routesFor(ids);
  const draftKey = productDraftKey(productId, mode);
  const attachedRoute = "GET /v1/scenario-sessions/attached";
  const render = makeRender(scenario.messages);

  // The real route's owner: the URL is removed, and remount reads only persisted recovery state.
  function Page({ client, sessionId }: { client: PlatformApiClient; sessionId?: string }) {
    const attach = useAttachSession(productId, sessionId);
    return <Component client={client} {...attach} />;
  }

  function queues() {
    const scenarioIds = cases.filter(row => row.productId === productId).map(row => `${productId}.${row.mode}_v1`);
    return {
      [r.RUNTIME_CONFIG]: [runtimeConfigResponse({ ...ids, scenarioIds })],
      [r.GUEST_IDENTITY]: [guestIdentityResponse()],
      [r.QUOTA]: Array.from({ length: 5 }, () => quotaResponse(ids)),
      [attachedRoute]: Array.from({ length: 2 }, () => sessionResponse({
        scenario_session_id: "attached", scenario_id: ids.scenarioId, result_artifact_id: "attached_result",
      })),
      "GET /v1/results/attached_result": [resultResponse(ids, {
        scenario_session_id: "attached", result_artifact_id: "attached_result", output: { text: "Old attached result." },
      })],
      [r.START]: [startResponse()],
      [r.SESSION]: [sessionResponse({ scenario_id: ids.scenarioId })],
      [r.RESULT]: [resultResponse(ids, { output: { text: "New own result." } })],
    };
  }

  const nextIds = { scenario_session_id: "session_2", result_artifact_id: "result_2" };
  const nextSession = "GET /v1/scenario-sessions/session_2";
  const nextResult = "GET /v1/results/result_2";
  function replacementRoutes(includeFirst = false) {
    return {
      ...queues(),
      [r.START]: [...(includeFirst ? [startResponse()] : []), startResponse({ scenario_session_id: nextIds.scenario_session_id })],
      [nextSession]: [sessionResponse({ ...nextIds, scenario_id: ids.scenarioId })],
      [nextResult]: [resultResponse(ids, { ...nextIds, output: { text: "Replacement result." } })],
    };
  }
  function replacementClient(includeFirst = false) {
    return makeClient(replacementRoutes(includeFirst));
  }

  async function fillForm(client: PlatformApiClient) {
    const original = render(<Page client={client} />);
    if (scenario.radio) {
      await screen.findByLabelText("Progress notes");
      fireEvent.click(screen.getByRole("radio", { name: scenario.radio }));
    }
    const label = scenario.fields[0]![0];
    for (const [field, value] of scenario.fields) fireEvent.change(await screen.findByLabelText(field), { target: { value } });
    return { original, label };
  }

  async function completeFirstRun() {
    const first = replacementClient(true);
    const { original, label } = await fillForm(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
    return { first, original, label };
  }

  function failReset(unreadable: boolean) {
    const remove = blockDraftRemoval(draftKey);
    const reads = unreadable ? blockDraftReads(draftKey) : undefined;
    const writes = blockDraftWrites(draftKey, "all");
    try {
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      expectCleanForm("");
      expect(remove).toHaveBeenCalledWith(draftKey);
      expect(writes).toHaveBeenCalledWith(draftKey, expect.any(String));
      if (reads) expect(reads).toHaveBeenCalledWith(draftKey);
    } finally {
      reads?.mockRestore();
      writes.mockRestore();
      remove.mockRestore();
    }
  }

  function submitAt(name: string) {
    const startedAtMs = Date.now() - 400;
    const now = vi.spyOn(Date, "now").mockReturnValue(startedAtMs);
    try {
      fireEvent.click(screen.getByRole("button", { name }));
    } finally {
      now.mockRestore();
    }
    return startedAtMs;
  }

  // Same tab storage, independent visit state. The original component stays mounted in BFCache.
  function openOtherDocument(original: ReturnType<typeof render>, client: PlatformApiClient, afterExit?: () => void, sessionId?: string) {
    fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
    afterExit?.();
    original.container.remove();
    const other = render(<Page client={client} sessionId={sessionId} />);
    return function back() {
      other.unmount();
      document.body.append(original.container);
      fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
    };
  }

  function visits(access: "guest" | "paid") {
    const owner = access === "paid"
      ? { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" } : undefined;
    if (owner) {
      requirePortalAuthorization(true);
      installPortalSession({ consumerId: "platform-kernel", consumerPolicyRevision: 1, owner,
        accessToken: "t".repeat(43), expiresAt: "2099-01-01T00:00:00Z" });
    }
    const key = productDraftKey(productId, mode, owner);
    function visit(includeFirst = false, linked = false, extend?: (routes: RouteQueues) => void) {
      const routes = replacementRoutes(includeFirst);
      if (linked) routes[r.SESSION]!.push(sessionResponse({ scenario_id: ids.scenarioId }));
      extend?.(routes);
      if (!owner) return makeClient(routes);
      // Paid multi-mode products resolve the session's scenario before polling it.
      if (scenario.radio) {
        routes[r.SESSION]!.push(sessionResponse({ scenario_id: ids.scenarioId }));
        routes[nextSession]!.push(sessionResponse({ ...nextIds, scenario_id: ids.scenarioId }));
      }
      const calls: CapturedCall[] = [];
      vi.stubGlobal("fetch", fetchImplFor(routes, calls));
      return { client: createPlatformApiClient(), calls };
    }
    return { visit, key, owner };
  }

  it("restores a paid draft after one failed verification read of the accepted start", async () => {
    const { visit, key } = visits("paid");
    const { original, label } = await fillForm(visit(true).client);
    const input = readProductDraft(key)!.values;
    const get = Storage.prototype.getItem;
    let failed = false;
    const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, item) {
      const raw = get.call(this, item);
      if (!failed && this === sessionStorage && item === `anytoolai.paid_start.v1.${productId}` &&
          raw && parsePaidStartRecovery(JSON.parse(raw))?.kind === "accepted") {
        failed = true;
        throw new Error("Verification read failed");
      }
      return raw;
    });
    const startedAtMs = submitAt(scenario.submit);
    await screen.findByText("New own result.");
    read.mockRestore();
    expect(failed).toBe(true);
    original.unmount();

    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByText("New own result.");
    expect(fresh.calls.some(call => call.key === r.START)).toBe(false);
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(scenario.fields[0]![1]);
    expect(readProductDraft(key)).toEqual({ values: input, run: { scenarioSessionId: "session_1", input, startedAtMs } });
  });

  it.each(["guest", "paid"] as const)("keeps a later run when reset stays unreadable through page exit (%s)", async access => {
    const { visit, key } = visits(access);
    const { original, label } = await fillForm(visit(true).client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    const removal = blockDraftRemoval(key);
    const reads = blockDraftReads(key);
    const writes = blockDraftWrites(key, "all");
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(removal).toHaveBeenCalledWith(key);
    expect(writes).toHaveBeenCalledWith(key, expect.any(String));
    reads.mockClear();
    const back = openOtherDocument(original, visit().client, () => {
      expect(reads).toHaveBeenCalledWith(key);
      reads.mockRestore();
      removal.mockRestore();
      writes.mockRestore();
    });

    // The paid operation was dismissed independently of its draft.
    if (access === "guest") await screen.findByText("New own result.");
    for (const [field, value] of scenario.fields) fireEvent.change(await screen.findByLabelText(field), {
      target: { value: field === label ? scenario.replacement : value },
    });
    const input = readProductDraft(key)!.values;
    const startedAtMs = submitAt(access === "guest" ? scenario.rewrite : scenario.submit);
    await screen.findByText("Replacement result.");
    const run = { scenarioSessionId: "session_2", input, startedAtMs };
    expect(readProductDraft(key)?.run).toEqual(run);
    back();
    const text = "  Updated after Back.  ";
    fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
    original.unmount();
    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectOnlyReplacement(fresh.calls, access === "paid" && !!scenario.radio);
    expect(await screen.findByText("Replacement result.")).toBeTruthy();
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(text);
    expect(readProductDraft(key)).toEqual({ values: scenario.expectedValues(text), run });
  });

  it.each(["guest", "paid"] as const)("keeps a later edit on Back → regenerate → reload (%s)", async access => {
    const { visit, key } = visits(access);
    const { original, label } = await fillForm(visit(true).client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    const input = readProductDraft(key)!.values;
    const back = openOtherDocument(original, visit().client);
    await screen.findByText("New own result.");
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    const edited = readProductDraft(key)!.values;
    expect(edited).not.toEqual(input);
    back();
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(scenario.fields[0]![1]);
    const startedAtMs = submitAt(scenario.rewrite);
    expect(readProductDraft(key)?.values).toEqual(edited);
    await screen.findByText("Replacement result.");
    original.unmount();

    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByText("Replacement result.");
    expectOnlyReplacement(fresh.calls, access === "paid" && !!scenario.radio);
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(scenario.replacement);
    expect(readProductDraft(key)).toEqual({ values: edited, run: { scenarioSessionId: "session_2", input, startedAtMs } });
  });

  it("restores a run submitted while a reset after Back cannot be saved", async () => {
    const { original, label } = await completeFirstRun();
    const otherIds = { scenario_session_id: "other_document", result_artifact_id: "other_result" };
    const other = makeClient({
      ...queues(),
      [r.START]: [startResponse(otherIds)],
      "GET /v1/scenario-sessions/other_document": [sessionResponse({ ...otherIds, scenario_id: ids.scenarioId })],
      "GET /v1/results/other_result": [resultResponse(ids, { ...otherIds, output: { text: "Other document result." } })],
    });
    const back = openOtherDocument(original, other.client);
    await screen.findByText("New own result.");
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
    await screen.findByText("Other document result.");
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe(otherIds.scenario_session_id);
    back();

    const reads = blockDraftReads(draftKey);
    const removal = blockDraftRemoval(draftKey);
    const writes = blockDraftWrites(draftKey, "all");
    let startedAtMs: number;
    try {
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      for (const [field, value] of scenario.fields) fireEvent.change(screen.getByLabelText(field), { target: { value } });
      startedAtMs = submitAt(scenario.submit);
      await screen.findByText("Replacement result.");
    } finally {
      reads.mockRestore();
      removal.mockRestore();
      writes.mockRestore();
    }
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe(otherIds.scenario_session_id);
    const edited = "  Revised after the new task was accepted.  ";
    fireEvent.change(screen.getByLabelText(label), { target: { value: edited } });
    const saved = readProductDraft(draftKey);
    expect(saved?.values).toMatchObject({ [scenario.primaryField]: edited });
    expect(saved?.run).toMatchObject({
      scenarioSessionId: nextIds.scenario_session_id,
      input: { [scenario.primaryField]: scenario.fields[0]![1] },
      startedAtMs,
    });
    original.unmount();

    const reloaded = replacementClient();
    render(<Page client={reloaded.client} />);
    await screen.findByText("Replacement result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(edited);
    expectOnlyReplacement(reloaded.calls);
  });

  it("saves unsent edits after a pending reset survives an unavailable page exit", async () => {
    const { original, label } = await completeFirstRun();
    const reads = blockDraftReads(draftKey);
    const removal = blockDraftRemoval(draftKey);
    const writes = blockDraftWrites(draftKey, "all");
    const text = "  new after reset  ";
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
    const back = openOtherDocument(original, makeClient(queues()).client, () => {
      reads.mockRestore();
      removal.mockRestore();
      writes.mockRestore();
    });

    await screen.findByText("New own result.");
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
    back();
    expectCleanForm(text);
    original.unmount();
    expect(readProductDraft(draftKey)).toEqual({ values: scenario.expectedValues(text) });

    const fresh = makeClient(queues());
    render(<Page client={fresh.client} />);
    expect((await screen.findByLabelText<HTMLTextAreaElement>(label)).value).toBe(text);
    expectNoRunRequests(fresh.calls);
  });

  it.each(["read", "write"] as const)("restores a rewrite started after Back with a failed draft %s", async failure => {
    const { visit, key } = visits("guest");
    const first = visit(true);
    const { original, label } = await fillForm(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    const input = readProductDraft(key)!.values as Record<string, string>;
    const back = openOtherDocument(original, visit().client);
    await screen.findByText("New own result.");
    back();

    const fault = failure === "read" ? blockDraftReads(key) : blockDraftWrites(key, "all");
    const startedAtMs = submitAt(scenario.rewrite);
    try {
      await screen.findByText("Replacement result.");
      expect(fault.mock.calls.some(([item]) => item === key)).toBe(true);
    } finally {
      fault.mockRestore();
    }
    expect(first.calls.filter(call => call.key === r.START)).toHaveLength(2);

    const text = "  Revised after the replacement.  ";
    const edited = { ...input, [scenario.primaryField]: text };
    fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
    const savedAfterEdit = readProductDraft(key);
    original.unmount();
    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    const expected = { values: edited, run: { scenarioSessionId: "session_2", input, startedAtMs } };
    expect(savedAfterEdit).toEqual(expected);
    expect(readProductDraft(key)).toEqual(expected);
    await screen.findByText("Replacement result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(text);
    expectOnlyReplacement(fresh.calls);
  });

  async function openSecondDocumentDuringRewrite() {
    const first = makeClientWithDeferredCalls(replacementRoutes(), { [r.START]: 2 });
    const { original, label } = await fillForm(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    first.resolveCall(r.START, 0, startResponse());
    await screen.findByText("New own result.");
    const input = readProductDraft(draftKey)!.values;
    const startedAtMs = submitAt(scenario.rewrite);
    await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(2));
    const back = openOtherDocument(original, makeClient(queues()).client);
    await screen.findByText("New own result.");
    async function acceptAndReload(beforeAcceptance?: () => void) {
      back();
      beforeAcceptance?.();
      first.resolveCall(r.START, 1, startResponse({ scenario_session_id: nextIds.scenario_session_id }));
      await screen.findByText("Replacement result.");
      original.unmount();
      const fresh = replacementClient();
      render(<Page client={fresh.client} />);
      return fresh;
    }
    return { label, input, startedAtMs, acceptAndReload };
  }

  it("recovers a delayed rewrite when the v1 draft read and its retry both fail", async () => {
    const { input, startedAtMs, acceptAndReload } = await openSecondDocumentDuringRewrite();
    let read!: ReturnType<typeof blockDraftReads>;
    const fresh = await acceptAndReload(() => { read = blockDraftReads(draftKey, 2); });
    expect(read).toHaveBeenCalledWith(draftKey);
    expect(read.mock.results.filter(result => result.type === "throw")).toHaveLength(2);
    read.mockRestore();
    expect(readProductDraft(draftKey)).toEqual({ values: input, run: { scenarioSessionId: "session_2", input, startedAtMs } });
    await screen.findByText("Replacement result.");
    expectOnlyReplacement(fresh.calls);
  });

  async function revisitMode(label: string | RegExp) {
    if (scenario.radio) {
      const other = mode === "update" ? "Reply Draft" : "Update";
      fireEvent.click(screen.getByRole("radio", { name: other }));
      await screen.findByLabelText(other === "Update" ? "Progress notes" : "Client message");
      fireEvent.click(screen.getByRole("radio", { name: scenario.radio }));
      await screen.findByLabelText(label);
      await act(async () => {});
      expectCleanForm("");
    }
  }

  const paidKey = `anytoolai.paid_start.v1.${productId}`;
  const linkKey = `anytoolai.attach_session.${productId}`;
  const modeKey = `anytoolai.product_draft_scenario.${productId}`;
  const [primaryLabel] = scenario.fields[0]!;

  function paidRecoveryKind(raw = sessionStorage.getItem(paidKey)) {
    return raw === null ? undefined : parsePaidStartRecovery(JSON.parse(raw))?.kind;
  }

  function blockAcceptedWrite(draftKey?: string) {
    const set = Storage.prototype.setItem;
    return vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
      if (this === sessionStorage && (key === draftKey || (key === paidKey && paidRecoveryKind(value) === "accepted"))) {
        throw new Error("Write blocked");
      }
      set.call(this, key, value);
    });
  }

  it.each(["healthy", "accepted write", "accepted verification"] as const)(
    "reloads an edited paid result without replaying its start after %s",
    async fault => {
      const { visit, key } = visits("paid");
      const { original, label } = await fillForm(visit(true).client);
      const input = readProductDraft(key)!.values;
      if (typeof input !== "object" || input === null) throw new Error("Missing paid draft input");
      const failure = fault === "accepted write" ? blockAcceptedWrite()
        : fault === "accepted verification" ? blockDraftReads(paidKey, Infinity, raw => paidRecoveryKind(raw) === "accepted")
        : undefined;
      const startedAtMs = submitAt(scenario.submit);
      await screen.findByText("New own result.");
      expect(failure?.mock.calls.filter(([key]) => key === paidKey).length ?? 0)
        .toBeGreaterThanOrEqual(fault === "accepted verification" ? 2 : fault === "accepted write" ? 1 : 0);
      failure?.mockRestore();

      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
      original.unmount();
      const fresh = visit();
      render(<Page client={fresh.client} />);
      await screen.findByText("New own result.");
      expect(fresh.calls.some(call => call.key === r.START)).toBe(false);
      expect(readProductDraft(key)).toEqual({
        values: { ...input, [scenario.primaryField]: scenario.replacement },
        run: { scenarioSessionId: "session_1", input, startedAtMs },
      });
    },
  );

  it.each([false, true].flatMap(edit => [false, true].map(blocked => ({ edit, blocked }))))(
    "regenerates a paid result (edited=$edit, acceptance write blocked=$blocked)",
    async ({ edit, blocked }) => {
      const { visit } = visits("paid");
      const first = visit(true);
      const { label } = await fillForm(first.client);
      const failure = blocked ? blockAcceptedWrite() : undefined;
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("New own result.");
      failure?.mockRestore();
      expect(paidRecoveryKind()).toBe(blocked ? "pending" : "accepted");

      if (edit) fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
      await screen.findByText("Replacement result.");
      const starts = first.calls.filter(call => call.key === r.START);
      expect(starts).toHaveLength(2);
      expect(idempotencyKeyOf(starts[1]!)).not.toBe(idempotencyKeyOf(starts[0]!));
    },
  );

  it.each(["available", "unreadable", "unwritable"] as const)(
    "reconciles an accepted paid start on exit when its draft was %s",
    async draft => {
      const { visit, key } = visits("paid");
      const { original } = await fillForm(visit(true).client);
      const write = blockAcceptedWrite(draft === "unwritable" ? key : undefined);
      const read = draft === "unreadable" ? blockDraftReads(key) : undefined;
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("New own result.");
      write.mockRestore();
      read?.mockRestore();
      expect(paidRecoveryKind()).toBe("pending");
      original.unmount();
      expect(paidRecoveryKind()).toBe("accepted");
      expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");
    },
  );

  it.each([2, 3])("saves the paid binding on pagehide after %s failed acceptance reads", async failures => {
    const { visit, key } = visits("paid");
    await fillForm(visit(true).client);
    let acceptedReads = 0;
    const read = blockDraftReads(paidKey, failures, raw => {
      if (paidRecoveryKind(raw) !== "accepted") return false;
      acceptedReads++;
      return true;
    });
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
    read.mockRestore();
    expect(acceptedReads).toBeGreaterThanOrEqual(failures);
    expect(paidRecoveryKind()).toBe("accepted");
    expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");
  });

  it.each([false, true].flatMap(reset => [false, true].map(edit => ({ reset, edit }))))(
    "reconciles the paid start after Back (attachment reset=$reset, own draft edited=$edit)",
    async ({ reset, edit }) => {
      const { visit, key } = visits("paid");
      const { original, label } = await fillForm(visit(true).client);
      const input = readProductDraft(key)!.values as Record<string, string>;
      const write = blockAcceptedWrite();
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("New own result.");
      expect(paidRecoveryKind()).toBe("pending");

      const back = openOtherDocument(original, visit().client, () => {
        history.replaceState(null, "", `/products/${productId}?session=attached`);
      }, "attached");
      await screen.findByText("Old attached result.");
      if (reset) fireEvent.click(screen.getByRole("button", { name: "New task" }));
      back();
      expect(paidRecoveryKind()).toBe("pending");
      if (edit) fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      write.mockRestore();
      original.unmount();
      expect(parsePaidStartRecovery(JSON.parse(sessionStorage.getItem(paidKey)!))).toMatchObject({
        ...ids, kind: "accepted", scenarioSessionId: "session_1",
      });
      const restored = readProductDraft(key);
      const edited = { ...input, [scenario.primaryField]: scenario.replacement };
      if (reset) {
        expect(restored?.run).toBeUndefined();
        expect(restored?.values).toEqual(edit ? edited : undefined);
      } else {
        expect(restored?.run).toMatchObject({ scenarioSessionId: "session_1", input });
        expect(restored?.values).toEqual(edit ? edited : input);
      }
    },
  );

  async function completeWithPendingRecord() {
    const { visit, key } = visits("paid");
    const first = visit(true);
    const { original, label } = await fillForm(first.client);
    // The request is already verified and sent. Only the response and cleanup lose storage.
    const request = first.client.request.bind(first.client);
    let reads: ReturnType<typeof blockDraftReads> | undefined;
    vi.spyOn(first.client, "request").mockImplementation(options => {
      if (options.path.endsWith("/start")) reads = blockDraftReads(paidKey);
      return request(options);
    });
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    expect(reads).toHaveBeenCalledWith(paidKey);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    reads!.mockRestore();
    const pending = parsePaidStartRecovery(JSON.parse(sessionStorage.getItem(paidKey)!));
    if (pending?.kind !== "pending") throw new Error("Missing pending request");
    return { original, label, visit, key, pending };
  }

  it("preserves a different pending key when retrying dismissal", async () => {
    const { original, label, pending } = await completeWithPendingRecord();
    const newer = JSON.stringify({ ...pending, idempotencyKey: "later_key" });
    sessionStorage.setItem(paidKey, newer);
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    original.unmount();
    expect(sessionStorage.getItem(paidKey)).toBe(newer);
  });

  it.each(["edit", "exit"])("dismisses a paid result still saved as pending on %s", async retry => {
    const { original, label, visit, key } = await completeWithPendingRecord();
    const reads = retry === "exit" ? blockDraftReads(paidKey) : undefined;
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    reads?.mockRestore();
    original.unmount();
    await expectFreshForm(visit, key, label);
    expect(sessionStorage.getItem(paidKey)).toBeNull();
  });

  it.each((["edit", "exit"] as const).flatMap(retry => [
    { retry, source: "accepted", access: "paid" },
    { retry, source: "link", access: "guest" },
    { retry, source: "link", access: "paid" },
  ] as const))("retries a failed $access $source dismissal on $retry before reload", async ({ source, access, retry }) => {
    const { visit, key } = visits(access);
    const { original, label } = await fillForm(visit(true).client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    let page = original;
    if (source === "link") {
      original.unmount();
      history.replaceState(null, "", `/products/${productId}?session=session_1&scenario=${ids.scenarioId}`);
      page = render(<Page client={visit(false, true).client} sessionId="session_1" />);
      await screen.findByText("New own result.");
      expect(location.search).toBe("");
    }
    const target = source === "link" ? linkKey : paidKey;
    const previous = sessionStorage.getItem(target);
    expect(previous).toBeTruthy();
    const removal = retry === "edit" ? blockDraftRemoval(target) : blockDraftRemoval(target, paidKey);
    try {
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      expect(removal).toHaveBeenCalledWith(target);
      if (retry === "edit") removal.mockRestore();
      else await revisitMode(label);
      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      expect(sessionStorage.getItem(target)).toBe(retry === "edit" ? null : previous);
    } finally {
      removal.mockRestore();
    }
    page.unmount();
    await expectFreshForm(visit, key, label);
  });

  async function expectFreshForm(visit: ReturnType<typeof visits>["visit"], key: string, label: string | RegExp) {
    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectNoRunRequests(fresh.calls);
    expectCleanForm(scenario.replacement);
    expect(readProductDraft(key)).toEqual({ values: scenario.expectedValues(scenario.replacement) });
  }

  async function completeOwnResult(visit: ReturnType<typeof visits>["visit"]) {
    const { original, label } = await fillForm(visit(true).client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    original.unmount();
    return label;
  }

  it.each(["guest", "paid"] as const)("retries an unreadable %s draft before restoring its run", async access => {
    const { visit, key } = visits(access);
    const label = await completeOwnResult(visit);
    const saved = readProductDraft(key);
    const blocked = blockDraftReads(key, 2);
    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByText("New own result.");
    expect(blocked.mock.results.filter(result => result.type === "throw")).toHaveLength(2);
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(scenario.fields[0]![1]);
    expect(fresh.calls.some(call => call.key === r.START)).toBe(false);
    expect(readProductDraft(key)).toEqual(saved);
  });

  function writeResultUrl(sessionId: string) {
    history.replaceState(null, "", `/products/${productId}?session=${sessionId}`);
  }

  it.each(["guest", "paid"] as const)(
    "retires an unverified %s run when both reset writes fail",
    async access => {
      const { visit, key } = visits(access);
      const { original, label } = await fillForm(visit(true).client);
      const reads = blockDraftReads(key, Infinity, raw => raw?.includes('"session_1"') === true);
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("New own result.");
      expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);

      const remove = blockDraftRemoval(key);
      const fallback = blockDraftWrites(key, "all");
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      expect(remove).toHaveBeenCalledWith(key);
      expect(fallback).toHaveBeenCalledWith(key, expect.any(String));
      reads.mockRestore();
      remove.mockRestore();
      fallback.mockRestore();
      expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");
      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      expect(readProductDraft(key)).toEqual({ values: scenario.expectedValues(scenario.replacement) });
      original.unmount();
      await expectFreshForm(visit, key, label);
    },
  );

  it.each([
    { access: "guest", action: "reset" },
    { access: "paid", action: "reset" },
    { access: "paid", action: "rewrite" },
    { access: "paid", action: "rewrite restored" },
    { access: "paid", action: "retry selection" },
    { access: "paid", action: "retry pending" },
  ] as const)("restores a new $access start after Back from a link ($action)", async ({ access, action }) => {
    const { visit, key } = visits(access);
    const first = visit(true);
    const { original, label } = await fillForm(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    let page = original;
    if (action === "rewrite restored") {
      original.unmount();
      page = render(<Page client={visit().client} />);
      await screen.findByText("New own result.");
    }
    const linked = visit();
    const back = openOtherDocument(page, linked.client, () => writeResultUrl("attached"), "attached");
    await screen.findByText("Old attached result.");
    expect(location.search).toBe("");
    expect(readAttachSessionId(productId)).toBe("attached");

    const reads = action === "retry selection" ? blockDraftReads(linkKey) : undefined;
    back();
    const rewrite = action.startsWith("rewrite");
    if (!rewrite) fireEvent.click(screen.getByRole("button", { name: "New task" }));
    for (const [field, value] of scenario.fields) {
      fireEvent.change(screen.getByLabelText(field), { target: { value: field === label ? scenario.replacement : value } });
    }
    const writes = action === "retry pending" ? blockDraftWrites(paidKey, "all") : undefined;
    fireEvent.click(screen.getByRole("button", { name: rewrite ? scenario.rewrite : scenario.submit }));
    if (reads || writes) {
      const retry = await screen.findByRole("button", { name: "Try again" });
      expect([...first.calls, ...linked.calls].filter(call => call.key === r.START)).toHaveLength(1);
      if (reads) expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
      if (writes) {
        expect(writes).toHaveBeenCalledWith(paidKey, expect.any(String));
        expect(screen.getByLabelText<HTMLTextAreaElement>(label).disabled).toBe(true);
      }
      reads?.mockRestore();
      writes?.mockRestore();
      expect(readAttachSessionId(productId)).toBe("attached");
      fireEvent.click(retry);
    }
    await screen.findByText("Replacement result.");
    page.unmount();
    const saved = readProductDraft(key);
    expect(saved?.run).toMatchObject({ scenarioSessionId: "session_2", input: saved?.values });
    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByText("Replacement result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(scenario.replacement);
    expectOnlyReplacement(fresh.calls, access === "paid" && Boolean(scenario.radio));
    expect(fresh.calls.map(call => call.key)).not.toContain("GET /v1/results/attached_result");
    expect(readProductDraft(key)).toEqual(saved);
  });

  it("treats an edited paid retry after a definite rejection and Back as a new request", async () => {
    const { visit } = visits("paid");
    const first = visit(false, false, routes => {
      routes[r.START]!.unshift(errorResponse(429, "quota_capacity_reserved"));
    });
    const { original, label } = await fillForm(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
    const back = openOtherDocument(original, visit().client, () => writeResultUrl("attached"), "attached");
    await screen.findByText("Old attached result.");
    back();
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).disabled).toBe(false);
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Replacement result.");
    const starts = first.calls.filter(call => call.key === r.START);
    expect(starts).toHaveLength(2);
    for (const start of starts) expect(idempotencyKeyOf(start)).toBeTruthy();
    expect(idempotencyKeyOf(starts[1]!)).not.toBe(idempotencyKeyOf(starts[0]!));
    original.unmount();
    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByText("Replacement result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(scenario.replacement);
    expectOnlyReplacement(fresh.calls, Boolean(scenario.radio));
  });

  async function rememberOwnResultLink(visit: ReturnType<typeof visits>["visit"]) {
    const label = await completeOwnResult(visit);
    writeResultUrl("session_1");
    const linked = render(<Page client={visit(false, true).client} sessionId="session_1" />);
    await screen.findByText("New own result.");
    expect(location.search).toBe("");
    linked.unmount();
    expect(readAttachSessionId(productId)).toBe("session_1");
    return label;
  }

  it("recognizes the submitted task when saving missed fields succeeds but verification fails", async () => {
    const { visit, key } = visits("guest");
    writeResultUrl("attached");
    const page = render(<Page client={visit(true).client} sessionId="attached" />);
    await screen.findByText("Old attached result.");
    const writes = blockDraftWrites(key, "all");
    for (const [field, value] of scenario.fields) fireEvent.change(screen.getByLabelText(field), { target: { value } });
    writes.mockRestore();
    expect(readProductDraft(key)).toBeUndefined();
    const reads = blockDraftReads(key, 2, raw => raw !== null);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    expect(reads.mock.results.filter(result => result.type === "throw")).toHaveLength(2);
    reads.mockRestore();
    page.unmount();

    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByText("New own result.");
    expect(fresh.calls.some(call => call.key === attachedRoute || call.key === r.START)).toBe(false);
    expect(screen.getByLabelText<HTMLTextAreaElement>(scenario.fields[0]![0]).value).toBe(scenario.fields[0]![1]);
  });

  it.each(([
    { access: "guest", blockRemoval: false },
    { access: "paid", blockRemoval: false },
    { access: "paid", blockRemoval: true },
  ] as const).flatMap(setup => (["404", "404 with unreadable drafts", "missing scenario"] as const).map(failure => ({ ...setup, failure }))))(
    "discards a matching $access link ($failure, removal blocked=$blockRemoval)",
    async ({ access, blockRemoval, failure }) => {
      const { visit, key } = visits(access);
      const label = await completeOwnResult(visit);
      writeResultUrl("session_1");
      const linked = visit(false, false, routes => {
        routes[r.SESSION] = [failure.startsWith("404") ? errorResponse(404, "scenario_session_not_found")
          : sessionResponse({ scenario_id: undefined })];
      });
      const siblingMode = mode === "update" ? "reply_draft" : "update";
      const sibling = scenario.radio ? productDraftKey(productId, siblingMode, linked.client.portalIdentity?.owner) : undefined;
      const siblingInput = siblingMode === "update" ? { progressNotes: "Separate draft" } : { clientMessage: "Separate draft" };
      if (sibling) {
        saveDraftValues(sibling, siblingInput);
        saveDraftRun(sibling, { scenarioSessionId: "session_2", input: siblingInput });
      }
      const siblingBefore = sibling ? readProductDraft(sibling) : undefined;
      if (sibling) expect(siblingBefore?.run?.scenarioSessionId).toBe("session_2");

      const page = render(<Page client={linked.client} sessionId="session_1" />);
      const discard = await screen.findByRole("button", { name: "New task" });
      expect(linked.calls.filter(call => call.key === r.SESSION)).toHaveLength(1);
      const beforeDiscard = linked.calls.length;
      const remove = blockRemoval ? blockDraftRemoval(paidKey) : undefined;
      const read = failure === "404 with unreadable drafts" ? blockDraftReads(key, 2) : undefined;
      fireEvent.click(discard);
      await screen.findByLabelText(label);
      await act(async () => {});
      expect(location.search).toBe("");
      expectCleanForm("");
      if (read) {
        expect(read.mock.results.filter(result => result.type === "throw")).toHaveLength(2);
        read.mockRestore();
      } else expect(readProductDraft(key)?.run).toBeUndefined();
      expectNoRunRequests(linked.calls.slice(beforeDiscard));
      if (remove) {
        expect(remove).toHaveBeenCalledWith(paidKey);
        expect(paidRecoveryKind()).toBe("accepted");
        remove.mockRestore();
      }
      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      expect(paidRecoveryKind()).toBeUndefined();
      expectNoRunRequests(linked.calls.slice(beforeDiscard));
      page.unmount();
      await expectFreshForm(visit, key, label);
      if (sibling) expect(readProductDraft(sibling)).toEqual(siblingBefore);
    },
  );

  it.each((["guest", "paid"] as const).flatMap(access =>
    (["healthy", "before reset", "before edit"] as const).map(recovers => ({ access, recovers })),
  ))("dismisses a reopened $access result when its attachment reads recover $recovers", async ({ access, recovers }) => {
    const { visit, key } = visits(access);
    const label = await rememberOwnResultLink(visit);

    writeResultUrl("session_1");
    const reads = recovers === "healthy" ? undefined : blockDraftReads(linkKey);
    const reopened = render(<Page client={visit(false, true).client} sessionId="session_1" />);
    await screen.findByText("New own result.");
    if (reads) {
      expect(reads).toHaveBeenCalledWith(linkKey);
      expect(location.search).toBe("?session=session_1");
    }
    if (recovers === "before reset") reads?.mockRestore();
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expectCleanForm("");
    if (recovers === "before edit") reads?.mockRestore();
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    expect(readProductDraft(key)).toEqual({ values: scenario.expectedValues(scenario.replacement) });
    const remainingLink = readAttachSessionId(productId);
    fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
    reopened.unmount();
    await expectFreshForm(visit, key, label);
    expect(remainingLink).toBeUndefined();
  });

  it.each(["guest", "paid"] as const)(
    "keeps a later same-session %s selection after resetting an unreadable link and going Back",
    async access => {
      const { visit } = visits(access);
      const label = await rememberOwnResultLink(visit);
      const initialSelection = sessionStorage.getItem(linkKey);
      expect(initialSelection).toBeTruthy();

      writeResultUrl("session_1");
      const reads = blockDraftReads(linkKey);
      const reopened = render(<Page client={visit(false, true).client} sessionId="session_1" />);
      await screen.findByText("New own result.");
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      expectCleanForm("");
      const back = openOtherDocument(reopened, visit(false, true).client, () => {
        reads.mockRestore();
        writeResultUrl("session_1");
      }, "session_1");
      await screen.findByText("New own result.");
      expect(location.search).toBe("");
      expect(readAttachSessionId(productId)).toBe("session_1");
      const laterSelection = sessionStorage.getItem(linkKey);
      expect(laterSelection).not.toBe(initialSelection);
      back();
      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
      reopened.unmount();
      expect(sessionStorage.getItem(linkKey)).toBe(laterSelection);
      const fresh = visit(false, true);
      render(<Page client={fresh.client} />);
      await screen.findByText("New own result.");
      expect(fresh.calls.some(call => call.key === r.START)).toBe(false);
    },
  );

  it.each(["guest", "paid"] as const)(
    "reloads the selected link over a prior own %s result after one failure at each attachment read",
    async access => {
      const { visit } = visits(access);
      await selectLinkOverOwnResult(visit);

      async function reloadWithFailure(failAt?: number) {
        let count = 0;
        const reads = blockDraftReads(linkKey, 1, () => ++count === failAt);
        const fresh = visit();
        const page = render(<Page client={fresh.client} />);
        try {
          const result = await screen.findByText(/Old attached result\.|New own result\./);
          expect(result.textContent, `reload after attachment read ${failAt ?? "without failure"}`).toBe("Old attached result.");
          expect(fresh.calls.filter(call => call.key.startsWith("GET /v1/results/")).map(call => call.key))
            .toEqual(["GET /v1/results/attached_result"]);
          expect(fresh.calls.some(call => call.key === r.START)).toBe(false);
          if (failAt !== undefined) expect(reads.mock.results.filter(result => result.type === "throw")).toHaveLength(1);
          return count;
        } finally {
          reads.mockRestore();
          page.unmount();
        }
      }

      const reads = await reloadWithFailure();
      expect(reads).toBeGreaterThan(0);
      for (let failAt = 1; failAt <= reads; failAt++) await reloadWithFailure(failAt);
    },
  );

  async function selectLinkOverOwnResult(visit: ReturnType<typeof visits>["visit"]) {
    await completeOwnResult(visit);
    writeResultUrl("attached");
    const selected = render(<Page client={visit().client} sessionId="attached" />);
    await screen.findByText("Old attached result.");
    expect(location.search).toBe("");
    selected.unmount();
  }

  it.each(scenario.radio ? (["guest", "paid"] as const) : (["paid"] as const))(
    "retries a known %s link when attachment reads fail during session lookup",
    async access => {
      const { visit } = visits(access);
      await selectLinkOverOwnResult(visit);
      const fresh = visit(false, true, routes => {
        routes[attachedRoute]!.push(sessionResponse({
          scenario_session_id: "attached", scenario_id: ids.scenarioId, result_artifact_id: "attached_result",
        }));
      });
      let reads = 0;
      const failure = blockDraftReads(linkKey, Infinity, () => ++reads > 1);
      render(<Page client={fresh.client} />);
      const retry = await screen.findByRole("button", { name: "Try again" });
      expect(failure.mock.results.some(result => result.type === "throw")).toBe(true);
      expect(fresh.calls.some(call => call.key === r.SESSION || call.key === attachedRoute)).toBe(true);
      expect(fresh.calls.some(call => call.key.startsWith("GET /v1/results/") || call.key === r.START)).toBe(false);
      failure.mockRestore();
      fireEvent.click(retry);
      await screen.findByText("Old attached result.");
      expect(fresh.calls.filter(call => call.key.startsWith("GET /v1/results/")).map(call => call.key))
        .toEqual(["GET /v1/results/attached_result"]);
      expect(fresh.calls.some(call => call.key === r.START)).toBe(false);
    },
  );

  it("allows a guest submission when attachment storage is unreadable from initial load", async () => {
    const read = blockDraftReads(linkKey);
    const first = makeClient(queues());
    await fillForm(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    expect(read.mock.results.some(result => result.type === "throw")).toBe(true);
    expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1);
    read.mockRestore();
  });

  it.each((["accepted", "pending"] as const).flatMap(kind =>
    (["attachment", "paid recovery"] as const).map(storage => ({ kind, storage })),
  ))(
    "recovers a $kind paid start after the first $storage read fails",
    async ({ kind, storage }) => {
      const { visit } = visits("paid");
      const first = visit(true, false, kind === "accepted" ? undefined : routes => {
        function loseStartResponse(): never { throw new TypeError("Lost start response"); }
        routes[r.START] = [loseStartResponse, loseStartResponse];
      });
      const { original } = await fillForm(first.client);
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      if (kind === "accepted") await screen.findByText("New own result.");
      else await screen.findByRole("button", { name: "Try again" });
      original.unmount();
      expect(paidRecoveryKind()).toBe(kind);

      const fresh = visit(true);
      const reads = blockDraftReads(storage === "attachment" ? linkKey : paidKey, 1);
      render(<Page client={fresh.client} />);
      await screen.findByText("New own result.");
      expect(reads.mock.results.filter(result => result.type === "throw")).toHaveLength(1);
      reads.mockRestore();
      const starts = fresh.calls.filter(call => call.key === r.START);
      expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
      if (kind === "pending") {
        const previous = first.calls.find(call => call.key === r.START)!;
        const replay = starts[0]!;
        expect(idempotencyKeyOf(replay)).toBe(idempotencyKeyOf(previous));
        expect(replay.init.body).toBe(previous.init.body);
      }
    },
  );

  async function openSecondDocumentDuringStart(missedEdit = false) {
    const first = makeClientWithDeferredCalls(queues(), { [r.START]: 1 });
    const { original, label } = await fillForm(first.client);
    const text = scenario.fields[0]![1] + " Please confirm the next step.";
    if (missedEdit) missEdit(label, "read", text);
    const startedAtMs = submitAt(scenario.submit);
    await waitFor(() => expect(first.calls.some(call => call.key === r.START)).toBe(true));
    const back = openOtherDocument(original, replacementClient().client);
    const input = readProductDraft(draftKey)!.values;
    const field = await screen.findByLabelText<HTMLTextAreaElement>(label);
    if (missedEdit) expect(field.value).toBe(text);
    async function acceptAndReload() {
      back();
      first.resolveCall(r.START, 0, startResponse());
      await screen.findByText("New own result.");
      original.unmount();
      const fresh = makeClient(queues());
      render(<Page client={fresh.client} />);
      return fresh;
    }
    return { label, input, startedAtMs, acceptAndReload };
  }

  it.each([
    { operation: "first start", removal: "successful" },
    { operation: "first start", removal: "failed" },
    { operation: "rewrite", removal: "successful" },
    { operation: "rewrite", removal: "failed" },
  ])("respects New task during a delayed $operation ($removal removal)", async ({ operation, removal }) => {
    const { label, acceptAndReload } = operation === "rewrite"
      ? await openSecondDocumentDuringRewrite() : await openSecondDocumentDuringStart();
    if (operation === "first start") {
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("Replacement result.");
    }
    if (removal === "failed") failReset(false);
    else fireEvent.click(screen.getByRole("button", { name: "New task" }));
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    const expected = { values: scenario.expectedValues(scenario.replacement) };
    expect(readProductDraft(draftKey)).toEqual(expected);
    const fresh = await acceptAndReload();
    await screen.findByLabelText(label);
    await act(async () => {});
    expectNoRunRequests(fresh.calls);
    expectCleanForm(scenario.replacement);
    expect(readProductDraft(draftKey)).toEqual(expected);
  });

  it.each([false, true])("preserves later edits on delayed acceptance (undo missed edit=%s)", async undo => {
    const { label, input, startedAtMs, acceptAndReload } = await openSecondDocumentDuringStart(undo);
    const text = undo ? scenario.fields[0]![1] : `  ${scenario.replacement}  `;
    fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
    const edited = readProductDraft(draftKey)!.values;
    expect(edited).not.toEqual(input);
    const fresh = await acceptAndReload();
    await screen.findByText("New own result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(text);
    expect(readProductDraft(draftKey)).toEqual({ values: edited, run: { scenarioSessionId: "session_1", input, startedAtMs } });
    expect(screen.getByText("Created from previous details")).toBeTruthy();
    expect(fresh.calls.filter(call => call.key === r.SESSION || call.key === r.RESULT || call.key.endsWith("/start"))
      .map(call => call.key)).toEqual([r.SESSION, r.RESULT]);
  });

  it("does not bind a first start with no observed task after another document resets", async () => {
    const first = makeClientWithDeferredCalls(queues(), { [r.START]: 1 });
    const reads = blockDraftReads(draftKey);
    const writes = blockDraftWrites(draftKey, "all");
    const { original, label } = await fillForm(first.client);
    submitAt(scenario.submit);
    await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1));
    const back = openOtherDocument(original, replacementClient().client, () => {
      expect(reads).toHaveBeenCalledWith(draftKey);
      reads.mockRestore();
      writes.mockRestore();
    });
    for (const [field, value] of scenario.fields) fireEvent.change(await screen.findByLabelText(field), {
      target: { value: field === label ? scenario.replacement : value },
    });
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("Replacement result.");
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    back();
    first.resolveCall(r.START, 0, startResponse());
    await screen.findByText("New own result.");
    original.unmount();

    const fresh = makeClient(queues());
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectCleanForm(scenario.replacement);
    expect(readProductDraft(draftKey)).toEqual({ values: scenario.expectedValues(scenario.replacement) });
    expectNoRunRequests(fresh.calls);
  });

  function missEdit(label: string | RegExp, failure: "read" | "write", text = `  ${scenario.replacement}  `) {
    const before = readProductDraft(draftKey);
    const fault = failure === "read" ? blockDraftReads(draftKey) : blockDraftWrites(draftKey, "all");
    try {
      fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
      expect(fault.mock.calls.some(([key]) => key === draftKey)).toBe(true);
    } finally {
      fault.mockRestore();
    }
    expect(readProductDraft(draftKey)).toEqual(before);
    return text;
  }

  it.each(["read", "write", "client navigation"])("retries a missed edit on exit without submitting after failed removal (%s)", async failure => {
    const { original, label } = await completeFirstRun();
    failReset(false);
    const text = missEdit(label, failure === "write" ? "write" : "read");
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
    if (failure !== "client navigation") {
      fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
      expect(readProductDraft(draftKey)).toEqual({ values: scenario.expectedValues(text) });
    }
    original.unmount();
    const fresh = makeClient(queues());
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectCleanForm(text);
    expect(readProductDraft(draftKey)).toEqual({ values: scenario.expectedValues(text) });
    expectNoRunRequests(fresh.calls);
  });

  it.each([false, true])("preserves a later X → Y → X edit (first write succeeds on exit=%s)", async saveOnExit => {
    const { original, label } = await fillForm(makeClient(queues()).client);
    const input = readProductDraft(draftKey)!.values;
    const earlierText = missEdit(label, "write");
    const writes = saveOnExit ? undefined : blockDraftWrites(draftKey, "all");
    const back = openOtherDocument(original, makeClient(queues()).client, () => {
      if (writes) expect(writes).toHaveBeenCalledWith(draftKey, expect.any(String));
      writes?.mockRestore();
    });
    const field = await screen.findByLabelText<HTMLTextAreaElement>(label);
    expect(field.value).toBe(saveOnExit ? earlierText : scenario.fields[0]![1]);
    fireEvent.change(field, { target: { value: "   A separate edit.   " } });
    fireEvent.change(field, { target: { value: scenario.fields[0]![1] } });
    back();
    original.unmount();

    const fresh = makeClient(queues());
    render(<Page client={fresh.client} />);
    expect((await screen.findByLabelText<HTMLTextAreaElement>(label)).value).toBe(scenario.fields[0]![1]);
    await act(async () => {});
    expect(readProductDraft(draftKey)).toEqual({ values: input });
    expectNoRunRequests(fresh.calls);
  });

  it.each(["read", "write", "read after reset"])("accepts live fields after missing the last edit (%s)", async failure => {
    const { original, label } = await completeFirstRun();
    if (failure === "read after reset") {
      failReset(false);
      for (const [field, value] of scenario.fields.slice(1)) fireEvent.change(screen.getByLabelText(field), { target: { value } });
    }
    const text = missEdit(label, failure === "write" ? "write" : "read");
    fireEvent.submit(screen.getByRole("form"));
    await screen.findByText("Replacement result.");
    const saved = readProductDraft(draftKey);
    expect(saved?.run?.scenarioSessionId).toBe("session_2");
    expect(saved?.values).toEqual(saved?.run?.input);
    original.unmount();

    const fresh = replacementClient();
    render(<Page client={fresh.client} />);
    await screen.findByText("Replacement result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(text);
    expect(screen.queryByText("Created from previous details")).toBeNull();
    expectOnlyReplacement(fresh.calls);
  });

  function expectOnlyReplacement(calls: { key: string }[], resolveMode = false) {
    expect(calls.filter(call => call.key === nextSession || call.key === nextResult).map(call => call.key))
      .toEqual(resolveMode ? [nextSession, nextSession, nextResult] : [nextSession, nextResult]);
    expect(calls.some(call => call.key === r.SESSION || call.key === r.RESULT || call.key.endsWith("/start"))).toBe(false);
  }

  async function restoreFirstPage(reset = false) {
    const { first, original, label } = await completeFirstRun();
    if (reset) failReset(true);
    const back = openOtherDocument(original, replacementClient().client);
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe(reset ? undefined : "session_1");
    if (!reset) await screen.findByText("New own result.");
    for (const [field, value] of scenario.fields) fireEvent.change(await screen.findByLabelText(field), {
      target: { value: field === label ? scenario.replacement : value },
    });
    fireEvent.submit(screen.getByRole("form"));
    await screen.findByText("Replacement result.");
    const saved = readProductDraft(draftKey)?.run;
    expect(saved?.scenarioSessionId).toBe("session_2");
    back();
    return { first, original, label, saved };
  }

  it.each([false, true])("keeps the second document's run after Back (unresolved reset=%s)", async reset => {
    const { first, original, label, saved } = await restoreFirstPage(reset);
    const edited = `  ${scenario.fields[0]![1]} Revised.  `;
    fireEvent.change(screen.getByLabelText(label), { target: { value: edited } });
    expect(readProductDraft(draftKey)?.run).toEqual(saved);
    expect(first.calls.some(call => call.key === nextSession || call.key === nextResult)).toBe(false);
    original.unmount();

    const fresh = replacementClient();
    render(<Page client={fresh.client} />);
    await screen.findByText("Replacement result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(edited);
    expect(screen.getByText("Created from previous details")).toBeTruthy();
    expectOnlyReplacement(fresh.calls);
  });

  it.each([
    { storedId: "session_1", unreadable: false },
    { storedId: "other_document", unreadable: false },
    { storedId: "other_document", unreadable: true },
  ])("restores the accepted replacement of $storedId after a failed write (unreadable=$unreadable)", async ({ storedId, unreadable }) => {
    const { original, label } = await completeFirstRun();
    original.unmount();
    render(<Page client={replacementClient().client} />);
    await screen.findByText("New own result.");
    if (storedId !== "session_1") {
      // The next acceptance also supersedes a run saved since this page last polled.
      saveDraftRun(draftKey, { scenarioSessionId: storedId, input: readProductDraft(draftKey)?.values });
    }
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe(storedId);
    const input = readProductDraft(draftKey)!.values as Record<string, string>;
    const writes = blockDraftWrites(draftKey, "all");
    const reads = unreadable ? blockDraftReads(draftKey) : undefined;
    const startedAtMs = submitAt(scenario.rewrite);
    try {
      await screen.findByText("Replacement result.");
      if (reads) expect(reads).toHaveBeenCalledWith(draftKey);
      else expect(writes.mock.calls.some(([key]) => key === draftKey)).toBe(true);
    } finally {
      reads?.mockRestore();
      writes.mockRestore();
    }
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe(storedId);

    const blocked = blockDraftReads(draftKey);
    try {
      fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
    } finally {
      blocked.mockRestore();
    }
    fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
    const text = "  Edited after replacement.  ";
    const edited = { ...input, [scenario.primaryField]: text };
    fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
    const savedAfterEdit = readProductDraft(draftKey);
    cleanup();
    const fresh = replacementClient();
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    const expected = { values: edited, run: { scenarioSessionId: "session_2", input, startedAtMs } };
    expect(savedAfterEdit).toEqual(expected);
    expect(readProductDraft(draftKey)).toEqual(expected);
    await screen.findByText("Replacement result.");
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(text);
    expectOnlyReplacement(fresh.calls);
  });

  function expectCleanForm(text: string) {
    for (const [index, [label]] of scenario.fields.entries()) {
      expect(screen.getByLabelText<HTMLInputElement>(label).value).toBe(index === 0 ? text : "");
    }
    if (scenario.radio) expect(screen.getByRole<HTMLInputElement>("radio", { name: scenario.radio }).checked).toBe(true);
    const tone = scenario.radio ? "neutral" : "Warm & personable";
    expect(screen.getByRole<HTMLInputElement>("radio", { name: tone }).checked).toBe(true);
    if (mode === "prepaid_request") expect(screen.getByLabelText<HTMLInputElement>("Due date (optional)").value).toBe("");
    if (mode === "generate") {
      expect(screen.getByLabelText<HTMLSelectElement>("Proposal language").value).toBe("auto");
      expect(screen.getByLabelText<HTMLSelectElement>("Language of experience gaps").value).toBe("auto");
    }
    if (mode === "prepaid_request") expect(screen.getByLabelText<HTMLSelectElement>("Request language").value).toBe("auto");
    expect(screen.queryByText("New own result.")).toBeNull();
    expect(screen.queryByText("Created from previous details")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  }

  it.each(["removal", "read and removal"])("resets the tab's other run after Back with failed %s", async failure => {
    const { first, original, label, saved } = await restoreFirstPage();
    failReset(failure === "read and removal");
    expect(readProductDraft(draftKey)?.run).toEqual(saved);
    const before = first.calls.length;
    if (scenario.radio) {
      await revisitMode(label);
      expectNoRunRequests(first.calls.slice(before));
    }
    const text = `  ${scenario.replacement}  `;
    fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
    expect(readProductDraft(draftKey)).toEqual({ values: scenario.expectedValues(text) });
    original.unmount();

    const fresh = replacementClient();
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectCleanForm(text);
    expectNoRunRequests(fresh.calls);
  });

  it.each([
    { deferredBinding: false, sameLink: false, unavailableUntil: undefined, crossMode: false },
    { deferredBinding: true, sameLink: false, unavailableUntil: undefined, crossMode: false },
    { deferredBinding: false, sameLink: true, unavailableUntil: undefined, crossMode: false },
    { deferredBinding: false, sameLink: false, unavailableUntil: "submission", crossMode: false },
    { deferredBinding: false, sameLink: false, unavailableUntil: "acceptance", crossMode: false },
    ...(scenario.radio ? [{ deferredBinding: false, sameLink: false, unavailableUntil: "acceptance", crossMode: true }] : []),
  ])("preserves a link selected during a guest start (deferred binding=$deferredBinding, same link=$sameLink, initial link unverified until $unavailableUntil, different mode=$crossMode)", async ({ deferredBinding, sameLink, unavailableUntil, crossMode }) => {
    const first = makeClientWithDeferredCalls(queues(), { [r.START]: 1 });
    const read = unavailableUntil ? blockDraftReads(linkKey, Infinity, raw => raw?.includes('"active":"attached"') === true) : undefined;
    const original = await openAndFill(first.client, !read);
    const originalUrl = location.href;
    if (unavailableUntil === "submission") read?.mockRestore();
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1));
    if (unavailableUntil === "acceptance") read?.mockRestore();

    const linkedIds = crossMode
      ? { productId, scenarioId: mode === "update" ? "client_update_writer.reply_draft_v1" : "client_update_writer.update_v1" }
      : ids;
    const linked = () => makeClient({
      ...replacementRoutes(),
      [nextSession]: Array.from({ length: 2 }, () => sessionResponse({ ...nextIds, scenario_id: linkedIds.scenarioId })),
      [nextResult]: [resultResponse(linkedIds, { ...nextIds, output: { text: "Replacement result." } })],
    });
    const selected = sameLink ? "attached" : nextIds.scenario_session_id;
    const result = sameLink ? "Old attached result." : "Replacement result.";
    const back = openOtherDocument(original, linked().client, () => {
      history.replaceState(null, "", `/products/${productId}?session=${selected}`);
    }, selected);
    await screen.findByText(result);
    expect(location.search).toBe("");
    expect(readAttachSessionId(productId)).toBe(selected);
    history.replaceState(null, "", originalUrl);
    back();

    const refusal = deferredBinding ? blockDraftWrites(draftKey, "all") : undefined;
    try {
      first.resolveCall(r.START, 0, startResponse());
      await screen.findByText("New own result.");
      if (refusal) {
        expect(refusal).toHaveBeenCalledWith(draftKey, expect.any(String));
        expect(readProductDraft(draftKey)?.run).toBeUndefined();
      }
    } finally {
      refusal?.mockRestore();
    }
    if (deferredBinding) {
      fireEvent.change(screen.getByLabelText(scenario.fields[0]![0]), { target: { value: scenario.replacement } });
    }
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
    expect(readAttachSessionId(productId)).toBe(selected);
    fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
    original.unmount();
    expect(location.search).toBe("");
    const fresh = linked();
    const sessionId = new URLSearchParams(location.search).get("session") ?? undefined;
    render(<Page client={fresh.client} sessionId={sessionId} />);
    await screen.findByText(result);
    expect(fresh.calls.filter(({ key }) => key.startsWith("GET /v1/scenario-sessions/")).map(({ key }) => key))
      .toEqual(Array(scenario.radio ? 2 : 1).fill(sameLink ? attachedRoute : nextSession));
    expect(fresh.calls.some(({ key }) => key.endsWith("/start"))).toBe(false);
  });

  it.each([false, true])("replaces an unverified guest link only after the guest binding saves (deferred=%s)", async deferred => {
    chooseAttachSession(productId, nextIds.scenario_session_id, "2026-11-13T00:00:00Z");
    history.replaceState(null, "", `/products/${productId}?session=attached`);
    const key = `anytoolai.attach_session.${productId}`;
    const failed = blockDraftReads(key, Infinity, raw => raw?.includes('"active":"attached"') === true);
    const first = makeClient(queues());
    const page = render(<Page client={first.client} sessionId="attached" />);
    try {
      await screen.findByText("Old attached result.");
      expect(failed).toHaveBeenCalledWith(key);
      expect(location.search).toBe("?session=attached");
    } finally {
      failed.mockRestore();
    }

    for (const [label, value] of scenario.fields) fireEvent.change(screen.getByLabelText(label), { target: { value } });
    const bindingWrite = deferred ? blockDraftWrites(draftKey, "all") : undefined;
    try {
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("New own result.");
      if (bindingWrite) {
        expect(bindingWrite).toHaveBeenCalledWith(draftKey, expect.any(String));
        expect(location.search).toBe("?session=attached");
      }
    } finally {
      bindingWrite?.mockRestore();
    }
    if (deferred) {
      fireEvent.change(screen.getByLabelText(scenario.fields[0]![0]), { target: { value: scenario.replacement } });
    }
    expect(location.search).toBe("");
    page.unmount();
    const fresh = makeClient(queues());
    render(<Page client={fresh.client} />);
    await screen.findByText("New own result.");
    expect(fresh.calls.filter(({ key }) => key.startsWith("GET /v1/scenario-sessions/")).map(({ key }) => key))
      .toEqual([r.SESSION]);
    expect(fresh.calls.some(({ key }) => key.endsWith("/start"))).toBe(false);
  });

  if (scenario.radio) {
    it("keeps the mode chosen by a later document while a start is in flight", async () => {
      const { acceptAndReload } = await openSecondDocumentDuringStart();
      const other = mode === "update" ? "Reply Draft" : "Update";
      fireEvent.click(screen.getByRole("radio", { name: other }));
      const label = other === "Update" ? "Progress notes" : "Client message";
      fireEvent.change(await screen.findByLabelText(label), { target: { value: "Newer mode" } });
      const fresh = await acceptAndReload();
      expect((await screen.findByLabelText<HTMLTextAreaElement>(label)).value).toBe("Newer mode");
      expectNoRunRequests(fresh.calls);
      expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
    });

    it("retries an inactive mode's edit without selecting it or rewriting its sibling", async () => {
      const { label } = await completeFirstRun();
      failReset(false);
      const text = missEdit(label, "read");
      const other = mode === "update" ? "Reply Draft" : "Update";
      fireEvent.click(screen.getByRole("radio", { name: other }));
      const field = await screen.findByLabelText(other === "Update" ? "Progress notes" : "Client message");
      fireEvent.change(field, { target: { value: "Sibling draft" } });
      const writes = vi.spyOn(Storage.prototype, "setItem");
      fireEvent(window, new PageTransitionEvent("pagehide"));
      expect(writes.mock.calls.map(([key]) => key)).toEqual([draftKey]);
      expect(readProductDraft(draftKey)).toEqual({ values: scenario.expectedValues(text) });
    });

    it("reconciles an inactive mode before another document writes its run", async () => {
      const { first, label } = await completeFirstRun();
      failReset(true);
      const other = mode === "update" ? "Reply Draft" : "Update";
      fireEvent.click(screen.getByRole("radio", { name: other }));
      await screen.findByLabelText(other === "Update" ? "Progress notes" : "Client message");
      const previous = readProductDraft(draftKey);
      fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
      expect(readProductDraft(draftKey)).toBeUndefined();
      const later = { scenarioSessionId: "session_2", input: previous?.values, startedAtMs: Date.now() };
      saveDraftRun(draftKey, later);
      fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
      const before = first.calls.length;
      fireEvent.click(screen.getByRole("radio", { name: scenario.radio }));
      await screen.findByText("Replacement result.");
      expectOnlyReplacement(first.calls.slice(before));
      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      expect(readProductDraft(draftKey)?.run).toEqual(later);
    });
  }

  const radio = scenario.radio;
  if (radio) {
    it("leaves an unverified link behind after a later Writer mode edit and Back", async () => {
      const first = makeClientWithDeferredCalls(queues(), { [r.START]: 1 });
      const blocked = blockDraftReads(linkKey, Infinity, raw => raw?.includes('"active":"attached"') === true);
      const original = await openAndFill(first.client, false);
      const url = location.href;
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await waitFor(() => expect(first.calls.some(call => call.key === r.START)).toBe(true));
      blocked.mockRestore();
      const back = openOtherDocument(original, makeClient(queues()).client,
        () => history.replaceState(null, "", `/products/${productId}`));
      await screen.findByText("Old attached result.");
      const other = mode === "update" ? "Reply Draft" : "Update";
      const field = other === "Update" ? "Progress notes" : "Client message";
      fireEvent.click(screen.getByRole("radio", { name: other }));
      fireEvent.change(await screen.findByLabelText(field), { target: { value: "Later edit" } });
      history.replaceState(null, "", url);
      back();
      first.resolveCall(r.START, 0, startResponse());
      await screen.findByText("New own result.");
      expect(location.search).toBe("");
      expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
      original.unmount();
      const fresh = makeClient(queues());
      render(<Page client={fresh.client} />);
      expect((await screen.findByLabelText<HTMLInputElement>(field)).value).toBe("Later edit");
      expectNoRunRequests(fresh.calls);
    });
  }

  if (radio && mode !== "update") {
    const updateScenario = "client_update_writer.update_v1";

    it.each(["healthy", "mode write", "mode read and write", "storage read and write"] as const)(
      "restores a Writer run after %s storage",
      async fault => {
        sessionStorage.setItem(modeKey, updateScenario);
        const older = { scenario_session_id: "older", result_artifact_id: "older_result" };
        const input = { progressNotes: "Initial update", tone: "neutral" };
        sessionStorage.setItem(productDraftKey(productId, "update"), JSON.stringify({
          v: 1, values: input, run: { scenarioSessionId: older.scenario_session_id, input, startedAtMs: Date.now() },
        }));
        const routes = () => ({
          ...queues(),
          "GET /v1/scenario-sessions/older": [sessionResponse({ ...older, scenario_id: updateScenario })],
          "GET /v1/results/older_result": [resultResponse({ ...ids, scenarioId: updateScenario }, {
            ...older, output: { text: "Earlier update." },
          })],
        });
        const first = makeClientWithDeferredCalls(routes(), { [r.START]: 1 });
        const page = render(<Page client={first.client} />);
        await screen.findByText("Earlier update.");

        const all = fault === "storage read and write";
        const get = Storage.prototype.getItem;
        const set = Storage.prototype.setItem;
        const read = fault === "mode read and write" || all ? vi.spyOn(Storage.prototype, "getItem")
          .mockImplementation(function (this: Storage, key) {
            if (this === sessionStorage && (all || key === modeKey)) throw new Error("Read blocked");
            return get.call(this, key);
          }) : undefined;
        const write = fault !== "healthy" ? vi.spyOn(Storage.prototype, "setItem")
          .mockImplementation(function (this: Storage, key, value) {
            if (this === sessionStorage && (all || key === modeKey)) throw new Error("Write blocked");
            set.call(this, key, value);
          }) : undefined;
        fireEvent.click(screen.getByRole("radio", { name: radio }));
        for (const [label, value] of scenario.fields) fireEvent.change(await screen.findByLabelText(label), { target: { value } });
        fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
        await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1));
        if (write) expect(write).toHaveBeenCalledWith(modeKey, expect.stringContaining(ids.scenarioId));
        read?.mockRestore();
        write?.mockRestore();
        expect(readProductDraftScenario(productId)).toBe(write ? updateScenario : ids.scenarioId);

        first.resolveCall(r.START, 0, startResponse());
        await screen.findByText("New own result.");
        expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
        fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
        page.unmount();
        const fresh = makeClient(routes());
        render(<Page client={fresh.client} />);
        await screen.findByText("New own result.");
        expect(screen.getByRole<HTMLInputElement>("radio", { name: radio }).checked).toBe(true);
        expect(fresh.calls.filter(call => call.key.startsWith("GET /v1/scenario-sessions/")).map(call => call.key))
          .toEqual([r.SESSION]);
      },
    );

    it.each([false, true])("preserves a later Writer mode choice equal to the old one (reselected=%s)", async reselected => {
      sessionStorage.setItem(modeKey, updateScenario);
      const first = makeClientWithDeferredCalls(queues(), { [r.START]: 1 });
      const set = Storage.prototype.setItem;
      const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
        if (this === sessionStorage && key === modeKey) throw new Error("Write blocked");
        set.call(this, key, value);
      });
      const { original } = await fillForm(first.client);
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1));
      expect(write).toHaveBeenCalledWith(modeKey, expect.stringContaining(ids.scenarioId));
      const back = openOtherDocument(original, makeClient(queues()).client, () => write.mockRestore());
      await screen.findByLabelText("Progress notes");
      if (reselected) {
        fireEvent.click(screen.getByRole("radio", { name: radio }));
        await screen.findByLabelText(primaryLabel);
        expect(readProductDraftScenario(productId)).toBe(ids.scenarioId);
        fireEvent.click(screen.getByRole("radio", { name: "Update" }));
        await screen.findByLabelText("Progress notes");
      }
      back();
      expect(readProductDraftScenario(productId)).toBe(updateScenario);
      first.resolveCall(r.START, 0, startResponse());
      await screen.findByText("New own result.");
      original.unmount();
      expect(readProductDraftScenario(productId)).toBe(reselected ? updateScenario : ids.scenarioId);
    });
  }

  it.each(["healthy", "failed"])("guest New task followed by an edit and reload with %s removal", async failure => {
    const { label } = await completeFirstRun();
    const removal = failure === "failed" ? blockDraftRemoval(draftKey) : undefined;
    try {
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      expectCleanForm("");
      if (removal) expect(removal.mock.calls.filter(([key]) => key === draftKey)).toHaveLength(1);
      expect(readProductDraft(draftKey)).toBeUndefined();
    } finally {
      removal?.mockRestore();
    }

    const text = `  ${scenario.replacement}  `;
    fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
    expect(readProductDraft(draftKey)).toEqual({ values: scenario.expectedValues(text) });
    cleanup();

    const second = replacementClient();
    render(<Page client={second.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectCleanForm(text);
    expectNoRunRequests(second.calls);

    for (const [field, value] of scenario.fields.slice(1)) fireEvent.change(screen.getByLabelText(field), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("Replacement result.");
    expect(second.calls.filter(call => call.key.endsWith("/start"))).toHaveLength(1);
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_2");
    cleanup();
    const third = replacementClient();
    render(<Page client={third.client} />);
    await screen.findByText("Replacement result.");
    expect(third.calls.filter(call => call.key === nextSession || call.key === nextResult)).toHaveLength(2);
    expect(third.calls.some(call => call.key === r.SESSION || call.key === r.RESULT || call.key.endsWith("/start"))).toBe(false);
  });

  async function openAndFill(client: PlatformApiClient, verified = true) {
    window.history.replaceState(null, "", `/products/${productId}?session=attached`);
    const original = render(<Page client={client} sessionId="attached" />);
    await screen.findByText("Old attached result.");
    expect(window.location.search).toBe(verified ? "" : "?session=attached");
    if (verified) expect(readAttachSessionId(productId)).toBe("attached");
    for (const [label, value] of scenario.fields) fireEvent.change(screen.getByLabelText(label), { target: { value } });
    return original;
  }

  it.each([false, true])("keeps a reopened link after Back and exit (initial removal blocked=%s)", async blocked => {
    const original = await openAndFill(makeClient(queues()).client);
    const remove = blocked ? blockDraftRemoval(linkKey) : undefined;
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expectCleanForm("");
    if (remove) expect(remove).toHaveBeenCalledWith(linkKey);
    const back = openOtherDocument(original, makeClient(queues()).client, () => {
      remove?.mockRestore();
      history.replaceState(null, "", `/products/${productId}?session=attached`);
    }, "attached");
    await screen.findByText("Old attached result.");
    expect(location.search).toBe("");
    back();
    original.unmount();
    const fresh = makeClient(queues());
    render(<Page client={fresh.client} />);
    await screen.findByText("Old attached result.");
    expect(fresh.calls.some(call => call.key === r.START || call.key === r.SESSION)).toBe(false);
  });

  it.each((["restore", "reset", "reset and edit", "rewrite and reset", "failed result and edit"] as const)
    .flatMap(action => (["healthy", "write", "read"] as const).map(fault => ({ action, fault }))))(
    "reloads after replacing an attached guest result ($action, attachment storage $fault)",
    async ({ action, fault }) => {
      const routes = action === "rewrite and reset" ? replacementRoutes() : queues();
      if (action === "failed result and edit") {
        routes[r.SESSION] = [sessionResponse({
          scenario_id: ids.scenarioId, status: "failed", result_artifact_id: null,
        })];
      }
      const first = makeClientWithDeferredCalls(routes, { [r.START]: 1 });
      const page = await openAndFill(first.client);
      const set = Storage.prototype.setItem;
      let blockedWrites = 0;
      const failure = fault === "read" ? blockDraftReads(linkKey, 1)
        : fault === "write" ? vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
          if (this === sessionStorage && key === linkKey && blockedWrites++ === 0) throw new Error("Write blocked");
          set.call(this, key, value);
        }) : undefined;
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1));
      first.resolveCall(r.START, 0, startResponse());
      if (action === "failed result and edit") {
        await screen.findByRole("alert");
        expect(readProductDraft(draftKey)?.run).toBeUndefined();
      } else {
        await screen.findByText("New own result.");
        expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
      }
      if (failure) expect(failure.mock.calls.some(([key]) => key === linkKey)).toBe(true);
      failure?.mockRestore();

      if (action === "rewrite and reset") {
        fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
        await screen.findByText("Replacement result.");
        expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_2");
      }
      if (action === "reset" || action === "reset and edit" || action === "rewrite and reset") {
        fireEvent.click(screen.getByRole("button", { name: "New task" }));
        expectCleanForm("");
      }
      const edit = action === "reset and edit" || action === "failed result and edit";
      if (edit) fireEvent.change(screen.getByLabelText(primaryLabel), { target: { value: scenario.replacement } });
      fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
      page.unmount();

      const fresh = makeClient(queues());
      render(<Page client={fresh.client} />);
      if (action === "restore") {
        await screen.findByText("New own result.");
        expect(fresh.calls.filter(call => call.key.startsWith("GET /v1/scenario-sessions/")).map(call => call.key))
          .toEqual([r.SESSION]);
        expect(fresh.calls.some(call => call.key === r.START)).toBe(false);
      } else {
        const field = await screen.findByLabelText<HTMLInputElement>(primaryLabel);
        await act(async () => {});
        expectNoRunRequests(fresh.calls);
        expect(field.value).toBe(edit ? scenario.replacement : "");
      }
    },
  );

  it.each([false, true])("resets a reloaded guest result after a repeated attachment write fails (blocked=%s)", async blocked => {
    const page = await openAndFill(makeClient(queues()).client);
    const set = Storage.prototype.setItem;
    let attempts = 0;
    const write = blocked ? vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
      if (this === sessionStorage && key === linkKey && ++attempts > 1) throw new Error("Write blocked");
      set.call(this, key, value);
    }) : undefined;
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    fireEvent(window, new PageTransitionEvent("pagehide"));
    page.unmount();
    write?.mockRestore();
    if (blocked) expect(attempts).toBeGreaterThan(0);

    const reloaded = render(<Page client={makeClient(queues()).client} />);
    await screen.findByText("New own result.");
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    fireEvent.change(screen.getByLabelText(primaryLabel), { target: { value: scenario.replacement } });
    reloaded.unmount();
    await expectFreshForm(visits("guest").visit, draftKey, primaryLabel);
  });

  it.each([false, true])("prefers an accepted guest run over a background handoff after reset (read blocked=%s)", async blocked => {
    rememberAttachSession(productId, nextIds.scenario_session_id, "2026-03-14T20:50:00Z");
    const first = makeClientWithDeferredCalls(queues(), { [r.START]: 1 });
    const page = await openAndFill(first.client);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(readAttachSessionId(productId)).toBe(nextIds.scenario_session_id);
    for (const [label, value] of scenario.fields) fireEvent.change(await screen.findByLabelText(label), { target: { value } });
    const read = blocked ? blockDraftReads(linkKey) : undefined;
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1));
    read?.mockRestore();
    first.resolveCall(r.START, 0, startResponse());
    await screen.findByText("New own result.");
    page.unmount();
    const fresh = makeClient(replacementRoutes());
    render(<Page client={fresh.client} />);
    await screen.findByText("New own result.");
    expect(fresh.calls.filter(call => call.key.startsWith("GET /v1/scenario-sessions/")).map(call => call.key))
      .toEqual([r.SESSION]);
  });

  it.each(["link verification", "both verifications", "until guest submission", "until guest acceptance"] as const)(
    "restores a guest run after attachment reads fail (%s)",
    async blocked => {
      history.replaceState(null, "", `/products/${productId}?session=attached`);
      const first = makeClientWithDeferredCalls(queues(), { [r.START]: 1 });
      const set = Storage.prototype.setItem;
      const get = Storage.prototype.getItem;
      let remaining = 0;
      const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
        set.call(this, key, value);
        if (this !== sessionStorage || key !== linkKey) return;
        const entry: unknown = JSON.parse(value);
        if (entry !== null && typeof entry === "object" && "draft" in entry) {
          if (blocked === "both verifications") remaining = 2;
        } else {
          remaining = blocked === "until guest submission" || blocked === "until guest acceptance" ? Infinity : 2;
        }
      });
      const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, key) {
        if (this === sessionStorage && key === linkKey && remaining > 0) {
          remaining--;
          throw new Error("Verification read blocked");
        }
        return get.call(this, key);
      });
      const page = render(<Page client={first.client} sessionId="attached" />);
      await screen.findByText("Old attached result.");
      expect(location.search).toBe("?session=attached");
      for (const [label, value] of scenario.fields) fireEvent.change(await screen.findByLabelText(label), { target: { value } });
      if (blocked === "until guest submission") remaining = 0;
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await waitFor(() => expect(first.calls.filter(call => call.key === r.START)).toHaveLength(1));
      if (blocked === "until guest submission" || blocked === "until guest acceptance") remaining = 0;
      first.resolveCall(r.START, 0, startResponse());
      await screen.findByText("New own result.");
      read.mockRestore();
      write.mockRestore();
      fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
      page.unmount();
      expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
      expect(readAttachSessionId(productId)).toBeUndefined();
      const fresh = makeClient(queues());
      const sessionId = new URLSearchParams(location.search).get("session") ?? undefined;
      render(<Page client={fresh.client} sessionId={sessionId} />);
      await screen.findByText("New own result.");
      expect(fresh.calls.filter(call => call.key.startsWith("GET /v1/scenario-sessions/")).map(call => call.key))
        .toEqual([r.SESSION]);
    },
  );

  it("selects an accepted guest run on edit after writes of both its mode and binding failed", async () => {
    const setItem = Storage.prototype.setItem;
    const failed = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
      if (this === sessionStorage && (key === draftKey || key === modeKey)) throw new DOMException("Full", "QuotaExceededError");
      setItem.call(this, key, value);
    });
    const first = makeClient(queues());
    const page = await openAndFill(first.client);
    try {
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("New own result.");
      expect(failed).toHaveBeenCalledWith(draftKey, expect.any(String));
      expect(failed).toHaveBeenCalledWith(modeKey, expect.stringContaining(ids.scenarioId));
      expect(readAttachSessionId(productId)).toBe("attached");
    } finally {
      failed.mockRestore();
    }

    fireEvent.change(screen.getByLabelText(scenario.fields[0]![0]), { target: { value: scenario.replacement } });
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
    expect(readProductDraftScenario(productId)).toBe(ids.scenarioId);
    page.unmount();
    const fresh = makeClient(queues());
    render(<Page client={fresh.client} />);
    await screen.findByText("New own result.");
    expect(fresh.calls.filter(({ key }) => key.startsWith("GET /v1/scenario-sessions/")).map(({ key }) => key))
      .toEqual([r.SESSION]);
    expect(fresh.calls.some(({ key }) => key.endsWith("/start"))).toBe(false);
  });

  it.each([25_000, undefined])("restores elapsed time from a stored run (age=%s)", async (age) => {
    const first = makeClientWithDeferredCalls(queues(), { [r.SESSION]: 1 });
    await openAndFill(first.client);
    const now = Date.now();
    vi.spyOn(Date, "now").mockReturnValue(now);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await waitFor(() => expect(first.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1));
    const draft = readProductDraft(draftKey)!;
    expect(draft.run?.startedAtMs).toBe(now);
    window.sessionStorage.setItem(draftKey, JSON.stringify({ v: 1, ...draft, run: {
      ...draft.run, startedAtMs: age === undefined ? undefined : now - age,
    } }));
    cleanup();
    const second = makeClientWithDeferredCalls(queues(), { [r.SESSION]: 1 });
    render(<Page client={second.client} />);
    try {
      await screen.findByText(age === undefined ? "Elapsed: 0:00" : "Elapsed: 0:25");
      expect(second.calls.some((call) => call.key === r.START)).toBe(false);
      second.resolveCall(r.SESSION, 0, sessionResponse());
      await screen.findByText("New own result.");
      expect(screen.queryByTestId("run-progress")).toBeNull();
    } finally {
      first.resolveCall(r.SESSION, 0, sessionResponse());
    }
  });

  it.each(["poll", "result"])("reload before own %s completes restores the new session without another start", async (stage) => {
    const deferred = stage === "poll" ? r.SESSION : r.RESULT;
    const first = makeClientWithDeferredCalls(queues(), { [deferred]: 1 });
    await openAndFill(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await waitFor(() => expect(first.calls.filter((call) => call.key === deferred)).toHaveLength(1));
    expect(readProductDraft(draftKey)?.run?.scenarioSessionId).toBe("session_1");
    expect(screen.getByText("Old attached result.")).toBeTruthy();
    cleanup();
    const second = makeClient(queues());
    render(<StrictMode><Page client={second.client} /></StrictMode>);
    try {
      await screen.findByText("New own result.");
      for (const [label, value] of scenario.fields) expect((screen.getByLabelText(label) as HTMLInputElement).value).toBe(value);
      expect(second.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1);
      expect(second.calls.some((call) => call.key === attachedRoute || call.key.endsWith("/start"))).toBe(false);
      expect(first.calls.filter((call) => call.key.endsWith("/start"))).toHaveLength(1);
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      cleanup();
      const third = makeClient(queues());
      render(<Page client={third.client} />);
      // New task must not resurrect either the replaced attachment or the cleared own run.
      await screen.findByLabelText(scenario.fields[0]![0]);
      expect(third.calls.some((call) => call.key.includes("/scenario-sessions/") || call.key.endsWith("/start"))).toBe(false);
    } finally {
      first.resolveCall(deferred, 0, stage === "poll" ? sessionResponse() : resultResponse(ids));
    }
  });

  it.each(["draft", "selection"])("preserves old recovery when the accepted run's %s write fails", async (failure) => {
    const first = makeClientWithDeferredCalls(queues(), { [r.SESSION]: 1 });
    await openAndFill(first.client);
    const originalSet = Storage.prototype.setItem;
    const blockedKey = failure === "draft" ? draftKey : `anytoolai.attach_session.${productId}`;
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
      if (key === blockedKey) throw new DOMException("Full", "QuotaExceededError");
      originalSet.call(this, key, value);
    });
    try {
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await waitFor(() => expect(first.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1));
      expect(readAttachSessionId(productId)).toBe("attached");
      expect(screen.getByText("Old attached result.")).toBeTruthy();
      cleanup();
      spy.mockRestore();
      const second = makeClient(queues());
      render(<Page client={second.client} />);
      await screen.findByText("Old attached result.");
      expect(second.calls.some((call) => call.key === r.SESSION || call.key.endsWith("/start"))).toBe(false);
    } finally {
      spy.mockRestore();
      first.resolveCall(r.SESSION, 0, sessionResponse());
    }
  });

  it.each([422, 429, 503])("keeps the old session across reload after a %s start failure", async (status) => {
    const first = makeClient({ ...queues(), [r.START]: Array.from({ length: 2 }, () => errorResponse(status, status === 429 ? "quota_exhausted" : "start_failed")) });
    await openAndFill(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    if (status === 429) await screen.findByText(/used all your/);
    else await screen.findByRole("button", { name: "Try again" });
    expect(readAttachSessionId(productId)).toBe("attached");
    expect(readProductDraft(draftKey)?.run).toBeUndefined();
    const starts = first.calls.filter((call) => call.key === r.START);
    expect(starts).toHaveLength(status === 503 ? 2 : 1);
    if (status === 503) expect(idempotencyKeyOf(starts[0]!)).toBe(idempotencyKeyOf(starts[1]!));
    cleanup();
    const second = makeClient(queues());
    render(<Page client={second.client} />);
    await screen.findByText("Old attached result.");
    expect(second.calls.some((call) => call.key === r.SESSION || call.key.endsWith("/start"))).toBe(false);
  });

  const accessModes = ["guest", "paid"] as const;

  async function firstResult(access: (typeof accessModes)[number], extend?: (routes: RouteQueues) => void) {
    const { visit, key } = visits(access);
    const first = visit(true, false, extend);
    const { original, label } = await fillForm(first.client);
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("New own result.");
    expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");
    return { visit, key, original, label, first };
  }

  function exitPage(page: ReturnType<typeof render>) {
    fireEvent(window, new PageTransitionEvent("pagehide", { persisted: false }));
    page.unmount();
  }

  describe("guest selection after Back", () => {
    async function returnFromLink() {
      const { visit, original, label } = await firstResult("guest");
      const back = openOtherDocument(original, visit().client, () => writeResultUrl("attached"), "attached");
      await screen.findByText("Old attached result.");
      expect(readAttachSessionId(productId)).toBe("attached");
      back();
      return { original, label };
    }

    async function expectReplacementOnReload(page: ReturnType<typeof render>, text: string) {
      await screen.findByText("Replacement result.");
      const saved = readProductDraft(draftKey);
      expect(saved?.run).toMatchObject({ scenarioSessionId: nextIds.scenario_session_id, input: saved?.values });
      exitPage(page);
      const fresh = replacementClient();
      render(<Page client={fresh.client} />);
      await screen.findByLabelText(scenario.fields[0]![0]);
      await act(async () => {});
      expect(fresh.calls.map(call => call.key).filter(key =>
        key.startsWith("GET /v1/scenario-sessions/") || key.startsWith("GET /v1/results/") || key.endsWith("/start"),
      )).toEqual([nextSession, nextResult]);
      expect(screen.getByText("Replacement result.")).toBeTruthy();
      expect(screen.getByLabelText<HTMLTextAreaElement>(scenario.fields[0]![0]).value).toBe(text);
      expect(readProductDraft(draftKey)).toEqual(saved);
    }

    it.each(["reset", "rewrite"].flatMap(action => [0, 1, 2].map(failures => ({ action, failures }))))(
      "replaces the intervening link on $action with $failures failed reads during submission",
      async ({ action, failures }) => {
        const { original, label } = await returnFromLink();
        if (action === "reset") {
          fireEvent.click(screen.getByRole("button", { name: "New task" }));
          for (const [field, value] of scenario.fields) {
            fireEvent.change(screen.getByLabelText(field), { target: { value: field === label ? scenario.replacement : value } });
          }
        }
        const reads = blockDraftReads(linkKey, failures);
        try {
          fireEvent.click(screen.getByRole("button", { name: action === "reset" ? scenario.submit : scenario.rewrite }));
          expect(reads.mock.results.filter(result => result.type === "throw")).toHaveLength(failures);
        } finally {
          reads.mockRestore();
        }
        await expectReplacementOnReload(original, action === "reset" ? scenario.replacement : scenario.fields[0]![1]);
      },
    );

    it("keeps the same link selected again after submission but before acceptance", async () => {
      const { original } = await returnFromLink();
      const reads = blockDraftReads(linkKey, 2);
      try {
        fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
        expect(reads.mock.results.filter(result => result.type === "throw")).toHaveLength(2);
      } finally {
        reads.mockRestore();
      }
      expect(chooseAttachSession(productId, "attached", "2026-12-17T00:00:00Z")).toBe(true);
      const later = sessionStorage.getItem(linkKey);
      await screen.findByText("Replacement result.");
      exitPage(original);
      expect(sessionStorage.getItem(linkKey)).toBe(later);
      const fresh = replacementClient();
      render(<Page client={fresh.client} />);
      await screen.findByText("Old attached result.");
      expect(fresh.calls.some(call => call.key === nextSession || call.key === nextResult || call.key === r.START)).toBe(false);
    });

    if (scenario.radio) {
      it.each([false, true].flatMap(read => [false, true].map(write => ({ read, write }))))(
        "restores the rewritten mode after a sibling edit (block mode reads=$read, writes=$write)",
        async ({ read, write }) => {
          const { visit, original } = await firstResult("guest");
          const sibling = cases.find(row => row.productId === productId && row.mode !== mode)!;
          const siblingKey = productDraftKey(productId, sibling.mode);
          const back = openOtherDocument(original, visit().client);
          await screen.findByText("New own result.");
          fireEvent.click(screen.getByRole("radio", { name: sibling.radio }));
          fireEvent.change(await screen.findByLabelText(sibling.fields[0]![0]), { target: { value: sibling.replacement } });
          const saved = sessionStorage.getItem(siblingKey);
          expect(saved).toContain(sibling.replacement);
          expect(readProductDraftScenario(productId)).toBe(`${productId}.${sibling.mode}_v1`);
          back();
          const reads = read ? blockDraftReads(modeKey) : undefined;
          const writes = write ? blockDraftWrites(modeKey, "all") : undefined;
          try {
            fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
            if (reads) expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
            if (writes) expect(writes).toHaveBeenCalledWith(modeKey, expect.stringContaining(ids.scenarioId));
          } finally {
            reads?.mockRestore();
            writes?.mockRestore();
          }
          await expectReplacementOnReload(original, scenario.fields[0]![1]);
          expect(sessionStorage.getItem(siblingKey)).toBe(saved);
        },
      );
    }
  });

  const third = { scenario_session_id: "session_3", result_artifact_id: "result_3" };
  const thirdSession = "GET /v1/scenario-sessions/session_3";
  const thirdResult = "GET /v1/results/result_3";
  function withThirdRun(routes: RouteQueues, startIndex = routes[r.START]!.length) {
    routes[r.START]![startIndex] = startResponse({ scenario_session_id: third.scenario_session_id });
    routes[thirdSession] = Array.from({ length: 2 }, () => sessionResponse({ ...third, scenario_id: ids.scenarioId }));
    routes[thirdResult] = [resultResponse(ids, { ...third, output: { text: "Third result." } })];
  }

  async function returnAfterReplacement(access: (typeof accessModes)[number], extend?: (routes: RouteQueues) => void) {
    const page = await firstResult(access, routes => {
      withThirdRun(routes, 1);
      extend?.(routes);
    });
    const { visit, key, original, label } = page;
    const originalInput = readProductDraft(key)!.values as Record<string, string>;
    const other = visit();
    const back = openOtherDocument(original, other.client);
    await screen.findByText("New own result.");
    fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
    fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
    await screen.findByText("Replacement result.");
    expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_2");
    back();
    return { ...page, originalInput, other };
  }

  describe("deferred draft actions", () => {
    it.each(accessModes.flatMap(access => [
      { access, status: "failed", recoverBeforeFailure: true },
      { access, status: "failed", recoverBeforeFailure: false },
      { access, status: "expired", recoverBeforeFailure: false },
    ]))("retires the displaced $access run after Back ($status, reads recover early=$recoverBeforeFailure)", async ({
      access, status, recoverBeforeFailure,
    }) => {
      const { visit, key, original, label } = await returnAfterReplacement(access, routes => {
        routes[thirdSession] = [() => {
          if (recoverBeforeFailure) reads.mockRestore();
          return sessionResponse({ ...third, scenario_id: ids.scenarioId, status, result_artifact_id: null });
        }];
      });
      const reads = blockDraftReads(key);
      try {
        fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
        expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
        await screen.findByRole("alert");
      } finally {
        reads.mockRestore();
      }
      const text = "Edited after the failed rewrite.";
      fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
      exitPage(original);
      const fresh = visit();
      render(<Page client={fresh.client} />);
      expect((await screen.findByLabelText<HTMLTextAreaElement>(label)).value).toBe(text);
      const saved = readProductDraft(key);
      expect(saved?.values).toMatchObject({ [scenario.primaryField]: text });
      expect(saved?.run).toBeUndefined();
      expectNoRunRequests(fresh.calls);
      expect(screen.queryByRole("alert")).toBeNull();
    });

    it.each(accessModes.flatMap(access => [false, true].flatMap(blocked =>
      (access === "guest" ? ["edit", "submit", "replace"] : ["edit", "submit"]).map(action => ({ access, action, blocked })),
    )))("keeps a new $access $action after discarding an unrelated 404 link (blocked=$blocked)", async ({
      access, action, blocked,
    }) => {
      const { visit, key, owner } = visits(access);
      if (action === "replace") await completeOwnResult(visit);
      else if (scenario.radio) saveProductDraftScenario(productId, ids.scenarioId, owner);
      writeResultUrl("attached");
      const linked = visit(false, false, routes => {
        routes[attachedRoute] = [errorResponse(404, "scenario_session_not_found")];
      });
      const page = render(<Page client={linked.client} sessionId="attached" />);
      const discard = await screen.findByRole("button", { name: "New task" });
      const label = scenario.fields[0]![0];
      const reads = blocked ? blockDraftReads(key) : undefined;
      try {
        fireEvent.click(discard);
        await screen.findByLabelText(label);
        if (action === "replace" && !blocked) await screen.findByText("New own result.");
        for (const [field, value] of scenario.fields) {
          fireEvent.change(screen.getByLabelText(field), { target: { value: field === label ? scenario.replacement : value } });
        }
        if (action !== "edit") fireEvent.submit(screen.getByRole("form"));
        if (reads) expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
      } finally {
        reads?.mockRestore();
      }
      if (action !== "edit") await screen.findByText("Replacement result.");
      exitPage(page);
      const fresh = visit();
      render(<Page client={fresh.client} />);
      const field = await screen.findByLabelText<HTMLTextAreaElement>(label);
      expect(field.value).toBe(scenario.replacement);
      const saved = readProductDraft(key);
      expect(saved?.values).toMatchObject({ [scenario.primaryField]: scenario.replacement });
      if (action === "edit") {
        expect(saved?.run).toBeUndefined();
        expectNoRunRequests(fresh.calls);
      } else {
        await screen.findByText("Replacement result.");
        expect(saved?.run).toMatchObject({ scenarioSessionId: nextIds.scenario_session_id, input: saved?.values });
        expectOnlyReplacement(fresh.calls, access === "paid" && !!scenario.radio);
      }
    });
  });

  it.each(accessModes.flatMap(access =>
    [false, true].flatMap(edit => [false, true].map(blocked => ({ access, edit, blocked }))),
  ))("DEV-982 Back after a newer run ($access, edit=$edit, draft read blocked=$blocked)", async ({
    access, edit, blocked,
  }) => {
    const { visit, key, first, original, label, originalInput, other } = await returnAfterReplacement(access);

    // Only the editable draft is unreadable. Reads recover before the response to C.
    const typed = "Edited after returning to the first form.";
    const reads = blocked ? blockDraftReads(key) : undefined;
    let startedAtMs: number;
    try {
      if (edit) fireEvent.change(screen.getByLabelText(label), { target: { value: typed } });
      startedAtMs = submitAt(scenario.rewrite);
      if (reads) expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
    } finally {
      reads?.mockRestore();
    }
    await screen.findByText("Third result.");
    expect(first.calls.filter(call => call.key === r.START)).toHaveLength(2);
    expect(other.calls.filter(call => call.key === r.START)).toHaveLength(1);
    exitPage(original);

    const fresh = visit(false, false, withThirdRun);
    render(<Page client={fresh.client} />);
    const field = await screen.findByLabelText<HTMLTextAreaElement>(label);
    await screen.findByText("Third result.");
    const saved = readProductDraft(key);
    expect(saved?.run).toEqual({
      scenarioSessionId: third.scenario_session_id,
      input: edit ? { ...originalInput, [scenario.primaryField]: typed } : originalInput,
      startedAtMs,
    });
    expect(field.value).toBe(edit ? typed : scenario.replacement);
    expect(fresh.calls.map(call => call.key)).toContain(thirdResult);
    expect(screen.queryByText("Replacement result.")).toBeNull();
    expect(fresh.calls.some(call => call.key === nextSession || call.key === nextResult || call.key === r.START)).toBe(false);
  });

  async function submitSecondRun() {
    for (const [field, value] of scenario.fields) {
      fireEvent.change(screen.getByLabelText(field), { target: { value } });
    }
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("Replacement result.");
  }

  it.each(accessModes)("keeps the last %s edit across two resets with an unverified empty draft", async access => {
    const { visit, key, original, label } = await firstResult(access);
    const reads = blockDraftReads(key);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);

    // The first reset landed. The second one cannot even write its empty record.
    const writes = blockDraftWrites(key, "all");
    const removal = blockDraftRemoval(key);
    try {
      await submitSecondRun();
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      expect(writes).toHaveBeenCalledWith(key, expect.any(String));
      expect(removal).toHaveBeenCalledWith(key);
    } finally {
      reads.mockRestore();
      writes.mockRestore();
      removal.mockRestore();
    }
    const empty = JSON.parse(sessionStorage.getItem(key)!) as { task: unknown };
    expect(empty.task).toBeTypeOf("string");
    expect(empty).toEqual({ v: 1, task: empty.task });
    exitPage(original);

    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectCleanForm(scenario.replacement);
    expect(readProductDraft(key)).toEqual({ values: scenario.expectedValues(scenario.replacement) });
    expectNoRunRequests(fresh.calls);
  });

  it.each(accessModes)("replaces a %s run first persisted by an unverified edit", async access => {
    const { visit, key, original, label } = await firstResult(access, withThirdRun);
    const reads = blockDraftReads(key);
    const writes = blockDraftWrites(key, "all");
    const removal = blockDraftRemoval(key);
    try {
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      await submitSecondRun();
    } finally {
      reads.mockRestore();
      writes.mockRestore();
      removal.mockRestore();
    }
    expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");

    // B lands with the edit. Only C's response can verify the new predecessor.
    const verify = blockDraftReads(key, Infinity, raw => raw?.includes('"session_2"') === true);
    let startedAtMs: number;
    try {
      fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      expect(verify.mock.results.some(result => result.type === "throw")).toBe(true);
      startedAtMs = submitAt(scenario.rewrite);
    } finally {
      verify.mockRestore();
    }
    await screen.findByText("Third result.");
    exitPage(original);

    const fresh = visit(false, false, withThirdRun);
    render(<Page client={fresh.client} />);
    await screen.findByText("Third result.");
    const saved = readProductDraft(key);
    expect(saved?.values).toMatchObject({ [scenario.primaryField]: scenario.replacement });
    expect(saved?.run).toEqual({ scenarioSessionId: third.scenario_session_id, input: saved?.values, startedAtMs });
    expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(scenario.replacement);
    expect(fresh.calls.map(call => call.key)).toContain(thirdResult);
    expect(fresh.calls.some(call => call.key === nextSession || call.key === nextResult || call.key === r.START)).toBe(false);
  });

  it("rechecks a deferred paid binding after another document dismissed the operation", async () => {
    const { visit, key, original, label } = await firstResult("paid");
    const before = readProductDraft(key);
    const writes = blockDraftWrites(key, "all");
    const removal = blockDraftRemoval(key);
    try {
      fireEvent.click(screen.getByRole("button", { name: scenario.rewrite }));
      await screen.findByText("Replacement result.");
      expect(paidRecoveryKind()).toBe("accepted");
      expect(writes).toHaveBeenCalledWith(key, expect.any(String));
      const back = openOtherDocument(original, visit().client);
      await screen.findByText("Replacement result.");
      fireEvent.click(screen.getByRole("button", { name: "New task" }));
      expect(sessionStorage.getItem(paidKey)).toBeNull();
      expect(removal).toHaveBeenCalledWith(key);
      back();
    } finally {
      removal.mockRestore();
      writes.mockRestore();
    }
    exitPage(original);
    expect(readProductDraft(key)).toEqual(before);
    expect(sessionStorage.getItem(paidKey)).toBeNull();
    const fresh = visit();
    render(<Page client={fresh.client} />);
    await screen.findByLabelText(label);
    await act(async () => {});
    expectNoRunRequests(fresh.calls);
  });

  describe("DEV-982 combinations", () => {
    const edits = ["exit", "erase", "submit", ...(scenario.radio ? ["switch"] : [])];
    it.each(accessModes.flatMap(access => edits.flatMap(action =>
      [false, true].map(blockReset => ({ access, action, blockReset })),
    )))("E • $access • $action • blocked reset $blockReset", async ({ access, action, blockReset }) => {
      const { visit, key, original, label, first } = await firstResult(access);
      const remove = blockDraftRemoval(key);
      const writes = blockReset ? blockDraftWrites(key, "all") : undefined;
      try {
        fireEvent.click(screen.getByRole("button", { name: "New task" }));
        expect(remove).toHaveBeenCalledWith(key);
        if (writes) expect(writes).toHaveBeenCalledWith(key, expect.any(String));
        // Let the first verified opportunity to store every field be the primary edit below.
        if (action === "submit") {
          for (const [field, value] of scenario.fields.slice(1)) {
            fireEvent.change(screen.getByLabelText(field), { target: { value } });
          }
        }
      } finally {
        remove.mockRestore();
        writes?.mockRestore();
      }

      const prefix = scenario.replacement.slice(0, 3);
      const finalText = action === "erase" ? "" : scenario.replacement;
      const reads = blockDraftReads(key, Infinity, raw => raw?.includes(JSON.stringify(prefix)) === true);
      try {
        fireEvent.change(screen.getByLabelText(label), { target: { value: prefix } });
        fireEvent.change(screen.getByLabelText(label), { target: { value: finalText } });
        expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(finalText);
        expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
      } finally {
        reads.mockRestore();
      }

      let startedAtMs: number | undefined;
      if (action === "submit") {
        startedAtMs = submitAt(scenario.submit);
        await screen.findByText("Replacement result.");
        expect(first.calls.filter(call => call.key === r.START)).toHaveLength(2);
      } else if (action === "switch" && scenario.radio) {
        const other = mode === "update" ? "Reply Draft" : "Update";
        fireEvent.click(screen.getByRole("radio", { name: other }));
        await screen.findByLabelText(other === "Update" ? "Progress notes" : "Client message");
        fireEvent.click(screen.getByRole("radio", { name: scenario.radio }));
        await screen.findByLabelText(label);
        expect(screen.getByLabelText<HTMLTextAreaElement>(label).value).toBe(finalText);
      }
      exitPage(original);
      const fresh = visit();
      render(<Page client={fresh.client} />);
      const field = await screen.findByLabelText<HTMLTextAreaElement>(label);
      if (action === "submit") {
        await screen.findByText("Replacement result.");
        expectOnlyReplacement(fresh.calls, access === "paid" && Boolean(scenario.radio));
        const saved = readProductDraft(key);
        expect(saved?.run?.startedAtMs).toBe(startedAtMs);
        expect(saved?.run?.input).toMatchObject({ [scenario.primaryField]: finalText });
        expect.soft(saved?.values).toEqual(saved?.run?.input);
        expect.soft(screen.queryByText("Created from previous details")).toBeNull();
      } else {
        await act(async () => {});
        expectNoRunRequests(fresh.calls);
        expect(readProductDraft(key)?.run).toBeUndefined();
      }
      expect(field.value).toBe(finalText);
    });

    it.each(accessModes.flatMap(access => ["reset", "rewrite", "rewrite and edit", "rewrite with early recovery", "failed", "expired"].flatMap(action =>
      [false, true].map(blockReset => ({ access, action, blockReset })),
    )))("R • $access • $action • blocked reset $blockReset", async ({ access, action, blockReset }) => {
      const terminal = action === "failed" || action === "expired";
      const rewriting = action.startsWith("rewrite");
      let startedAtMs: number | undefined;
      let blockReads = true;
      let blockWrites = blockReset;
      const { visit, key, original, label, first } = await firstResult(access, routes => {
        withThirdRun(routes);
        if (action === "rewrite with early recovery") {
          routes[r.START]![2] = () => {
            blockReads = false;
            blockWrites = false;
            return startResponse({ scenario_session_id: third.scenario_session_id });
          };
        }
        if (terminal) {
          routes[nextSession] = [sessionResponse({
            ...nextIds, scenario_id: ids.scenarioId, status: action, result_artifact_id: null,
          })];
        }
      });
      const set = Storage.prototype.setItem;
      const remove = blockDraftRemoval(key);
      // The write of B lands. Storage cannot verify it or service subsequent reads.
      const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, item, value) {
        if (this === sessionStorage && item === key && blockWrites && !value.includes('"session_2"')) {
          throw new DOMException("Full", "QuotaExceededError");
        }
        set.call(this, item, value);
      });
      const reads = blockDraftReads(key, Infinity, raw => blockReads && raw?.includes('"session_2"') === true);
      try {
        fireEvent.click(screen.getByRole("button", { name: "New task" }));
        expect(remove).toHaveBeenCalledWith(key);
        for (const [field, value] of scenario.fields) {
          fireEvent.change(screen.getByLabelText(field), { target: { value } });
        }
        blockWrites = true;
        fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
        if (terminal) await screen.findByRole("alert");
        else await screen.findByText("Replacement result.");
        expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
        if (action === "reset") fireEvent.click(screen.getByRole("button", { name: "New task" }));
        if (rewriting) {
          startedAtMs = submitAt(scenario.rewrite);
          await screen.findByText("Third result.");
          expect(first.calls.filter(call => call.key === r.START)).toHaveLength(3);
        }
      } finally {
        reads.mockRestore();
        write.mockRestore();
        remove.mockRestore();
      }

      if (!rewriting || action === "rewrite and edit") {
        fireEvent.change(screen.getByLabelText(label), { target: { value: scenario.replacement } });
      }
      exitPage(original);
      const fresh = visit(false, false, withThirdRun);
      render(<Page client={fresh.client} />);
      const field = await screen.findByLabelText<HTMLTextAreaElement>(label);
      await act(async () => {});
      const saved = readProductDraft(key);
      if (rewriting) {
        expect(saved?.run?.scenarioSessionId).toBe(third.scenario_session_id);
        expect(saved?.run?.startedAtMs).toBe(startedAtMs);
        expect(saved?.run?.input).toMatchObject({ [scenario.primaryField]: scenario.fields[0]![1] });
        expect.soft(fresh.calls.map(call => call.key)).toContain(thirdResult);
        expect.soft(screen.queryByText("Replacement result.")).toBeNull();
        expect(fresh.calls.some(call => call.key === nextSession || call.key === nextResult || call.key === r.START)).toBe(false);
        expect(screen.getByText("Third result.")).toBeTruthy();
        expect(field.value).toBe(action === "rewrite and edit" ? scenario.replacement : scenario.fields[0]![1]);
      } else {
        expect(field.value).toBe(scenario.replacement);
        expect.soft(saved?.run).toBeUndefined();
        expectNoRunRequests(fresh.calls);
        expect(screen.queryByRole("alert")).toBeNull();
      }
    });

    if (scenario.radio) {
      const currentMode = scenario.radio;
      const siblings = cases.filter(row => row.productId === productId && row.mode !== mode);
      it.each(siblings.flatMap(other => [0, 4].map(failures => ({ other, failures }))))(
        "M • return from $other.mode • sibling read failures $failures", async ({ other, failures }) => {
          const sibling = { productId, scenarioId: productId + "." + other.mode + "_v1" };
          const routes: RouteQueues = queues();
          const config = { ...ids, scenarioIds: cases.filter(row => row.productId === productId)
            .map(row => productId + "." + row.mode + "_v1") };
          routes[r.RUNTIME_CONFIG]!.push(...Array.from({ length: 3 }, () => runtimeConfigResponse(config)));
          routes[r.SESSION]!.push(sessionResponse({ scenario_id: ids.scenarioId }));
          routes[r.RESULT]!.push(resultResponse(ids, { output: { text: "New own result." } }));
          routes[routesFor(sibling).START] = [startResponse({ scenario_session_id: "session_2" })];
          routes[nextSession] = [sessionResponse({ ...nextIds, scenario_id: sibling.scenarioId })];
          routes[nextResult] = [resultResponse(sibling, { ...nextIds, output: { text: "Sibling result." } })];

          const { original, label } = await fillForm(makeClient(routes).client);
          fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
          await screen.findByText("New own result.");
          fireEvent.click(screen.getByRole("radio", { name: other.radio }));
          for (const [field, value] of other.fields) {
            fireEvent.change(await screen.findByLabelText(field), { target: { value } });
          }
          fireEvent.click(screen.getByRole("button", { name: other.submit }));
          await screen.findByText("Sibling result.");
          fireEvent.click(screen.getByRole("radio", { name: currentMode }));
          await screen.findByText("New own result.");
          exitPage(original);

          const otherKey = productDraftKey(productId, other.mode);
          const previous = sessionStorage.getItem(otherKey);
          expect(readProductDraft(otherKey)?.run?.scenarioSessionId).toBe("session_2");
          const reads = blockDraftReads(otherKey, failures);
          const fresh = makeClient(queues());
          try {
            render(<Page client={fresh.client} />);
            const field = await screen.findByLabelText<HTMLTextAreaElement>(label);
            await act(async () => {});
            expect(field.value).toBe(scenario.fields[0]![1]);
            expect(reads).not.toHaveBeenCalledWith(otherKey);
            expect(fresh.calls.map(call => call.key).filter(item =>
              item.startsWith("GET /v1/scenario-sessions/") || item.startsWith("GET /v1/results/") || item.endsWith("/start"),
            )).toEqual([r.SESSION, r.RESULT]);
            expect(screen.getByText("New own result.")).toBeTruthy();
          } finally {
            reads.mockRestore();
          }
          expect(sessionStorage.getItem(otherKey)).toBe(previous);
        },
      );
    }
  });
});
