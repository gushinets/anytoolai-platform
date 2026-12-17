import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { Suspense } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { persistPaidStartRecovery, PORTAL_SESSION_KEY, readPaidStartRecovery, writePortalSession, type PlatformApiClient } from "@anytoolai/ce-kit";
import { HOST_MESSAGES } from "../src/i18n/messages";
import { createPlatformApiClient } from "../src/lib/apiClient";
import { getPaidPersistence, getPortalIdentity, installPortalSession, requirePortalAuthorization, tabStorage } from "../src/lib/portalSession";
import { chooseAttachSession, rememberAttachSession, readAttachSessionId, useAttachSession } from "../src/products/runtime/attachSession";
import { readProductDraftScenario, saveProductDraftScenario } from "../src/products/runtime/draftStorage";
import { ProductRunPage } from "../src/products/runtime/ProductRunPage";
import { MultiModeProduct } from "../src/products/shared/MultiModeProduct";
import { ProposalAIProduct, proposalAiDefinition } from "../src/products/proposalAi/ProposalAIProduct";
import { PROPOSAL_AI_MESSAGES } from "../src/products/proposalAi/messages";
import detectFixture from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.detect_v1.json";
import scoreFixture from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.score_v1.json";
import rewriteFixture from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.rewrite_v1.json";
import { SendReadyProduct, diagnoseDefinition, rewriteDefinition } from "../src/products/sendReady/SendReadyProduct";
import { SEND_READY_MESSAGES } from "../src/products/sendReady/messages";
import { PortalIdentityBoundary } from "../src/components/PortalIdentityBoundary";
import ProductPage from "../src/app/products/[productId]/page";
import { testProductDefinition, TEST_PRODUCT_MESSAGES_EN } from "./fixtures/testProductDefinition";
import { errorResponse, resultResponse, runtimeConfigResponse, sessionResponse, startResponse } from "./fixtures/platformResponses";
import { englishForAllLocales, makeRender } from "./support/renderWithI18n";

const render = makeRender(englishForAllLocales(TEST_PRODUCT_MESSAGES_EN));
const owner = { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" };
const ids = { productId: "proposal_ai", scenarioId: "proposal_ai.generate_v1" };
const definition = { ...testProductDefinition, ...ids };
const fetched: string[] = [];
const fetcher = vi.fn<typeof fetch>();
// Keep the boundary's expiry timer within the browser's signed 32-bit timeout range.
const oneHourFromNow = () => new Date(Date.now() + 3_600_000).toISOString();
function fetchUrl(url: Parameters<typeof fetch>[0]): URL {
  return new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url);
}
beforeEach(() => {
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/products/proposal_ai");
  requirePortalAuthorization(true);
  installPortalSession({ consumerId: "platform-kernel", consumerPolicyRevision: 1, owner, accessToken: "t".repeat(43), expiresAt: oneHourFromNow() });
  fetched.length = 0;
  fetcher.mockReset();
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

function AttachedProduct({ client }: { client: PlatformApiClient }) {
  const attach = useAttachSession(ids.productId, undefined);
  return <ProductRunPage client={client} definition={definition} {...attach} />;
}

it.each(["before", "after"])("a restored result document preserves a newer pending written %s New task", async (when) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const starts: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    if (path.endsWith("runtime-config")) return runtimeConfigResponse(ids);
    if (path.endsWith("/start")) { starts.push(init!); return startResponse(); }
    if (path.startsWith("/v1/scenario-sessions/")) return sessionResponse();
    if (path.startsWith("/v1/results/")) return resultResponse(ids);
    throw new Error("unexpected request");
  });
  render(<ProductRunPage client={client} definition={definition} />);
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Old document input" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  const pending = { version: 1 as const, kind: "pending" as const, owner, ...ids, idempotencyKey: "newer_document_key",
    request: { ...ids, frontendId: "web_mirror", input: { text: "Frozen newer document input" } } };
  if (when === "before") persistPaidStartRecovery(persistence, pending);
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  if (when === "after") persistPaidStartRecovery(persistence, pending);
  const generation = getPortalIdentity().generation;
  act(() => { window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })); });
  expect(getPortalIdentity().generation).toBe(generation);
  fireEvent.change(screen.getByLabelText("Text"), { target: { value: "A fresh stale-document request" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("An unfinished operation is saved. Choose Try again to reload and continue it.");
  expect(readPaidStartRecovery(persistence, ids.productId)).toEqual(pending);
  expect(starts).toHaveLength(1);
});

it.each(["accepted", "pending"])("reload after starting from a handoff result recovers the new %s operation", async (outcome) => {
  let reloaded = false;
  let finishFirstPoll: ((response: Response) => void) | undefined;
  const starts: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return runtimeConfigResponse(ids);
    if (path.endsWith("/start")) {
      starts.push(init!);
      if (outcome === "pending" && !reloaded) throw new TypeError("lost start response");
      return startResponse({ scenario_session_id: "new_session" });
    }
    if (path.endsWith("/old_session")) return sessionResponse({ scenario_session_id: "old_session", result_artifact_id: "old_result" });
    if (path.endsWith("/old_result")) return resultResponse(ids, { scenario_session_id: "old_session", result_artifact_id: "old_result", output: { text: "Previous handoff result" } });
    if (path.endsWith("/new_session")) return reloaded
      ? sessionResponse({ scenario_session_id: "new_session", result_artifact_id: "new_result" })
      : new Promise<Response>((resolve) => { finishFirstPoll = resolve; });
    if (path.endsWith("/new_result")) return resultResponse(ids, { scenario_session_id: "new_session", result_artifact_id: "new_result", output: { text: "New paid result" } });
    throw new Error("unexpected request");
  });
  chooseAttachSession(ids.productId, "old_session", "2026-11-10T00:00:00Z");
  const client = createPlatformApiClient();
  const first = render(<AttachedProduct client={client} />);
  await screen.findByText("Previous handoff result");
  fireEvent.change(screen.getByLabelText("Text"), { target: { value: "New paid input" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  if (outcome === "accepted") {
    await waitFor(() => expect(finishFirstPoll).toBeDefined());
    expect(readPaidStartRecovery(getPaidPersistence(client)!, ids.productId)).toMatchObject({ kind: "accepted", scenarioSessionId: "new_session" });
  } else {
    await screen.findByText("Could not start Test Product. Please try again.");
    expect(readPaidStartRecovery(getPaidPersistence(client)!, ids.productId)?.kind).toBe("pending");
  }
  first.unmount();
  await act(async () => { finishFirstPoll?.(sessionResponse()); });
  reloaded = true;
  fetched.length = 0;
  render(<AttachedProduct client={createPlatformApiClient()} />);
  await screen.findByText("New paid result");
  expect(screen.queryByText("Previous handoff result")).toBeNull();
  expect(fetched.filter((path) => path.startsWith("/v1/scenario-sessions/"))).toEqual(["/v1/scenario-sessions/new_session"]);
  expect(starts).toHaveLength(outcome === "accepted" ? 1 : 3);
  expect(new Set(starts.map((start) => new Headers(start.headers).get("Idempotency-Key"))).size).toBe(1);
  expect(new Set(starts.map((start) => start.body)).size).toBe(1);
  expect(readAttachSessionId(ids.productId)).toBeUndefined();
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  expect(readPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, ids.productId)).toBeNull();
});

it("a scenario left in the URL by an earlier deep link must not override pending recovery in another mode", async () => {
  const client = createPlatformApiClient();
  const productId = "acceptance_builder";
  const scenarioId = "acceptance_builder.check_v1";
  persistPaidStartRecovery(getPaidPersistence(client)!, { version: 1, kind: "pending", owner, productId, scenarioId, idempotencyKey: "original_key",
    request: { productId, scenarioId, frontendId: "web_mirror", input: { text: "Frozen check input" } } });
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return runtimeConfigResponse({ productId, scenarioId });
    if (path.endsWith("/start")) return startResponse();
    if (path.startsWith("/v1/scenario-sessions/")) return sessionResponse();
    if (path.startsWith("/v1/results/")) return resultResponse({ productId, scenarioId });
    throw new Error("unexpected request");
  });
  render(<MultiModeProduct client={client} legend="Mode" name="mode" attachScenarioId="acceptance_builder.draft_v1" modes={[
    { id: "draft", label: "Draft", definition: { ...testProductDefinition, productId, scenarioId: "acceptance_builder.draft_v1" } },
    { id: "check", label: "Check", definition: { ...testProductDefinition, productId, scenarioId } },
  ]} />);
  await screen.findByText("Generated result text.");
  expect((screen.getByRole("radio", { name: "Check" }) as HTMLInputElement).checked).toBe(true);
  const start = fetcher.mock.calls.find(([url]) => fetchUrl(url).pathname.endsWith("/start"));
  expect(new Headers(start?.[1]?.headers).get("Idempotency-Key")).toBe("original_key");
});

