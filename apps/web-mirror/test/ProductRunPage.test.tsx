// The shared web product runtime, proven against the test-only product definition (ANY-453:
// "One test-only definition proves registration, form submission, scenario polling, canonical
// result rendering, next-action callback, retry, and quota/error behavior") -- no real product's
// meaning is in the loop here. ProposalAI's own meaning is covered in ProposalAIProduct.test.tsx.
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Component, StrictMode, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProductRunPage, type ProductRunPageProps } from "../src/products/runtime/ProductRunPage";
import { readProductDraft } from "../src/products/runtime/draftStorage";
import type { ProductRunEvent } from "../src/products/runtime/productDefinition";
import {
  RESULT_TEXT,
  errorResponse,
  guestIdentityResponse,
  idempotencyKeyOf,
  makeClient,
  makeClientCapturingRequests,
  makeClientWithDeferredCalls,
  makeClientWithDeferredRoute,
  quotaResponse,
  resultResponse,
  routesFor,
  runtimeConfigResponse,
  sessionResponse,
  startResponse,
  type RouteQueues,
} from "./fixtures/platformResponses";
import {
  TEST_PRODUCT_IDS,
  TEST_PRODUCT_MESSAGES_EN,
  testProductDefinition,
  type TestProductValues,
} from "./fixtures/testProductDefinition";
import { englishForAllLocales, makeRender } from "./support/renderWithI18n";
import { blockDraftReads, expectNoRunRequests } from "./support/draftRecovery";
const render = makeRender(englishForAllLocales(TEST_PRODUCT_MESSAGES_EN));


const ROUTES = routesFor(TEST_PRODUCT_IDS);
const RUN_FAILED = TEST_PRODUCT_MESSAGES_EN.run.runFailed;

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

beforeEach(() => {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: vi.fn(() => Promise.resolve()) },
  });
});

/** The three boot responses every ready-form test needs. */
function bootRoutes(): RouteQueues {
  return {
    [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS)],
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS)],
  };
}

/** A complete successful run on top of bootRoutes(). */
function happyPathRoutes(): RouteQueues {
  return {
    ...bootRoutes(),
    [ROUTES.START]: [startResponse()],
    [ROUTES.SESSION]: [sessionResponse()],
    [ROUTES.RESULT]: [resultResponse(TEST_PRODUCT_IDS)],
  };
}

type Props = Omit<ProductRunPageProps<TestProductValues, string>, "definition">;

function renderPage(props: Props) {
  return render(<ProductRunPage definition={testProductDefinition} {...props} />);
}

async function waitForForm() {
  await waitFor(() => expect(screen.getByLabelText("Text")).toBeTruthy());
}

function fillValidForm() {
  fireEvent.change(screen.getByLabelText("Text"), { target: { value: "Some input text." } });
}

function submit() {
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
}

async function waitForResult() {
  await waitFor(() => expect(screen.getByText(RESULT_TEXT)).toBeTruthy());
}

/** Advances fake timers in small ticks so pending microtasks (fetch/promise chains) settle in
 * between -- same pattern ce-kit's own pollScenarioSession.test.ts uses. */
async function advance(ms: number, step = 50): Promise<void> {
  for (let elapsed = 0; elapsed < ms; elapsed += step) {
    await vi.advanceTimersByTimeAsync(Math.min(step, ms - elapsed));
  }
}

/** Catches a throwing renderer above `ProductRunPage`, the way an app-level boundary would. */
class TestErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <p>render boundary</p> : this.props.children;
  }
}

