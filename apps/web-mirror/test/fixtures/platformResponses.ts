// Platform API response builders and route keys shared by the web product runtime suites.
// Reuses ce-kit's routed-fetch test util for the common case; `makeClientWithDeferredRoute` is
// the one addition (see its docstring).
import { PlatformApiClient } from "@anytoolai/ce-kit";
import { makeRoutedFetchClient } from "@anytoolai/ce-kit/test/testUtils/routedFetchClient";
import { vi } from "vitest";

export type ProductIds = {
  productId: string;
  scenarioId: string;
  outputSchema?: { schemaRef: string; schemaVersion: number };
};

function outputSchemaFields(ids: ProductIds) {
  return {
    schema_ref: ids.outputSchema?.schemaRef ?? `${ids.productId}.output_v1`,
    schema_version: ids.outputSchema?.schemaVersion ?? 1,
  };
}

export function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export function errorResponse(status: number, code: string, message = "x"): Response {
  return jsonResponse(status, { error: { code, message, request_id: "req_1" } });
}

export function guestIdentityResponse(guestId = "guest_1"): Response {
  return jsonResponse(200, { guest_id: guestId });
}

export function runtimeConfigResponse(ids: ProductIds & { scenarioIds?: string[] }, overrides: Record<string, unknown> = {}): Response {
  const scenarioIds = ids.scenarioIds ?? [ids.scenarioId];
  return jsonResponse(200, {
    product_id: ids.productId,
    frontend_ids: ["web_mirror"],
    frontends: [{ frontend_id: "web_mirror", type: "web", enabled: true }],
    scenario_ids: scenarioIds,
    scenarios: scenarioIds.map(scenarioId => ({
      scenario_id: scenarioId,
      version: 1,
      allowed_next_actions: ["copy_result"],
      input_renderer_hint: { renderer: "json_schema", schema_ref: `${ids.productId}.input_v1`, schema_version: 1 },
      output_renderer_hint: { renderer: "json_schema", ...outputSchemaFields(ids) },
    })),
    quota_summary: {
      quota_policy_id: `${ids.productId}.guest_quota_v1`,
      unit: "scenario_run",
      limit_count: 3,
      period: "lifetime",
      dimension: "product",
    },
    allowed_ui_capabilities: [],
    ...overrides,
  });
}

export function quotaResponse(ids: ProductIds, overrides: Record<string, unknown> = {}): Response {
  const used = typeof overrides.used_count === "number" ? overrides.used_count : 0;
  const reserved = typeof overrides.reserved_count === "number" ? overrides.reserved_count : 0;
  const limit = typeof overrides.limit_count === "number" ? overrides.limit_count : 3;
  const legacy = typeof overrides.legacy_used_count === "number" ? overrides.legacy_used_count : 0;
  return jsonResponse(200, {
    guest_id: "guest_1",
    product_id: ids.productId,
    quota_policy_id: `${ids.productId}.guest_quota_v1`,
    quota_dimension: "product",
    dimension_key: ids.productId,
    scenario_id: null,
    unit: "scenario_run",
    period: "lifetime",
    limit_count: 3,
    used_count: used,
    successful_used_count: used - legacy,
    legacy_used_count: legacy,
    reserved_count: reserved,
    available_count: Math.max(limit - used - reserved, 0),
    read_at: "2026-11-04T00:00:00Z",
    remaining_count: 3,
    exhausted: false,
    ...overrides,
  });
}

export function startResponse(overrides: Record<string, unknown> = {}): Response {
  return jsonResponse(200, {
    scenario_session_id: "session_1",
    job_id: "job_1",
    status: "started",
    allowed_next_actions: [],
    result_artifact_id: null,
    ...overrides,
  });
}

export function sessionResponse(overrides: Record<string, unknown> = {}): Response {
  return jsonResponse(200, {
    scenario_session_id: "session_1",
    job_id: "job_1",
    status: "completed",
    allowed_next_actions: ["copy_result"],
    result_artifact_id: "result_1",
    current_checkpoint_id: "checkpoint_1",
    ...overrides,
  });
}

export const RESULT_TEXT = "Generated result text.";

export function resultResponse(ids: ProductIds, overrides: Record<string, unknown> = {}): Response {
  return jsonResponse(200, {
    result_artifact_id: "result_1",
    scenario_session_id: "session_1",
    job_id: "job_1",
    workflow_id: ids.scenarioId,
    workflow_version: 1,
    ...outputSchemaFields(ids),
    created_at: "2026-09-10T00:00:00Z",
    output: { text: RESULT_TEXT },
    ...overrides,
  });
}

export function routesFor(ids: ProductIds) {
  return {
    GUEST_IDENTITY: "POST /v1/identity/guest",
    RUNTIME_CONFIG: `GET /v1/products/${ids.productId}/runtime-config`,
    QUOTA: `GET /v1/products/${ids.productId}/quota`,
    START: `POST /v1/products/${ids.productId}/scenarios/${ids.scenarioId}/start`,
    SESSION: "GET /v1/scenario-sessions/session_1",
    RESULT: "GET /v1/results/result_1",
    NEXT_ACTION: "POST /v1/scenario-sessions/session_1/next-actions/copy_result",
  } as const;
}

