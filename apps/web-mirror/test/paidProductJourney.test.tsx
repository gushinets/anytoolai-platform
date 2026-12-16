import { webcrypto } from "node:crypto";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { readPaidStartRecovery, persistPaidStartRecovery, prepareScenarioStart, preparePortalAuthorization, readPortalAuthorization, readPortalSession, writePortalSession } from "@anytoolai/ce-kit";
import { ProductRunPage } from "../src/products/runtime/ProductRunPage";
import { MultiModeProduct } from "../src/products/shared/MultiModeProduct";
import { createPlatformApiClient, getPlatformApiClient } from "../src/lib/apiClient";
import { getPaidPersistence, getPortalIdentity, installPortalSession, requirePortalAuthorization, synchronizePortalIdentity, tabStorage } from "../src/lib/portalSession";
import { LOCALE_STORAGE_KEY } from "../src/i18n/localeStorage";
import { beginPortalAuthorization, completePortalAuthorization, readPortalContinuation } from "../src/lib/portalAuthorization";
import { PortalIdentityBoundary } from "../src/components/PortalIdentityBoundary";
import { PortalSessionFlow } from "../src/components/PortalSessionFlow";
import { HandoffConsent } from "../src/components/HandoffConsent";
import { HANDOFF_MESSAGES } from "../src/components/handoffMessages";
import { handoffPreviewPayload } from "@anytoolai/ce-kit/test/handoffs/fixtures";
import { testProductDefinition, TEST_PRODUCT_MESSAGES_EN } from "./fixtures/testProductDefinition";
import { errorResponse, resultResponse, runtimeConfigResponse, sessionResponse, startResponse } from "./fixtures/platformResponses";
import { englishForAllLocales, makeRender } from "./support/renderWithI18n";
import { blockDraftRemoval } from "./support/draftRecovery";

import { ProposalAIProduct, proposalAiDefinition } from "../src/products/proposalAi/ProposalAIProduct";
import { PROPOSAL_AI_MESSAGES } from "../src/products/proposalAi/messages";
import { BriefDecoderProduct, briefDecoderDefinition } from "../src/products/briefDecoder/BriefDecoderProduct";
import { BRIEF_DECODER_MESSAGES } from "../src/products/briefDecoder/messages";
import { productDraftKey, saveDraftRun, saveDraftValues } from "../src/products/runtime/draftStorage";

