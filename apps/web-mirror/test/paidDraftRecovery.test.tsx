import { StrictMode } from "react";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { persistPaidStartRecovery, readPaidStartRecovery } from "@anytoolai/ce-kit";
import { createPlatformApiClient } from "../src/lib/apiClient";
import { getPaidPersistence, installPortalSession, requirePortalAuthorization } from "../src/lib/portalSession";
import { ProductRunPage } from "../src/products/runtime/ProductRunPage";
import { MultiModeProduct } from "../src/products/shared/MultiModeProduct";
import { productDraftKey, readProductDraft, readProductDraftScenario, saveDraftRun, saveDraftValues, saveProductDraftScenario } from "../src/products/runtime/draftStorage";
import { testProductDefinition, TEST_PRODUCT_IDS, TEST_PRODUCT_MESSAGES_EN } from "./fixtures/testProductDefinition";
import { errorResponse, resultResponse, runtimeConfigResponse, sessionResponse, startResponse } from "./fixtures/platformResponses";
import { blockDraftReads, blockDraftRemoval, blockDraftWrites } from "./support/draftRecovery";
import { englishForAllLocales, makeRender } from "./support/renderWithI18n";

const render = makeRender(englishForAllLocales({ ...TEST_PRODUCT_MESSAGES_EN, other: TEST_PRODUCT_MESSAGES_EN.run }));
const owner = { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" };
const otherOwner = { ...owner, userId: "22222222-2222-2222-2222-222222222222" };
const definition = {
  ...testProductDefinition,
  draft: { parseValues: (raw: unknown) => typeof raw === "object" && raw !== null && "text" in raw && typeof raw.text === "string"
    ? { text: raw.text } : null },
};
const fetcher = vi.fn<typeof fetch>();
const paths: string[] = [];
const starts: RequestInit[] = [];

function authorize(nextOwner = owner) {
  installPortalSession({ consumerId: "platform-kernel", consumerPolicyRevision: 1, owner: nextOwner,
    accessToken: "t".repeat(43), expiresAt: "2099-01-01T00:00:00Z" });
}
function open() {
  return render(<StrictMode><ProductRunPage client={createPlatformApiClient()} definition={definition} /></StrictMode>);
}
function textField() { return screen.getByLabelText<HTMLTextAreaElement>("Text"); }

beforeEach(() => {
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/products/test_product");
  requirePortalAuthorization(true);
  authorize();
  paths.length = 0;
  starts.length = 0;
  fetcher.mockReset().mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    paths.push(path);
    if (path.endsWith("runtime-config")) {
      const config = await runtimeConfigResponse(TEST_PRODUCT_IDS).json() as { scenarios: Record<string, unknown>[]; scenario_ids: string[] };
      config.scenarios.push({ ...config.scenarios[0], scenario_id: "test_product.other_v1" });
      config.scenario_ids.push("test_product.other_v1");
      return Response.json(config);
    }
    if (path.endsWith("/start")) { starts.push(init!); return startResponse(); }
    if (path.startsWith("/v1/scenario-sessions/")) return sessionResponse({ scenario_id: TEST_PRODUCT_IDS.scenarioId });
    if (path.startsWith("/v1/results/")) return resultResponse(TEST_PRODUCT_IDS);
    throw new Error("Unexpected guest/quota request: " + path);
  });
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("does not restore a guest draft in a Portal-owned form", async () => {
  saveDraftValues(productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope), { text: "Guest private text" });
  open();
  await screen.findByLabelText("Text");
  expect(textField().value).toBe("");
});

it.each(["reauthorize", "change-owner", "logout"] as const)("restores only the current owner's form after %s", async (change) => {
  const page = open();
  await screen.findByLabelText("Text");
  fireEvent.change(textField(), { target: { value: "Owner A private draft" } });
  page.unmount();
  requirePortalAuthorization(change === "logout");
  authorize(change === "change-owner" ? otherOwner : owner);
  open();
  await screen.findByLabelText("Text");
  expect(textField().value).toBe(change === "reauthorize" ? "Owner A private draft" : "");
  expect(starts).toHaveLength(0);
});