it("an explicitly selected result chooses its scenario before a different saved recovery", async () => {
  const client = createPlatformApiClient();
  const productId = "acceptance_builder";
  const scenarioId = "acceptance_builder.check_v1";
  persistPaidStartRecovery(getPaidPersistence(client)!, { version: 1, kind: "accepted", owner, productId,
    scenarioId: "acceptance_builder.draft_v1", scenarioSessionId: "previous_session" });
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return runtimeConfigResponse({ productId, scenarioId });
    if (path.endsWith("/selected_session")) return sessionResponse({ scenario_id: scenarioId, scenario_session_id: "selected_session" });
    if (path.startsWith("/v1/results/")) return resultResponse({ productId, scenarioId }, { scenario_session_id: "selected_session" });
    throw new Error("unexpected request");
  });
  render(<MultiModeProduct client={client} legend="Mode" name="mode" attachFromUrl attachSessionId="selected_session" attachScenarioId="acceptance_builder.draft_v1" modes={[
    { id: "draft", label: "Draft", definition: { ...testProductDefinition, productId, scenarioId: "acceptance_builder.draft_v1" } },
    { id: "check", label: "Check", definition: { ...testProductDefinition, productId, scenarioId } },
  ]} />);
  await screen.findByText("Generated result text.");
  expect((screen.getByRole("radio", { name: "Check" }) as HTMLInputElement).checked).toBe(true);
  expect(fetched.some((path) => path.endsWith("/start") || path.endsWith("/previous_session"))).toBe(false);
});

function modeConfig(productId: string, scenarios: string[]) {
  return runtimeConfigResponse({ productId, scenarioId: scenarios[0] }, {
    scenario_ids: scenarios,
    scenarios: scenarios.map((scenario_id) => ({
      scenario_id, version: 1, allowed_next_actions: ["copy_result"],
      input_renderer_hint: { renderer: "json_schema", schema_ref: `${productId}.input_v1`, schema_version: 1 },
      output_renderer_hint: { renderer: "json_schema", schema_ref: `${productId}.output_v1`, schema_version: 1 },
    })),
  });
}

const paidModePages = [
  { productId: "acceptance_builder", modes: ["draft", "check"], target: "Check deliverable", field: "Finished work" },
  { productId: "client_update_writer", modes: ["update", "reply_draft"], target: "Reply Draft", field: "Client message" },
];

async function renderPaidPage(productId: string, session?: string) {
  const params = Promise.resolve({ productId });
  const searchParams = Promise.resolve({ paid: "1", session });
  await act(async () => {
    render(<Suspense fallback={null}><ProductPage params={params} searchParams={searchParams} /></Suspense>);
    await params; await searchParams;
  });
}

const selectorPages = [
  { productId: diagnoseDefinition.productId, config: sendReadyConfig, field: "Your draft", target: undefined },
  ...paidModePages.map(({ productId, modes, target, field }) => ({
    productId, target, field, config: () => modeConfig(productId, modes.map(mode => `${productId}.${mode}_v1`)),
  })),
];

async function renderPaidSelector({ productId, config }: typeof selectorPages[number]) {
  window.history.replaceState(null, "", `/products/${productId}?paid=1`);
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("/runtime-config")) return config();
    if (path === "/v1/client-events") {
      const { event_id, event_type } = JSON.parse(init!.body as string) as { event_id: string; event_type: string };
      return Response.json({ event_id, event_type });
    }
    throw new Error("unexpected request");
  });
  await renderPaidPage(productId);
  await screen.findByRole("form");
  await waitFor(() => expect(fetched).toEqual([`/v1/products/${productId}/runtime-config`, "/v1/client-events"]));
  expect(fetcher.mock.calls[1][1]?.body).toContain("web.product_viewed");
}

it.each(selectorPages)("reauthorizes $productId on a locale change without updating the boundary during render", async (page) => {
  await renderPaidSelector(page);
  const error = vi.spyOn(console, "error");
  try {
    window.sessionStorage.removeItem(PORTAL_SESSION_KEY);
    fireEvent.change(screen.getByLabelText("Language"), { target: { value: "es" } });
    await screen.findByText(HOST_MESSAGES.es.portalSession.required);
    expect(getPortalIdentity().kind).toBe("required");
    expect(screen.queryByRole("form")).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(2);
    const warnings = error.mock.calls.filter(([format, boundary, component]) =>
      typeof format === "string" && format.includes("Cannot update a component") &&
      format.includes("while rendering a different component") && boundary === "PortalIdentityBoundary" &&
      (component === "SendReadyProduct" || component === "MultiModeProduct"));
    expect(warnings).toHaveLength(0);
  } finally { error.mockRestore(); }
});

it.each(selectorPages)("keeps the paid $productId draft and mode on a locale change with the same session", async (page) => {
  await renderPaidSelector(page);
  const mode = page.target && screen.getByRole<HTMLInputElement>("radio", { name: page.target });
  if (mode) fireEvent.click(mode);
  const draft = "  First line\nSecond line  ";
  const field = await screen.findByLabelText<HTMLTextAreaElement>(page.field);
  fireEvent.change(field, { target: { value: draft } });
  fireEvent.change(screen.getByLabelText("Language"), { target: { value: "es" } });
  expect(screen.getByLabelText<HTMLSelectElement>(HOST_MESSAGES.es.language.label).value).toBe("es");
  expect(field.isConnected).toBe(true);
  expect(field.value).toBe(draft);
  if (mode) {
    expect(mode.isConnected).toBe(true);
    expect(mode.checked).toBe(true);
  }
  expect(getPortalIdentity().kind).toBe("authorized");
  expect(fetched.some(path => path.endsWith("/start"))).toBe(false);
});