describe("ProductRunPage", () => {
  it.each(["completed", "failed"])("includes submission time and removes progress on %s", async (status) => {
    const routed = makeClientWithDeferredCalls(happyPathRoutes(), { [ROUTES.START]: 1, [ROUTES.SESSION]: 1 });
    const view = renderPage({ client: routed.client });
    await waitForForm();
    fillValidForm();
    vi.useFakeTimers();
    try {
      submit();
      expect(screen.getByText("Elapsed: 0:00")).toBeTruthy();
      expect(within(screen.getByTestId("run-progress")).getByRole("status").textContent).toBe(
        "Starting… Waiting for confirmation that your request has started.",
      );
      await act(async () => { await advance(5_000); });
      expect(screen.getByText("Elapsed: 0:05")).toBeTruthy();
      await act(async () => { routed.resolveCall(ROUTES.START, 0, startResponse()); });
      await act(async () => { await advance(2_000); });
      expect(screen.getByText("Elapsed: 0:07")).toBeTruthy();
      await act(async () => { routed.resolveCall(ROUTES.SESSION, 0, sessionResponse({ status })); });
      expect(screen.queryByTestId("run-progress")).toBeNull();
      expect(screen.getByText(status === "completed" ? RESULT_TEXT : RUN_FAILED)).toBeTruthy();
    } finally {
      view.unmount();
      vi.useRealTimers();
    }
  });

  it.each(["start", "poll", "attach"])("preserves elapsed time after a retryable %s error", async (failure) => {
    const routes = happyPathRoutes();
    if (failure === "start") routes[ROUTES.START] = [errorResponse(503, "internal_error"), errorResponse(503, "internal_error"), startResponse()];
    routes[ROUTES.SESSION] = [
      ...(failure === "start" ? [] : [() => { throw new TypeError("Connection lost"); }]),
      ...Array.from({ length: 10 }, () => () => sessionResponse({ status: "running" })),
    ];
    const routed = makeClient(routes);
    vi.useFakeTimers();
    const view = renderPage({ client: routed.client, ...(failure === "attach" ? { attachSessionId: "session_1" } : {}) });
    try {
      await act(async () => { await advance(100); });
      if (failure !== "attach") {
        fillValidForm();
        submit();
      }
      await act(async () => { await advance(5_000); });
      expect(screen.queryByTestId("run-progress")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(screen.getByText("Elapsed: 0:05")).toBeTruthy();
      await act(async () => { await advance(2_000); });
      expect(screen.getByText("Elapsed: 0:07")).toBeTruthy();
      expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(failure === "start" ? 3 : failure === "attach" ? 0 : 1);
    } finally {
      view.unmount();
      vi.useRealTimers();
    }
  });

  it.each(["503", "network"])("waits for acceptance before claiming generation after ambiguous %s retries", async (failure) => {
    let resolveStart!: (response: Response) => void;
    const pendingStart = new Promise<Response>((resolve) => { resolveStart = resolve; });
    let attempts = 0;
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.SESSION]: [sessionResponse({ status: "running" })],
    }, (key) => {
      if (key !== ROUTES.START) return undefined;
      attempts += 1;
      if (attempts > 2) return pendingStart;
      if (failure === "network") throw new TypeError("Connection lost");
      return errorResponse(503, "internal_error");
    });
    const view = renderPage({ client });
    await waitForForm();
    fillValidForm();
    vi.useFakeTimers();
    try {
      submit();
      await act(async () => { await advance(100); });
      expect(attempts).toBe(2);
      expect(screen.queryByTestId("run-progress")).toBeNull();
      await act(async () => { await advance(65_000, 1_000); });
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      const progress = screen.getByTestId("run-progress");
      expect(progress.dataset.stage).toBe("long");
      expect(screen.getByRole("timer").textContent).toBe("Elapsed: 1:05");
      expect(within(progress).getByRole("status").textContent).toBe(
        "Starting… Waiting for confirmation that your request has started.",
      );
      expect(calls.some((call) => call.key === ROUTES.SESSION)).toBe(false);
      const starts = calls.filter((call) => call.key === ROUTES.START);
      expect(starts).toHaveLength(3);
      expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(1);
      await act(async () => { resolveStart(startResponse()); });
      expect(within(progress).getByRole("status").textContent).toBe(
        "Running… Taking longer than usual. Generation continues on the server — keep this page open.",
      );
      expect(screen.getByRole("timer").textContent).toBe("Elapsed: 1:05");
      expect(calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
    } finally {
      view.unmount();
      vi.useRealTimers();
    }
  });

  it("keeps the notice before submit and describes the button through idle, running and result", async () => {
    const routed = makeClientWithDeferredRoute(happyPathRoutes(), ROUTES.SESSION);
    renderPage({ client: routed.client });
    await waitForForm();
    const form = screen.getByRole("form");
    const notice = within(form).getByTestId("data-processing-notice");
    const button = within(form).getByRole("button", { name: "Run" });
    expect(notice.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(button.getAttribute("aria-describedby")?.split(" ")).toContain(notice.id);
    fillValidForm();
    submit();
    await screen.findByRole("button", { name: "Generating…" });
    expect(within(form).getByTestId("data-processing-notice")).toBe(notice);
    await act(async () => routed.resolveDeferred(sessionResponse()));
    await waitForResult();
    expect(within(form).getByTestId("data-processing-notice")).toBe(notice);
    expect(button.getAttribute("aria-describedby")?.split(" ")).toContain(notice.id);
  });

  it.each(["Try again", "Run"])("retries occupied capacity using %s with the same key and an unlocked form", async (button) => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(429, "quota_capacity_reserved"), startResponse()],
      [ROUTES.QUOTA]: [
        quotaResponse(TEST_PRODUCT_IDS, { limit_count: 1, remaining_count: 1 }),
        quotaResponse(TEST_PRODUCT_IDS, { limit_count: 1, remaining_count: 1, reserved_count: 1 }),
        quotaResponse(TEST_PRODUCT_IDS, { limit_count: 1, remaining_count: 1, reserved_count: 1 }),
        quotaResponse(TEST_PRODUCT_IDS, { limit_count: 1, used_count: 1, remaining_count: 0, exhausted: true }),
      ],
    });
    const onLockedChange = vi.fn();
    renderPage({ client, onLockedChange });
    await waitForForm();
    fillValidForm();
    submit();
    await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
    expect(screen.queryByText("You've used all your Test Product runs for now.")).toBeNull();
    await screen.findByText(/Available now: 0. In progress: 1./);
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(false);
    expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(false);
    expect(onLockedChange.mock.calls.at(-1)).toEqual([false]);
    fireEvent.click(screen.getByRole("button", { name: button }));
    await waitForResult();
    const starts = calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(2);
    expect(idempotencyKeyOf(starts[0]!)).toBe(idempotencyKeyOf(starts[1]!));
    await screen.findByText("0 of 1 runs remaining.");
    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
  });

  it("uses edited input and a new key after a definite capacity rejection", async () => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(429, "quota_capacity_reserved"), startResponse()],
    });
    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "A different request." } });
    submit();
    await waitForResult();
    const starts = calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(2);
    expect(idempotencyKeyOf(starts[0]!)).not.toBe(idempotencyKeyOf(starts[1]!));
    expect(JSON.parse(starts[1]!.init.body as string)).toMatchObject({ input: { text: "A different request." } });
  });

  it.each([
    { ambiguous: false, button: "Try again" },
    { ambiguous: false, button: "Run" },
    { ambiguous: true, button: "Try again" },
  ])("times delayed capacity retries through $button (earlier ambiguous start=$ambiguous)", async ({ ambiguous, button }) => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [
        ...(ambiguous ? [errorResponse(503, "internal_error")] : []),
        errorResponse(429, "quota_capacity_reserved"),
        errorResponse(429, "quota_capacity_reserved"),
        startResponse(),
      ],
      [ROUTES.SESSION]: [sessionResponse({ status: "running" })],
    });
    const view = renderPage({ client });
    await waitForForm();
    fillValidForm();
    vi.useFakeTimers();
    try {
      submit();
      for (const elapsed of ["1:05", "2:10"]) {
        await act(async () => { await advance(100); });
        expect(screen.getByText("Capacity is temporarily in use. Please try again shortly.")).toBeTruthy();
        expect(screen.queryByTestId("run-progress")).toBeNull();
        await act(async () => { await advance(65_000, 1_000); });
        fireEvent.click(screen.getByRole("button", { name: button }));
        expect(screen.getByTestId("run-progress").dataset.stage).toBe(ambiguous ? "long" : "normal");
        expect(screen.getByText(`Elapsed: ${ambiguous ? elapsed : "0:00"}`)).toBeTruthy();
      }
      await act(async () => { await advance(100); });
      expect(screen.getByRole("button", { name: "Generating…" })).toBeTruthy();
      expect(screen.getByText(ambiguous ? "Elapsed: 2:10" : "Elapsed: 0:00")).toBeTruthy();
      const starts = calls.filter((call) => call.key === ROUTES.START);
      expect(starts).toHaveLength(ambiguous ? 4 : 3);
      expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(1);
    } finally {
      view.unmount();
      vi.useRealTimers();
    }
  });

  it("keeps repeated definite capacity rejections unlocked without replacing the prepared key", async () => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(429, "quota_capacity_reserved"), errorResponse(429, "quota_capacity_reserved"), startResponse()],
    });
    const onLockedChange = vi.fn();
    renderPage({ client, onLockedChange });
    await waitForForm();
    fillValidForm();
    for (let attempt = 0; attempt < 2; attempt += 1) {
      submit();
      await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
      expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(false);
      expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(false);
      expect(onLockedChange.mock.calls.at(-1)).toEqual([false]);
    }
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitForResult();
    const starts = calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(3);
    expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(1);
  });

  it.each([
    { name: "client timeout", responses: [], manualRetry: false, clientTimeout: true },
    { name: "gateway timeout", responses: [() => new Response("<html>504</html>", { status: 504 })], manualRetry: false, clientTimeout: false },
    { name: "network failure", responses: [() => { throw new TypeError("Connection lost"); }], manualRetry: false, clientTimeout: false },
    { name: "manual retry after 5xx", responses: [() => errorResponse(503, "internal_error"), () => errorResponse(503, "internal_error")], manualRetry: true, clientTimeout: false },
    { name: "unreadable acceptance", responses: [() => new Response("<html>ok</html>", { status: 200 })], manualRetry: true, clientTimeout: false },
  ])("retains the lock and recovers the same execution after $name then capacity rejection", async ({ responses, manualRetry, clientTimeout }) => {
    let timedOutSendStarted = false;
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [
        ...responses,
        errorResponse(429, "quota_capacity_reserved"),
        errorResponse(429, "quota_capacity_reserved"),
        startResponse(),
        errorResponse(429, "quota_capacity_reserved"),
      ],
    }, (key, init) => {
      if (clientTimeout && key === ROUTES.START && !timedOutSendStarted) {
        timedOutSendStarted = true;
        return new Promise<Response>((_resolve, reject) => {
          init.signal!.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
        });
      }
      return undefined;
    });
    const onLockedChange = vi.fn();
    renderPage({ client, onLockedChange });
    await waitForForm();
    fillValidForm();
    if (clientTimeout) {
      vi.useFakeTimers();
      try {
        submit();
        await act(async () => { await advance(20_100); });
      } finally {
        vi.useRealTimers();
      }
    } else {
      submit();
    }
    if (manualRetry) {
      fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    }
    for (let rejection = 0; rejection < 2; rejection += 1) {
      await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
      expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(true);
      expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(true);
      expect(onLockedChange.mock.calls.at(-1)).toEqual([true]);
      expect(screen.queryByText("You've used all your Test Product runs for now.")).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    }
    await waitForResult();
    const starts = calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(responses.length + Number(clientTimeout) + 3);
    expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(1);
    expect(calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
    expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(1);
    expect(onLockedChange.mock.calls.at(-1)).toEqual([false]);

    // The uncertainty belongs to the recovered key, never to the next logical submission.
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    fillValidForm();
    submit();
    await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(false);
    expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(false);
    expect(onLockedChange.mock.calls.at(-1)).toEqual([false]);
    const laterStart = calls.filter((call) => call.key === ROUTES.START).at(-1)!;
    expect(idempotencyKeyOf(laterStart)).not.toBe(idempotencyKeyOf(starts[0]!));
  });

  it.each([
    { status: 404, code: "scenario_not_found" },
    { status: 422, code: "scenario_frontend_invalid" },
    { status: 429, code: "quota_exhausted" },
    { status: 404, code: "guest_identity_not_found" },
  ])("recovers the original key after an uncertain start then $code", async ({ status, code }) => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [
        new Response("Gateway timeout", { status: 504 }),
        errorResponse(status, code),
        errorResponse(status, code),
        startResponse(),
      ],
    });
    const onLockedChange = vi.fn();
    renderPage({ client, onLockedChange });
    await waitForForm();
    fillValidForm();
    submit();
    for (let rejection = 0; rejection < 2; rejection += 1) {
      const retry = await screen.findByRole("button", { name: "Try again" });
      expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(true);
      expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(true);
      expect(onLockedChange.mock.calls.at(-1)).toEqual([true]);
      expect(screen.queryByText("You've used all your Test Product runs for now.")).toBeNull();
      fireEvent.click(retry);
    }
    await waitForResult();
    const starts = calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(4);
    expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(1);
    expect(calls.filter((call) => call.key === ROUTES.GUEST_IDENTITY)).toHaveLength(1);
    expect(onLockedChange.mock.calls.at(-1)).toEqual([false]);
  });

  it("releases an uncertain key when the backend proves it belongs to a different request", async () => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [
        errorResponse(503, "internal_error"),
        errorResponse(503, "internal_error"),
        errorResponse(409, "idempotency_key_conflict"),
        startResponse(),
      ],
    });
    const onLockedChange = vi.fn();
    renderPage({ client, onLockedChange });
    await waitForForm();
    fillValidForm();
    submit();
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() => expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(false));
    expect(onLockedChange.mock.calls.at(-1)).toEqual([false]);
    submit();
    await waitForResult();
    const starts = calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(4);
    expect(new Set(starts.slice(0, 3).map(idempotencyKeyOf)).size).toBe(1);
    expect(idempotencyKeyOf(starts[3]!)).not.toBe(idempotencyKeyOf(starts[0]!));
  });

  it.each(["HTML 403", "backend 422"])("unlocks after definite capacity rejection then %s without inventing uncertainty", async (rejection) => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.START]: [
        errorResponse(429, "quota_capacity_reserved"),
        rejection === "HTML 403" ? new Response("Forbidden", { status: 403 }) : errorResponse(422, "scenario_input_invalid"),
        startResponse(),
      ],
    });
    const onLockedChange = vi.fn();
    renderPage({ client, onLockedChange });
    await waitForForm();
    fillValidForm();
    submit();
    await screen.findByText("Capacity is temporarily in use. Please try again shortly.");
    submit();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(false);
    expect(onLockedChange.mock.calls.at(-1)).toEqual([false]);
    fireEvent.click(retry);
    await waitForResult();
    const starts = calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(3);
    expect(idempotencyKeyOf(starts[1]!)).toBe(idempotencyKeyOf(starts[0]!));
    expect(idempotencyKeyOf(starts[2]!)).not.toBe(idempotencyKeyOf(starts[0]!));
  });

  it("refreshes capacity after terminal failure without starting another execution", async () => {
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.SESSION]: [sessionResponse({ status: "failed", result_artifact_id: null })],
      [ROUTES.QUOTA]: [
        quotaResponse(TEST_PRODUCT_IDS, { reserved_count: 1 }),
        quotaResponse(TEST_PRODUCT_IDS, { reserved_count: 1 }),
        quotaResponse(TEST_PRODUCT_IDS),
      ],
    });
    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await screen.findByText(RUN_FAILED);
    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(3));
    await waitFor(() => expect(screen.queryByText(/In progress: 1/)).toBeNull());
    expect(screen.getByText("3 of 3 runs remaining.")).toBeTruthy();
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
  });
  it("keeps validating an invalid field after correction without starting a scenario", async () => {
    const { client, calls } = makeClient(bootRoutes());
    renderPage({ client });
    await waitForForm();
    submit();
    const field = screen.getByLabelText("Text");
    expect(field.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(field, { target: { value: "   " } });
    fireEvent.blur(field);
    expect(field.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(field, { target: { value: "Corrected input" } });
    fireEvent.blur(field);
    expect(field.getAttribute("aria-invalid")).toBe("false");
    expect(field.getAttribute("aria-describedby")).toBe("test-product-text-help");
    expect((field as HTMLTextAreaElement).value).toBe("Corrected input");
    expect(screen.queryByText("Text: required.")).toBeNull();
    fireEvent.change(field, { target: { value: "   " } });
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(field.getAttribute("aria-describedby")).toBe("test-product-text-help test-product-text-error");
    expect(screen.getByText("Text: required.")).toBeTruthy();
    fireEvent.change(field, { target: { value: "Corrected again" } });
    expect(field.getAttribute("aria-invalid")).toBe("false");
    fireEvent.change(field, { target: { value: "" } });
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(0);
  });

  it("shows no premature error for an untouched or edited field before first submit", async () => {
    const { client } = makeClient(bootRoutes());
    renderPage({ client });
    await waitForForm();
    const field = screen.getByLabelText("Text");
    fireEvent.change(field, { target: { value: "   " } });
    fireEvent.blur(field);
    expect(field.getAttribute("aria-invalid")).toBe("false");
    expect(screen.queryByText("Text: required.")).toBeNull();
  });

  it("loads runtime config, guest identity, and advisory quota, then shows the product's form", async () => {
    const { client } = makeClient(bootRoutes());

    renderPage({ client });

    expect(screen.getByRole("status").textContent).toMatch(/loading test product/i);
    await waitForForm();
    await waitFor(() => expect(screen.getByText("3 of 3 runs remaining.")).toBeTruthy());
    expect(screen.getByRole("heading", { name: "Test Product" })).toBeTruthy();
    expect(screen.getByText("Describe the test run.")).toBeTruthy();
    expect(screen.getByText("3 of 3 runs remaining.").getAttribute("aria-live")).toBe("polite");
    expect(screen.getByRole("form", { name: "Test Product form" }).hasAttribute("novalidate")).toBe(true);
  });

  it("includes scenario_id in the advisory quota request, so a scenario-dimension quota policy is also supported", async () => {
    const { client, calls } = makeClientCapturingRequests(bootRoutes());

    renderPage({ client });
    await waitForForm();

    const quotaCall = calls.find((call) => call.key === ROUTES.QUOTA);
    expect(quotaCall).toBeTruthy();
    expect(new URL(quotaCall!.url).searchParams.get("scenario_id")).toBe(TEST_PRODUCT_IDS.scenarioId);
  });

  it("shows an unmetered form without requesting quota", async () => {
    const { client, calls } = makeClientCapturingRequests({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS, { quota_summary: null })],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    });

    renderPage({ client });
    await waitForForm();
    expect(calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(0);
  });

  it("treats a runtime config with no enabled web frontend as unavailable, never falling back to an arbitrary frontend", async () => {
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [
        runtimeConfigResponse(TEST_PRODUCT_IDS, {
          frontend_ids: ["web_mirror", "kernel_demo_ce"],
          frontends: [
            { frontend_id: "web_mirror", type: "web", enabled: false },
            { frontend_id: "kernel_demo_ce", type: "chrome_extension", enabled: true },
          ],
        }),
      ],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    });

    renderPage({ client });

    await waitFor(() =>
      expect(screen.getByText("Test Product is unavailable right now. Please reload the page.")).toBeTruthy(),
    );
    expect(screen.queryByLabelText("Text")).toBeNull();
  });

  it("selects the scenario named by the product definition, not just the first one runtime config lists", async () => {
    const otherScenario = {
      scenario_id: "test_product.other_v1",
      version: 1,
      allowed_next_actions: ["copy_result"],
      input_renderer_hint: { renderer: "json_schema", schema_ref: "test_product.other_input_v1", schema_version: 1 },
      output_renderer_hint: { renderer: "json_schema", schema_ref: "test_product.other_output_v1", schema_version: 1 },
    };
    const { client, calls } = makeClient({
      ...bootRoutes(),
      [ROUTES.RUNTIME_CONFIG]: [
        runtimeConfigResponse(TEST_PRODUCT_IDS, {
          // The product's own scenario is listed *second* -- selection must not depend on order.
          scenario_ids: [otherScenario.scenario_id, TEST_PRODUCT_IDS.scenarioId],
          scenarios: [
            otherScenario,
            {
              scenario_id: TEST_PRODUCT_IDS.scenarioId,
              version: 1,
              allowed_next_actions: ["copy_result"],
              input_renderer_hint: { renderer: "json_schema", schema_ref: "test_product.input_v1", schema_version: 1 },
              output_renderer_hint: { renderer: "json_schema", schema_ref: "test_product.output_v1", schema_version: 1 },
            },
          ],
        }),
      ],
      [ROUTES.START]: [startResponse()],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(calls.some((call) => call.key === ROUTES.START)).toBe(true));
  });

  it("treats a runtime config missing the product's own scenario id as unavailable, never falling back to another one", async () => {
    const otherScenario = {
      scenario_id: "test_product.other_v1",
      version: 1,
      allowed_next_actions: ["copy_result"],
      input_renderer_hint: { renderer: "json_schema", schema_ref: "test_product.other_input_v1", schema_version: 1 },
      output_renderer_hint: { renderer: "json_schema", schema_ref: "test_product.other_output_v1", schema_version: 1 },
    };
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [
        runtimeConfigResponse(TEST_PRODUCT_IDS, {
          scenario_ids: [otherScenario.scenario_id],
          scenarios: [otherScenario],
        }),
      ],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    });

    renderPage({ client });

    await waitFor(() =>
      expect(screen.getByText("Test Product is unavailable right now. Please reload the page.")).toBeTruthy(),
    );
    expect(screen.queryByLabelText("Text")).toBeNull();
  });

  it("fires product_viewed exactly once even under React StrictMode's dev-only double-invoke of effects", async () => {
    const events: ProductRunEvent[] = [];
    // StrictMode's mount -> cleanup -> remount genuinely re-runs the boot effect's body (the
    // abort only stops the first invocation's own continuation from acting on its response, it
    // doesn't stop the fake fetch mock from "completing" the request) -- two responses queued per
    // route, matching how HandoffConsent.test.tsx's own remount test does this.
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS), runtimeConfigResponse(TEST_PRODUCT_IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS), quotaResponse(TEST_PRODUCT_IDS)],
    });

    render(
      <StrictMode>
        <ProductRunPage definition={testProductDefinition} client={client} onEvent={(event) => events.push(event)} />
      </StrictMode>,
    );

    await waitForForm();
    expect(events.filter((event) => event.type === "product_viewed")).toHaveLength(1);
  });

  it("blocks submission on the product's own validation errors, without starting a scenario", async () => {
    const { client, calls } = makeClient(bootRoutes());

    renderPage({ client });
    await waitForForm();

    submit();

    expect(await screen.findAllByText("Text: required.")).toHaveLength(1);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("Text")));
    expect(calls.some((call) => call.key === ROUTES.START)).toBe(false);
  });

  it("runs the full happy path: submit the product's input, poll to completion, render its result, and copy triggers its next action", async () => {
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.NEXT_ACTION]: [sessionResponse({ status: "completed" })],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();

    submit();

    await waitForResult();
    const startCall = calls.find((call) => call.key === ROUTES.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      frontend_id: "web_mirror",
      guest_id: "guest_1",
      input: { text: "Some input text." },
    });

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    await waitFor(() => expect(calls.some((call) => call.key === ROUTES.NEXT_ACTION)).toBe(true));
    const nextActionCall = calls.find((call) => call.key === ROUTES.NEXT_ACTION);
    expect(JSON.parse(nextActionCall?.init.body as string)).toEqual({ checkpoint_id: "checkpoint_1" });
  });

  it("writes to the clipboard before recording the copy_result activation, exactly once per copy", async () => {
    const order: string[] = [];
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: vi.fn(() => {
          order.push("clipboard_write");
          return Promise.resolve();
        }),
      },
    });
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.NEXT_ACTION]: [
        () => {
          order.push("next_action_recorded");
          return sessionResponse({ status: "completed" });
        },
      ],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    // "Copied" no longer waits on the activation record settling (see the dedicated test below),
    // so this waits for the record explicitly before asserting ordering.
    await waitFor(() => expect(calls.some((call) => call.key === ROUTES.NEXT_ACTION)).toBe(true));

    expect(order).toEqual(["clipboard_write", "next_action_recorded"]);
    expect(calls.filter((call) => call.key === ROUTES.NEXT_ACTION)).toHaveLength(1);
  });

  it("shows Copied as soon as the clipboard write succeeds, without waiting for the copy_result activation record", async () => {
    // Code review finding: handleCopy used to await the whole copy-and-record call before
    // resolving, so "Copied" only appeared once the (network-bound) activation record had also
    // settled -- a regression from the previous fire-and-forget UX. The activation record is left
    // deliberately pending here to prove the UI no longer waits on it.
    const { client, calls, resolveDeferred } = makeClientWithDeferredRoute(happyPathRoutes(), ROUTES.NEXT_ACTION);

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    // The record request has been sent, but hasn't resolved yet -- "Copied" already showed anyway.
    expect(calls.some((call) => call.key === ROUTES.NEXT_ACTION)).toBe(true);

    resolveDeferred(sessionResponse({ status: "completed" }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy();
  });

  describe("a copy that outlives the page", () => {
    // Code review finding [P2]: the copy_result activation was tied to the page's own mount-level
    // AbortSignal. Unmounting (a mode switch, or just navigating away) right after clicking Copy
    // therefore cancelled it -- before it was sent if the clipboard write was still pending, or
    // mid-flight otherwise -- even though the text had already reached the clipboard, losing the
    // journey's required `copy_result` for the user's own successful copy. `init.signal` is the
    // client's per-request signal, aborted by an external abort, so it is what tells these apart.
    function nextActionCall(calls: Array<{ key: string; init: RequestInit }>) {
      return calls.find((call) => call.key === ROUTES.NEXT_ACTION);
    }

    it("still sends copy_result when the page unmounts while the clipboard write is pending", async () => {
      let resolveClipboard!: () => void;
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: vi.fn(() => new Promise<void>((resolve) => (resolveClipboard = resolve))) },
      });
      const { client, calls } = makeClient({
        ...happyPathRoutes(),
        [ROUTES.NEXT_ACTION]: [sessionResponse({ status: "completed" })],
      });

      const view = renderPage({ client });
      await waitForForm();
      fillValidForm();
      submit();
      await waitForResult();

      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
      view.unmount();
      resolveClipboard();
      await waitFor(() => expect(nextActionCall(calls)).toBeTruthy());

      expect(nextActionCall(calls)!.init.signal?.aborted).toBe(false);
    });

    it("does not cancel an in-flight copy_result when the page unmounts", async () => {
      const { client, calls, resolveDeferred } = makeClientWithDeferredRoute(happyPathRoutes(), ROUTES.NEXT_ACTION);

      const view = renderPage({ client });
      await waitForForm();
      fillValidForm();
      submit();
      await waitForResult();

      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
      await waitFor(() => expect(nextActionCall(calls)).toBeTruthy());
      view.unmount();
      resolveDeferred(sessionResponse({ status: "completed" }));
      await new Promise((resolve) => setTimeout(resolve, 0));

      expect(nextActionCall(calls)!.init.signal?.aborted).toBe(false);
    });
  });

  it("disables the Copy button for the duration of a copy, so a fast double-click can't fire two activations", async () => {
    // Code review finding: handleCopy had no debounce/in-flight guard.
    const { client, calls, resolveDeferred } = makeClientWithDeferredRoute(happyPathRoutes(), ROUTES.NEXT_ACTION);

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    const copyButton = screen.getByRole("button", { name: "Copy" });
    fireEvent.click(copyButton);
    // The button disables itself (and relabels to "Copying…") the instant the first click's
    // handler runs -- this second click must be a no-op, not a second activation.
    fireEvent.click(copyButton);

    resolveDeferred(sessionResponse({ status: "completed" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    expect(calls.filter((call) => call.key === ROUTES.NEXT_ACTION)).toHaveLength(1);
  });

  it("treats an unavailable clipboard API as a failed copy, recording no activation", async () => {
    // Code review finding: this exact rejection path (writeToClipboard's own "Clipboard API
    // unavailable" branch) had lost all test coverage when ResultView stopped implementing the
    // clipboard write itself.
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    const { client, calls } = makeClient(happyPathRoutes());

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not copy to clipboard/i));
    expect(calls.some((call) => call.key === ROUTES.NEXT_ACTION)).toBe(false);
  });

  it("falls back to the legacy copy command when the clipboard API is blocked", async () => {
    const expectedText = "Project summary.\nNext step: review the draft.";
    const writeText = vi.fn(() => Promise.reject(new Error("denied")));
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    let selectedText: string | undefined;
    const execCommand = vi.fn((command: string) => {
      if (command !== "copy") return false;
      const field = document.querySelector<HTMLTextAreaElement>("body > textarea");
      selectedText = field?.value.slice(field.selectionStart, field.selectionEnd);
      return true;
    });
    Object.defineProperty(document, "execCommand", { configurable: true, value: execCommand });
    const { client } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.RESULT]: [resultResponse(TEST_PRODUCT_IDS, { output: { text: expectedText } })],
    });

    try {
      renderPage({ client });
      await waitForForm();
      fillValidForm();
      submit();
      const copyButton = await screen.findByRole("button", { name: "Copy" });

      // the page moves focus to the result heading once; wait for that, or it can land after the
      // button focus below and make the assertion race on a slow runner
      const resultHeading = document.getElementById("product-result-heading");
      await waitFor(() => expect(document.activeElement).toBe(resultHeading));
      copyButton.focus();
      fireEvent.click(copyButton);

      await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
      expect(writeText).toHaveBeenCalledWith(expectedText);
      expect(execCommand).toHaveBeenCalledWith("copy");
      expect(selectedText).toBe(expectedText);
      // the temporary textarea must not leave the keyboard user's focus behind
      expect(document.activeElement).toBe(copyButton);
    } finally {
      Reflect.deleteProperty(document, "execCommand");
    }
  });

  it("offers to select the text for a manual copy when every copy path fails", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    const { client } = makeClient(happyPathRoutes());

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    const select = await screen.findByRole("button", { name: "Select text" });
    // same row as Copy, not a separate block under the error
    expect(select.parentElement).toBe(screen.getByRole("button", { name: "Copy" }).parentElement);
    fireEvent.click(select);
    expect(window.getSelection()?.toString()).toContain(RESULT_TEXT);
  });

  it("starts another run from the result with a cleared form and refreshed quota", async () => {
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      // Boot, reserve, completion, then "New task".
      [ROUTES.QUOTA]: [
        quotaResponse(TEST_PRODUCT_IDS),
        quotaResponse(TEST_PRODUCT_IDS, { used_count: 1, remaining_count: 2 }),
        quotaResponse(TEST_PRODUCT_IDS, { used_count: 1, remaining_count: 2 }),
        quotaResponse(TEST_PRODUCT_IDS, { used_count: 1, remaining_count: 2 }),
      ],
    });

    renderPage({ client });
    await waitForForm();
    submit();
    expect(screen.getByLabelText("Text").getAttribute("aria-invalid")).toBe("true");
    fillValidForm();
    submit();
    await waitForResult();

    fireEvent.click(screen.getByRole("button", { name: "New task" }));

    await waitForForm();
    const field = screen.getByLabelText("Text");
    expect((field as HTMLTextAreaElement).value).toBe("");
    expect(field.getAttribute("aria-invalid")).toBe("false");
    fireEvent.change(field, { target: { value: "   " } });
    expect(field.getAttribute("aria-invalid")).toBe("false");
    expect(screen.queryByText("Text: required.")).toBeNull();
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(screen.queryByText(RESULT_TEXT)).toBeNull();
    await waitFor(() => expect(screen.getByText("2 of 3 runs remaining.")).toBeTruthy());
    expect(calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(4);
  });

  it("starts another unmetered run without requesting quota", async () => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS, { quota_summary: null })],
      [ROUTES.QUOTA]: [],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();
    fireEvent.click(screen.getByRole("button", { name: "New task" }));

    await waitForForm();
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("");
    expect(calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(0);
  });

  it("keeps the inputs beside the result through edit, regeneration, copy and new task", async () => {
    const routed = makeClientWithDeferredCalls(
      {
        [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS)],
        [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
        [ROUTES.QUOTA]: [
          quotaResponse(TEST_PRODUCT_IDS),
          quotaResponse(TEST_PRODUCT_IDS, { used_count: 1, remaining_count: 2 }),
          quotaResponse(TEST_PRODUCT_IDS, { used_count: 2, remaining_count: 1 }),
          quotaResponse(TEST_PRODUCT_IDS, { used_count: 2, remaining_count: 1 }),
        ],
        [ROUTES.START]: [startResponse(), startResponse()],
        [ROUTES.SESSION]: [sessionResponse(), sessionResponse()],
        [ROUTES.NEXT_ACTION]: [],
      },
      { [ROUTES.RESULT]: 2 },
    );
    renderPage({ client: routed.client });
    await waitForForm();
    const text = screen.getByLabelText("Text") as HTMLTextAreaElement;
    fillValidForm();
    submit();
    await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(1));
    routed.resolveCall(ROUTES.RESULT, 0, resultResponse(TEST_PRODUCT_IDS));
    await waitForResult();

    // The inputs stay put, in their own card next to the result card.
    expect(text.isConnected).toBe(true);
    expect(text.value).toBe("Some input text.");
    expect(screen.getByRole("heading", { name: "Your details", level: 2 })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Test result", level: 2 })).toBeTruthy();
    expect(screen.queryByText("Created from previous details")).toBeNull();

    // Editing outdates the result and says so, without hiding it.
    fireEvent.change(text, { target: { value: "Edited input." } });
    expect(screen.getByText("Created from previous details")).toBeTruthy();
    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();

    // Regenerating keeps the old result visible with a single progress notice; a fresh key is used.
    fireEvent.click(screen.getByRole("button", { name: "Run again" }));
    await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(2));
    const starts = routed.calls.filter((call) => call.key === ROUTES.START);
    expect(idempotencyKeyOf(starts[0]!)).not.toBe(idempotencyKeyOf(starts[1]!));
    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
    expect(text.value).toBe("Edited input.");
    // The progress notice lives in the result card, next to the still-relevant "previous details" one.
    const resultCard = screen.getByRole("heading", { name: "Test result", level: 2 }).closest("section")!;
    const progress = within(resultCard).getByTestId("run-progress");
    expect(within(progress).getByRole("status").textContent).toContain("Running…");
    expect(progress.compareDocumentPosition(screen.getByText(RESULT_TEXT)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(resultCard).getByText("Created from previous details")).toBeTruthy();
    routed.resolveCall(ROUTES.RESULT, 1, resultResponse(TEST_PRODUCT_IDS, { output: { text: "Second result." } }));
    await screen.findByText("Second result.");
    expect(screen.queryByTestId("run-progress")).toBeNull();
    expect(screen.queryByText("Created from previous details")).toBeNull();

    // Copy and New task share one action group.
    const copy = screen.getByRole("button", { name: "Copy" });
    const newTask = screen.getByRole("button", { name: "New task" });
    expect(copy.parentElement).toBe(newTask.parentElement);
    fireEvent.click(copy);
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());

    fireEvent.click(newTask);
    expect(text.value).toBe("");
    expect(screen.queryByText("Second result.")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(text));
    await waitFor(() => expect(screen.getByText("1 of 3 runs remaining.")).toBeTruthy());
  });

  it("shows a regeneration error in the result card above the retained result", async () => {
    const { client } = makeClient({
      ...bootRoutes(),
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS), quotaResponse(TEST_PRODUCT_IDS, { used_count: 1, remaining_count: 2 })],
      [ROUTES.START]: [startResponse(), errorResponse(500, "internal_error")],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [resultResponse(TEST_PRODUCT_IDS)],
    });
    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    const previousResult = await screen.findByText(RESULT_TEXT);

    fireEvent.click(screen.getByRole("button", { name: "Run again" }));

    const error = await screen.findByText("Could not start Test Product. Please try again.");
    const resultCard = screen.getByRole("heading", { name: "Test result", level: 2 }).closest("section")!;
    expect(resultCard.contains(error)).toBe(true);
    expect(error.compareDocumentPosition(previousResult) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("Some input text.");
  });

  it("enters a quota-exhausted state from the advisory quota check: notice in the result card, submit disabled, no scenario started", async () => {
    const { client, calls } = makeClient({
      ...bootRoutes(),
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS, { used_count: 3, remaining_count: 0, exhausted: true })],
    });

    renderPage({ client });

    const notice = await screen.findByText("You've used all your Test Product runs for now.");
    expect(within(screen.getByRole("heading", { name: "Test result", level: 2 }).closest("section")!).getByText(notice.textContent!)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(true);
    expect(calls.some((call) => call.key === ROUTES.START)).toBe(false);
  });

  it("enters a quota-exhausted state when the authoritative start rejects with 429, showing no fake progress", async () => {
    const { client } = makeClient({
      ...bootRoutes(),
      [ROUTES.START]: [errorResponse(429, "quota_exhausted")],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();

    submit();

    await waitFor(() => expect(screen.getByText("You've used all your Test Product runs for now.")).toBeTruthy());
    expect(screen.queryByRole("status", { name: /running/i })).toBeNull();
  });

  it("does not let a late advisory quota response clobber an in-progress or completed run", async () => {
    // Call 0 is the boot-time advisory GET, call 1 the post-acceptance refresh.
    const { client, resolveCall } = makeClientWithDeferredCalls(
      {
        [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS)],
        [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
        [ROUTES.START]: [startResponse()],
        [ROUTES.SESSION]: [sessionResponse()],
        [ROUTES.RESULT]: [resultResponse(TEST_PRODUCT_IDS)],
      },
      { [ROUTES.QUOTA]: 3 },
    );

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    // Completion refresh settles before the older boot/reserve reads.
    resolveCall(ROUTES.QUOTA, 2, quotaResponse(TEST_PRODUCT_IDS, { used_count: 3, remaining_count: 0, exhausted: true }));
    await waitFor(() => expect(screen.getByText("0 of 3 runs remaining.")).toBeTruthy());
    // The older boot-time response then arrives; it must not overwrite the newer counter...
    resolveCall(ROUTES.QUOTA, 0, quotaResponse(TEST_PRODUCT_IDS, { used_count: 1, remaining_count: 2 }));
    resolveCall(ROUTES.QUOTA, 1, quotaResponse(TEST_PRODUCT_IDS, { used_count: 0, reserved_count: 1 }));
    await act(async () => {});
    expect(screen.getByText("0 of 3 runs remaining.")).toBeTruthy();
    // ...and neither may replace the already-completed run.
    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
    expect(screen.queryByText("You've used all your Test Product runs for now.")).toBeNull();
  });

  it("preserves entered form values and retries with the same Idempotency-Key after a retryable start failure", async () => {
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(500, "internal_error"), errorResponse(500, "internal_error"), startResponse()],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();

    submit();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));

    // Values must still be in the form -- a recoverable failure must not reset them.
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("Some input text.");

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitForResult();
    const startCalls = calls.filter((call) => call.key === ROUTES.START);
    // The first submit already retried once on its own (500, 500), then "Try again" succeeded.
    expect(startCalls).toHaveLength(3);
    expect(idempotencyKeyOf(startCalls[0]!)).toBeTruthy();
    expect(new Set(startCalls.map((call) => idempotencyKeyOf(call))).size).toBe(1);
  });

  it("retries an ambiguous /start failure once on its own with the same Idempotency-Key", async () => {
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(500, "internal_error"), startResponse()],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitForResult();
    const startCalls = calls.filter((call) => call.key === ROUTES.START);
    expect(startCalls).toHaveLength(2);
    expect(idempotencyKeyOf(startCalls[0]!)).toBe(idempotencyKeyOf(startCalls[1]!));
  });

  it("retries a 5xx that carries no error envelope (a proxy's HTML 502) with the same Idempotency-Key", async () => {
    const htmlBadGateway = new Response("<html><body>502 Bad Gateway</body></html>", {
      status: 502,
      headers: { "Content-Type": "text/html" },
    });
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [htmlBadGateway, startResponse()],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitForResult();
    const startCalls = calls.filter((call) => call.key === ROUTES.START);
    expect(startCalls).toHaveLength(2);
    expect(idempotencyKeyOf(startCalls[0]!)).toBe(idempotencyKeyOf(startCalls[1]!));
  });

  it.each([408, 422, 429])("never retries a definite %s /start rejection automatically", async (status) => {
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(status, "start_rejected"), startResponse()],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
  });

  it("unlocks the form after a 4xx /start rejection with no error envelope, and resubmits with a new Idempotency-Key", async () => {
    // A proxy or older API can answer 422 with HTML: the rejection is just as definite as an
    // enveloped one, so the form must not stay locked replaying the same rejected key.
    const htmlUnprocessable = new Response("<html>422</html>", {
      status: 422,
      headers: { "Content-Type": "text/html" },
    });
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [htmlUnprocessable, startResponse()],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(false);

    submit();
    await waitForResult();
    const startCalls = calls.filter((call) => call.key === ROUTES.START);
    expect(startCalls).toHaveLength(2);
    expect(idempotencyKeyOf(startCalls[0]!)).not.toBe(idempotencyKeyOf(startCalls[1]!));
  });

  it.each([429, 403])(
    "keeps the Idempotency-Key when the automatic retry of an ambiguous /start meets an edge HTML %i",
    async (status) => {
      // The first POST may have created the session before its response was lost; the edge
      // rejecting the retry proves nothing about it, so "Try again" must replay the same key.
      const htmlBadGateway = new Response("<html>502</html>", { status: 502, headers: { "Content-Type": "text/html" } });
      const htmlEdgeRejection = new Response(`<html>${status}</html>`, {
        status,
        headers: { "Content-Type": "text/html" },
      });
      const { client, calls } = makeClient({
        ...happyPathRoutes(),
        [ROUTES.START]: [htmlBadGateway, htmlEdgeRejection, startResponse()],
      });

      renderPage({ client });
      await waitForForm();
      fillValidForm();
      submit();

      await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));

      await waitForResult();
      const startCalls = calls.filter((call) => call.key === ROUTES.START);
      expect(startCalls).toHaveLength(3);
      expect(new Set(startCalls.map((call) => idempotencyKeyOf(call))).size).toBe(1);
    },
  );

  it.each([429, 403])(
    "keeps the Idempotency-Key when a manual Try again after ambiguous /start attempts meets an edge HTML %i",
    async (status) => {
      // The attempt history belongs to the key, not to one submit: the edge rejecting the third,
      // manual request still settles nothing about the first two.
      const htmlBadGateway = () => new Response("<html>502</html>", { status: 502, headers: { "Content-Type": "text/html" } });
      const htmlEdgeRejection = new Response(`<html>${status}</html>`, {
        status,
        headers: { "Content-Type": "text/html" },
      });
      const { client, calls } = makeClient({
        ...happyPathRoutes(),
        [ROUTES.START]: [htmlBadGateway(), htmlBadGateway(), htmlEdgeRejection, startResponse()],
      });

      renderPage({ client });
      await waitForForm();
      fillValidForm();
      submit();
      await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy());
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(3));
      await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy());
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));

      await waitForResult();
      const startCalls = calls.filter((call) => call.key === ROUTES.START);
      expect(startCalls).toHaveLength(4);
      expect(new Set(startCalls.map((call) => idempotencyKeyOf(call))).size).toBe(1);
    },
  );

  it.each([429, 403])(
    "keeps the Idempotency-Key when a Try again after a garbled /start 200 meets an edge HTML %i",
    async (status) => {
      // A 200 is the strongest sign the session was created, even when its body cannot be read.
      const garbledOk = new Response("<html>ok</html>", { status: 200, headers: { "Content-Type": "text/html" } });
      const htmlEdgeRejection = new Response(`<html>${status}</html>`, {
        status,
        headers: { "Content-Type": "text/html" },
      });
      const { client, calls } = makeClient({
        ...happyPathRoutes(),
        [ROUTES.START]: [garbledOk, htmlEdgeRejection, startResponse()],
      });

      renderPage({ client });
      await waitForForm();
      fillValidForm();
      submit();
      await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy());
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(2));
      await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy());
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));

      await waitForResult();
      const startCalls = calls.filter((call) => call.key === ROUTES.START);
      expect(startCalls).toHaveLength(3);
      expect(new Set(startCalls.map((call) => idempotencyKeyOf(call))).size).toBe(1);
    },
  );

  it.each([429, 403])(
    "resumes polling the session a start already created on Try again, never re-sending /start (edge HTML %i queued)",
    async (status) => {
      // start 200 (S1) -> GET S1 503 -> Try again: re-sending /start could meet an edge 4xx that
      // releases the key and lets the next try start a second, quota-spending session.
      const htmlEdgeRejection = new Response(`<html>${status}</html>`, {
        status,
        headers: { "Content-Type": "text/html" },
      });
      const { client, calls } = makeClient({
        ...happyPathRoutes(),
        [ROUTES.START]: [startResponse(), htmlEdgeRejection, startResponse({ scenario_session_id: "session_2" })],
        [ROUTES.SESSION]: [errorResponse(503, "internal_error"), sessionResponse()],
      });

      renderPage({ client });
      await waitForForm();
      fillValidForm();
      submit();
      await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy());
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));

      await waitForResult();
      expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
      expect(calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(2);
    },
  );

  it("starts a genuinely new logical submission (new Idempotency-Key) after a terminal execution failure, instead of replaying the dead session", async () => {
    const SECOND_SESSION_ROUTE = "GET /v1/scenario-sessions/session_2";
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [startResponse(), startResponse({ scenario_session_id: "session_2" })],
      [ROUTES.SESSION]: [sessionResponse({ status: "failed" })],
      [ROUTES.RESULT]: [resultResponse(TEST_PRODUCT_IDS, { scenario_session_id: "session_2" })],
      [SECOND_SESSION_ROUTE]: [
        sessionResponse({ scenario_session_id: "session_2", status: "completed", result_artifact_id: "result_1" }),
      ],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(screen.getByText(RUN_FAILED)).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    // Same, unchanged form values -- the natural case a user retries without editing anything.
    submit();

    await waitForResult();
    const startCalls = calls.filter((call) => call.key === ROUTES.START);
    expect(startCalls).toHaveLength(2);
    expect(idempotencyKeyOf(startCalls[0]!)).toBeTruthy();
    expect(idempotencyKeyOf(startCalls[1]!)).toBeTruthy();
    expect(idempotencyKeyOf(startCalls[0]!)).not.toBe(idempotencyKeyOf(startCalls[1]!));
  });

  it("also uses a new Idempotency-Key when the user bypasses \"Try again\" and clicks the form's own Submit button directly after a terminal execution failure", async () => {
    // unknown-error is grouped with the form-showing phases, so the ordinary submit button stays
    // enabled and reachable -- the fix must not rely on the user going through the dedicated
    // "Try again" control.
    const SECOND_SESSION_ROUTE = "GET /v1/scenario-sessions/session_2";
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [startResponse(), startResponse({ scenario_session_id: "session_2" })],
      [ROUTES.SESSION]: [sessionResponse({ status: "failed" })],
      [ROUTES.RESULT]: [resultResponse(TEST_PRODUCT_IDS, { scenario_session_id: "session_2" })],
      [SECOND_SESSION_ROUTE]: [
        sessionResponse({ scenario_session_id: "session_2", status: "completed", result_artifact_id: "result_1" }),
      ],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitFor(() => expect(screen.getByText(RUN_FAILED)).toBeTruthy());

    // Same, unchanged form values -- directly hitting the form's own submit button, not "Try
    // again".
    submit();

    await waitForResult();
    const startCalls = calls.filter((call) => call.key === ROUTES.START);
    expect(startCalls).toHaveLength(2);
    expect(idempotencyKeyOf(startCalls[0]!)).toBeTruthy();
    expect(idempotencyKeyOf(startCalls[1]!)).toBeTruthy();
    expect(idempotencyKeyOf(startCalls[0]!)).not.toBe(idempotencyKeyOf(startCalls[1]!));
  });

  it("retries just the result fetch, without starting a new (quota-consuming) run, after a transient failure to fetch an already-completed session's result", async () => {
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.RESULT]: [errorResponse(500, "internal_error"), resultResponse(TEST_PRODUCT_IDS)],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() =>
      expect(screen.getByText("Your result is ready, but we couldn't load it. Please try again.")).toBeTruthy(),
    );
    // The run already succeeded: the form stays visible with the entered text but locked, and the
    // submit button cannot start a second, wasteful run.
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(true);
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("Some input text.");
    expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitForResult();
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
    expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(2);
  });

  it("lands on the safe error state when the completed result is unusable by the product", async () => {
    const { client } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.RESULT]: [resultResponse(TEST_PRODUCT_IDS, { output: { unexpected: 42 } })],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(screen.getByText(RUN_FAILED)).toBeTruthy());
    expect(screen.queryByText(RESULT_TEXT)).toBeNull();
  });

  it("keeps the copied result readable when the next-action call fails", async () => {
    const { client } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.NEXT_ACTION]: [errorResponse(500, "internal_error")],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
  });

  it("reports the full funnel to an injected onEvent handler, with no form/result text in any payload", async () => {
    const events: ProductRunEvent[] = [];
    const { client } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.NEXT_ACTION]: [sessionResponse({ status: "completed" })],
    });

    renderPage({ client, onEvent: (event) => events.push(event) });
    await waitFor(() => expect(events).toEqual([{ type: "product_viewed", guestId: "guest_1" }]));

    fillValidForm();
    expect(events).toEqual([
      { type: "product_viewed", guestId: "guest_1" },
      { type: "form_started", guestId: "guest_1" },
    ]);

    // A second field edit must not emit a second "form_started".
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "Edited input text." } });
    expect(events.filter((event) => event.type === "form_started")).toHaveLength(1);

    submit();
    await waitForResult();
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());

    expect(events).toEqual([
      { type: "product_viewed", guestId: "guest_1" },
      { type: "form_started", guestId: "guest_1" },
      { type: "form_submitted", guestId: "guest_1" },
      { type: "scenario_completed", scenarioSessionId: "session_1", guestId: "guest_1", resultViewed: true },
      { type: "copy_activated", scenarioSessionId: "session_1", guestId: "guest_1" },
    ]);
    const serialized = JSON.stringify(events);
    expect(serialized).not.toContain("input text");
    expect(serialized).not.toContain(RESULT_TEXT);
  });

  it.each([
    ["is left unset", undefined, true],
    ["returns true", () => true, true],
    ["returns false", () => false, false],
    [
      "throws",
      () => {
        throw new Error("boom");
      },
      false,
    ],
  ])("reports resultViewed per emitsResultViewed when it %s, still completing and rendering the result", async (_name, hook, expected) => {
    const events: ProductRunEvent[] = [];
    const { client } = makeClient(happyPathRoutes());
    const definition = { ...testProductDefinition, emitsResultViewed: hook };

    render(<ProductRunPage definition={definition} client={client} onEvent={(event) => events.push(event)} />);
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    // `scenario_completed` comes from a commit-time effect, so it can land just after the DOM does.
    await waitFor(() =>
      expect(events.filter((event) => event.type === "scenario_completed")).toEqual([
        { type: "scenario_completed", scenarioSessionId: "session_1", guestId: "guest_1", resultViewed: expected },
      ]),
    );
    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
  });

  it("emits scenario_completed only after the result has rendered: a renderer that throws never reports a viewed result", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const events: ProductRunEvent[] = [];
    const { client } = makeClient(happyPathRoutes());
    const definition = {
      ...testProductDefinition,
      Result: () => {
        throw new Error("render failed");
      },
    };

    render(
      <TestErrorBoundary>
        <ProductRunPage definition={definition} client={client} onEvent={(event) => events.push(event)} />
      </TestErrorBoundary>,
    );
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(screen.getByText("render boundary")).toBeTruthy());
    expect(events.map((event) => event.type)).not.toContain("scenario_completed");
    vi.restoreAllMocks();
  });

  it("emits scenario_completed exactly once per session under StrictMode's effect replay", async () => {
    const events: ProductRunEvent[] = [];
    const { client } = makeClient(happyPathRoutes());

    render(
      <StrictMode>
        <ProductRunPage definition={testProductDefinition} client={client} onEvent={(event) => events.push(event)} />
      </StrictMode>,
    );
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    await waitFor(() => expect(events.filter((event) => event.type === "scenario_completed")).toHaveLength(1));
  });

  it("emits copy_activated even when the completed session has no checkpoint id, only skipping the next-action call", async () => {
    const events: ProductRunEvent[] = [];
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.SESSION]: [sessionResponse({ current_checkpoint_id: null })],
    });

    renderPage({ client, onEvent: (event) => events.push(event) });
    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    await waitFor(() => expect(events.some((event) => event.type === "copy_activated")).toBe(true));
    expect(calls.some((call) => call.key === ROUTES.NEXT_ACTION)).toBe(false);
  });

  it("retrying after a failed submission emits a second form_submitted", async () => {
    const events: ProductRunEvent[] = [];
    const { client } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(500, "internal_error"), errorResponse(500, "internal_error"), startResponse()],
    });

    renderPage({ client, onEvent: (event) => events.push(event) });
    await waitForForm();
    fillValidForm();
    submit();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitForResult();

    expect(events.filter((event) => event.type === "form_submitted")).toHaveLength(2);
  });

  it.each<{ label: string; onEvent: Props["onEvent"] }>([
    { label: "no handler at all", onEvent: undefined },
    {
      label: "a throwing handler",
      onEvent: () => {
        throw new Error("handler boom");
      },
    },
    {
      label: "an async handler that rejects",
      // Deliberately a Promise-returning handler -- exactly the shape emitEvent() must survive
      // (TS's `() => void` accepts an `async` handler structurally; see emitEvent()'s docstring).
      // eslint-disable-next-line @typescript-eslint/no-misused-promises
      onEvent: () => Promise.reject(new Error("async handler boom")),
    },
  ])("keeps working through the full flow with $label", async ({ onEvent }) => {
    const { client } = makeClient(happyPathRoutes());

    renderPage({ client, onEvent });

    await waitForForm();
    fillValidForm();
    submit();
    await waitForResult();
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
  });

  it.each([
    { durationMs: 20_000, status: "running", attached: false },
    { durationMs: 70_000, status: "running", attached: false },
    { durationMs: 1_210_000, status: "running", attached: false },
    { durationMs: 1_210_000, status: "started", attached: true },
  ])("keeps $status for $durationMs ms on the same session (attached=$attached)", async ({ durationMs, status, attached }) => {
    let completed = false;
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.SESSION]: Array.from({ length: Math.ceil(durationMs / 2_000) + 5 }, () =>
        () => sessionResponse({ status: completed ? "completed" : status })),
    });
    vi.useFakeTimers();
    const { unmount } = renderPage({ client, ...(attached ? { attachSessionId: "session_1" } : {}) });
    try {
      await act(async () => { await advance(100); });
      if (!attached) {
        fillValidForm();
        submit();
      }
      await act(async () => { await advance(durationMs, 2_000); });
      expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
      expect(screen.queryByText(RESULT_TEXT)).toBeNull();
      expect(screen.getByRole("button", { name: "Generating…" }).hasAttribute("disabled")).toBe(true);
      const progress = screen.getByTestId("run-progress");
      expect(progress.dataset.stage).toBe(durationMs >= 60_000 ? "long" : "normal");
      expect(within(progress).getByText(`Elapsed: ${Math.floor(durationMs / 60_000)}:${String(durationMs / 1_000 % 60).padStart(2, "0")}`)).toBeTruthy();
      expect(screen.getByRole("heading", { name: "Test result" }).closest("section")!.contains(progress)).toBe(true);
      completed = true;
      await act(async () => { await advance(2_000); });
      expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
      expect(screen.queryByTestId("run-progress")).toBeNull();
      expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(attached ? 0 : 1);
      expect(calls.filter((call) => call.key.startsWith("GET /v1/scenario-sessions/"))
        .every((call) => call.key === ROUTES.SESSION)).toBe(true);
      expect(calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(durationMs / 2_000 + 2);
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
      await act(async () => { await advance(0); });
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(RESULT_TEXT);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it.each(["network", "timeout"])("rechecks the accepted session after a %s failure without another start", async (failure) => {
    let failedOnce = false;
    const { client, calls } = makeClientCapturingRequests(happyPathRoutes(), (key, init) => {
      if (key !== ROUTES.SESSION || failedOnce) return undefined;
      failedOnce = true;
      if (failure === "network") throw new TypeError("Connection lost");
      return new Promise<Response>((_resolve, reject) => {
        init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
      });
    });
    vi.useFakeTimers();
    const { unmount } = renderPage({ client });
    try {
      await act(async () => { await advance(100); });
      fillValidForm();
      submit();
      await act(async () => { await advance(10_100); });
      expect(screen.queryByText(RUN_FAILED)).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await act(async () => { await advance(100); });
      expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
      expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
      expect(calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(2);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("stops polling on unmount after renewing a healthy window", async () => {
    const { client, calls } = makeClientCapturingRequests({
      ...happyPathRoutes(),
      [ROUTES.SESSION]: Array.from({ length: 310 }, () => () => sessionResponse({ status: "running" })),
    });
    vi.useFakeTimers();
    const { unmount } = renderPage({ client });
    try {
      await act(async () => { await advance(100); });
      fillValidForm();
      submit();
      await act(async () => { await advance(602_000, 2_000); });
      expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
      unmount();
      const callCount = calls.length;
      await act(async () => { await advance(10_000); });
      expect(calls).toHaveLength(callCount);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("submits freshly edited values, with a new Idempotency-Key, instead of silently replaying stale ones after a retryable failure", async () => {
    // Code review finding [P1]: a definite 4xx (never an ambiguous 5xx/network/timeout) is what
    // makes this edit safe -- the backend rejected the request before ever creating a session, so
    // there's nothing to reattach to and no risk a fresh submit doubles up a run.
    const { client, calls } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(422, "scenario_input_invalid"), startResponse()],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));

    // The form re-enables in this phase -- an edit made here must actually reach the backend.
    await waitFor(() => expect((screen.getByLabelText("Text") as HTMLInputElement).disabled).toBe(false));
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "Edited input text." } });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitForResult();
    const startCalls = calls.filter((call) => call.key === ROUTES.START);
    expect(startCalls).toHaveLength(2);
    expect(JSON.parse(startCalls[1]!.init.body as string)).toMatchObject({ input: { text: "Edited input text." } });
    // A genuinely different submission must mint a fresh key, not reuse the pre-edit one.
    expect(idempotencyKeyOf(startCalls[1]!)).not.toBe(idempotencyKeyOf(startCalls[0]!));
  });

  it("treats a permanently unavailable result as a dead run, not a same-artifact retry", async () => {
    const { client } = makeClient({
      ...bootRoutes(),
      [ROUTES.START]: [startResponse()],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [errorResponse(404, "result_artifact_not_found")],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(screen.getByText(RUN_FAILED)).toBeTruthy());
    // Not the same-artifact "couldn't load it" retry -- that would strand the user on an artifact
    // the backend has definitively rejected, forever.
    expect(screen.queryByText("Your result is ready, but we couldn't load it. Please try again.")).toBeNull();
  });

  it("ignores a stale, slower result-fetch retry so it can't clobber an already-applied newer success", async () => {
    const { client, calls, resolveCall } = makeClientWithDeferredCalls(
      {
        ...bootRoutes(),
        [ROUTES.START]: [startResponse()],
        [ROUTES.SESSION]: [sessionResponse()],
      },
      { [ROUTES.RESULT]: 3 },
    );

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(1));
    resolveCall(ROUTES.RESULT, 0, errorResponse(500, "internal_error"));
    await waitFor(() =>
      expect(screen.getByText("Your result is ready, but we couldn't load it. Please try again.")).toBeTruthy(),
    );

    // Two overlapping retries -- the retry button isn't disabled while a fetch is in flight.
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(3));

    // The later (newer-generation) call settles first, with the real result.
    resolveCall(ROUTES.RESULT, 2, resultResponse(TEST_PRODUCT_IDS));
    await waitForResult();

    // The earlier (now-stale) call settles after, with a failure -- must not clobber the result
    // already showing.
    resolveCall(ROUTES.RESULT, 1, errorResponse(500, "internal_error"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
    expect(screen.queryByText("Your result is ready, but we couldn't load it. Please try again.")).toBeNull();
  });

  it("does not let a stale result-fetch retry from a superseded session corrupt the new session's own state", async () => {
    const SECOND_SESSION_ROUTE = "GET /v1/scenario-sessions/session_2";
    const SECOND_RESULT_ROUTE = "GET /v1/results/result_2";
    const { client, calls, resolveCall } = makeClientWithDeferredCalls(
      {
        ...bootRoutes(),
        [ROUTES.START]: [startResponse(), startResponse({ scenario_session_id: "session_2" })],
        [ROUTES.SESSION]: [sessionResponse()],
        [SECOND_SESSION_ROUTE]: [
          sessionResponse({ scenario_session_id: "session_2", status: "completed", result_artifact_id: "result_2" }),
        ],
      },
      { [ROUTES.RESULT]: 3, [SECOND_RESULT_ROUTE]: 1 },
    );

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    // Session 1's initial result fetch fails transiently.
    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(1));
    resolveCall(ROUTES.RESULT, 0, errorResponse(500, "internal_error"));
    await waitFor(() =>
      expect(screen.getByText("Your result is ready, but we couldn't load it. Please try again.")).toBeTruthy(),
    );

    // Two overlapping retries, both still for session 1's own artifact.
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(3));

    // The first retry comes back permanently rejected -- session 1 is a dead end, so the form for
    // a fresh run reappears. The second retry is deliberately left pending here.
    resolveCall(ROUTES.RESULT, 1, errorResponse(404, "result_artifact_unavailable"));
    await waitFor(() => expect(screen.getByText(RUN_FAILED)).toBeTruthy());

    // Start a brand new, unrelated session 2 -- its own result fetch is deliberately left pending
    // too, so the next step lands squarely in the window the original bug report describes.
    submit();
    await waitFor(() => expect(calls.filter((call) => call.key === SECOND_RESULT_ROUTE)).toHaveLength(1));

    // Session 1's still-pending second retry resolves now, *while session 2's own result fetch is
    // still in flight*. It belongs to an already-superseded session, so it must not be allowed to
    // act on session 2's state at all -- not even via the same "permanently unavailable" outcome
    // that was a correct, deterministic verdict for session 1's own artifact.
    resolveCall(ROUTES.RESULT, 2, errorResponse(404, "result_artifact_unavailable"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText(RUN_FAILED)).toBeNull();

    // Session 2's own result then arrives and must be shown, undisturbed.
    resolveCall(SECOND_RESULT_ROUTE, 0, resultResponse(TEST_PRODUCT_IDS, { scenario_session_id: "session_2", result_artifact_id: "result_2" }));
    await waitForResult();
    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
  });

  it.each([1, 2])("accepts a concurrent valid result after retry %i returns another artifact", async (foreign) => {
    const { client, calls, resolveCall } = makeClientWithDeferredCalls(happyPathRoutes(), { [ROUTES.RESULT]: 3 });
    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();
    await waitFor(() => expect(calls.some((call) => call.key === ROUTES.RESULT)).toBe(true));
    resolveCall(ROUTES.RESULT, 0, errorResponse(503, "unavailable"));
    const retry = await screen.findByRole("button", { name: "Try again" });
    fireEvent.click(retry);
    fireEvent.click(retry);
    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(3));
    await act(async () => resolveCall(ROUTES.RESULT, foreign, resultResponse(TEST_PRODUCT_IDS, { result_artifact_id: "other" })));
    expect(screen.queryByText(RESULT_TEXT)).toBeNull();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
    resolveCall(ROUTES.RESULT, foreign === 1 ? 2 : 1, resultResponse(TEST_PRODUCT_IDS));
    await waitForResult();
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
  });

  it("keeps an already-successful result-fetch retry even when an even-newer overlapping retry later fails", async () => {
    const { client, calls, resolveCall } = makeClientWithDeferredCalls(
      {
        ...bootRoutes(),
        [ROUTES.START]: [startResponse()],
        [ROUTES.SESSION]: [sessionResponse()],
      },
      { [ROUTES.RESULT]: 3 },
    );

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(1));
    resolveCall(ROUTES.RESULT, 0, errorResponse(500, "internal_error"));
    await waitFor(() =>
      expect(screen.getByText("Your result is ready, but we couldn't load it. Please try again.")).toBeTruthy(),
    );

    // Two overlapping retries -- the retry button isn't disabled while a fetch is in flight.
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(3));

    // The earlier (older-generation) retry settles first, with the real result -- this is the
    // reverse of the resolution order the sibling test above covers, and generation order alone
    // (call 1 started before call 2) must not be what decides the outcome here.
    resolveCall(ROUTES.RESULT, 1, resultResponse(TEST_PRODUCT_IDS));
    await waitForResult();

    // The later (newer-generation) retry settles after, with a failure -- it's just a transient
    // problem with *that* network call, not a fact about the artifact itself, so it must not
    // clobber the result the older call already, correctly, obtained.
    resolveCall(ROUTES.RESULT, 2, errorResponse(500, "internal_error"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(screen.getByText(RESULT_TEXT)).toBeTruthy();
    expect(screen.queryByText("Your result is ready, but we couldn't load it. Please try again.")).toBeNull();
  });

  it("does not emit form_started with no guest id when identity fails at boot, not just after a self-heal retry", async () => {
    const events: ProductRunEvent[] = [];
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS)],
      // Boot-time identity resolution itself fails -- no self-heal (that only runs after a start
      // call rejects with guest_identity_not_found) is involved here.
      [ROUTES.GUEST_IDENTITY]: [errorResponse(500, "internal_error")],
    });

    renderPage({ client, onEvent: (event) => events.push(event) });
    await waitForForm();
    expect(screen.getByText("We couldn't verify your identity. Please reload the page and try again.")).toBeTruthy();

    // The form is still interactive despite the unresolved identity; typing into it must not fire
    // a permanently-unrecoverable form_started with guestId: undefined.
    fillValidForm();

    expect(events.some((event) => event.type === "form_started")).toBe(false);
  });

  it("does not offer a retry that would submit with no guest identity after a failed guest-identity self-heal", async () => {
    const { client, calls } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS)],
      // First call succeeds (boot); the second is the self-heal refresh triggered below, and it
      // fails, so no valid guest id survives it.
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(), errorResponse(500, "internal_error")],
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS)],
      [ROUTES.START]: [errorResponse(404, "guest_identity_not_found")],
    });

    renderPage({ client });
    await waitForForm();
    fillValidForm();
    submit();

    await waitFor(() =>
      expect(screen.getByText("We couldn't verify your identity. Please reload the page and try again.")).toBeTruthy(),
    );
    expect(screen.getByText("Please try again.")).toBeTruthy();

    // No "Try again" action offered for this dead end -- clicking one would only submit with
    // guest_id: null.
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
  });

  it("retries runtime config on a later mount sharing the same client, instead of caching a failed fetch forever", async () => {
    // Code review finding: the runtime-config cache used to store the raw pending promise
    // unconditionally; since getRuntimeConfig() resolves {ok: false} rather than rejecting on a
    // network failure, that failure got remembered forever, permanently boot-erroring every later
    // mount for the same (client, productId) -- e.g. every mode in Client Update Writer's mode
    // switcher, which remounts ProductRunPage on switch while reusing the same client.
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [errorResponse(500, "internal_error"), runtimeConfigResponse(TEST_PRODUCT_IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS)],
    });

    const first = renderPage({ client });
    await waitFor(() =>
      expect(screen.getByText("Test Product is unavailable right now. Please reload the page.")).toBeTruthy(),
    );
    first.unmount();

    renderPage({ client });
    await waitForForm();
  });

  it("dedupes product_viewed/form_started across remounts sharing the same client and productId", async () => {
    // Code review finding: productViewedFiredRef/formStartedRef were per-component-instance refs,
    // so a remount (e.g. Client Update Writer's key={modeId} mode switch) reset them and could
    // refire these top-of-funnel events once per mode instead of once per real visit.
    const events: ProductRunEvent[] = [];
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS), runtimeConfigResponse(TEST_PRODUCT_IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS), quotaResponse(TEST_PRODUCT_IDS)],
    });

    const first = render(
      <ProductRunPage definition={testProductDefinition} client={client} onEvent={(event) => events.push(event)} />,
    );
    await waitForForm();
    fillValidForm();
    first.unmount();

    render(
      <ProductRunPage definition={testProductDefinition} client={client} onEvent={(event) => events.push(event)} />,
    );
    await waitForForm();
    fillValidForm();

    expect(events.filter((event) => event.type === "product_viewed")).toHaveLength(1);
    expect(events.filter((event) => event.type === "form_started")).toHaveLength(1);
  });

  it("refires product_viewed/form_started on a remount with a new visitId, even sharing the same client", async () => {
    // Code review finding [P1]: the (client, productId)-only dedupe above lives for as long as the
    // client instance does, not for one visit -- apps/web-mirror's own route wrapper keeps one
    // client across a client-side navigation between products, so a genuine A -> B -> A revisit to
    // the same product shares that client and silently dropped these events on the second visit.
    // `visitId` (minted fresh per landing by that route wrapper) fixes this: a new visitId here
    // must refire both events, proving the dedupe is scoped to the visit, not the client.
    const events: ProductRunEvent[] = [];
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS), runtimeConfigResponse(TEST_PRODUCT_IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS), quotaResponse(TEST_PRODUCT_IDS)],
    });

    const first = render(
      <ProductRunPage
        definition={testProductDefinition}
        client={client}
        visitId="visit-1"
        onEvent={(event) => events.push(event)}
      />,
    );
    await waitForForm();
    fillValidForm();
    first.unmount();

    render(
      <ProductRunPage
        definition={testProductDefinition}
        client={client}
        visitId="visit-2"
        onEvent={(event) => events.push(event)}
      />,
    );
    await waitForForm();
    fillValidForm();

    expect(events.filter((event) => event.type === "product_viewed")).toHaveLength(2);
    expect(events.filter((event) => event.type === "form_started")).toHaveLength(2);
  });

  it("does not refire product_viewed/form_started across a remount sharing the same visitId (a mode switch)", async () => {
    // The other half of the visitId fix: Client Update Writer's mode switcher passes the *same*
    // visitId to every mode's ProductRunPage mount, so switching modes must still dedupe exactly
    // like the plain (client, productId) case did.
    const events: ProductRunEvent[] = [];
    const { client } = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(TEST_PRODUCT_IDS), runtimeConfigResponse(TEST_PRODUCT_IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS), quotaResponse(TEST_PRODUCT_IDS)],
    });

    const first = render(
      <ProductRunPage
        definition={testProductDefinition}
        client={client}
        visitId="shared-visit"
        onEvent={(event) => events.push(event)}
      />,
    );
    await waitForForm();
    fillValidForm();
    first.unmount();

    render(
      <ProductRunPage
        definition={testProductDefinition}
        client={client}
        visitId="shared-visit"
        onEvent={(event) => events.push(event)}
      />,
    );
    await waitForForm();
    fillValidForm();

    expect(events.filter((event) => event.type === "product_viewed")).toHaveLength(1);
    expect(events.filter((event) => event.type === "form_started")).toHaveLength(1);
  });

  it("reuses one in-memory guest identity across remounts against the same client when localStorage is unavailable", async () => {
    // Code review finding [P2]: the in-memory fallback storage was created per mount, so every
    // remount (a multi-mode product's mode switch, or navigating between products on one client)
    // minted a brand-new guest. It now lives per client, like localStorage would for the page.
    const { client, calls } = makeClient({
      ...bootRoutes(),
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse("guest_A"), guestIdentityResponse("guest_B")],
    });
    const storageSpy = vi.spyOn(window, "localStorage", "get").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    try {
      const first = renderPage({ client });
      await waitForForm();
      first.unmount();
      renderPage({ client });
      await waitForForm();

      expect(calls.filter((call) => call.key === ROUTES.GUEST_IDENTITY)).toHaveLength(1);
    } finally {
      cleanup();
      storageSpy.mockRestore();
    }
  });

  it("reports busy true from submit through a settled result, and false again after", async () => {
    // Code review finding [P1]: a multi-mode product needs to know when it's safe to remount
    // (switch mode) without abandoning an in-flight run -- this is the shared-runtime contract a
    // multi-mode caller (Client Update Writer) disables its own mode switch on.
    const busyStates: boolean[] = [];
    const { client } = makeClient(happyPathRoutes());

    renderPage({ client, onLockedChange: (busy) => busyStates.push(busy) });
    await waitForForm();
    fillValidForm();

    expect(busyStates).toEqual([false]);
    submit();
    await waitForResult();

    expect(busyStates).toEqual([false, true, false]);
  });

  it("reports busy true through a result-fetch-error, and false again once the retry succeeds", async () => {
    // Code review finding [P1]: result-fetch-error means the scenario session already completed
    // and consumed its quota unit -- only the follow-up result GET failed. A multi-mode caller must
    // not be told it's safe to remount (destroying the only handle on that already-paid-for result)
    // just because the phase isn't "submitting"/"running"/an ambiguous "retryable-error".
    const busyStates: boolean[] = [];
    const { client } = makeClient({
      ...bootRoutes(),
      [ROUTES.START]: [startResponse()],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [errorResponse(500, "internal_error"), resultResponse(TEST_PRODUCT_IDS)],
    });

    renderPage({ client, onLockedChange: (busy) => busyStates.push(busy) });
    await waitForForm();
    fillValidForm();
    submit();
    await waitFor(() =>
      expect(screen.getByText("Your result is ready, but we couldn't load it. Please try again.")).toBeTruthy(),
    );
    expect(busyStates.at(-1)).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitForResult();

    expect(busyStates.at(-1)).toBe(false);
  });

  it("stays busy through an ambiguous /start failure, but not through a deterministic one", async () => {
    // Code review finding [P1]: only a genuinely ambiguous /start failure (network/timeout/5xx) may
    // have already created a session server-side before the response was lost -- a definite 4xx
    // (e.g. scenario_input_invalid) never did, so treating it the same way over-blocks the form and
    // mode switch on a failure that's actually safe to abandon and resubmit.
    const ambiguousBusyStates: boolean[] = [];
    const { client: ambiguousClient } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(500, "internal_error"), errorResponse(500, "internal_error"), startResponse()],
    });
    renderPage({ client: ambiguousClient, onLockedChange: (busy) => ambiguousBusyStates.push(busy) });
    await waitForForm();
    fillValidForm();
    submit();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));
    expect(ambiguousBusyStates.at(-1)).toBe(true);
    expect((screen.getByLabelText("Text") as HTMLInputElement).disabled).toBe(true);

    cleanup();

    const deterministicBusyStates: boolean[] = [];
    const { client: deterministicClient } = makeClient({
      ...happyPathRoutes(),
      [ROUTES.START]: [errorResponse(422, "scenario_input_invalid"), startResponse()],
    });
    renderPage({ client: deterministicClient, onLockedChange: (busy) => deterministicBusyStates.push(busy) });
    await waitForForm();
    fillValidForm();
    submit();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/could not start test product/i));
    expect(deterministicBusyStates.at(-1)).toBe(false);
    expect((screen.getByLabelText("Text") as HTMLInputElement).disabled).toBe(false);
  });
});