it.each((["pending", "accepted"] as const).flatMap((kind) => (["guest", "paid"] as const).map((scope) => ({ kind, scope }))))(
  "restores paid $kind without polling a $scope draft's saved run", async ({ kind, scope }) => {
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, scope === "paid" ? owner : undefined);
  saveDraftValues(key, { text: "Old guest draft" });
  saveDraftRun(key, { scenarioSessionId: "stale_session", input: { text: "Old guest input" } });
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  persistPaidStartRecovery(persistence, kind === "pending"
    ? { version: 1, kind, owner, ...TEST_PRODUCT_IDS, idempotencyKey: "original_key",
      request: { ...TEST_PRODUCT_IDS, frontendId: "web_mirror", input: { text: "Frozen paid input" } } }
    : { version: 1, kind, owner, ...TEST_PRODUCT_IDS, scenarioSessionId: "session_1" });
  open();
  await screen.findByText("Generated result text.");
  expect(paths).not.toContain("/v1/scenario-sessions/stale_session");
  expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
  if (kind === "pending") {
    expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("original_key");
    expect(starts[0].body).toContain("Frozen paid input");
  }
  expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
});

it.each([
  { replay: true, unreadable: false }, { replay: true, unreadable: true }, { replay: false, unreadable: false },
])("preserves independently edited fields on paid acceptance (replay=$replay, unreadable=$unreadable)", async ({ replay, unreadable }) => {
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner);
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const frozen = { text: "Frozen input" };
  const edited = { text: "  Later editable fields  " };
  saveDraftValues(key, frozen);
  if (replay) persistPaidStartRecovery(persistence, {
    version: 1, kind: "pending", owner, ...TEST_PRODUCT_IDS, idempotencyKey: "original_key",
    request: { ...TEST_PRODUCT_IDS, frontendId: "web_mirror", input: frozen },
  });
  const respond = fetcher.getMockImplementation()!;
  let reads: ReturnType<typeof blockDraftReads> | undefined;
  fetcher.mockImplementation(async (url, init) => {
    const response = await respond(url, init);
    if (new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname.endsWith("/start")) {
      saveDraftValues(key, edited);
      if (unreadable) reads = blockDraftReads(key);
    }
    return response;
  });
  try {
    open();
    if (!replay) {
      await screen.findByLabelText("Text");
      fireEvent.click(screen.getByRole("button", { name: "Run" }));
    }
    await screen.findByText("Generated result text.");
    expect(starts).toHaveLength(1);
    expect(starts[0].body).toContain(frozen.text);
    if (replay) expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("original_key");
    if (unreadable) expect(reads).toHaveBeenCalledWith(key);
  } finally {
    reads?.mockRestore();
  }
  expect(readProductDraft(key)?.values).toEqual(edited);
  if (!unreadable) expect(readProductDraft(key)?.run?.input).toEqual(frozen);
  expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
});

it("saves deferred paid fields when the start responds and its accepted binding is still unverified", async () => {
  const { productId } = TEST_PRODUCT_IDS;
  const key = productDraftKey(productId, definition.messageScope, owner);
  const recoveryKey = `anytoolai.paid_start.v1.${productId}`;
  const values = { text: "  Live paid fields  " };
  const respond = fetcher.getMockImplementation()!;
  const writes = blockDraftWrites(key, "all");
  let reads: ReturnType<typeof blockDraftReads> | undefined;
  fetcher.mockImplementation(async (url, init) => {
    const response = await respond(url, init);
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/start")) {
      writes.mockRestore();
      reads = blockDraftReads(recoveryKey);
    }
    return response;
  });
  try {
    open();
    fireEvent.change(await screen.findByLabelText("Text"), { target: { value: values.text } });
    expect(writes).toHaveBeenCalledWith(key, expect.any(String));
    expect(readProductDraft(key)).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    await screen.findByText("Generated result text.");
    expect(reads).toHaveBeenCalledWith(recoveryKey);
    expect(readProductDraft(key)).toEqual({ values });
    expect(starts).toHaveLength(1);
  } finally {
    reads?.mockRestore();
    writes.mockRestore();
  }
  expect(readPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, productId)).toMatchObject({ kind: "pending" });
});