it("refuses a stale mode click before writing the new choice or disturbing recovery", async () => {
  const page = selectorPages.find(page => page.productId === "client_update_writer")!;
  await renderPaidSelector(page);
  const target = screen.getByRole<HTMLInputElement>("radio", { name: page.target });
  expect(target.disabled).toBe(false);
  const { productId } = page;
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const saved = { version: 1 as const, kind: "accepted" as const, owner, productId,
    scenarioId: "client_update_writer.update_v1", scenarioSessionId: "saved_session" };
  persistPaidStartRecovery(persistence, saved);
  const previous = readProductDraftScenario(productId, owner);
  window.sessionStorage.removeItem(PORTAL_SESSION_KEY);
  fireEvent.click(target);
  await screen.findByText(HOST_MESSAGES.en.portalSession.required);
  expect(readProductDraftScenario(productId, owner)).toBe(previous);
  expect(readPaidStartRecovery(persistence, productId)).toEqual(saved);
  expect(screen.queryByRole("form")).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it.each(paidModePages.flatMap(page => [408, 429, 503].map(status => ({ ...page, status }))))(
  "retries paid $productId configuration after $status without navigating to an unverified mode",
  async ({ productId, modes, target, field, status }) => {
    const scenarios = modes.map((mode) => `${productId}.${mode}_v1`);
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    let attempts = 0;
    fetcher.mockImplementation(async (url) => {
      const path = fetchUrl(url).pathname;
      fetched.push(path);
      if (path.endsWith("runtime-config")) return ++attempts === 1 ? errorResponse(status, "unavailable") : pending;
      if (path === "/v1/client-events") return Response.json({ event_id: "event_1", event_type: "web.product_viewed" });
      throw new Error("unexpected request");
    });
    await renderPaidPage(productId);
    const retry = await screen.findByRole("button", { name: "Try again" });
    const mode = screen.getByRole<HTMLInputElement>("radio", { name: target });
    expect(mode.disabled).toBe(true);
    fireEvent.click(retry);
    await waitFor(() => expect(attempts).toBe(2));
    expect(mode.disabled).toBe(true);
    expect(screen.queryByRole("form")).toBeNull();
    await act(async () => finish(modeConfig(productId, scenarios)));
    await waitFor(() => expect(mode.disabled).toBe(false));
    if (productId === "client_update_writer") {
      expect(screen.getByRole<HTMLInputElement>("radio", { name: "Prepaid Request" }).disabled).toBe(true);
    }
    fireEvent.click(mode);
    await screen.findByLabelText(field);
    expect(attempts).toBe(2);
    expect(fetched.filter((path) => path === "/v1/client-events")).toHaveLength(1);
    expect(fetched.some((path) => path.endsWith("/start"))).toBe(false);
  },
);

it.each(paidModePages.flatMap(page => [false, true].map(moved => ({ ...page, moved }))))(
  "respects focus during paid $productId attachment discard (moved=$moved)",
  async ({ productId, modes, moved }) => {
    const scenarios = modes.map(mode => `${productId}.${mode}_v1`);
    window.history.replaceState(null, "", `/products/${productId}?session=missing_session&paid=1`);
    if (productId === "client_update_writer") saveProductDraftScenario(productId, scenarios[1], owner);
    let finish!: (response: Response) => void;
    fetcher.mockImplementation(async (url) => {
      const path = fetchUrl(url).pathname;
      if (path.endsWith("/missing_session")) return errorResponse(404, "session_not_found");
      if (path.endsWith("runtime-config")) return new Promise<Response>(resolve => { finish = resolve; });
      if (path === "/v1/client-events") return Response.json({ event_id: "event_1", event_type: "web.product_viewed" });
      throw new Error("unexpected request");
    });
    await renderPaidPage(productId, "missing_session");
    const discard = await screen.findByRole("button", { name: "New task" });
    discard.focus();
    fireEvent.click(discard);
    await waitFor(() => expect(finish).toBeDefined());
    const language = screen.getByLabelText("Language");
    if (moved) language.focus();
    await act(async () => finish(modeConfig(productId, scenarios)));
    const name = productId === "client_update_writer" ? "Reply Draft" : "Draft criteria";
    const mode = screen.getByRole<HTMLInputElement>("radio", { checked: true, name });
    expect(mode.disabled).toBe(false);
    expect(document.activeElement).toBe(moved ? language : mode);
  },
);

it("the product route keeps an explicit result's scenario while consuming the URL before boot completes", async () => {
  const productId = "acceptance_builder";
  const scenarioId = "acceptance_builder.check_v1";
  window.history.replaceState(null, "", `/products/${productId}?session=selected_session&scenario=${scenarioId}&paid=1`);
  let finishRuntime: ((response: Response) => void) | undefined;
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return new Promise<Response>((resolve) => { finishRuntime = resolve; });
    if (path.endsWith("/selected_session")) return sessionResponse({ scenario_id: scenarioId, scenario_session_id: "selected_session", status: "failed", result_artifact_id: null });
    if (path === "/v1/client-events") return Response.json({ event_id: "event_1", event_type: "web.product_viewed" });
    throw new Error("unexpected request");
  });
  const params = Promise.resolve({ productId });
  const searchParams = Promise.resolve({ session: "selected_session", scenario: scenarioId, paid: "1" });
  let view!: ReturnType<typeof render>;
  await act(async () => {
    view = render(<Suspense fallback={null}><ProductPage params={params} searchParams={searchParams} /></Suspense>);
    await params;
    await searchParams;
  });
  await waitFor(() => expect(finishRuntime).toBeDefined());
  expect(window.location.search).toBe("?paid=1");
  const consumed = Promise.resolve({ paid: "1" });
  await act(async () => {
    view.rerender(<Suspense fallback={null}><ProductPage params={params} searchParams={consumed} /></Suspense>);
  });
  await act(async () => { finishRuntime!(runtimeConfigResponse({ productId, scenarioId })); });
  await waitFor(() => expect(fetched).toContain("/v1/scenario-sessions/selected_session"));
  expect((screen.getAllByRole("radio").find((radio) => (radio as HTMLInputElement).value === "check") as HTMLInputElement).checked).toBe(true);
  expect(fetched.some((path) => path.endsWith("/start"))).toBe(false);
});

it("a historical check link preserves a pending draft before boot, after failure and across reload", async () => {
  const productId = "acceptance_builder";
  const scenarioId = "acceptance_builder.check_v1";
  const draftId = "acceptance_builder.draft_v1";
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const pending = { version: 1 as const, kind: "pending" as const, owner, productId, scenarioId: draftId, idempotencyKey: "original_key",
    request: { productId, scenarioId: draftId, frontendId: "web_mirror", input: { brief_text: "Frozen original draft" } } };
  persistPaidStartRecovery(persistence, pending);
  window.history.replaceState(null, "", `/products/${productId}?session=historical_check&scenario=${scenarioId}&paid=1`);
  let finishRuntime: ((response: Response) => void) | undefined;
  let finishPoll: ((response: Response) => void) | undefined;
  const starts: RequestInit[] = [];
  const productConfig = () => modeConfig(productId, [scenarioId, draftId]);
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return finishRuntime ? productConfig()
      : new Promise<Response>((resolve) => { finishRuntime = resolve; });
    if (path.endsWith("/historical_check")) return sessionResponse({ scenario_id: scenarioId, scenario_session_id: "historical_check", status: "failed", result_artifact_id: null });
    if (path.endsWith("/start")) { starts.push(init!); return startResponse({ scenario_session_id: "original_draft" }); }
    if (path.endsWith("/original_draft")) return new Promise<Response>((resolve) => { finishPoll = resolve; });
    if (path === "/v1/client-events") return Response.json({ event_id: "event_1", event_type: "web.product_viewed" });
    throw new Error("unexpected request");
  });
  const params = Promise.resolve({ productId });
  const searchParams = Promise.resolve({ session: "historical_check", scenario: scenarioId, paid: "1" });
  let first!: ReturnType<typeof render>;
  await act(async () => {
    first = render(<Suspense fallback={null}><ProductPage params={params} searchParams={searchParams} /></Suspense>);
    await params; await searchParams;
  });
  await waitFor(() => expect(finishRuntime).toBeDefined());
  expect(readPaidStartRecovery(persistence, productId)).toEqual(pending);
  await act(async () => { finishRuntime!(productConfig()); });
  await screen.findByRole("alert");
  expect(fetched).toContain("/v1/scenario-sessions/historical_check");
  expect(readPaidStartRecovery(persistence, productId)).toEqual(pending);
  expect(starts).toHaveLength(0);
  first.unmount();
  const consumed = Promise.resolve({ paid: "1" });
  await act(async () => {
    render(<Suspense fallback={null}><ProductPage params={params} searchParams={consumed} /></Suspense>);
    await consumed;
  });
  await waitFor(() => expect(finishPoll).toBeDefined());
  expect(starts).toHaveLength(1);
  expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("original_key");
  expect(starts[0].body).toContain('"input":{"brief_text":"Frozen original draft"}');
  expect(fetched).toContain(`/v1/products/${productId}/scenarios/${draftId}/start`);
  cleanup();
  await act(async () => { finishPoll!(sessionResponse({ status: "failed", result_artifact_id: null })); });
});