const routerPush = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: routerPush }) }));
const render = makeRender(englishForAllLocales(TEST_PRODUCT_MESSAGES_EN));
const renderHandoff = makeRender(HANDOFF_MESSAGES);
const owner = { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" };
const token = "t".repeat(43);
const session = { consumerId: "platform-kernel", consumerPolicyRevision: 1, owner, accessToken: token, expiresAt: "2099-01-01T00:00:00Z" };
const ids = { productId: "proposal_ai", scenarioId: "proposal_ai.generate_v1" };
const scenarios = ["proposal_ai.generate_v1", "client_update_writer.update_v1", "client_update_writer.prepaid_request_v1", "client_update_writer.reply_draft_v1", "brief_decoder.decode_v1", "acceptance_builder.draft_v1", "acceptance_builder.check_v1"];
const fetcher = vi.fn<typeof fetch>();
function parseBody(body: BodyInit | null | undefined): unknown {
  if (typeof body !== "string") throw new Error("JSON string expected");
  const parsed: unknown = JSON.parse(body);
  return parsed;
}
const starts: RequestInit[] = [];
const events: unknown[] = [];
function routeFetch(scenarioId = ids.scenarioId, respondToStart: () => Response = startResponse) {
  const product = { productId: scenarioId.split(".")[0], scenarioId };
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("runtime-config")) return runtimeConfigResponse(product);
    if (path.endsWith("/start")) { starts.push(init!); return respondToStart(); }
    if (path.startsWith("/v1/scenario-sessions/")) return sessionResponse({ scenario_id: scenarioId });
    if (path.startsWith("/v1/results/")) return resultResponse(product);
    if (path === "/v1/client-events") {
      const body: unknown = parseBody(init?.body);
      events.push(body);
      return Response.json({ event_id: "event_1", event_type: "web.product_viewed" });
    }
    throw new Error("unexpected guest/quota/network request");
  });
}
beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.replaceState(null, "", "/products/proposal_ai");
  requirePortalAuthorization(true);
  installPortalSession(session);
  starts.length = 0;
  events.length = 0;
  fetcher.mockReset();
  vi.stubGlobal("fetch", fetcher);
  vi.stubEnv("NEXT_PUBLIC_PORTAL_AUTHORIZE_URL", "https://portal.invalid/ru/backend/authorize");
  routerPush.mockClear();
});
afterEach(() => { cleanup(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

it.each(scenarios)("reload restores %s with no guest or new key", async (scenarioId) => {
  routeFetch(scenarioId);
  const productId = scenarioId.split(".")[0];
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  // A network response was lost after a real logical submission; emulate a reload of its tab descriptor.
  fetcher.mockRejectedValueOnce(new TypeError("lost start response"));
  await prepareScenarioStart({ productId, scenarioId, frontendId: "web_mirror", input: { text: "frozen private input" } }, persistence).execute(client);
  const pending = readPaidStartRecovery(persistence, productId)!;
  expect(pending.kind).toBe("pending");
  const nextClient = createPlatformApiClient();
  render(<ProductRunPage definition={{ ...testProductDefinition, productId, scenarioId }} client={nextClient} />);
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(1);
  if (pending.kind !== "pending") throw new Error("pending expected");
  expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe(pending.idempotencyKey);
  expect(parseBody(starts[0].body)).toMatchObject({ input: { text: "frozen private input" } });
  expect(readPaidStartRecovery(persistence, productId)).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
  const paths = fetcher.mock.calls.map(([url]) => new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname);
  expect(paths.some((path) => path.includes("identity/guest") || path.endsWith("/quota"))).toBe(false);
});

async function submitPaidStart(scenarioId = ids.scenarioId) {
  const client = createPlatformApiClient();
  const productId = scenarioId.split(".")[0];
  render(<ProductRunPage client={client} definition={{ ...testProductDefinition, productId, scenarioId }} />);
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Original input" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  return client;
}

it.each([
  {
    scenarioId: "proposal_ai.generate_v1",
    kernelLocale: "en",
    portalLocale: "fr",
    message: "Paid access is not available for this run.",
    action: "Open product in Portal",
    section: "Mes produits",
    hint: "If you have already paid, check your access under Mes produits in your Portal account.",
    retry: "Try again",
  },
  {
    scenarioId: "brief_decoder.decode_v1",
    kernelLocale: "en",
    portalLocale: "ru",
    message: "Paid access is not available for this run.",
    action: "Open product in Portal",
    section: "Мои продукты",
    hint: "If you have already paid, check your access under Мои продукты in your Portal account.",
    retry: "Try again",
  },
  {
    scenarioId: "brief_decoder.decode_v1",
    kernelLocale: "pt",
    portalLocale: "pt",
    message: "O acesso pago não está disponível para esta execução.",
    action: "Abrir o produto no Portal",
    section: "Meus produtos",
    hint: "Se já pagou, verifique o acesso na secção «Meus produtos» da sua conta do Portal.",
    retry: "Tentar novamente",
  },
])("explains a definite paid denial for $scenarioId ($kernelLocale → $portalLocale)", async ({
  scenarioId, kernelLocale, portalLocale, message, action, section, hint, retry,
}) => {
  const productId = scenarioId.split(".")[0];
  window.localStorage.setItem(LOCALE_STORAGE_KEY, kernelLocale);
  vi.stubEnv("NEXT_PUBLIC_PORTAL_AUTHORIZE_URL", `https://portal.invalid:8443/${portalLocale}/backend/authorize`);
  routeFetch(scenarioId, () => errorResponse(403, "paid_access_denied"));
  const client = await submitPaidStart(scenarioId);

  await screen.findByText(message);
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Test result" })));
  expect(screen.getByRole("link", { name: action }).getAttribute("href"))
    .toBe(`https://portal.invalid:8443/${portalLocale}/products/${productId}?from=paid-start-denied`);
  const sectionLabel = screen.getByText(section, { selector: "[lang]" });
  expect(sectionLabel.getAttribute("lang")).toBe(portalLocale);
  expect(sectionLabel.parentElement?.textContent).toBe(hint);
  expect(sectionLabel.parentElement?.closest("[lang]")?.getAttribute("lang")).toBe(kernelLocale);
  expect(screen.queryByRole("button", { name: retry })).toBeNull();
  expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("Original input");
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Run" }).disabled).toBe(false);
  expect(readPaidStartRecovery(getPaidPersistence(client)!, productId)).toBeNull();
  expect(starts).toHaveLength(1);
});

it.each([
  undefined,
  "not a URL",
  "https://portal.invalid/ru/backend/authorize?unexpected=1",
  "https://portal.invalid/xx/backend/authorize",
])(
  "explains a paid denial with a generic account hint when the Portal URL is invalid or missing (%s)",
  async (authorizeUrl) => {
    vi.stubEnv("NEXT_PUBLIC_PORTAL_AUTHORIZE_URL", authorizeUrl);
    routeFetch(ids.scenarioId, () => errorResponse(403, "paid_access_denied"));
    await submitPaidStart();
    await screen.findByText("Paid access is not available for this run.");
    expect(screen.queryByRole("link", { name: "Open product in Portal" })).toBeNull();
    expect(screen.getByText("If you have already paid, check your access in your Portal account.")).toBeTruthy();
  },
);

it("explains temporary paid-access unavailability and retries the same prepared start", async () => {
  routeFetch(ids.scenarioId, () => errorResponse(503, "paid_access_unavailable"));
  const client = await submitPaidStart();

  await screen.findByText("We couldn't check paid access right now. Please try again.");
  expect(starts).toHaveLength(2);
  expect(screen.queryByRole("link", { name: "Open product in Portal" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("We couldn't check paid access right now. Please try again.");

  expect(starts).toHaveLength(4);
  const key = new Headers(starts[0].headers).get("Idempotency-Key");
  expect(key).toBeTruthy();
  for (const start of starts) {
    expect(new Headers(start.headers).get("Idempotency-Key")).toBe(key);
    expect(parseBody(start.body)).toEqual(parseBody(starts[0].body));
  }
  expect(readPaidStartRecovery(getPaidPersistence(client)!, ids.productId))
    .toMatchObject({ kind: "pending", idempotencyKey: key });
});

it("keeps recovering an uncertain paid start when its retry gets a paid denial", async () => {
  let loseReply = true;
  routeFetch(ids.scenarioId, () => {
    if (loseReply) {
      loseReply = false;
      throw new TypeError("lost start response");
    }
    return errorResponse(403, "paid_access_denied");
  });
  const client = await submitPaidStart();

  await screen.findByText("Could not start Test Product. Please try again.");
  expect(screen.queryByRole("link", { name: "Open product in Portal" })).toBeNull();
  expect(starts).toHaveLength(2);
  const key = new Headers(starts[0].headers).get("Idempotency-Key");
  expect(key).toBeTruthy();
  expect(new Headers(starts[1].headers).get("Idempotency-Key")).toBe(key);
  expect(parseBody(starts[1].body)).toEqual(parseBody(starts[0].body));
  expect(readPaidStartRecovery(getPaidPersistence(client)!, ids.productId))
    .toMatchObject({ kind: "pending", idempotencyKey: key });
});

it("restores the selected mode and accepted result without a start", async () => {
  const scenarioId = "acceptance_builder.check_v1";
  routeFetch(scenarioId);
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  persistPaidStartRecovery(persistence, { version: 1, owner, productId: "acceptance_builder", scenarioId, kind: "accepted", scenarioSessionId: "session_1" });
  render(<MultiModeProduct client={client} legend="Mode" name="mode" modes={[
    { id: "draft", label: "Draft", definition: { ...testProductDefinition, productId: "acceptance_builder", scenarioId: "acceptance_builder.draft_v1" } },
    { id: "check", label: "Check", definition: { ...testProductDefinition, productId: "acceptance_builder", scenarioId } },
  ]} />);
  await screen.findByText("Generated result text.");
  expect((screen.getByRole("radio", { name: "Check" }) as HTMLInputElement).checked).toBe(true);
  expect(starts).toHaveLength(0);
});

it.each(["accepted", "pending"] as const)("recovers a rejected Brief Decoder submission from %s paid recovery", async (kind) => {
  const product = { productId: briefDecoderDefinition.productId, scenarioId: briefDecoderDefinition.scenarioId };
  const briefText = "Рецепт борща: свёкла, капуста, говядина. Варить два часа.";
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const recovery = { version: 1, owner, ...product } as const;
  persistPaidStartRecovery(persistence, kind === "accepted"
    ? { ...recovery, kind, scenarioSessionId: "session_1" }
    : {
        ...recovery, kind, idempotencyKey: "original_brief_key",
        request: { ...product, frontendId: "web_mirror", input: { brief_text: briefText } },
      });
  routeFetch(product.scenarioId);
  const routed = fetcher.getMockImplementation()!;
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/runtime-config")) {
      return runtimeConfigResponse(product, {
        scenarios: [{
          scenario_id: product.scenarioId,
          version: 1,
          allowed_next_actions: ["copy_result"],
          input_renderer_hint: { renderer: "json_schema", schema_ref: "brief_decoder.decode_input_v1", schema_version: 1 },
          output_renderer_hint: { renderer: "json_schema", schema_ref: "brief_decoder.decode_output_v1", schema_version: 2 },
        }],
      });
    }
    if (path.startsWith("/v1/results/")) {
      return resultResponse(product, {
        schema_ref: "brief_decoder.decode_output_v1",
        schema_version: 2,
        output: {
          brief_text: briefText, brief: { values: {} }, questions: [],
          issues: [{ category: "missing_task_description", severity: "high", description: "Нет задачи клиента." }],
          document: { sections: [], summary: "Уточните задачу клиента." },
        },
      });
    }
    return routed(url, init);
  });
  const renderBrief = makeRender(BRIEF_DECODER_MESSAGES);
  renderBrief(<BriefDecoderProduct client={client} />);
  await screen.findByText(BRIEF_DECODER_MESSAGES.en.validation.missing_task_description);
  expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe(briefText);
  expect(readPaidStartRecovery(persistence, product.productId)).toBeNull();
  fireEvent.submit(screen.getByRole("form"));
  expect(starts).toHaveLength(kind === "accepted" ? 0 : 1);
  if (kind === "pending") {
    expect(new Headers(starts[0]!.headers).get("Idempotency-Key")).toBe("original_brief_key");
  }
});

it("retries a restored uncertain request without validating an empty product form", async () => {
  routeFetch();
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "pending", owner, ...ids, idempotencyKey: "original_key",
    request: { ...ids, frontendId: "web_mirror", input: { text: "frozen private input" } } });
  const routed = fetcher.getMockImplementation()!;
  let failures = 2;
  fetcher.mockImplementation(async (url, init) => {
    if (typeof url === "string" && url.endsWith("/start") && failures-- > 0) throw new TypeError("lost response");
    return routed(url, init);
  });
  render(<ProductRunPage client={client} definition={{ ...testProductDefinition, ...ids }} />);
  await screen.findByText("Could not start Test Product. Please try again.");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(1);
  expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("original_key");
  expect(parseBody(starts[0].body)).toMatchObject({ input: { text: "frozen private input" } });
});

it.each([
  { edited: true, blocked: false }, { edited: true, blocked: true },
  { edited: false, blocked: false }, { edited: false, blocked: true },
])("retries a rejected start with a new key only for edits (edited=$edited, blocked=$blocked)", async ({ edited, blocked }) => {
  routeFetch();
  const routed = fetcher.getMockImplementation()!;
  let rejected: RequestInit | undefined;
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/start") && !rejected) { rejected = init!; return errorResponse(429, "quota_capacity_reserved"); }
    return routed(url, init);
  });
  const client = createPlatformApiClient();
  const saved = () => readPaidStartRecovery(getPaidPersistence(client)!, ids.productId);
  const page = render(<ProductRunPage client={client} definition={{ ...testProductDefinition, ...ids }} />);
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Original input" } });
  const removal = blocked ? blockDraftRemoval(`anytoolai.paid_start.v1.${ids.productId}`) : undefined;
  try {
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
    if (blocked) expect(saved()?.kind).toBe("pending");
    else expect(saved()).toBeNull();
  } finally { removal?.mockRestore(); }
  if (edited) {
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "Edited input" } });
    expect(saved()).toBeNull();
  }
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Generated result text.");
  const originalKey = new Headers(rejected?.headers).get("Idempotency-Key");
  const retryKey = new Headers(starts[0].headers).get("Idempotency-Key");
  expect(retryKey === originalKey).toBe(!edited);
  expect(parseBody(starts[0].body)).toMatchObject({ input: { text: edited ? "Edited input" : "Original input" } });
  page.unmount();
  expect(saved()).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
});

