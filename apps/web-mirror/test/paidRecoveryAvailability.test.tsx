import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { persistPaidStartRecovery, readPaidStartRecovery } from "@anytoolai/ce-kit";
import { createPlatformApiClient } from "../src/lib/apiClient";
import { getPaidPersistence, installPortalSession, requirePortalAuthorization } from "../src/lib/portalSession";
import { ProductRunPage } from "../src/products/runtime/ProductRunPage";
import { testProductDefinition, TEST_PRODUCT_IDS, TEST_PRODUCT_MESSAGES_EN } from "./fixtures/testProductDefinition";
import { errorResponse, resultResponse, runtimeConfigResponse, sessionResponse, startResponse } from "./fixtures/platformResponses";
import { englishForAllLocales, makeRender } from "./support/renderWithI18n";

const render = makeRender(englishForAllLocales(TEST_PRODUCT_MESSAGES_EN));
const owner = { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" };
const request = { ...TEST_PRODUCT_IDS, frontendId: "web_mirror", input: { text: "Frozen original input" } };
const fetcher = vi.fn<typeof fetch>();
const starts: RequestInit[] = [];
const paths: string[] = [];

beforeEach(() => {
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/products/test_product");
  requirePortalAuthorization(true);
  installPortalSession({ consumerId: "platform-kernel", consumerPolicyRevision: 1, owner, accessToken: "t".repeat(43), expiresAt: "2099-01-01T00:00:00Z" });
  starts.length = 0;
  paths.length = 0;
  fetcher.mockReset();
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function setup(
  kind: "fresh" | "pending" | "accepted", runtime: () => Response | Promise<Response>,
  output: Record<string, unknown> = {}, failure?: "start" | "poll" | "artifact",
) {
  const client = createPlatformApiClient();
  const persistence = getPaidPersistence(client)!;
  if (kind !== "fresh") {
    persistPaidStartRecovery(persistence, kind === "pending"
      ? { version: 1, kind, owner, ...TEST_PRODUCT_IDS, idempotencyKey: "original_key", request }
      : { version: 1, kind, owner, ...TEST_PRODUCT_IDS, scenarioSessionId: "session_1" });
  }
  let polls = 0;
  let reads = 0;
  fetcher.mockImplementation(async (url, init) => {
    const path = new URL(typeof url === "string" ? url : url instanceof URL ? url.href : url.url).pathname;
    paths.push(path);
    if (path.endsWith("runtime-config")) return runtime();
    if (path.endsWith("/start")) {
      starts.push(init!);
      if (failure === "start" && starts.length <= 2) throw new TypeError("Lost start response");
      return startResponse();
    }
    if (path.startsWith("/v1/scenario-sessions/")) {
      if (failure === "poll" && polls++ === 0) return errorResponse(503, "temporarily_unavailable");
      return sessionResponse({ scenario_id: TEST_PRODUCT_IDS.scenarioId });
    }
    if (path.startsWith("/v1/results/")) {
      if (failure === "artifact" && reads++ === 0) return errorResponse(503, "temporarily_unavailable");
      return resultResponse(TEST_PRODUCT_IDS, output);
    }
    throw new Error("Unexpected request: " + path);
  });
  return { client, persistence };
}

const unavailable = [
  { name: "disabled product", runtime: () => errorResponse(404, "product_not_found") },
  { name: "unavailable config", runtime: () => errorResponse(503, "runtime_unavailable") },
  { name: "removed scenario", runtime: () => runtimeConfigResponse(TEST_PRODUCT_IDS, { scenarios: [] }) },
  { name: "disabled frontend", runtime: () => runtimeConfigResponse(TEST_PRODUCT_IDS, {
    frontends: [{ frontend_id: "web_mirror", type: "web", enabled: false }],
  }) },
];

it.each(["pending", "accepted"] as const)("recovers %s with available config (control)", async (kind) => {
  const { client } = setup(kind, () => runtimeConfigResponse(TEST_PRODUCT_IDS));
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
});

it.each(unavailable.flatMap((config) => (["pending", "accepted"] as const).map((kind) => ({ ...config, kind }))))(
  "recovers $kind with $name without enabling a new run", async ({ kind, runtime }) => {
    const { client, persistence } = setup(kind, runtime);
    render(<ProductRunPage client={client} definition={testProductDefinition} />);
    await screen.findByText("Generated result text.");
    expect(paths).toContain("/v1/scenario-sessions/session_1");
    expect(paths).toContain("/v1/results/result_1");
    expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
    if (kind === "pending") {
      expect(new Headers(starts[0].headers).get("Idempotency-Key")).toBe("original_key");
      const body = starts[0].body;
      if (typeof body !== "string") throw new Error("Expected the original JSON request");
      const submitted: unknown = JSON.parse(body);
      expect(submitted).toMatchObject({ input: request.input });
    }
    expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "New task" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(screen.getByRole("form"));
    expect(starts).toHaveLength(kind === "pending" ? 1 : 0);
  },
);

it.each((["pending", "accepted"] as const).flatMap((kind) => [
  { kind, output: { schema_ref: "another_product.output_v1" } },
  { kind, output: { schema_version: 2 } },
]))("rejects an incompatible result when restoring $kind without config: $output", async ({ kind, output }) => {
  const { client } = setup(kind, () => errorResponse(404, "product_not_found"), output);
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  await screen.findByText(TEST_PRODUCT_MESSAGES_EN.run.runFailed);
  expect(screen.queryByText("Generated result text.")).toBeNull();
});

it("keeps an unavailable product closed without an existing operation", async () => {
  fetcher.mockResolvedValue(errorResponse(404, "product_not_found"));
  render(<ProductRunPage client={createPlatformApiClient()} definition={testProductDefinition} />);
  await screen.findByText("Test Product is unavailable right now. Please reload the page.");
  expect(screen.queryByLabelText("Text")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it.each([
  ["pending", "start"], ["pending", "poll"], ["pending", "artifact"],
  ["accepted", "poll"], ["accepted", "artifact"],
] as const)("keeps the original %s schema across settings changes before a %s retry", async (kind, failure) => {
  let offline = true;
  const updated = { ...TEST_PRODUCT_IDS, outputSchema: { schemaRef: "test_product.output_v2", schemaVersion: 2 } };
  const { client } = setup(kind, () => offline ? errorResponse(503, "unavailable") : runtimeConfigResponse(updated), {}, failure);
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  const retry = await screen.findByRole("button", { name: "Try again" });
  offline = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry loading settings" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Retry loading settings" })).toBeNull());
  fireEvent.click(retry);
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(kind === "accepted" ? 0 : failure === "start" ? 3 : 1);
});

it.each((["fresh", "pending", "accepted"] as const).flatMap(kind =>
  ["lost", "moved", "unfocused"].map(focus => ({ kind, focus })),
))("restores only lost settings retry focus after a second 503 ($kind, $focus)", async ({ kind, focus }) => {
  let finish!: (response: Response) => void;
  const delayed = new Promise<Response>(resolve => { finish = resolve; });
  const unavailable = () => errorResponse(503, "runtime_unavailable");
  let attempts = 0;
  const { client } = setup(kind, () => {
    if (++attempts === 1) return unavailable();
    return attempts === 2 ? delayed : runtimeConfigResponse(TEST_PRODUCT_IDS);
  });
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  const name = kind === "fresh" ? "Try again" : "Retry loading settings";
  if (kind !== "fresh") await screen.findByText("Generated result text.");
  const retry = await screen.findByRole<HTMLButtonElement>("button", { name });
  const reads = paths.length;
  expect(document.activeElement).not.toBe(retry);
  if (focus !== "unfocused") retry.focus();
  else if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
  fireEvent.click(retry);
  await waitFor(() => expect(attempts).toBe(2));
  if (kind === "fresh") expect(retry.isConnected).toBe(false);
  else expect(retry.disabled).toBe(true);
  const language = screen.getByLabelText("Language");
  if (focus === "moved") language.focus();
  else if (document.activeElement === retry) {
    // jsdom can keep focus on a disabled button after Chromium would have dropped it.
    document.body.tabIndex = -1;
    document.body.focus();
    document.body.removeAttribute("tabindex");
  }
  await act(async () => finish(unavailable()));
  const next = screen.getByRole<HTMLButtonElement>("button", { name });
  expect(next.disabled).toBe(false);
  expect(document.activeElement).toBe(focus === "lost" ? next : focus === "moved" ? language : document.body);
  fireEvent.click(next);
  await waitFor(() => expect(screen.getByLabelText<HTMLTextAreaElement>("Text").disabled).toBe(false));
  expect(screen.queryByRole("button", { name })).toBeNull();
  expect(paths.slice(reads)).toEqual(Array(2).fill(`/v1/products/${TEST_PRODUCT_IDS.productId}/runtime-config`));
  if (kind !== "fresh") expect(screen.getByText("Generated result text.")).toBeTruthy();
});

it.each(["pending", "accepted"] as const)("retries only configuration after recovering a saved %s run", async (kind) => {
  const failures = [
    new Response(null, { status: 408 }),
    new Response("Rate limited", { status: 429 }),
    errorResponse(503, "runtime_unavailable"),
  ];
  let attempts = 0;
  const { client, persistence } = setup(kind, () => failures[attempts++] ?? runtimeConfigResponse(TEST_PRODUCT_IDS));
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  await screen.findByText("Generated result text.");
  const recovery = readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId);
  const reads = paths.length;
  const field = screen.getByLabelText<HTMLTextAreaElement>("Text");
  const retry = () => screen.getByRole<HTMLButtonElement>("button", { name: "Retry loading settings" });
  for (let attempt = 1; attempt <= failures.length; attempt++) {
    await waitFor(() => expect(retry().disabled).toBe(false));
    expect(attempts).toBe(attempt);
    expect(field.disabled).toBe(true);
    expect(screen.getByText("Generated result text.")).toBeTruthy();
    fireEvent.click(retry());
  }
  await waitFor(() => expect(field.disabled).toBe(false));
  expect(screen.getByText("Generated result text.")).toBeTruthy();
  const configPath = `/v1/products/${TEST_PRODUCT_IDS.productId}/runtime-config`;
  expect(paths.slice(reads)).toEqual([configPath, configPath, configPath]);
  expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)).toEqual(recovery);
});