export type RouteQueues = Record<string, Array<Response | (() => Response)>>;

export function makeClient(routes: RouteQueues) {
  return makeRoutedFetchClient("https://api.example.com", routes);
}

export type CapturedCall = { key: string; url: string; init: RequestInit };

/** Shared by makeClientWithDeferredRoute()/makeClientCapturingRequests(): dispatches by (method,
 * path) from `routes`' FIFO queues, recording every call (including its full URL, e.g. for
 * asserting on query-string parameters) as it goes. */
export function fetchImplFor(
  routes: RouteQueues,
  calls: CapturedCall[],
  onCall?: (key: string, init: RequestInit) => Response | Promise<Response> | undefined,
) {
  const queues = new Map(Object.entries(routes).map(([key, responses]) => [key, [...responses]]));
  return vi.fn(async (url: string, init: RequestInit) => {
    const key = `${init.method ?? "GET"} ${new URL(url).pathname}`;
    calls.push({ key, url, init });
    const overridden = onCall?.(key, init);
    if (overridden !== undefined) {
      return overridden;
    }
    const queue = queues.get(key);
    if (!queue || queue.length === 0) {
      throw new Error(`No mock response queued for ${key}`);
    }
    const next = queue.shift();
    return typeof next === "function" ? next() : (next as Response);
  });
}

/**
 * Like makeClient(), but `deferredRouteKey`'s response is a promise this function returns control
 * of via `resolveDeferred`, instead of being queued up front -- for tests that need one specific
 * request to settle *after* other, later requests/UI interactions have already happened.
 */
export function makeClientWithDeferredRoute(routes: RouteQueues, deferredRouteKey: string) {
  const calls: CapturedCall[] = [];
  let resolveDeferred!: (response: Response) => void;
  const deferredResponse = new Promise<Response>((resolve) => {
    resolveDeferred = resolve;
  });
  const fetchImpl = fetchImplFor(routes, calls, (key) => (key === deferredRouteKey ? deferredResponse : undefined));
  const client = new PlatformApiClient({
    baseUrl: "https://api.example.com",
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  return { client, calls, resolveDeferred };
}

/**
 * Like makeClientWithDeferredRoute(), but each route named in `deferred` (route key -> how many of
 * its calls to defer) gets its own independent, separately resolvable promise per call -- for
 * tests proving an out-of-order response race (e.g. a second, slower call's later failure must not
 * clobber a first call's already-applied earlier success), including races that span two different
 * routes (e.g. a stale retry against one session's result racing a fresh session's own result).
 * `resolveCall(key, 0, ...)` resolves the first call to that route, `resolveCall(key, 1, ...)` the
 * second, and so on, independently per route key.
 */
export function makeClientWithDeferredCalls(routes: RouteQueues, deferred: Record<string, number>) {
  const calls: CapturedCall[] = [];
  const resolvers = new Map<string, Array<(response: Response) => void>>();
  const deferredResponses = new Map<string, Promise<Response>[]>();
  const nextCallIndex = new Map<string, number>();
  for (const [key, callCount] of Object.entries(deferred)) {
    const keyResolvers: Array<(response: Response) => void> = [];
    const keyResponses: Promise<Response>[] = [];
    for (let index = 0; index < callCount; index += 1) {
      let resolve!: (response: Response) => void;
      keyResponses.push(new Promise<Response>((res) => (resolve = res)));
      keyResolvers.push(resolve);
    }
    resolvers.set(key, keyResolvers);
    deferredResponses.set(key, keyResponses);
    nextCallIndex.set(key, 0);
  }
  const fetchImpl = fetchImplFor(routes, calls, (key) => {
    const responses = deferredResponses.get(key);
    if (!responses) {
      return undefined;
    }
    const callIndex = nextCallIndex.get(key)!;
    nextCallIndex.set(key, callIndex + 1);
    return responses[callIndex];
  });
  const client = new PlatformApiClient({
    baseUrl: "https://api.example.com",
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  return {
    client,
    calls,
    resolveCall: (routeKey: string, index: number, response: Response) => {
      resolvers.get(routeKey)![index]!(response);
    },
  };
}

/** Like makeClient(), but each call is recorded with its full URL -- for asserting on
 * query-string parameters (e.g. that a request includes `scenario_id`). */
export function makeClientCapturingRequests(
  routes: RouteQueues,
  onCall?: (key: string, init: RequestInit) => Response | Promise<Response> | undefined,
) {
  const calls: CapturedCall[] = [];
  const fetchImpl = fetchImplFor(routes, calls, onCall);
  const client = new PlatformApiClient({
    baseUrl: "https://api.example.com",
    fetchImpl: fetchImpl as unknown as typeof fetch,
  });
  return { client, calls };
}

export function idempotencyKeyOf(call: { init: RequestInit }): string | null {
  return (call.init.headers as Headers).get("Idempotency-Key");
}