it.each([true, false])("retries deferred rejection deletion at page exit (still blocked: %s)", async stillBlocked => {
  routeFetch(ids.scenarioId, () => errorResponse(429, "quota_capacity_reserved"));
  const removal = blockDraftRemoval(`anytoolai.paid_start.v1.${ids.productId}`);
  const client = await submitPaidStart();
  await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
  const saved = () => readPaidStartRecovery(getPaidPersistence(client)!, ids.productId);
  const previous = saved();
  expect(previous?.kind).toBe("pending");
  if (!stillBlocked) removal.mockRestore();
  fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
  if (stillBlocked) removal.mockRestore();
  fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  expect(saved()).toEqual(stillBlocked ? previous : null);
  const field = screen.getByLabelText<HTMLTextAreaElement>("Text");
  expect(field.disabled).toBe(stillBlocked);
  fireEvent.change(field, { target: { value: "Edited input" } });
  expect(saved()).toEqual(stillBlocked ? previous : null);
  expect(starts).toHaveLength(1);
});

it.each([true, false])("only releases a rejected unverified write that stayed in this document (page exit: %s)", async leftPage => {
  routeFetch(ids.scenarioId, () => errorResponse(429, "quota_capacity_reserved"));
  const key = `anytoolai.paid_start.v1.${ids.productId}`;
  const get = Storage.prototype.getItem;
  const set = Storage.prototype.setItem;
  let failVerification = false;
  const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, item) {
    if (this === sessionStorage && item === key && failVerification) throw new Error("Verification failed");
    return get.call(this, item);
  });
  const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, item, value) {
    set.call(this, item, value);
    if (this === sessionStorage && item === key) failVerification = true;
  });
  const client = await submitPaidStart();
  try {
    await screen.findByText("Browser storage is unavailable. Enable it and retry the same request.");
    expect(starts).toHaveLength(0);
  } finally {
    read.mockRestore();
    write.mockRestore();
  }
  const saved = () => readPaidStartRecovery(getPaidPersistence(client)!, ids.productId);
  const pending = saved();
  if (pending?.kind !== "pending") throw new Error("Pending write expected");
  if (leftPage) {
    fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
    fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  }
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
  expect(starts).toHaveLength(1);
  expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe(pending.idempotencyKey);
  expect(parseBody(starts[0].body)).toMatchObject({ input: pending.request.input });
  expect(saved()).toEqual(leftPage ? pending : null);
  expect(screen.getByLabelText<HTMLTextAreaElement>("Text").disabled).toBe(leftPage);
});