it.each(["before", "after"] as const)("keeps the replayed paid session when the first document receives a 429 %s replay acceptance", async (order) => {
  const { productId } = TEST_PRODUCT_IDS;
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const respond = fetcher.getMockImplementation()!;
  const release: Array<(response: Response) => void> = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/start") && starts.length < 2) {
      starts.push(init!);
      return new Promise<Response>(resolve => release.push(resolve));
    }
    return respond(url, init);
  });
  const first = open();
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Original paid input" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await waitFor(() => expect(starts).toHaveLength(1));
  fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
  first.container.remove();
  const second = open();
  await waitFor(() => expect(starts).toHaveLength(2));
  const key = new Headers(starts[0]!.headers).get("Idempotency-Key");
  expect(key).toBeTruthy();
  expect(new Headers(starts[1]!.headers).get("Idempotency-Key")).toBe(key);
  expect(starts[1]!.body).toEqual(starts[0]!.body);

  async function rejectFirst() {
    second.container.remove();
    document.body.append(first.container);
    fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
    await act(async () => { release[0]!(errorResponse(429, "quota_capacity_reserved")); });
    expect(await within(first.container).findByText("Capacity is temporarily in use. Please try again shortly.")).toBeTruthy();
    expect(within(first.container).getByLabelText<HTMLTextAreaElement>("Text").disabled).toBe(true);
  }
  if (order === "before") await rejectFirst();
  const afterEarlyRejection = order === "before" ? readPaidStartRecovery(persistence, productId) : undefined;
  await act(async () => { release[1]!(startResponse()); });
  await within(second.container).findByText("Generated result text.");
  if (order === "after") await rejectFirst();
  if (order === "before") expect(afterEarlyRejection).toMatchObject({ kind: "pending", idempotencyKey: key });
  expect(readPaidStartRecovery(persistence, productId)).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
  expect(starts).toHaveLength(2);

  first.unmount();
  second.unmount();
  paths.length = 0;
  open();
  await screen.findByText("Generated result text.");
  expect(paths).toContain("/v1/scenario-sessions/session_1");
  expect(starts).toHaveLength(2);
});

it("keeps New task after a second document replays and dismisses a pending paid start", async () => {
  const { productId } = TEST_PRODUCT_IDS;
  const key = productDraftKey(productId, definition.messageScope, owner);
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const respond = fetcher.getMockImplementation()!;
  const first = open();
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "First task" } });
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  fetcher.mockImplementation(async (url, init) => {
    const response = await respond(url, init);
    return starts.length === 1 && init === starts[0] ? pending : response;
  });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await waitFor(() => expect(starts).toHaveLength(1));
  fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
  first.container.remove();

  const second = open();
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(2);
  expect(new Headers(starts[1].headers).get("Idempotency-Key")).toBe(new Headers(starts[0].headers).get("Idempotency-Key"));
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  fireEvent.change(textField(), { target: { value: "Replacement" } });
  expect(readPaidStartRecovery(persistence, productId)).toBeNull();
  second.unmount();
  document.body.append(first.container);
  fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  release(startResponse());
  await screen.findByText("Generated result text.");
  first.unmount();

  paths.length = 0;
  open();
  await screen.findByLabelText("Text");
  expect(readPaidStartRecovery(persistence, productId)).toBeNull();
  expect(readProductDraft(key)).toEqual({ values: { text: "Replacement" } });
  expect(textField().value).toBe("Replacement");
  expect(paths.filter(path => !path.endsWith("runtime-config"))).toEqual([]);
});

it("keeps the paid draft and selected mode isolated even when another owner's entries remain", () => {
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, otherOwner);
  saveDraftValues(key, { text: "Other owner private text" });
  saveProductDraftScenario(TEST_PRODUCT_IDS.productId, "other_scenario", otherOwner);
  expect(readProductDraft(productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner))).toBeUndefined();
  expect(readProductDraftScenario(TEST_PRODUCT_IDS.productId, owner)).toBeUndefined();
  expect(readProductDraft(productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope))).toBeUndefined();
});