it.each(["same", "different"])("leaving a selected result preserves a pending operation in the %s scenario and refuses a fresh key", async (scenario) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const pendingScenarioId = scenario === "same" ? ids.scenarioId : "proposal_ai.other_v1";
  const pending = { version: 1 as const, kind: "pending" as const, owner, productId: ids.productId, scenarioId: pendingScenarioId, idempotencyKey: "original_key",
    request: { productId: ids.productId, scenarioId: pendingScenarioId, frontendId: "web_mirror", input: { text: "Frozen original input" } } };
  persistPaidStartRecovery(persistence, pending);
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return runtimeConfigResponse(ids);
    if (path.endsWith("/historical_session")) return sessionResponse({ scenario_id: ids.scenarioId, scenario_session_id: "historical_session" });
    if (path.startsWith("/v1/results/")) return resultResponse(ids, { scenario_session_id: "historical_session" });
    throw new Error("unexpected request");
  });
  render(<ProductRunPage client={client} definition={definition} attachFromUrl attachSessionId="historical_session" />);
  await screen.findByText("Generated result text.");
  expect(readPaidStartRecovery(persistence, ids.productId)).toEqual(pending);
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  expect(readPaidStartRecovery(persistence, ids.productId)).toEqual(pending);
  fireEvent.change(screen.getByLabelText("Text"), { target: { value: "A fresh request" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("An unfinished operation is saved. Choose Try again to reload and continue it.");
  expect(readPaidStartRecovery(persistence, ids.productId)).toEqual(pending);
  expect(fetched.some((path) => path.endsWith("/start"))).toBe(false);
});

it("a document restored from history must discard identity cleared by logout in a newer document", async () => {
  render(<PortalIdentityBoundary>{() => <p>Private result belonging to previous owner</p>}</PortalIdentityBoundary>);
  expect(await screen.findByText("Private result belonging to previous owner")).toBeTruthy();
  // While this document is in BFCache another same-tab document signs out. Its memory is
  // separate, but sessionStorage is shared; these are requirePortalAuthorization(true)'s writes.
  window.sessionStorage.removeItem("anytoolai.portal_session.v1");
  window.sessionStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner: null, custodyId: "logout_document_custody" }));
  await act(async () => { window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })); });
  expect(screen.queryByText("Private result belonging to previous owner")).toBeNull();
});

it.each(["logout", "clear", "invalid"])("refuses stale-client sends after another document changes custody: %s", async (change) => {
  const client = createPlatformApiClient();
  if (change === "logout") {
    window.sessionStorage.removeItem("anytoolai.portal_session.v1");
    window.sessionStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner: null, custodyId: "logout_document_custody" }));
  } else if (change === "clear") {
    window.sessionStorage.clear();
  } else {
    window.sessionStorage.setItem("anytoolai.portal_session.v1", "malformed JSON");
  }
  expect(await client.request({ path: "/v1/scenario-sessions/old_session" })).toEqual({ ok: false, error: { type: "aborted" } });
  expect(getPortalIdentity().kind).toBe("required");
  expect(fetcher).not.toHaveBeenCalled();
});

it("discards a late result from the previous owner without removing the new owner's recovery", async () => {
  render(<PortalIdentityBoundary>{(client) => <p>Owner: {client.portalIdentity?.owner.userId}</p>}</PortalIdentityBoundary>);
  const client = createPlatformApiClient();
  let finish!: (response: Response) => void;
  fetcher.mockReturnValueOnce(new Promise<Response>((resolve) => { finish = resolve; }));
  const pending = client.request({ path: "/v1/scenario-sessions/old_session" });
  const nextOwner = { ...owner, userId: "22222222-2222-2222-2222-222222222222" };
  // These writes belong to a newer document in the same tab; this document's module is still cached.
  writePortalSession(tabStorage, { consumerId: "platform-kernel", consumerPolicyRevision: 1, owner: nextOwner, accessToken: "n".repeat(43), expiresAt: oneHourFromNow() });
  window.sessionStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner: nextOwner, custodyId: "newer_document_custody" }));
  const recovery = { version: 1, kind: "accepted", owner: nextOwner, ...ids, scenarioSessionId: "new_owner_session" };
  window.sessionStorage.setItem(`anytoolai.paid_start.v1.${ids.productId}`, JSON.stringify(recovery));
  await act(async () => { finish(sessionResponse()); });
  expect(await pending).toEqual({ ok: false, error: { type: "aborted" } });
  expect(screen.queryByText(`Owner: ${owner.userId}`)).toBeNull();
  expect(await screen.findByText(`Owner: ${nextOwner.userId}`)).toBeTruthy();
  expect(readPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, ids.productId)).toEqual(recovery);
});

it("keeps the current client on unchanged page restoration and replaces it on same-owner token renewal", async () => {
  let displayedClient: PlatformApiClient | undefined;
  render(<PortalIdentityBoundary>{(client) => { displayedClient = client; return <p>Authorized</p>; }}</PortalIdentityBoundary>);
  const original = displayedClient!;
  const persistence = getPaidPersistence(original)!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...ids, scenarioSessionId: "session_1" });
  await act(async () => { window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })); });
  expect(displayedClient).toBe(original);
  writePortalSession(tabStorage, { consumerId: "platform-kernel", consumerPolicyRevision: 1, owner, accessToken: "n".repeat(43), expiresAt: oneHourFromNow() });
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(displayedClient).not.toBe(original);
  expect(readPaidStartRecovery(getPaidPersistence(displayedClient!)!, ids.productId)?.kind).toBe("accepted");
  expect(await original.request({ path: "/v1/scenario-sessions/session_1" })).toEqual({ ok: false, error: { type: "aborted" } });
  expect(fetcher).not.toHaveBeenCalled();
});