it("keeps an uncertain paid key when a later attempt gets a definite capacity rejection", async () => {
  routeFetch();
  const routed = fetcher.getMockImplementation()!;
  const attempts: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/start")) {
      attempts.push(init!);
      if (attempts.length === 1) throw new TypeError("lost response");
      if (attempts.length === 2) return errorResponse(429, "quota_capacity_reserved");
    }
    return routed(url, init);
  });
  const client = createPlatformApiClient();
  render(<ProductRunPage client={client} definition={{ ...testProductDefinition, ...ids }} />);
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "Original input" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
  const pending = readPaidStartRecovery(getPaidPersistence(client)!, ids.productId);
  expect(pending).toMatchObject({ kind: "pending", idempotencyKey: new Headers(attempts[0].headers).get("Idempotency-Key") });
  expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("Generated result text.");
  expect(new Set(attempts.map((attempt) => new Headers(attempt.headers).get("Idempotency-Key"))).size).toBe(1);
});

it("opens an explicit result deep link with no new paid start", async () => {
  routeFetch();
  render(<ProductRunPage client={createPlatformApiClient()} definition={{ ...testProductDefinition, ...ids }} attachSessionId="session_1" />);
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(0);
});

it("refuses a new send when tab persistence is unavailable, while result reads still work", async () => {
  routeFetch();
  const client = createPlatformApiClient();
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("storage denied"); });
  const view = render(<ProductRunPage client={client} definition={{ ...testProductDefinition, ...ids }} />);
  fireEvent.change(await screen.findByLabelText("Text"), { target: { value: "private input" } });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
  await screen.findByText("Browser storage is unavailable. Enable it and retry the same request.");
  expect(starts).toHaveLength(0);
  view.unmount();
  render(<ProductRunPage client={client} definition={{ ...testProductDefinition, ...ids }} attachSessionId="session_1" />);
  await screen.findByText("Generated result text.");
});

it("rebuilds clients on reauthorization, preserving same-owner recovery and clearing different-owner data", async () => {
  routeFetch();
  const client = getPlatformApiClient();
  expect(getPlatformApiClient()).toBe(client);
  const persistence = getPaidPersistence(client)!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...ids, scenarioSessionId: "session_1" });
  requirePortalAuthorization();
  installPortalSession({ ...session, accessToken: "n".repeat(43) });
  expect(getPlatformApiClient()).not.toBe(client);
  expect(readPaidStartRecovery(getPaidPersistence(getPlatformApiClient())!, ids.productId)?.kind).toBe("accepted");
  installPortalSession({ ...session, owner: { ...owner, userId: "22222222-2222-2222-2222-222222222222" } });
  expect(readPaidStartRecovery(getPaidPersistence(getPlatformApiClient())!, ids.productId)).toBeNull();
});

it.each(["backend_delegation_expired", "backend_parent_authority_invalid"])("handles %s without guest fallback", async (code) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...ids, scenarioSessionId: "session_1" });
  fetcher.mockResolvedValue(errorResponse(401, code));
  await client.request({ path: "/v1/scenario-sessions/session_1" });
  expect(getPortalIdentity().kind).toBe("required");
  expect(readPaidStartRecovery(persistence, ids.productId)?.kind ?? null).toBe(code === "backend_delegation_expired" ? "accepted" : null);
  expect(fetcher).toHaveBeenCalledOnce();
});

it("removes displayed private results and discards late replies on logout", async () => {
  routeFetch();
  render(<PortalIdentityBoundary>{(client) => <ProductRunPage client={client} definition={{ ...testProductDefinition, ...ids }} attachSessionId="session_1" />}</PortalIdentityBoundary>);
  await screen.findByText("Generated result text.");
  act(() => { requirePortalAuthorization(true); });
  expect(screen.queryByText("Generated result text.")).toBeNull();
  expect(await screen.findByText("Sign in again to continue the same operation.")).toBeTruthy();
  let resolve!: (response: Response) => void;
  act(() => installPortalSession(session));
  const old = getPlatformApiClient();
  fetcher.mockReturnValueOnce(new Promise<Response>((done) => { resolve = done; }));
  const late = old.request({ path: "/v1/scenario-sessions/session_1" });
  act(() => installPortalSession({ ...session, owner: { ...owner, userId: "22222222-2222-2222-2222-222222222222" } }));
  await act(async () => { resolve(sessionResponse()); });
  expect(await late).toEqual({ ok: false, error: { type: "aborted" } });
});