it.each(["reauthorize", "change-owner", "logout"] as const)("restores only the current owner's selected mode after %s", async (change) => {
  const modes = [
    { id: "first", label: "First", definition },
    { id: "second", label: "Second", definition: { ...definition, scenarioId: "test_product.other_v1", messageScope: "other" } },
  ] as const;
  function openModes() {
    return render(<StrictMode><MultiModeProduct client={createPlatformApiClient()} modes={modes} legend="Mode" name="mode" /></StrictMode>);
  }
  const page = openModes();
  fireEvent.click(await screen.findByRole("radio", { name: "Second" }));
  page.unmount();
  requirePortalAuthorization(change === "logout");
  authorize(change === "change-owner" ? otherOwner : owner);
  openModes();
  const selected = await screen.findByRole<HTMLInputElement>("radio", { name: change === "reauthorize" ? "Second" : "First" });
  expect(selected.checked).toBe(true);
  expect(starts).toHaveLength(0);
});

it("clears a paid form and accepted recovery on New task without affecting guest drafts", async () => {
  const guestKey = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope);
  saveDraftValues(guestKey, { text: "Guest draft survives" });
  const page = open();
  await screen.findByLabelText("Text");
  fireEvent.change(textField(), { target: { value: "New paid task" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  page.unmount();
  paths.length = 0;
  open();
  await screen.findByLabelText("Text");
  expect(textField().value).toBe("");
  expect(paths.some((path) => path.startsWith("/v1/scenario-sessions/"))).toBe(false);
  expect(window.sessionStorage.getItem(guestKey)).toContain("Guest draft survives");
});

it("keeps a later paid binding and its execution recovery when editing an older page", async () => {
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner);
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  open();
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Original paid task" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");

  const run = { scenarioSessionId: "session_2", input: { text: "Later paid task" }, startedAtMs: Date.now() };
  const accepted = { version: 1, kind: "accepted", owner, ...TEST_PRODUCT_IDS, scenarioSessionId: run.scenarioSessionId } as const;
  persistPaidStartRecovery(persistence, accepted);
  saveDraftRun(key, run);
  const values = { text: "Edited on the earlier page" };
  fireEvent.change(textField(), { target: { value: values.text } });
  expect(readProductDraft(key)).toEqual({ values, run });
  expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)).toEqual(accepted);
  expect(starts).toHaveLength(1);
  expect(paths).not.toContain("/v1/scenario-sessions/session_2");
});

it.each(["same", "owner", "scenario", "session", "pending"])("rechecks a restored paid result before deferred dismissal (%s)", async change => {
  const { productId } = TEST_PRODUCT_IDS;
  const key = `anytoolai.paid_start.v1.${productId}`;
  const accepted = { version: 1, kind: "accepted", owner, ...TEST_PRODUCT_IDS, scenarioSessionId: "session_1" } as const;
  persistPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, accepted);
  const page = open();
  await screen.findByText("Generated result text.");
  const removal = blockDraftRemoval(key);
  try {
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(removal).toHaveBeenCalledWith(key);
  } finally {
    removal.mockRestore();
  }
  const replacement = change === "pending"
    ? { version: 1, kind: "pending", owner, ...TEST_PRODUCT_IDS, idempotencyKey: "later_key",
      request: { ...TEST_PRODUCT_IDS, frontendId: "web_mirror", input: { text: "Later request" } } }
    : { ...accepted, owner: change === "owner" ? otherOwner : owner,
      scenarioId: change === "scenario" ? "test_product.other_v1" : accepted.scenarioId,
      scenarioSessionId: change === "session" ? "session_2" : accepted.scenarioSessionId };
  sessionStorage.setItem(key, JSON.stringify(replacement));
  fireEvent.change(textField(), { target: { value: "Replacement" } });
  page.unmount();
  expect(sessionStorage.getItem(key)).toBe(change === "same" ? null : JSON.stringify(replacement));
  expect(starts).toHaveLength(0);
});