it.each(["pending", "accepted"] as const)("restores a %s non-default paid mode before a stale handoff when config is unavailable", async (kind) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const productId = "acceptance_builder";
  const scenarioId = "acceptance_builder.check_v1";
  const product = { productId, scenarioId };
  const base = { version: 1 as const, owner, ...product };
  persistPaidStartRecovery(persistence, kind === "pending"
    ? { ...base, kind, idempotencyKey: "original_key", request: { ...product, frontendId: "web_mirror", input: { text: "Frozen check input" } } }
    : { ...base, kind, scenarioSessionId: "recovered_session" });
  rememberAttachSession(productId, "old_handoff", "2026-11-10T00:00:00Z");
  const starts: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return errorResponse(404, "product_not_found");
    if (path.endsWith("/start")) { starts.push(init!); return startResponse({ scenario_session_id: "recovered_session" }); }
    if (path.endsWith("/recovered_session")) return sessionResponse({ scenario_id: scenarioId, scenario_session_id: "recovered_session" });
    if (path.startsWith("/v1/results/")) return resultResponse(product, { scenario_session_id: "recovered_session" });
    throw new Error("unexpected request");
  });
  function Attached() {
    const attach = useAttachSession(productId, undefined);
    return <MultiModeProduct client={client} {...attach} legend="Mode" name="recovery-mode" modes={[
      { id: "draft", label: "Draft", definition: { ...testProductDefinition, productId, scenarioId: "acceptance_builder.draft_v1" } },
      { id: "check", label: "Check", definition: { ...testProductDefinition, ...product, outputSchema: { schemaRef: `${productId}.output_v1`, schemaVersion: 1 } } },
    ]} />;
  }
  const first = render(<Attached />);
  await screen.findByText("Generated result text.");
  expect((screen.getByRole("radio", { name: "Check" }) as HTMLInputElement).checked).toBe(true);
  expect(readAttachSessionId(productId)).toBe("old_handoff");
  expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
  if (kind === "pending") {
    expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("original_key");
    expect(starts[0].body).toContain('"input":{"text":"Frozen check input"}');
  }
  first.unmount();
  render(<Attached />);
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
  expect(fetched.some((path) => path.endsWith("/old_handoff") || path.includes("identity/guest") || path.endsWith("/quota"))).toBe(false);
});

it.each([false, true])("explicit discard of an unavailable paid session preserves a newer pending operation (newer=%s)", async (newer) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const productId = "acceptance_builder";
  const scenarioId = "acceptance_builder.check_v1";
  const product = { productId, scenarioId };
  persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...product, scenarioSessionId: "missing_session" });
  chooseAttachSession(productId, "other_handoff", "2026-11-10T00:00:00Z");
  window.history.replaceState(null, "", `/products/${productId}?session=missing_session`);
  const starts: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return runtimeConfigResponse({ ...product,
      scenarioId: newer ? scenarioId : "acceptance_builder.draft_v1" });
    if (path.endsWith("/missing_session")) return errorResponse(404, "scenario_session_not_found");
    if (path.endsWith("/start")) { starts.push(init!); return startResponse(); }
    if (path.endsWith("/session_1")) return sessionResponse({ scenario_id: scenarioId });
    if (path.startsWith("/v1/results/")) return resultResponse(product);
    throw new Error("unexpected request");
  });
  function Attached() {
    const attach = useAttachSession(productId, "missing_session");
    return <MultiModeProduct client={client} {...attach} legend="Mode" name="discard-mode" modes={[
      { id: "draft", label: "Draft", definition: { ...testProductDefinition, productId, scenarioId: "acceptance_builder.draft_v1" } },
      { id: "check", label: "Check", definition: { ...testProductDefinition, ...product } },
    ]} />;
  }
  render(<Attached />);
  await screen.findByRole("button", { name: "New task" });
  expect(starts).toHaveLength(0);
  if (newer) persistPaidStartRecovery(persistence, { version: 1, kind: "pending", owner, ...product, idempotencyKey: "newer_key",
    request: { ...product, frontendId: "web_mirror", input: { text: "Frozen newer request" } } });
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  if (newer) {
    await screen.findByText("Generated result text.");
    expect(starts).toHaveLength(1);
    expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("newer_key");
    expect(starts[0].body).toContain('"input":{"text":"Frozen newer request"}');
  } else {
    await screen.findByRole("form");
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("radio", { name: "Draft" })));
    expect(readPaidStartRecovery(persistence, productId)).toBeNull();
    expect(starts).toHaveLength(0);
  }
  expect(readAttachSessionId(productId)).toBe("other_handoff");
  expect(fetched.some((path) => path.endsWith("/other_handoff"))).toBe(false);
});

it("an obsolete mode resolver leaves the current owner's pending request intact", async () => {
  const obsoleteClient = createPlatformApiClient();
  const nextOwner = { ...owner, userId: "22222222-2222-2222-2222-222222222222" };
  installPortalSession({ consumerId: "platform-kernel", consumerPolicyRevision: 1, owner: nextOwner,
    accessToken: "n".repeat(43), expiresAt: oneHourFromNow() });
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const pending = { version: 1 as const, kind: "pending" as const, owner: nextOwner, ...ids, idempotencyKey: "new_owner_key",
    request: { ...ids, frontendId: "web_mirror", input: { text: "Next owner's private input" } } };
  persistPaidStartRecovery(persistence, pending);
  render(<MultiModeProduct client={obsoleteClient} legend="Mode" name="obsolete-mode" modes={[
    { id: "main", label: "Main", definition },
  ]} />);
  await act(async () => {});
  expect(readPaidStartRecovery(persistence, ids.productId)).toEqual(pending);
  expect(fetcher).not.toHaveBeenCalled();
  expect(screen.queryByRole("form")).toBeNull();
});

it("protects a selected pending recovery even before boot begins its replay", async () => {
  const client = createPlatformApiClient();
  const productId = "acceptance_builder";
  const scenarioId = "acceptance_builder.check_v1";
  const persistence = getPaidPersistence(client)!;
  const pending = { version: 1 as const, kind: "pending" as const, owner, productId, scenarioId, idempotencyKey: "pending_boot_key",
    request: { productId, scenarioId, frontendId: "web_mirror", input: { text: "Frozen check input" } } };
  persistPaidStartRecovery(persistence, pending);
  let boot!: (response: Response) => void;
  const starts: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    if (path.endsWith("runtime-config")) return new Promise<Response>((resolve) => { boot = resolve; });
    if (path.endsWith("/start")) {
      starts.push(init!);
      if (starts.length === 1) return errorResponse(503, "unavailable");
      if (starts.length === 2) return errorResponse(429, "quota_capacity_reserved");
      return startResponse();
    }
    if (path.startsWith("/v1/scenario-sessions/")) return sessionResponse({ status: "failed", result_artifact_id: null });
    throw new Error("unexpected request");
  });
  render(<MultiModeProduct client={client} legend="Mode" name="pending-mode" modes={[
    { id: "draft", label: "Draft", definition: { ...testProductDefinition, productId, scenarioId: "acceptance_builder.draft_v1" } },
    { id: "check", label: "Check", definition: { ...testProductDefinition, productId, scenarioId } },
  ]} />);
  const draft = await screen.findByRole("radio", { name: "Draft" }) as HTMLInputElement;
  await waitFor(() => expect(boot).toBeDefined());
  expect(draft.disabled).toBe(true);
  fireEvent.click(draft);
  expect(starts).toHaveLength(0);
  expect(readPaidStartRecovery(persistence, productId)).toEqual(pending);
  const scenarios = ["acceptance_builder.draft_v1", scenarioId];
  await act(async () => boot(runtimeConfigResponse({ productId, scenarioId }, {
    scenario_ids: scenarios, scenarios: scenarios.map((id) => ({
      scenario_id: id, version: 1, allowed_next_actions: ["copy_result"],
      input_renderer_hint: { renderer: "json_schema", schema_ref: id, schema_version: 1 },
      output_renderer_hint: { renderer: "json_schema", schema_ref: id, schema_version: 1 },
    })),
  })));
  const retry = await screen.findByRole("button", { name: "Try again" });
  expect(draft.disabled).toBe(true);
  expect(starts).toHaveLength(2);
  expect(readPaidStartRecovery(persistence, productId)).toEqual(pending);
  fireEvent.click(retry);
  await screen.findByText(TEST_PRODUCT_MESSAGES_EN.run.runFailed);
  expect(starts).toHaveLength(3);
  expect(new Set(starts.map((start) => new Headers(start.headers).get("Idempotency-Key")))).toEqual(new Set(["pending_boot_key"]));
  await waitFor(() => expect(draft.disabled).toBe(false));
});