it("restarts a lost exchange while retaining the original frozen request/key and continuation", async () => {
  const client = createPlatformApiClient();
  fetcher.mockRejectedValue(new TypeError("lost response"));
  await prepareScenarioStart({ ...ids, frontendId: "web_mirror", input: { text: "private" } }, getPaidPersistence(client)).execute(client);
  const original = readPaidStartRecovery(getPaidPersistence(client)!, ids.productId);
  const target = "/products/proposal_ai?session=session_1";
  const first = new URL(await beginPortalAuthorization(target));
  fetcher.mockRejectedValueOnce(new TypeError("lost exchange response"));
  await expect(completePortalAuthorization(`#code=${"c".repeat(43)}&state=${first.searchParams.get("state")}`)).rejects.toThrow();
  expect(readPortalContinuation()).toBe(target);
  const second = new URL(await beginPortalAuthorization(target));
  expect(second.searchParams.get("state")).not.toBe(first.searchParams.get("state"));
  fetcher.mockResolvedValue(Response.json({ schema_version: 2, consumer_id: "platform-kernel", consumer_policy_revision: 1, token_type: "Bearer", tenant_id: owner.tenantId, region: owner.region,
    user_id: owner.userId, expires_at: session.expiresAt, access_token: token }));
  expect(await completePortalAuthorization(`#code=${"d".repeat(43)}&state=${second.searchParams.get("state")}`)).toBe(target);
  expect(readPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, ids.productId)).toEqual(original);
});

it("rejects invalid callback state without exchanging any credential", async () => {
  await preparePortalAuthorization(tabStorage, "/products/proposal_ai", getPortalIdentity().custodyId!, webcrypto as Crypto);
  await expect(completePortalAuthorization(`#code=${"c".repeat(43)}&state=invalid`)).rejects.toThrow();
  expect(fetcher).not.toHaveBeenCalled();
});

it("refuses a locally expired token before a new request and preserves the original recovery", async () => {
  routeFetch();
  vi.useFakeTimers();
  try {
    installPortalSession({ ...session, expiresAt: new Date(Date.now() + 1000).toISOString() });
    const client = getPlatformApiClient();
    const persistence = getPaidPersistence(client)!;
    persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...ids, scenarioSessionId: "session_1" });
    vi.advanceTimersByTime(1001);
    expect(await client.request({ path: "/v1/scenario-sessions/session_1" })).toEqual({ ok: false, error: { type: "aborted" } });
    expect(fetcher).not.toHaveBeenCalled();
    expect(getPortalIdentity().kind).toBe("required");
    installPortalSession(session);
    expect(readPaidStartRecovery(getPaidPersistence(getPlatformApiClient())!, ids.productId)?.kind).toBe("accepted");
  } finally { vi.useRealTimers(); }
});

it("ignores a successful exchange completed after explicit logout", async () => {
  const authorization = await preparePortalAuthorization(tabStorage, "/products/proposal_ai", getPortalIdentity().custodyId!, webcrypto as Crypto);
  let resolve!: (response: Response) => void;
  fetcher.mockReturnValue(new Promise<Response>((done) => { resolve = done; }));
  const result = completePortalAuthorization(`#code=${"c".repeat(43)}&state=${authorization.state}`);
  requirePortalAuthorization(true);
  resolve(Response.json({ schema_version: 2, consumer_id: "platform-kernel", consumer_policy_revision: 1, token_type: "Bearer", tenant_id: owner.tenantId, region: owner.region,
    user_id: owner.userId, expires_at: session.expiresAt, access_token: token }));
  await expect(result).rejects.toThrow();
  expect(getPortalIdentity().kind).toBe("required");
});

it.each([false, true])("ignores a first-login callback after a newer document signs in and out (logout write refused: %s)", async (refused) => {
  requirePortalAuthorization(true);
  const authorization = await preparePortalAuthorization(tabStorage, "/products/proposal_ai", getPortalIdentity().custodyId!, webcrypto as Crypto);
  let finish!: (response: Response) => void;
  fetcher.mockReturnValue(new Promise<Response>((resolve) => { finish = resolve; }));
  const exchange = completePortalAuthorization(`#code=${"c".repeat(43)}&state=${authorization.state}`);
  await waitFor(() => expect(finish).toBeDefined());
  const generation = getPortalIdentity().generation;
  const initialMode = tabStorage.getItem("anytoolai.portal_mode.v1");
  // Separate module memory models a newer document while the callback stays in BFCache.
  vi.resetModules();
  const newer = await import("../src/lib/portalSession");
  newer.installPortalSession(session);
  if (refused) vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("quota exceeded"); });
  newer.requirePortalAuthorization(true);
  expect(getPortalIdentity()).toMatchObject({ kind: "required", owner: null, generation });
  finish(Response.json({ schema_version: 2, consumer_id: "platform-kernel", consumer_policy_revision: 1, token_type: "Bearer", tenant_id: owner.tenantId, region: owner.region,
    user_id: owner.userId, expires_at: session.expiresAt, access_token: token }));
  await expect(exchange).rejects.toThrow("portal_exchange_failed");
  expect(tabStorage.getItem("anytoolai.portal_mode.v1")).not.toBe(initialMode);
  expect(readPortalSession(tabStorage, "platform-kernel")).toBeNull();
  expect(getPortalIdentity()).toMatchObject({ kind: "required", owner: null });
});

it("refuses an old authorization callback when the newer document has already signed out before exchange", async () => {
  requirePortalAuthorization(true);
  const launch = new URL(await beginPortalAuthorization("/products/proposal_ai"));
  vi.resetModules();
  const newer = await import("../src/lib/portalSession");
  newer.installPortalSession(session);
  newer.requirePortalAuthorization(true);
  fetcher.mockResolvedValue(Response.json({ schema_version: 2, consumer_id: "platform-kernel", consumer_policy_revision: 1, token_type: "Bearer", tenant_id: owner.tenantId, region: owner.region,
    user_id: owner.userId, expires_at: session.expiresAt, access_token: token }));
  await expect(completePortalAuthorization(`#code=${"c".repeat(43)}&state=${launch.searchParams.get("state")}`)).rejects.toThrow();
  expect(fetcher).not.toHaveBeenCalled();
  expect(readPortalSession(tabStorage, "platform-kernel")).toBeNull();
});

it("refuses a suspended launch without overwriting a newer document's authorization", async () => {
  let finish!: (value: ArrayBuffer) => void;
  vi.spyOn(crypto.subtle, "digest").mockImplementationOnce(() => new Promise<ArrayBuffer>((resolve) => { finish = resolve; }));
  const older = beginPortalAuthorization("/products/proposal_ai");
  vi.resetModules();
  const newer = await import("../src/lib/portalAuthorization");
  const launch = new URL(await newer.beginPortalAuthorization("/products/client_update_writer"));
  finish(new ArrayBuffer(32));
  await expect(older).rejects.toThrow("portal_authorization_invalid");
  expect(readPortalAuthorization(tabStorage)).toMatchObject({ state: launch.searchParams.get("state"), returnTarget: "/products/client_update_writer" });
});