it.each([
  { firstSave: "edit", unreadable: false }, { firstSave: "submit", unreadable: false },
  { firstSave: "edit", unreadable: true }, { firstSave: "submit", unreadable: true },
])("drops a stale paid run on $firstSave after New task (unreadable=$unreadable)", async ({ firstSave, unreadable }) => {
  const { productId } = TEST_PRODUCT_IDS;
  const key = productDraftKey(productId, definition.messageScope, owner);
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const isolated = [undefined, otherOwner].map(scope => productDraftKey(productId, definition.messageScope, scope));
  for (const otherKey of isolated) saveDraftValues(otherKey, { text: "Unrelated draft" });
  const page = open();
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Original paid task" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");
  if (unreadable) {
    fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
    saveDraftRun(key, { scenarioSessionId: "other_document", input: { text: "Later paid task" } });
    fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  }
  const saved = readProductDraft(key);
  const reads = unreadable ? blockDraftReads(key) : undefined;
  const removal = blockDraftRemoval(key, `anytoolai.paid_start.v1.${productId}`);
  const resetWrites = blockDraftWrites(key, "all");
  try {
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(removal.mock.calls.filter(([item]) => item === key)).toHaveLength(1);
    expect(resetWrites).toHaveBeenCalledWith(key, expect.any(String));
    expect(textField().value).toBe("");
    if (reads) expect(reads).toHaveBeenCalledWith(key);
  } finally {
    resetWrites.mockRestore();
    reads?.mockRestore();
    removal.mockRestore();
  }
  expect(readProductDraft(key)).toEqual(saved);
  const values = { text: "  Replacement paid task  " };
  const writes = firstSave === "submit" ? blockDraftWrites(key, "all") : undefined;
  try {
    fireEvent.change(textField(), { target: { value: values.text } });
    expect(textField().value).toBe(values.text);
    expect(readProductDraft(key)).toEqual(writes ? saved : { values });
  } finally {
    writes?.mockRestore();
  }

  if (firstSave === "edit") {
    page.unmount();
    paths.length = 0;
    open();
    await screen.findByLabelText("Text");
    expect(textField().value).toBe(values.text);
    expect(paths.filter(path => !path.endsWith("runtime-config"))).toEqual([]);
    expect(starts).toHaveLength(1);
  }

  const next = { scenario_session_id: "session_2", result_artifact_id: "result_2" };
  let accept!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { accept = resolve; });
  const respond = fetcher.getMockImplementation()!;
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/start")) { starts.push(init!); return pending; }
    if (path === "/v1/scenario-sessions/session_2") return sessionResponse({ ...next, scenario_id: TEST_PRODUCT_IDS.scenarioId });
    if (path === "/v1/results/result_2") return resultResponse(TEST_PRODUCT_IDS, { ...next, output: { text: "Replacement result." } });
    return respond(url, init);
  });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  try {
    await waitFor(() => expect(starts).toHaveLength(2));
    expect(readProductDraft(key)).toEqual({ values });
    const idempotencyKey = new Headers(starts[1].headers).get("Idempotency-Key");
    expect(idempotencyKey).not.toBe(new Headers(starts[0].headers).get("Idempotency-Key"));
    expect(readPaidStartRecovery(persistence, productId)).toMatchObject({
      kind: "pending", owner, idempotencyKey, request: { input: values },
    });
  } finally {
    accept(startResponse({ scenario_session_id: next.scenario_session_id }));
  }
  await screen.findByText("Replacement result.");
  expect(readProductDraft(key)).toMatchObject({ values, run: { scenarioSessionId: "session_2", input: values } });
  expect(readPaidStartRecovery(persistence, productId)).toMatchObject({ kind: "accepted", owner, scenarioSessionId: "session_2" });
  for (const otherKey of isolated) expect(readProductDraft(otherKey)).toEqual({ values: { text: "Unrelated draft" } });
});