it.each([false, true])("unavailable attachment discard focuses the actual fresh form unless focus moved (moved=%s)", async (moved) => {
  const client = createPlatformApiClient();
  window.history.replaceState(null, "", "/products/proposal_ai?session=missing_session");
  let boot!: (response: Response) => void;
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    if (path.endsWith("/missing_session")) return errorResponse(404, "session_not_found");
    if (path.endsWith("runtime-config")) return new Promise<Response>((resolve) => { boot = resolve; });
    throw new Error("unexpected request");
  });
  function Attached() {
    const attach = useAttachSession(ids.productId, "missing_session");
    return <><button type="button">Outside control</button><ProductRunPage client={client} definition={definition} {...attach} /></>;
  }
  render(<Attached />);
  const discard = await screen.findByRole("button", { name: "New task" });
  discard.focus();
  fireEvent.click(discard);
  await waitFor(() => expect(boot).toBeDefined());
  const outside = screen.getByRole("button", { name: "Outside control" });
  if (moved) outside.focus();
  await act(async () => boot(runtimeConfigResponse(ids)));
  const field = await screen.findByLabelText("Text");
  await waitFor(() => expect(document.activeElement).toBe(moved ? outside : field));
  expect(window.location.search).toBe("");
});

function sendReadyConfig(scenarios = [diagnoseDefinition, rewriteDefinition], enabled = true) {
  return runtimeConfigResponse(diagnoseDefinition, {
    quota_summary: null,
    frontends: [{ frontend_id: "web_mirror", type: "web", enabled }],
    scenario_ids: scenarios.map((def) => def.scenarioId),
    scenarios: scenarios.map((def) => ({
      scenario_id: def.scenarioId, version: 1, allowed_next_actions: [def === diagnoseDefinition ? "select_gap" : "copy_result"],
      input_renderer_hint: { renderer: "json_schema", schema_ref: def.scenarioId, schema_version: 1 },
      output_renderer_hint: { renderer: "json_schema", schema_ref: def.outputSchema.schemaRef, schema_version: 1 },
    })),
  });
}

it.each(["pending", "historical"])("Send-Ready uses the selected operation lock, not a background pending recovery (%s)", async (mode) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const { productId, scenarioId } = rewriteDefinition;
  const pending = { version: 1 as const, kind: "pending" as const, owner, productId, scenarioId, idempotencyKey: "rewrite_pending_key",
    request: { productId, scenarioId, frontendId: "web_mirror", input: { source_text: "Frozen source", selected_gap: "Frozen gap" } } };
  persistPaidStartRecovery(persistence, pending);
  let boot!: (response: Response) => void;
  let finishStart!: (response: Response) => void;
  const starts: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = fetchUrl(url).pathname;
    if (path.endsWith("runtime-config")) return new Promise<Response>((resolve) => { boot = resolve; });
    if (path.endsWith("/start")) {
      starts.push(init!);
      if (starts.length === 2) return errorResponse(503, "unavailable");
      return new Promise<Response>((resolve) => { finishStart = resolve; });
    }
    if (path.startsWith("/v1/scenario-sessions/")) return sessionResponse({ scenario_id: scenarioId,
      scenario_session_id: mode === "historical" ? "historical_rewrite" : "session_1", status: "failed", result_artifact_id: null });
    throw new Error("unexpected request");
  });
  const renderSendReady = makeRender(SEND_READY_MESSAGES);
  renderSendReady(<SendReadyProduct client={client} {...(mode === "historical" ? { attachFromUrl: true, attachSessionId: "historical_rewrite" } : {})} />);
  const back = await screen.findByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
  await waitFor(() => expect(boot).toBeDefined());
  expect(back.disabled).toBe(true);
  fireEvent.click(back);
  expect(starts).toHaveLength(0);
  await act(async () => boot(sendReadyConfig()));
  if (mode === "pending") {
    await waitFor(() => expect(finishStart).toBeDefined());
    expect(back.disabled).toBe(true);
    expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("rewrite_pending_key");
    expect(starts[0].body).toContain('"source_text":"Frozen source"');
    expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
    await act(async () => finishStart(errorResponse(503, "unavailable")));
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(back.disabled).toBe(true);
    expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
    fireEvent.click(retry);
    await waitFor(() => expect(starts).toHaveLength(3));
    expect(new Set(starts.map((start) => new Headers(start.headers).get("Idempotency-Key")))).toEqual(new Set(["rewrite_pending_key"]));
    expect(new Set(starts.map((start) => start.body)).size).toBe(1);
    await act(async () => finishStart(startResponse()));
  }
  await screen.findByText(SEND_READY_MESSAGES.en.rewrite.runFailed);
  expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  await waitFor(() => expect(back.disabled).toBe(false));
  if (mode === "historical") {
    expect(readPaidStartRecovery(persistence, productId)).toEqual(pending);
    expect(starts).toHaveLength(0);
  }
  fireEvent.click(back);
  const field = await screen.findByLabelText("Your draft") as HTMLTextAreaElement;
  expect(field.value).toBe("");
});

it.each([
  [false, "503"], [true, "503"], [false, "foreign artifact"], [true, "foreign artifact"],
] as const)("accepted rewrite retries the same session and artifact (config unavailable=%s, first GET=%s)", async (unavailable, failure) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const { productId, scenarioId } = rewriteDefinition;
  const sessionId = "accepted_rewrite";
  const artifactId = "accepted_artifact";
  persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, productId, scenarioId, scenarioSessionId: sessionId });
  let polls = 0;
  let results = 0;
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return unavailable ? errorResponse(404, "product_not_found")
      : sendReadyConfig();
    if (path.endsWith(`/${sessionId}`)) {
      polls++;
      if (polls === 2) return errorResponse(503, "unavailable");
      return sessionResponse({ scenario_id: scenarioId, scenario_session_id: sessionId, result_artifact_id: artifactId });
    }
    if (path.endsWith(`/${artifactId}`)) {
      results++;
      if (results === 1 && failure === "503") return errorResponse(503, "unavailable");
      return resultResponse({ productId, scenarioId }, { scenario_session_id: sessionId, result_artifact_id: results === 1 ? "foreign" : artifactId,
        schema_ref: rewriteDefinition.outputSchema.schemaRef, output: { selected_gap: "Confirmed gap", ...rewriteFixture.response_json } });
    }
    throw new Error("unexpected request");
  });
  makeRender(SEND_READY_MESSAGES)(<SendReadyProduct client={client} />);
  const retryPoll = await screen.findByRole("button", { name: "Try again" });
  const back = screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
  expect(back.disabled).toBe(true);
  expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
  fireEvent.click(retryPoll);
  await waitFor(() => expect(results).toBe(1));
  const retryArtifact = await screen.findByRole("button", { name: "Try again" });
  expect(readPaidStartRecovery(persistence, productId)).toMatchObject({ kind: "accepted", scenarioSessionId: sessionId });
  expect(back.disabled).toBe(true);
  fireEvent.click(retryArtifact);
  await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
  expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(3);
  expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
  expect(polls).toBe(3);
  expect(results).toBe(2);
  if (unavailable) {
    expect(back.disabled).toBe(true);
    fireEvent.click(back);
    expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(3);
    expect(readPaidStartRecovery(persistence, productId)?.kind).toBe("accepted");
    expect(fetched.some((path) => path.endsWith("/start"))).toBe(false);
    return;
  }
  expect(back.disabled).toBe(false);
  expect(fetched.some((path) => path.endsWith("/start"))).toBe(false);
  fireEvent.click(back);
  await waitFor(() => expect(screen.queryByRole("button", { name: "Back to diagnosis" })).toBeNull());
  expect((await screen.findByLabelText("Your draft") as HTMLTextAreaElement).value).toBe("");
  expect((screen.getByRole("button", { name: "Check draft" }) as HTMLButtonElement).disabled).toBe(false);
  expect(fetched.some((path) => path.endsWith("/start"))).toBe(false);
});