it("invalidates an old client after another document returns to the identical authorized token and owner", async () => {
  const client = createPlatformApiClient();
  const initial = tabStorage.getItem("anytoolai.portal_mode.v1");
  vi.resetModules();
  const newer = await import("../src/lib/portalSession");
  newer.requirePortalAuthorization(true);
  newer.installPortalSession(session);
  expect(readPortalSession(tabStorage, "platform-kernel")).toEqual(session);
  expect(tabStorage.getItem("anytoolai.portal_mode.v1")).not.toBe(initial);
  expect(await client.request({ path: "/v1/scenario-sessions/session_1" })).toEqual({ ok: false, error: { type: "aborted" } });
  expect(fetcher).not.toHaveBeenCalled();
});

it.each([undefined, "", 7])("requires reauthorization for legacy or invalid custody %s without deleting recovery", (custodyId) => {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "pending", owner, ...ids, idempotencyKey: "original_key",
    request: { ...ids, frontendId: "web_mirror", input: { text: "Frozen input" } } });
  const saved = readPaidStartRecovery(persistence, ids.productId);
  tabStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner, custodyId }));
  expect(synchronizePortalIdentity()).toMatchObject({ kind: "required", owner, custodyId: null });
  requirePortalAuthorization();
  installPortalSession(session);
  expect(readPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, ids.productId)).toEqual(saved);
});

it.each(["custody", "token"])("refuses silently lost %s writes before authorizing a client", (lost) => {
  const setItem = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
    if (key === (lost === "custody" ? "anytoolai.portal_mode.v1" : "anytoolai.portal_session.v1")) return;
    setItem.call(this, key, value);
  });
  expect(() => installPortalSession(session)).toThrow("portal_storage_unavailable");
  expect(synchronizePortalIdentity().kind).toBe("required");
  expect(readPortalSession(tabStorage, "platform-kernel")).toBeNull();
});

it.each(["different owner", "renewed token", "logout"])("ignores late exchange after another document installs %s without a browser event", async (change) => {
  requirePortalAuthorization();
  const authorization = await preparePortalAuthorization(tabStorage, "/products/proposal_ai", getPortalIdentity().custodyId!, webcrypto as Crypto);
  let finish!: (response: Response) => void;
  fetcher.mockReturnValue(new Promise<Response>((resolve) => { finish = resolve; }));
  const exchange = completePortalAuthorization(`#code=${"c".repeat(43)}&state=${authorization.state}`);
  await waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
  const generation = getPortalIdentity().generation;
  const nextOwner = change === "different owner" ? { ...owner, userId: "22222222-2222-2222-2222-222222222222" } : owner;
  const nextSession = { ...session, owner: nextOwner, accessToken: "n".repeat(43) };
  if (change === "logout") {
    tabStorage.removeItem("anytoolai.portal_session.v1");
    tabStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner: null, custodyId: "logout_document_custody" }));
  } else {
    writePortalSession(tabStorage, nextSession);
    tabStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner: nextOwner, custodyId: "newer_document_custody" }));
  }
  const recovery = { version: 1, kind: "accepted", owner: nextOwner, ...ids, scenarioSessionId: "new_document_session" };
  const recoveryKey = `anytoolai.paid_start.v1.${ids.productId}`;
  tabStorage.setItem(recoveryKey, JSON.stringify(recovery));
  expect(getPortalIdentity().generation).toBe(generation);
  finish(Response.json({ schema_version: 2, consumer_id: "platform-kernel", consumer_policy_revision: 1, token_type: "Bearer", tenant_id: owner.tenantId, region: owner.region,
    user_id: owner.userId, expires_at: session.expiresAt, access_token: token }));
  await expect(exchange).rejects.toThrow("portal_exchange_failed");
  expect(readPortalSession(tabStorage, "platform-kernel")).toEqual(change === "logout" ? null : nextSession);
  expect(tabStorage.getItem(recoveryKey)).toBe(JSON.stringify(recovery));
  expect(getPortalIdentity().generation).toBeGreaterThan(generation);
});

it.each(["pageshow", "focus"])("callback reconciles custody on %s while its exchange is suspended", async (event) => {
  requirePortalAuthorization();
  const authorization = await preparePortalAuthorization(tabStorage, "/products/proposal_ai", getPortalIdentity().custodyId!, webcrypto as Crypto);
  window.history.replaceState(null, "", `/portal-session/callback#code=${"c".repeat(43)}&state=${authorization.state}`);
  let finish!: (response: Response) => void;
  fetcher.mockImplementation(() => {
    expect(window.location.hash).toBe("");
    return new Promise<Response>((resolve) => { finish = resolve; });
  });
  render(<PortalSessionFlow callback />);
  await waitFor(() => expect(finish).toBeDefined());
  const nextSession = { ...session, owner: { ...owner, userId: "22222222-2222-2222-2222-222222222222" }, accessToken: "n".repeat(43) };
  writePortalSession(tabStorage, nextSession);
  tabStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner: nextSession.owner, custodyId: "newer_document_custody" }));
  act(() => { window.dispatchEvent(event === "pageshow" ? new PageTransitionEvent(event, { persisted: true }) : new Event(event)); });
  expect(getPortalIdentity()).toMatchObject({ kind: "authorized", session: nextSession });
  await act(async () => { finish(Response.json({ schema_version: 2, consumer_id: "platform-kernel", consumer_policy_revision: 1, token_type: "Bearer", tenant_id: owner.tenantId, region: owner.region,
    user_id: owner.userId, expires_at: session.expiresAt, access_token: token })); });
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(readPortalSession(tabStorage, "platform-kernel")).toEqual(nextSession);
  expect(fetcher).toHaveBeenCalledOnce();
});