it("restores own form after completed paid run and reload", async () => {
  const page = open();
  await screen.findByLabelText("Text");
  fireEvent.change(textField(), { target: { value: "Original paid task" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  page.unmount();
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner);
  expect(readProductDraft(key)?.values).toEqual({ text: "Original paid task" });
  open();
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(1);
  expect(textField().value).toBe("Original paid task");
});

it("preserves elapsed time across own paid start, acceptance and reload", async () => {
  const now = Date.now();
  const clock = vi.spyOn(Date, "now").mockReturnValue(now);
  const respond = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.startsWith("/v1/scenario-sessions/")) {
      return Promise.resolve(sessionResponse({ scenario_id: TEST_PRODUCT_IDS.scenarioId, status: "running", result_artifact_id: null }));
    }
    return respond(url, init);
  });
  try {
    const page = open();
    await screen.findByLabelText("Text");
    fireEvent.change(textField(), { target: { value: "Original paid task" } });
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    const persistence = getPaidPersistence(createPlatformApiClient())!;
    await waitFor(() => expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)?.kind).toBe("accepted"));
    const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner);
    expect(readProductDraft(key)?.run?.startedAtMs).toBe(now);
    page.unmount();
    clock.mockReturnValue(now + 65_000);
    open();
    await screen.findByText("Elapsed: 1:05");
    expect(screen.getByTestId("run-progress").getAttribute("data-stage")).toBe("long");
    expect(textField().value).toBe("Original paid task");
    expect(starts).toHaveLength(1);
  } finally { clock.mockRestore(); }
});

it.each(["missing-time", "other-session", "other-owner"])("times an attachment locally with %s draft", async (change) => {
  const now = Date.now();
  const clock = vi.spyOn(Date, "now").mockReturnValue(now);
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, change === "other-owner" ? otherOwner : owner);
  saveDraftValues(key, { text: "Saved input" });
  saveDraftRun(key, { scenarioSessionId: change === "other-session" ? "different_session" : "session_1", input: { text: "Saved input" },
    ...(change === "missing-time" ? {} : { startedAtMs: now - 65_000 }) });
  persistPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, { version: 1, kind: "accepted", owner, ...TEST_PRODUCT_IDS, scenarioSessionId: "session_1" });
  const respond = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    return path.startsWith("/v1/scenario-sessions/")
      ? Promise.resolve(sessionResponse({ scenario_id: TEST_PRODUCT_IDS.scenarioId, status: "running", result_artifact_id: null })) : respond(url, init);
  });
  try {
    open();
    await screen.findByText("Elapsed: 0:00");
    expect(screen.queryByText("Elapsed: 1:05")).toBeNull();
    expect(starts).toHaveLength(0);
  } finally { clock.mockRestore(); }
});

it("preserves a later selected mode after completed paid run", async () => {
  const modes = [
    { id: "first", label: "First", definition },
    { id: "second", label: "Second", definition: { ...definition, scenarioId: "test_product.other_v1", messageScope: "other" } },
  ] as const;
  function openModes() {
    return render(<StrictMode><MultiModeProduct client={createPlatformApiClient()} modes={modes} legend="Mode" name="mode" /></StrictMode>);
  }
  const page = openModes();
  await screen.findByLabelText("Text");
  fireEvent.change(textField(), { target: { value: "Mode A task" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  fireEvent.click(screen.getByRole("radio", { name: "Second" }));
  expect(readProductDraftScenario(TEST_PRODUCT_IDS.productId, owner)).toBe("test_product.other_v1");
  page.unmount();
  openModes();
  await screen.findByLabelText("Text");
  expect(starts).toHaveLength(1);
  expect(screen.getByRole<HTMLInputElement>("radio", { name: "Second" }).checked).toBe(true);
});

it.each([false, true])("offers manual restoration only for unbound drafts (foreign binding: %s)", async (foreignBinding) => {
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner);
  saveDraftValues(key, { text: "Saved editable fields" });
  if (foreignBinding) saveDraftRun(key, { scenarioSessionId: "other_result", input: { text: "Other input" } });
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const accepted = { version: 1, kind: "accepted", owner, ...TEST_PRODUCT_IDS, scenarioSessionId: "session_1" } as const;
  persistPaidStartRecovery(persistence, accepted);
  open();
  await screen.findByText("Generated result text.");
  expect(textField().value).toBe("");
  const before = [...paths];
  fireEvent.click(screen.getByRole("button", { name: "Restore saved draft" }));
  expect(textField().value).toBe("Saved editable fields");
  expect(paths).toEqual(before);
  expect(starts).toHaveLength(0);
  expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)).toEqual(accepted);
  expect(readProductDraft(key)?.run?.scenarioSessionId).toBe(foreignBinding ? "other_result" : undefined);
});