const diagnosisSession = () => sessionResponse({ scenario_id: diagnoseDefinition.scenarioId, allowed_next_actions: ["select_gap"] });
const diagnosisResult = () => resultResponse(diagnoseDefinition, {
  schema_ref: diagnoseDefinition.outputSchema.schemaRef,
  output: { source_text: "You ignored my message.\nPlease confirm.", ...detectFixture.response_json, assessment: scoreFixture.response_json },
});

it.each(["Confirm improvement", "Back to diagnosis"])("refuses a stale Send-Ready click on %s", async (action) => {
  const { productId, scenarioId } = diagnoseDefinition;
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const saved = { version: 1 as const, kind: "accepted" as const, owner, productId, scenarioId, scenarioSessionId: "session_1" };
  persistPaidStartRecovery(persistence, saved);
  const onEvent = vi.fn();
  fetcher.mockImplementation(async url => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return sendReadyConfig();
    if (path.endsWith("/session_1") || path.endsWith("/select_gap")) return diagnosisSession();
    if (path.endsWith("/result_1")) return diagnosisResult();
    throw new Error("unexpected request");
  });
  makeRender(SEND_READY_MESSAGES)(<PortalIdentityBoundary>{client =>
    <SendReadyProduct client={client} onEvent={onEvent} />
  }</PortalIdentityBoundary>);
  fireEvent.click(await screen.findByRole("radio", { name: detectFixture.response_json.issues[0].description }));
  if (action === "Back to diagnosis") {
    fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
    await screen.findByRole("button", { name: "Generate rewrites" });
    onEvent.mockClear();
  }
  const button = screen.getByRole<HTMLButtonElement>("button", { name: action });
  expect(button.disabled).toBe(false);
  const requestCount = fetched.length;
  window.sessionStorage.removeItem(PORTAL_SESSION_KEY);
  fireEvent.click(button);
  await screen.findByText(HOST_MESSAGES.en.portalSession.required);
  expect(screen.queryByRole("form")).toBeNull();
  expect(readPaidStartRecovery(persistence, productId)).toEqual(saved);
  expect(fetched).toHaveLength(requestCount);
  expect(fetched.some(path => path.endsWith("/start"))).toBe(false);
  expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "result_action_acknowledged" }));
});

it.each(["offline", "no rewrite", "disabled web", "storage blocked"])("keeps a paid diagnosis on reload when the destination is unavailable (%s)", async (mode) => {
  const { productId } = diagnoseDefinition;
  const client = createPlatformApiClient();
  window.history.replaceState(null, "", "/products/send_ready?session=session_1");
  const write = Storage.prototype.setItem;
  const storage = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
    if (mode === "storage blocked" && key === "anytoolai.attach_session.send_ready") throw new Error("storage blocked");
    write.call(this, key, value);
  });
  function AttachedDiagnosis() {
    const attach = useAttachSession(productId, new URLSearchParams(location.search).get("session") ?? undefined);
    return <SendReadyProduct client={client} {...attach} />;
  }
  let restored = false;
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) {
      if (!restored && (mode === "offline" || mode === "storage blocked")) return errorResponse(503, "unavailable");
      const scenarios = mode === "no rewrite" ? [diagnoseDefinition] : [diagnoseDefinition, rewriteDefinition];
      return sendReadyConfig(scenarios, mode !== "disabled web");
    }
    if (path.endsWith("/session_1") || path.endsWith("/select_gap")) return diagnosisSession();
    if (path.endsWith("/result_1")) return diagnosisResult();
    throw new Error("unexpected request");
  });
  const renderDiagnosis = makeRender(SEND_READY_MESSAGES);
  try {
    for (let visit = 0; visit < 2; visit++) {
      const view = renderDiagnosis(<AttachedDiagnosis />);
      await screen.findByText("Review before sending");
      expect(screen.queryByRole("button", { name: "Confirm improvement" })).toBeNull();
      if (mode === "storage blocked") expect(location.search).toBe("?session=session_1");
      else expect(readAttachSessionId(productId)).toBe("session_1");
      if (mode === "storage blocked" && visit === 1) {
        restored = true;
        const reads = fetched.length;
        fireEvent.click(screen.getByRole("button", { name: "Retry loading settings" }));
        await screen.findByRole("button", { name: "Confirm improvement" });
        expect(fetched.slice(reads)).toEqual(["/v1/products/send_ready/runtime-config"]);
        expect(location.search).toBe("?session=session_1");
      }
      view.unmount();
    }
    expect(fetched.some((path) => path.includes("/next-actions/") || path.endsWith("/start"))).toBe(false);
    if (mode === "offline") {
      restored = true;
      renderDiagnosis(<AttachedDiagnosis />);
      fireEvent.click(await screen.findByRole("radio", { name: detectFixture.response_json.issues[0].description }));
      fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
      await screen.findByRole("button", { name: "Generate rewrites" });
      expect(fetched.filter((path) => path.endsWith("/select_gap"))).toHaveLength(1);
      expect(fetched.some((path) => path.endsWith("/start"))).toBe(false);
    }
  } finally { storage.mockRestore(); }
});