it("removes the token and frozen inputs on logout even when new storage writes are refused", () => {
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "pending", owner, ...ids, idempotencyKey: "original_key",
    request: { ...ids, frontendId: "web_mirror", input: { text: "private" } } });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("quota exceeded"); });
  requirePortalAuthorization(true);
  expect(window.sessionStorage.getItem("anytoolai.portal_session.v1")).toBeNull();
  expect(readPaidStartRecovery(persistence, ids.productId)).toBeNull();
});

it.each([false, true])("accepts paid handoff without a guest and preserves unresolved target recovery (%s)", async (hasPending) => {
  const preview = handoffPreviewPayload();
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  const pending = { version: 1 as const, kind: "pending" as const, owner, productId: "freelancer_demo", scenarioId: "scenario_1", idempotencyKey: "original_key",
    request: { productId: "freelancer_demo", scenarioId: "scenario_1", frontendId: "web_mirror", input: { text: "Frozen input" } } };
  if (hasPending) persistPaidStartRecovery(persistence, pending);
  fetcher.mockImplementation(async (url) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("/accept")) return Response.json({ ...preview, status: "accepted", target_scenario_session_id: "target_session", target_job_id: "target_job" });
    if (path === "/v1/handoffs/token_abc") return Response.json(preview);
    throw new Error("unexpected guest request");
  });
  renderHandoff(<HandoffConsent client={createPlatformApiClient()} handoffToken="token_abc" canOpenTarget={() => true} />);
  fireEvent.click(await screen.findByRole("button", { name: "Accept" }));
  await waitFor(() => expect(routerPush).toHaveBeenCalledOnce());
  const acceptedCall = fetcher.mock.calls.find(([url]) => (typeof url === "string" ? url : url instanceof URL ? url.href : url.url).endsWith("/accept"))!;
  expect(parseBody(acceptedCall[1]?.body)).not.toHaveProperty("guest_id");
  expect(new Headers(acceptedCall[1]?.headers).get("Authorization")).toBe(`Bearer ${token}`);
  expect(readPaidStartRecovery(persistence, "freelancer_demo")).toMatchObject(hasPending ? pending : { kind: "accepted", scenarioSessionId: "target_session" });
});

it("quarantines a Step 8 token while retaining the exact uncertain start across same-owner V2 authorization", async () => {
  const client = createPlatformApiClient();
  const original = { request: { ...ids, frontendId: "web", input: { text: "frozen before cutover" } }, idempotencyKey: "original_cutover_key" };
  const recovery = { version: 1, kind: "pending", owner, ...ids, idempotencyKey: original.idempotencyKey, request: original.request } as const;
  persistPaidStartRecovery(getPaidPersistence(client)!, recovery);
  window.sessionStorage.setItem("anytoolai.portal_session.v1", JSON.stringify({ version: 1, owner, accessToken: "old".repeat(15), expiresAt: session.expiresAt }));
  expect(synchronizePortalIdentity()).toMatchObject({ kind: "required", owner });
  expect(() => createPlatformApiClient()).toThrow("portal_authorization_required");
  requirePortalAuthorization();
  installPortalSession({ ...session, accessToken: "n".repeat(43) });
  const restored = readPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, ids.productId);
  expect(restored).toEqual(recovery);
  const sends: RequestInit[] = [];
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.endsWith("runtime-config")) return runtimeConfigResponse(ids);
    if (path.endsWith("/start")) { sends.push(init!); return startResponse(); }
    if (path.startsWith("/v1/scenario-sessions/")) return sessionResponse({ scenario_id: ids.scenarioId });
    if (path.startsWith("/v1/results/")) return resultResponse(ids);
    throw new Error("unexpected request after cutover");
  });
  render(<ProductRunPage client={createPlatformApiClient()} definition={{ ...testProductDefinition, ...ids }} />);
  await screen.findByText("Generated result text.");
  expect(sends).toHaveLength(1);
  expect(new Headers(sends[0].headers).get("Idempotency-Key")).toBe(original.idempotencyKey);
  expect(parseBody(sends[0].body)).toMatchObject({ input: { text: "frozen before cutover" } });
});


it("uses the configured consumer throughout authorization and tab restoration", async () => {
  vi.stubGlobal("crypto", webcrypto);
  const originalClient = createPlatformApiClient();
  const persistence = getPaidPersistence(originalClient)!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "pending", owner, ...ids,
    idempotencyKey: "original_key", request: { ...ids, frontendId: "web_mirror", input: { text: "Frozen input" } } });
  const pending = readPaidStartRecovery(persistence, ids.productId);
  vi.stubEnv("NEXT_PUBLIC_PORTAL_CONSUMER_ID", "custom-kernel");
  const launch = new URL(await beginPortalAuthorization("/products/proposal_ai"));
  expect(launch.searchParams.get("consumer_id")).toBe("custom-kernel");
  fetcher.mockResolvedValueOnce(Response.json({ schema_version: 2, consumer_id: "custom-kernel", consumer_policy_revision: 2,
    token_type: "Bearer", tenant_id: owner.tenantId, region: owner.region, user_id: owner.userId,
    access_token: session.accessToken, expires_at: session.expiresAt }));
  await expect(completePortalAuthorization(`#code=${"c".repeat(43)}&state=${launch.searchParams.get("state")}`)).resolves.toBe("/products/proposal_ai");
  expect(synchronizePortalIdentity()).toMatchObject({ kind: "authorized", session: { consumerId: "custom-kernel" } });
  expect(readPaidStartRecovery(getPaidPersistence(createPlatformApiClient())!, ids.productId)).toEqual(pending);
});

it("rejects foreign audience before changing custody or clearing private recovery", () => {
  const persistence = getPaidPersistence(createPlatformApiClient())!;
  persistPaidStartRecovery(persistence, { version: 1, kind: "pending", owner, ...ids,
    idempotencyKey: "original_key", request: { ...ids, frontendId: "web_mirror", input: { text: "Frozen input" } } });
  const saved = JSON.stringify(window.sessionStorage);
  expect(() => installPortalSession({ ...session, consumerId: "foreign-backend", owner: { ...owner,
    userId: "22222222-2222-2222-2222-222222222222" } })).toThrow("portal_consumer_mismatch");
  expect(JSON.stringify(window.sessionStorage)).toBe(saved);
  writePortalSession(tabStorage, { ...session, consumerId: "foreign-backend" });
  expect(synchronizePortalIdentity()).toMatchObject({ kind: "required", owner });
  expect(readPaidStartRecovery(persistence, ids.productId)?.kind).toBe("pending");
});