it.each(["matching", "manual", "pending"] as const)("retains a paid draft shown during %s recovery within the visit", async (kind) => {
  const key = productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner);
  saveDraftValues(key, { text: "  Saved editable fields  " });
  saveDraftRun(key, { scenarioSessionId: kind === "matching" ? "session_1" : "other_result", input: { text: "Submitted input" } });
  const modes = [
    { id: "first", label: "First", definition },
    { id: "second", label: "Second", definition: { ...definition, scenarioId: "test_product.other_v1", messageScope: "other" } },
  ] as const;
  const client = createPlatformApiClient();
  if (kind === "pending") {
    persistPaidStartRecovery(getPaidPersistence(client)!, {
      version: 1, kind: "pending", owner, ...TEST_PRODUCT_IDS, idempotencyKey: "original_key",
      request: { ...TEST_PRODUCT_IDS, frontendId: "web_mirror", input: { text: "Submitted input" } },
    });
  }
  render(<MultiModeProduct client={client} modes={modes} legend="Mode" name="mode"
    attachSessionId={kind === "pending" ? undefined : "session_1"} attachFromUrl={kind !== "pending"} retainModeInputsForVisit />);
  await screen.findByText("Generated result text.");
  if (kind === "manual") {
    expect(textField().value).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Restore saved draft" }));
  }
  expect(textField().value).toBe("  Saved editable fields  ");
  const before = paths.filter((path) => path.startsWith("/v1/scenario-sessions/"));
  const getItem = Storage.prototype.getItem;
  const storage = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, item) {
    if (item === key) throw new Error("Draft storage blocked");
    return getItem.call(this, item);
  });
  try {
    fireEvent.click(screen.getByRole("radio", { name: "Second" }));
    await screen.findByLabelText("Text");
    expect(textField().value).toBe("");
    fireEvent.click(screen.getByRole("radio", { name: "First" }));
    await screen.findByLabelText("Text");
    expect(textField().value).toBe("  Saved editable fields  ");
    expect(screen.queryByText("Generated result text.")).toBeNull();
    expect(paths.filter((path) => path.startsWith("/v1/scenario-sessions/"))).toEqual(before);
    expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
  } finally {
    storage.mockRestore();
  }
});

it("restores editable values separately from original input even with unavailable config", async () => {
  const page = open();
  await screen.findByLabelText("Text");
  fireEvent.change(textField(), { target: { value: "Original input" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  fireEvent.change(textField(), { target: { value: "Next edited draft" } });
  page.unmount();
  const previous = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, init) => (typeof url === "string" ? url : url instanceof URL ? url.href : url.url).includes("runtime-config")
    ? Promise.resolve(Response.json({}, { status: 503 })) : previous(url, init));
  open();
  await screen.findByText("Generated result text.");
  expect(textField().value).toBe("Next edited draft");
  expect(textField().disabled).toBe(true);
  expect(readProductDraft(productDraftKey(TEST_PRODUCT_IDS.productId, definition.messageScope, owner))?.run?.input)
    .toEqual({ text: "Original input" });
  expect(starts).toHaveLength(1);
});

it("explicitly opening result A replaces saved mode B for the following reload", async () => {
  const modes = [
    { id: "first", label: "First", definition },
    { id: "second", label: "Second", definition: { ...definition, scenarioId: "test_product.other_v1", messageScope: "other" } },
  ] as const;
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...TEST_PRODUCT_IDS, scenarioSessionId: "session_1" });
  saveProductDraftScenario(TEST_PRODUCT_IDS.productId, "test_product.other_v1", owner);
  const page = render(<MultiModeProduct client={createPlatformApiClient()} modes={modes} legend="Mode" name="mode"
    attachSessionId="session_1" attachFromUrl />);
  await screen.findByText("Generated result text.");
  expect(readProductDraftScenario(TEST_PRODUCT_IDS.productId, owner)).toBe(TEST_PRODUCT_IDS.scenarioId);
  page.unmount();
  render(<MultiModeProduct client={createPlatformApiClient()} modes={modes} legend="Mode" name="mode" />);
  await screen.findByLabelText("Text");
  expect(screen.getByRole<HTMLInputElement>("radio", { name: "First" }).checked).toBe(true);
  expect(starts).toHaveLength(0);
});