it.each(["pending", "accepted"] as const)("can retry a failed %s recovery without config", async (kind) => {
  const { client } = setup(kind, () => errorResponse(404, "product_not_found"), {}, kind === "pending" ? "start" : "poll");
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(kind === "pending" ? 3 : 0);
  if (kind === "pending") {
    expect(new Set(starts.map((start) => new Headers(start.headers).get("Idempotency-Key")))).toEqual(new Set(["original_key"]));
    expect(new Set(starts.map((start) => start.body)).size).toBe(1);
  } else {
    expect(paths.filter((path) => path.startsWith("/v1/scenario-sessions/"))).toEqual([
      "/v1/scenario-sessions/session_1", "/v1/scenario-sessions/session_1",
    ]);
  }
});

it("opens an explicitly selected result without config and preserves another pending operation", async () => {
  const { client, persistence } = setup("pending", () => errorResponse(404, "product_not_found"));
  const pending = readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId);
  render(<ProductRunPage client={client} definition={testProductDefinition} attachSessionId="session_1" attachFromUrl />);
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(0);
  expect(readPaidStartRecovery(persistence, TEST_PRODUCT_IDS.productId)).toEqual(pending);
});

it.each([true, false])("retries a known session after pending replay with config available=%s", async available => {
  const { client } = setup("pending", () => available ? runtimeConfigResponse(TEST_PRODUCT_IDS) : errorResponse(503, "runtime_unavailable"), {}, "poll");
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await screen.findByText("Generated result text.");
  expect(starts).toHaveLength(1);
  expect(paths.filter(path => path.startsWith("/v1/scenario-sessions/"))).toEqual([
    "/v1/scenario-sessions/session_1", "/v1/scenario-sessions/session_1",
  ]);
});

it("keeps the session retry separate when configuration recovers after a network error", async () => {
  let online = false;
  const { client } = setup("accepted", () => {
    if (!online) throw new TypeError("Network unavailable");
    return runtimeConfigResponse(TEST_PRODUCT_IDS);
  }, {}, "poll");
  render(<ProductRunPage client={client} definition={testProductDefinition} />);
  await screen.findByRole("button", { name: "Try again" });
  online = true;
  fireEvent.click(screen.getByRole("button", { name: "Retry loading settings" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Retry loading settings" })).toBeNull());
  expect(paths.filter(path => path.endsWith("/session_1"))).toHaveLength(1);
  expect(screen.getByLabelText<HTMLTextAreaElement>("Text").disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("Generated result text.");
  expect(paths.filter(path => path.endsWith("/session_1"))).toHaveLength(2);
  expect(starts).toHaveLength(0);
});