it.each(["pending", "accepted", "attached"])("protects edits before posting select_gap for paid diagnosis recovery (%s)", async (kind) => {
  const { productId, scenarioId } = diagnoseDefinition;
  const client = createPlatformApiClient();
  const discard = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true);
  vi.stubGlobal("confirm", discard);
  const source = "You ignored my message.\nPlease confirm.";
  if (kind === "pending") {
    persistPaidStartRecovery(getPaidPersistence(client)!, { version: 1, kind, owner, productId, scenarioId,
      idempotencyKey: "pending_diagnosis", request: { productId, scenarioId, frontendId: "web_mirror", input: { source_text: source } } });
  } else if (kind === "accepted") {
    persistPaidStartRecovery(getPaidPersistence(client)!, { version: 1, kind, owner, productId, scenarioId, scenarioSessionId: "session_1" });
  }
  fetcher.mockImplementation(async url => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return sendReadyConfig();
    if (path.endsWith("/start")) return startResponse();
    if (path.endsWith("/session_1") || path.endsWith("/select_gap")) return diagnosisSession();
    if (path.endsWith("/result_1")) return diagnosisResult();
    throw new Error("unexpected request");
  });
  const attach = kind === "attached" ? { attachSessionId: "session_1", attachFromUrl: true } : {};
  makeRender(SEND_READY_MESSAGES)(<SendReadyProduct client={client} {...attach} />);
  fireEvent.click(await screen.findByRole("radio", { name: detectFixture.response_json.issues[0].description }));
  const draft = screen.getByLabelText<HTMLTextAreaElement>("Your draft");
  expect(draft.value).toBe("");
  expect(screen.queryByText("Created from previous details")).toBeNull();
  fireEvent.change(draft, { target: { value: "A new draft" } });
  const confirm = screen.getByRole("button", { name: "Confirm improvement" });
  fireEvent.click(confirm);
  expect(discard).toHaveBeenCalledTimes(1);
  expect(fetched.some(path => path.endsWith("/select_gap"))).toBe(false);
  expect(draft.value).toBe("A new draft");
  fireEvent.click(confirm);
  await screen.findByRole("button", { name: "Generate rewrites" });
  fireEvent.click(screen.getByRole("button", { name: "Back to diagnosis" }));
  expect((await screen.findByLabelText<HTMLTextAreaElement>("Your draft")).value).toBe(source);
  expect(fetched.filter(path => path.endsWith("/select_gap"))).toHaveLength(1);
  expect(fetched.filter(path => path.endsWith("/start"))).toHaveLength(kind === "pending" ? 1 : 0);
});

it("ignores an acknowledgement that arrives after sign-out", async () => {
  let finish: ((response: Response) => void) | undefined;
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    if (path.endsWith("runtime-config")) return sendReadyConfig();
    if (path.endsWith("/session_1")) return diagnosisSession();
    if (path.endsWith("/result_1")) return diagnosisResult();
    if (path.endsWith("/select_gap")) return new Promise<Response>((resolve) => { finish = resolve; });
    throw new Error("unexpected request");
  });
  const onEvent = vi.fn();
  makeRender(SEND_READY_MESSAGES)(<PortalIdentityBoundary>{(client) =>
    <SendReadyProduct client={client} onEvent={onEvent} attachSessionId="session_1" attachFromUrl />
  }</PortalIdentityBoundary>);
  fireEvent.click(await screen.findByRole("radio", { name: detectFixture.response_json.issues[0].description }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
  await waitFor(() => expect(finish).toBeDefined());
  act(() => { requirePortalAuthorization(true); });
  await act(async () => { finish!(diagnosisSession()); });
  expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "result_action_acknowledged" }));
  expect(screen.queryByRole("button", { name: "Generate rewrites" })).toBeNull();
});

const replayProducts = [
  {
    definition: rewriteDefinition, Product: SendReadyProduct, messages: SEND_READY_MESSAGES,
    input: { source_text: "Saved draft", selected_gap: "Saved gap" },
    output: { selected_gap: "Saved gap", ...rewriteFixture.response_json },
    failure: SEND_READY_MESSAGES.en.rewrite.runFailed,
  },
  {
    definition: proposalAiDefinition, Product: ProposalAIProduct, messages: PROPOSAL_AI_MESSAGES,
    input: proposalAiDefinition.toInput({ ...PROPOSAL_AI_MESSAGES.en.generate.example.inputs, tone: "warm", language: "auto", profileLanguage: "auto" }),
    output: { text: "Saved proposal" },
    failure: PROPOSAL_AI_MESSAGES.en.generate.runFailed,
  },
];

it.each(replayProducts.flatMap(product => [
  { retrySettings: false, version: 2 },
  { retrySettings: true, version: 2 },
  { retrySettings: true, version: 1 },
].map(test => ({ ...product, ...test }))))(
  "validates $definition.productId replay before copy and tracking (settings first=$retrySettings, artifact v$version)",
  async ({ definition, Product, messages, input, output, failure, retrySettings, version }) => {
    const client = createPlatformApiClient();
    const { productId, scenarioId } = definition;
    persistPaidStartRecovery(getPaidPersistence(client)!, { version: 1, kind: "pending", owner, productId, scenarioId,
      idempotencyKey: "pending_replay", request: { productId, scenarioId, frontendId: "web_mirror", input } });
    let settings = 0;
    let results = 0;
    fetcher.mockImplementation(async (url) => {
      const path = fetchUrl(url).pathname;
      fetched.push(path);
      if (path.endsWith("runtime-config")) return ++settings === 1 ? errorResponse(503, "unavailable")
        : runtimeConfigResponse(definition);
      if (path.endsWith("/start")) return startResponse();
      if (path.endsWith("/session_1")) return sessionResponse({ scenario_id: scenarioId });
      if (path.endsWith("/result_1")) return ++results === 1 ? errorResponse(503, "unavailable")
        : resultResponse(definition, { schema_version: version, output });
      throw new Error("unexpected request");
    });
    const onEvent = vi.fn();
    makeRender(messages)(<Product client={client} onEvent={onEvent} />);
    const retry = await screen.findByRole("button", { name: "Try again" });
    if (retrySettings) {
      fireEvent.click(screen.getByRole("button", { name: "Retry loading settings" }));
      await waitFor(() => expect(screen.queryByRole("button", { name: "Retry loading settings" })).toBeNull());
    }
    fireEvent.click(retry);
    if (version === 1) {
      await screen.findAllByRole("button", { name: "Copy" });
      await waitFor(() => expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: "scenario_completed", resultViewed: true })));
    } else {
      await screen.findByText(failure);
      expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
      expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "scenario_completed" }));
    }
    expect(results).toBe(2);
    expect(fetched.filter(path => path.endsWith("/start"))).toHaveLength(1);
    expect(fetched.filter(path => path.endsWith("/session_1"))).toHaveLength(1);
  },
);

it("replays a saved rewrite without treating missing form values as edits", async () => {
  const client = createPlatformApiClient();
  const { productId, scenarioId } = rewriteDefinition;
  persistPaidStartRecovery(getPaidPersistence(client)!, { version: 1, kind: "pending", owner, productId, scenarioId,
    idempotencyKey: "pending_rewrite", request: { productId, scenarioId, frontendId: "web_mirror",
      input: { source_text: "Saved draft", selected_gap: "Saved gap" } } });
  fetcher.mockImplementation(async (url) => {
    const path = fetchUrl(url).pathname;
    fetched.push(path);
    if (path.endsWith("runtime-config")) return sendReadyConfig([rewriteDefinition]);
    if (path.endsWith("/start")) return startResponse();
    if (path.endsWith("/session_1")) return sessionResponse({ scenario_id: scenarioId });
    if (path.endsWith("/result_1")) return resultResponse(rewriteDefinition, {
      output: { selected_gap: "Saved gap", ...rewriteFixture.response_json } });
    throw new Error("unexpected request");
  });
  makeRender(SEND_READY_MESSAGES)(<SendReadyProduct client={client} />);
  await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
  expect(screen.queryByText(/Created from previous details/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
  expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(3);
  // The host can render this rewrite, but diagnosis was omitted from the config.
  for (const name of ["Back to diagnosis", "New task"]) {
    const button = screen.getByRole<HTMLButtonElement>("button", { name });
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
  }
  expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(3);
  expect(readPaidStartRecovery(getPaidPersistence(client)!, productId)?.kind).toBe("accepted");
  expect(fetched.filter((path) => path.endsWith("/start"))).toHaveLength(1);
});