it.each(["started", "running", "waiting_for_user"] as const)("keeps accepted %s above a saved later mode", async (status) => {
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...TEST_PRODUCT_IDS, scenarioSessionId: "session_1" });
  saveProductDraftScenario(TEST_PRODUCT_IDS.productId, "test_product.other_v1", owner);
  const previous = fetcher.getMockImplementation()!;
  fetcher.mockImplementation((url, init) => (typeof url === "string" ? url : url instanceof URL ? url.href : url.url).includes("scenario-sessions")
    ? Promise.resolve(sessionResponse({ scenario_id: TEST_PRODUCT_IDS.scenarioId, status })) : previous(url, init));
  render(<MultiModeProduct client={createPlatformApiClient()} modes={[
    { id: "first", label: "First", definition },
    { id: "second", label: "Second", definition: { ...definition, scenarioId: "test_product.other_v1", messageScope: "other" } },
  ]} legend="Mode" name="mode" />);
  await screen.findByLabelText("Text");
  await waitFor(() => expect(screen.getByRole<HTMLInputElement>("radio", { name: "First" }).checked).toBe(true));
  expect(readProductDraftScenario(TEST_PRODUCT_IDS.productId, owner)).toBe("test_product.other_v1");
  expect(starts).toHaveLength(0);
});

it.each(["edit", "pagehide", "unmount", "mode switch"])("paid rejection still blocked on mode unmount, storage recovers at second mode %s", async trigger => {
  const { productId } = TEST_PRODUCT_IDS;
  const modes = [
    { id: "first", label: "First", definition },
    { id: "second", label: "Second", definition: { ...definition, scenarioId: "test_product.other_v1", messageScope: "other" } },
  ] as const;
  const client = createPlatformApiClient();
  const saved = () => readPaidStartRecovery(getPaidPersistence(client)!, productId);
  const respond = fetcher.getMockImplementation()!;
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/start") && starts.length === 0) { starts.push(init!); return errorResponse(429, "quota_capacity_reserved"); }
    return respond(url, init);
  });
  const page = render(<MultiModeProduct client={client} modes={modes} legend="Mode" name="mode" retainModeInputsForVisit />);
  const removal = blockDraftRemoval(`anytoolai.paid_start.v1.${productId}`);
  try {
    fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Original paid input" } });
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
    expect(saved()?.kind).toBe("pending");
    if (trigger === "mode switch") removal.mockRestore();
    fireEvent.click(screen.getByRole("radio", { name: "Second" }));
    await screen.findByLabelText("Text");
    expect(textField().value).toBe("");
  } finally { removal.mockRestore(); }
  if (trigger === "edit") fireEvent.change(textField(), { target: { value: "Newer input in other mode" }});
  if (trigger === "pagehide") fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
  if (trigger === "unmount") page.unmount();
  expect(saved()).toBeNull();
  page.unmount();
  render(<MultiModeProduct client={client} modes={modes} legend="Mode" name="mode" retainModeInputsForVisit />);
  await screen.findByLabelText("Text");
  await act(async () => {});
  expect(starts).toHaveLength(1);
});