it.each(["fresh", "accepted", "pending", "pending-newer-draft"] as const)("completes paid semantic rejection from %s without retaining dead recovery", async (origin) => {
  const renderProposal = makeRender(PROPOSAL_AI_MESSAGES);
  const rejected = { ...proposalAiDefinition.emptyValues, taskText: "hello", freelancerPositioning: "hello" };
  const corrected = { ...rejected, taskText: "Write a bakery landing page.", freelancerPositioning: "I write landing pages." };
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  const key = productDraftKey(ids.productId, proposalAiDefinition.messageScope, owner);
  if (origin !== "fresh") {
    saveDraftValues(key, origin === "pending-newer-draft" ? corrected : rejected);
    if (origin === "accepted") {
      saveDraftRun(key, { scenarioSessionId: "session_1", input: rejected });
      persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner, ...ids, scenarioSessionId: "session_1" });
    } else {
      persistPaidStartRecovery(persistence, { version: 1, kind: "pending", owner, ...ids, idempotencyKey: "rejected_key",
        request: { ...ids, frontendId: "web_mirror", input: proposalAiDefinition.toInput(rejected) } });
    }
  }
  routeFetch();
  const routed = fetcher.getMockImplementation()!;
  let results = 0;
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    if (path.startsWith("/v1/results/")) {
      results += 1;
      return resultResponse(ids, { output: results === 1 ? {
        text: "Internal clarification.",
        gaps: ["missing_task_description", "missing_profile_information"].map((category) => ({ category, description: "Missing input", severity: "high" })),
      } : { text: "Corrected paid proposal." } });
    }
    return routed(url, init);
  });
  const first = renderProposal(<ProposalAIProduct client={client} />);
  if (origin === "fresh") {
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: rejected.taskText } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: rejected.freelancerPositioning } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
  }
  if (origin !== "pending-newer-draft") {
    await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
    expect(screen.getByText(PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information)).toBeTruthy();
    fireEvent.submit(screen.getByRole("form"));
  } else {
    await waitFor(() => expect(readPaidStartRecovery(persistence, ids.productId)).toBeNull());
    expect(screen.queryByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description)).toBeNull();
    expect(screen.queryByText(PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information)).toBeNull();
    expect((screen.getByLabelText(/^Describe the task/) as HTMLTextAreaElement).value).toBe(corrected.taskText);
  }
  expect(readPaidStartRecovery(persistence, ids.productId)).toBeNull();
  expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
  const startsBefore = origin === "accepted" ? 0 : 1;
  expect(starts).toHaveLength(startsBefore);
  const rejectedKey = starts[0] ? new Headers(starts[0].headers).get("Idempotency-Key") : null;
  first.unmount();
  renderProposal(<ProposalAIProduct client={createPlatformApiClient()} />);
  await screen.findByRole("form");
  expect(results).toBe(1);
  expect(starts).toHaveLength(startsBefore);
  fireEvent.change(screen.getByLabelText(/^Describe the task/), { target: { value: corrected.taskText } });
  fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: corrected.freelancerPositioning } });
  fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
  await screen.findByText("Corrected paid proposal.");
  expect(starts).toHaveLength(startsBefore + 1);
  expect(new Headers(starts.at(-1)!.headers).get("Idempotency-Key")).not.toBe(rejectedKey);
  expect(parseBody(starts.at(-1)!.body)).toMatchObject({ input: proposalAiDefinition.toInput(corrected), guest_id: null });
});

it.each(["Edited input", "", "Original input"])("blocked capacity removal then edit %s followed by pagehide → Retry replays only the original key", async edited => {
  routeFetch(ids.scenarioId, () => starts.length === 1 ? errorResponse(429, "quota_capacity_reserved") : startResponse());
  const removal = blockDraftRemoval(`anytoolai.paid_start.v1.${ids.productId}`);
  const client = await submitPaidStart();
  await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
  const field = screen.getByLabelText<HTMLTextAreaElement>("Text");
  expect(field.disabled).toBe(false);
  fireEvent.change(field, { target: { value: edited } });
  expect(field.value).toBe(edited);
  const saved = () => readPaidStartRecovery(getPaidPersistence(client)!, ids.productId);
  const previous = saved();
  expect(previous?.kind).toBe("pending");
  fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
  removal.mockRestore();
  fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  expect(saved()).toEqual(previous);
  expect(field.disabled).toBe(true);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Run" }).disabled).toBe(true);
  const retry = screen.getByRole<HTMLButtonElement>("button", { name: "Try again" });
  expect(retry.disabled).toBe(false);
  await act(async () => { fireEvent.click(retry); });
  expect(starts).toHaveLength(2);
  expect(starts[1].body).toEqual(starts[0].body);
  expect(new Headers(starts[1].headers).get("Idempotency-Key")).toBe(new Headers(starts[0].headers).get("Idempotency-Key"));
  await screen.findByText("Generated result text.");
});
it("silent failed removal on definite 429 may not let a stale request reclaim a dismissed session", async () => {
  routeFetch(ids.scenarioId, () => starts.length === 1 ? errorResponse(429, "quota_capacity_reserved") : startResponse());
  const key = `anytoolai.paid_start.v1.${ids.productId}`;
  const base = Storage.prototype.removeItem;
  const removal = vi.spyOn(Storage.prototype, "removeItem").mockImplementation(function (this: Storage, item) {
    if (this === sessionStorage && item === key) return;
    return base.call(this, item);
  });
  const client = await submitPaidStart();
  await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
  const saved = () => readPaidStartRecovery(getPaidPersistence(client)!, ids.productId);
  expect(saved()?.kind).toBe("pending");
  fireEvent(window, new PageTransitionEvent("pagehide", { persisted: true }));
  removal.mockRestore();
  expect(saved()?.kind).toBe("pending");
  // Another document has since recovered the request, seen the result and cleared it.
  window.sessionStorage.removeItem(key);
  fireEvent(window, new PageTransitionEvent("pageshow", { persisted: true }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Try again" })); });
  expect(starts).toHaveLength(1);
  expect(saved()).toBeNull();
});