describe("opt-in draft recovery", () => {
  const key = "anytoolai.product_draft.test_product.run";
  const definition = {
    ...testProductDefinition,
    draft: {
      parseValues(raw: unknown): TestProductValues | null {
        return typeof raw === "object" && raw !== null && "text" in raw && typeof raw.text === "string"
          ? { text: raw.text }
          : null;
      },
    },
  };

  function seed() {
    window.sessionStorage.setItem(key, JSON.stringify({
      v: 1, values: { text: "Stored draft" }, run: { scenarioSessionId: "session_1", input: { text: "Original input" } },
    }));
  }

  it("keeps products without opt-in free of draft restore and writes", async () => {
    seed();
    const stored = window.sessionStorage.getItem(key);
    const routed = makeClient(happyPathRoutes());
    renderPage({ client: routed.client });
    await waitForForm();
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("");
    fillValidForm();
    submit();
    await waitForResult();
    expect(window.sessionStorage.getItem(key)).toBe(stored);
  });

  it("loads unsent fields after a transient v1 read failure", async () => {
    const values = { text: "  Unsent draft  " };
    window.sessionStorage.setItem(key, JSON.stringify({ v: 1, values }));
    const reads = blockDraftReads(key, 1);
    try {
      const routed = makeClient(bootRoutes());
      render(<ProductRunPage definition={definition} client={routed.client} />);
      expect((await screen.findByLabelText<HTMLTextAreaElement>("Text")).value).toBe(values.text);
      expect(reads.mock.results.filter(result => result.type === "throw")).toHaveLength(1);
      expectNoRunRequests(routed.calls);
    } finally {
      reads.mockRestore();
    }
  });

  it("resumes only once under StrictMode and derives completion identity from the session", async () => {
    seed();
    const routed = makeClient(happyPathRoutes());
    const onEvent = vi.fn();
    render(<StrictMode><ProductRunPage definition={definition} client={routed.client} onEvent={onEvent} /></StrictMode>);
    await waitForResult();
    expect(routed.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
    expect(routed.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    await waitFor(() => expect(onEvent).toHaveBeenCalledWith({
      type: "scenario_completed", scenarioSessionId: "session_1", guestId: undefined, resultViewed: true,
    }));
  });

  it("gives handoff attachment precedence over a saved draft and run", async () => {
    seed();
    const routed = makeClient(happyPathRoutes());
    const onAttachBegin = vi.fn();
    render(<ProductRunPage definition={definition} client={routed.client} attachSessionId="session_1" onAttachBegin={onAttachBegin} />);
    await waitForResult();
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("");
    expect(routed.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
    expect(routed.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    expect(onAttachBegin).toHaveBeenCalledOnce();
  });

  it("survives a throwing product parser and removes its unusable saved run", async () => {
    seed();
    const routed = makeClient(bootRoutes());
    render(<ProductRunPage definition={{ ...definition, draft: { parseValues: () => { throw new Error("stale parser"); } } }} client={routed.client} />);
    await waitForForm();
    expect((screen.getByLabelText("Text") as HTMLTextAreaElement).value).toBe("");
    await waitFor(() => expect(window.sessionStorage.getItem(key)).not.toContain('"run"'));
    expect(routed.calls.some((call) => call.key === ROUTES.SESSION)).toBe(false);
  });

  it.each(["failed", "expired"])("forgets a terminal %s run and keeps the draft", async (status) => {
    seed();
    const routed = makeClient({ ...bootRoutes(), [ROUTES.SESSION]: [sessionResponse({ status })] });
    render(<ProductRunPage definition={definition} client={routed.client} />);
    expect(await screen.findByText(RUN_FAILED)).toBeTruthy();
    expect(screen.getByLabelText<HTMLTextAreaElement>("Text").value).toBe("Stored draft");
    expect(readProductDraft(key)).toEqual({ values: { text: "Stored draft" } });
    expect(routed.calls.filter(call => call.key === ROUTES.SESSION || call.key === ROUTES.START || call.key === ROUTES.RESULT)
      .map(call => call.key)).toEqual([ROUTES.SESSION]);
  });

  it("retains the accepted run across a transient result fetch failure and retries only that artifact", async () => {
    seed();
    const routed = makeClient({
      ...happyPathRoutes(),
      [ROUTES.RESULT]: [errorResponse(503, "temporarily_unavailable"), resultResponse(TEST_PRODUCT_IDS)],
    });
    render(<ProductRunPage definition={definition} client={routed.client} />);
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await waitForResult();
    expect(routed.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
    expect(routed.calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(2);
    expect(routed.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    expect(window.sessionStorage.getItem(key)).toContain('"run"');
  });
});


describe("new execution admission after terminal outcomes", () => {
  describe.each(["regenerate", "new-task", "failed", "expired", "missing-artifact", "invalid-result", "unavailable-result"] as const)("%s", (outcome) => {
    it.each([false, true])("waits for terminal quota and handles exhausted=%s without an extra START", async (exhausted) => {
      const terminalError = !["regenerate", "new-task"].includes(outcome);
      const routed = makeClientWithDeferredCalls({
        ...happyPathRoutes(),
        [ROUTES.START]: [startResponse(), startResponse()],
        [ROUTES.SESSION]: [sessionResponse({
          ...(outcome === "failed" || outcome === "expired" ? { status: outcome } : {}),
          ...(outcome === "missing-artifact" ? { result_artifact_id: null } : {}),
        }), sessionResponse()],
        [ROUTES.RESULT]: [outcome === "invalid-result" ? resultResponse(TEST_PRODUCT_IDS, { output: {} })
          : outcome === "unavailable-result" ? errorResponse(422, "result_artifact_unavailable") : resultResponse(TEST_PRODUCT_IDS),
        resultResponse(TEST_PRODUCT_IDS)],
      }, { [ROUTES.QUOTA]: 3 });
      renderPage({ client: routed.client });
      await waitForForm();
      await act(async () => routed.resolveCall(ROUTES.QUOTA, 0, quotaResponse(TEST_PRODUCT_IDS, { used_count: 2, remaining_count: 1 })));
      fillValidForm();
      submit();
      if (terminalError) {
        await screen.findByText(RUN_FAILED);
        fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      } else {
        await waitForResult();
        expect((screen.getByRole("button", { name: "Copy" }) as HTMLButtonElement).disabled).toBe(false);
        if (outcome === "new-task") fireEvent.click(screen.getByRole("button", { name: "New task" }));
      }
      expect(screen.getByText("Checking remaining runs…")).toBeTruthy();
      const field = screen.getByLabelText("Text") as HTMLTextAreaElement;
      expect(field.disabled).toBe(false);
      fireEvent.change(field, { target: { value: "Corrected input." } });
      const button = screen.getByRole("button", { name: outcome === "regenerate" ? "Run again" : "Run" }) as HTMLButtonElement;
      expect(button.disabled).toBe(true);
      fireEvent.submit(screen.getByRole("form"));
      await act(async () => {});
      expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
      // New task must retain the pending terminal read, not supersede it with another GET.
      expect(routed.calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(3);
      await act(async () => routed.resolveCall(ROUTES.QUOTA, 2, quotaResponse(TEST_PRODUCT_IDS, {
        used_count: exhausted ? 3 : 2, remaining_count: exhausted ? 0 : 1, exhausted,
      })));
      // An older reservation response cannot undo the terminal decision in either direction.
      await act(async () => routed.resolveCall(ROUTES.QUOTA, 1, quotaResponse(TEST_PRODUCT_IDS, {
        used_count: exhausted ? 0 : 3, remaining_count: exhausted ? 3 : 0, exhausted: !exhausted,
      })));
      expect(button.disabled).toBe(exhausted);
      expect(field.value).toBe("Corrected input.");
      fireEvent.submit(screen.getByRole("form"));
      fireEvent.submit(screen.getByRole("form"));
      await act(async () => {});
      expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(exhausted ? 1 : 2);
    });
  });
});


it("switches quota ownership on guest self-heal and ignores the old guest's late zero", async () => {
  const routed = makeClientWithDeferredCalls({
    ...happyPathRoutes(),
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse("guest_2")],
    [ROUTES.START]: [errorResponse(404, "guest_identity_not_found"), startResponse()],
  }, { [ROUTES.QUOTA]: 4 });
  renderPage({ client: routed.client });
  await waitForForm();
  fillValidForm();
  submit();
  await screen.findByRole("button", { name: "Try again" });
  await act(async () => routed.resolveCall(ROUTES.QUOTA, 1, quotaResponse(TEST_PRODUCT_IDS, { guest_id: "guest_2" })));
  await act(async () => routed.resolveCall(ROUTES.QUOTA, 0, quotaResponse(TEST_PRODUCT_IDS, {
    used_count: 3, remaining_count: 0, exhausted: true,
  })));
  expect(screen.getByText("3 of 3 runs remaining.")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(false);
  submit();
  await waitForResult();
  const starts = routed.calls.filter((call) => call.key === ROUTES.START);
  expect(starts).toHaveLength(2);
  const body = starts[1]!.init.body;
  if (typeof body !== "string") throw new Error("Expected a JSON request body");
  expect(JSON.parse(body)).toMatchObject({ guest_id: "guest_2" });
});

it.each(["ambiguous-start", "poll", "result"] as const)("recovers %s while quota is pending/exhausted without creating another execution", async (failure) => {
  const routed = makeClientWithDeferredCalls({
    ...happyPathRoutes(),
    [ROUTES.START]: failure === "ambiguous-start"
      ? [errorResponse(503, "unavailable"), errorResponse(503, "unavailable"), startResponse()]
      : [startResponse()],
    [ROUTES.SESSION]: failure === "poll" ? [errorResponse(503, "unavailable"), sessionResponse()] : [sessionResponse()],
    [ROUTES.RESULT]: failure === "result" ? [errorResponse(503, "unavailable"), resultResponse(TEST_PRODUCT_IDS)] : [resultResponse(TEST_PRODUCT_IDS)],
  }, { [ROUTES.QUOTA]: 3 });
  renderPage({ client: routed.client });
  await waitForForm();
  fillValidForm();
  submit();
  const retry = await screen.findByRole("button", { name: "Try again" });
  if (failure === "ambiguous-start") {
    await act(async () => routed.resolveCall(ROUTES.QUOTA, 0, quotaResponse(TEST_PRODUCT_IDS, {
      used_count: 3, remaining_count: 0, exhausted: true,
    })));
  }
  fireEvent.click(retry);
  await waitForResult();
  const starts = routed.calls.filter((call) => call.key === ROUTES.START);
  expect(starts).toHaveLength(failure === "ambiguous-start" ? 3 : 1);
  expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(1);
  expect((screen.getByRole("button", { name: "Copy" }) as HTMLButtonElement).disabled).toBe(false);
});


it.each([false, true])("gates a definitely capacity-rejected key on fresh quota (exhausted=%s)", async (exhausted) => {
  const routed = makeClientWithDeferredCalls({
    ...happyPathRoutes(),
    [ROUTES.START]: [errorResponse(429, "quota_capacity_reserved"), startResponse()],
  }, { [ROUTES.QUOTA]: 4 });
  renderPage({ client: routed.client });
  await waitForForm();
  fillValidForm();
  submit();
  const retry = await screen.findByRole("button", { name: "Try again" });
  expect((screen.getByLabelText("Text") as HTMLTextAreaElement).disabled).toBe(false);
  expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(retry);
  fireEvent.submit(screen.getByRole("form"));
  expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
  await act(async () => routed.resolveCall(ROUTES.QUOTA, 1, quotaResponse(TEST_PRODUCT_IDS, {
    used_count: exhausted ? 3 : 2, remaining_count: exhausted ? 0 : 1, reserved_count: exhausted ? 0 : 1, exhausted,
  })));
  expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(exhausted);
  fireEvent.click(retry);
  await act(async () => {});
  const starts = routed.calls.filter((call) => call.key === ROUTES.START);
  expect(starts).toHaveLength(exhausted ? 1 : 2);
  expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(1);
  if (!exhausted) await waitForResult();
});

it("hides stale positive quota after START exhaustion even when the refresh fails", async () => {
  const { client, calls } = makeClientCapturingRequests({
    ...bootRoutes(),
    [ROUTES.QUOTA]: [quotaResponse(TEST_PRODUCT_IDS, { used_count: 2, remaining_count: 1 }), errorResponse(503, "unavailable")],
    [ROUTES.START]: [errorResponse(429, "quota_exhausted")],
  });
  renderPage({ client });
  await waitForForm();
  await screen.findByText("1 of 3 runs remaining.");
  fillValidForm();
  submit();
  await screen.findByText("You've used all your Test Product runs for now.");
  await waitFor(() => expect(calls.filter(call => call.key === ROUTES.QUOTA)).toHaveLength(2));
  expect(screen.queryByText("1 of 3 runs remaining.")).toBeNull();
  expect((screen.getByRole("button", { name: "Run" }) as HTMLButtonElement).disabled).toBe(true);
  submit();
  expect(calls.filter(call => call.key === ROUTES.START)).toHaveLength(1);
});

describe("completed result acknowledgement", () => {
  const actionId = "confirm_test";
  const ackRoute = `POST /v1/scenario-sessions/session_1/next-actions/${actionId}`;
  const confirmed = vi.fn();
  const definition = {
    ...testProductDefinition,
    Result: ({ result, checkpointActions, secondaryAction }: import("../src/products/runtime/productDefinition").ProductResultProps<string>) => <>
      <p>{result}</p>
      {checkpointActions?.allowed.includes(actionId) ? <button onClick={() => void checkpointActions.acknowledge(actionId, confirmed)}>Confirm test</button> : null}
      {secondaryAction}
    </>,
  };
  const snapshot = () => sessionResponse({ allowed_next_actions: [actionId], current_checkpoint_id: "actual_checkpoint" });
  beforeEach(() => confirmed.mockClear());
  it("retires an unavailable action even if the renderer retains the acknowledgement callback", async () => {
    const made = makeClientCapturingRequests({
      ...happyPathRoutes(), [ROUTES.SESSION]: [snapshot()],
      [ackRoute]: [errorResponse(404, "scenario_session_not_found"), snapshot()],
    });
    let retry!: () => void;
    const guarded = { ...definition, Result: (props: Parameters<typeof definition.Result>[0]) => {
      const { checkpointActions } = props;
      if (checkpointActions?.allowed.includes(actionId)) {
        retry = () => { void checkpointActions.acknowledge(actionId, confirmed); };
      }
      return <definition.Result {...props} />;
    } };
    render(<ProductRunPage definition={guarded} client={made.client} />);
    await waitForForm(); fillValidForm(); submit(); await waitForResult();
    fireEvent.click(screen.getByRole("button", { name: "Confirm test" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Confirm test" })).toBeNull());
    await act(async () => retry());
    expect(confirmed).not.toHaveBeenCalled();
    expect(made.calls.filter(call => call.key === ackRoute)).toHaveLength(1);
  });
  it("retains the checkpoint and action after a failed artifact GET, rejects a duplicate in flight", async () => {
    const made = makeClientWithDeferredCalls({
      ...happyPathRoutes(),
      [ROUTES.SESSION]: [snapshot()],
      [ROUTES.RESULT]: [errorResponse(503, "unavailable"), resultResponse(TEST_PRODUCT_IDS)],
    }, { [ackRoute]: 1 });
    render(<ProductRunPage definition={definition} client={made.client} />);
    await waitForForm(); fillValidForm(); submit();
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await waitForResult();
    const button = screen.getByRole("button", { name: "Confirm test" });
    fireEvent.click(button); fireEvent.click(button);
    await waitFor(() => expect(made.calls.filter((c) => c.key === ackRoute)).toHaveLength(1));
    expect(JSON.parse(made.calls.find((c) => c.key === ackRoute)!.init.body as string)).toEqual({ checkpoint_id: "actual_checkpoint" });
    await act(async () => made.resolveCall(ackRoute, 0, snapshot()));
    expect(confirmed).toHaveBeenCalledTimes(1);
    expect(made.calls.filter((c) => c.key === ROUTES.RESULT)).toHaveLength(2);
    expect(made.calls.filter((c) => c.key === ROUTES.START)).toHaveLength(1);
  });
  it("does not expose or acknowledge copy_result through the non-copy checkpoint contract", async () => {
    const maliciousAck = vi.fn();
    const made = makeClientCapturingRequests({ ...happyPathRoutes(), [ROUTES.SESSION]: [
      sessionResponse({ allowed_next_actions: ["copy_result", actionId] }),
    ] });
    const guarded = { ...definition, Result: ({ checkpointActions }: import("../src/products/runtime/productDefinition").ProductResultProps<string>) => <>
      <p>{checkpointActions?.allowed.join(",")}</p>
      <button onClick={() => void checkpointActions?.acknowledge("copy_result", maliciousAck)}>Attempt generic copy acknowledgement</button>
    </> };
    render(<ProductRunPage definition={guarded} client={made.client} />);
    await waitForForm(); fillValidForm(); submit();
    await screen.findByText(actionId, { exact: true });
    fireEvent.click(screen.getByRole("button", { name: "Attempt generic copy acknowledgement" }));
    expect(maliciousAck).not.toHaveBeenCalled();
    expect(made.calls.some((c) => c.key === ROUTES.NEXT_ACTION)).toBe(false);
  });
  it("cannot complete an acknowledgement against an old result while a new run is starting", async () => {
    const made = makeClientWithDeferredCalls({
      ...happyPathRoutes(), [ROUTES.SESSION]: [snapshot()],
    }, { [ackRoute]: 1 });
    render(<ProductRunPage definition={definition} client={made.client} />);
    await waitForForm(); fillValidForm(); submit(); await waitForResult();
    fireEvent.click(screen.getByRole("button", { name: "Confirm test" }));
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "Replacement input" } });
    fireEvent.click(screen.getByRole("button", { name: "Run again" }));
    await act(async () => made.resolveCall(ackRoute, 0, snapshot()));
    expect(confirmed).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Confirm test" })).toBeNull();
  });
});
