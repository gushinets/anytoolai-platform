import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import detect from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.detect_v1.json";
import score from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.score_v1.json";
import weakDetect from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.detect_v1.weak_input.json";
import weakScore from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.score_v1.weak_input.json";
import rewrite from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.rewrite_v1.json";
import { SendReadyProduct, diagnoseDefinition, rewriteDefinition } from "../src/products/sendReady/SendReadyProduct";
import { SEND_READY_MESSAGES } from "../src/products/sendReady/messages";
import { makeRender } from "./support/renderWithI18n";
import { errorResponse, guestIdentityResponse, idempotencyKeyOf, makeClientCapturingRequests, makeClientWithDeferredCalls,
  resultResponse, routesFor, runtimeConfigResponse, sessionResponse, startResponse, type RouteQueues } from "./fixtures/platformResponses";
import type { ProductRunEvent } from "../src/products/runtime/productDefinition";

const render = makeRender(SEND_READY_MESSAGES);
const d = routesFor(diagnoseDefinition);
const r = routesFor(rewriteDefinition);
const SOURCE = "You ignored my message.\nPlease confirm.";
const GAP = "Specify what the recipient should confirm.";
const diagnosis = { source_text: SOURCE, ...detect.response_json, assessment: score.response_json };
const rewriteOutput = { selected_gap: GAP, ...rewrite.response_json };
const ACK = "POST /v1/scenario-sessions/session_1/next-actions/select_gap";
const COPY = "POST /v1/scenario-sessions/session_2/next-actions/copy_result";
const SESSION2 = "GET /v1/scenario-sessions/session_2";
const RESULT2 = "GET /v1/results/result_2";
const completed = (overrides = {}) => sessionResponse({ scenario_id: diagnoseDefinition.scenarioId, allowed_next_actions: ["select_gap"], ...overrides });
const rewritten = () => sessionResponse({ scenario_id: rewriteDefinition.scenarioId, scenario_session_id: "session_2", job_id: "job_2", result_artifact_id: "result_2", current_checkpoint_id: "checkpoint_2" });
function routes(output: Record<string, unknown> = diagnosis): RouteQueues {
  return {
    [d.RUNTIME_CONFIG]: [runtimeConfigResponse(diagnoseDefinition, {
      quota_summary: null, scenario_ids: [diagnoseDefinition.scenarioId, rewriteDefinition.scenarioId],
      scenarios: [diagnoseDefinition, rewriteDefinition].map((def) => ({
        scenario_id: def.scenarioId, version: 1, allowed_next_actions: [def === diagnoseDefinition ? "select_gap" : "copy_result"],
        input_renderer_hint: { renderer: "json_schema", schema_ref: def.scenarioId, schema_version: 1 },
        output_renderer_hint: { renderer: "json_schema", schema_ref: def.outputSchema.schemaRef, schema_version: 1 },
      })),
    })],
    [d.GUEST_IDENTITY]: [guestIdentityResponse()],
    [d.START]: [startResponse()],
    [d.SESSION]: [completed()],
    [d.RESULT]: [resultResponse(diagnoseDefinition, { output, schema_ref: diagnoseDefinition.outputSchema.schemaRef })],
    [ACK]: [completed()],
    [r.START]: [startResponse({ scenario_session_id: "session_2", job_id: "job_2" })],
    [SESSION2]: [rewritten()],
    [RESULT2]: [resultResponse(rewriteDefinition, { output: rewriteOutput, schema_ref: rewriteDefinition.outputSchema.schemaRef,
      scenario_session_id: "session_2", job_id: "job_2", result_artifact_id: "result_2" })],
    [COPY]: [rewritten(), rewritten()],
  };
}
async function submitDiagnosis(source = SOURCE) {
  const button = await screen.findByRole("button", { name: "Check draft" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.change(screen.getByLabelText("Your draft"), { target: { value: source } });
  fireEvent.click(button);
}
async function choose(gap = GAP) {
  fireEvent.click(await screen.findByRole("radio", { name: gap }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
}
async function submitRewrite() {
  const button = await screen.findByRole("button", { name: "Generate rewrites" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
}
afterEach(() => { cleanup(); localStorage.clear(); sessionStorage.clear(); vi.restoreAllMocks(); });
beforeEach(() => Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn(async () => {}) } }));

describe("Send-Ready journey", () => {
  it("acknowledges the diagnosis then explicitly submits canonical input, copies distinct variants and resets", async () => {
    const made = makeClientCapturingRequests(routes());
    const events: ProductRunEvent[] = [];
    render(<SendReadyProduct client={made.client} onEvent={(e) => { events.push(e); if (e.type === "result_action_acknowledged") throw Error("analytics down"); }} />);
    await submitDiagnosis();
    await screen.findByText("Review before sending");
    fireEvent.change(screen.getByLabelText("Your draft"), { target: { value: "Edited draft" } });
    await choose();
    await screen.findByRole("button", { name: "Generate rewrites" });
    expect(made.calls.filter((c) => c.key === r.START)).toHaveLength(0);
    expect(JSON.parse(made.calls.find((c) => c.key === ACK)!.init.body as string)).toEqual({ checkpoint_id: "checkpoint_1" });
    expect(events).toContainEqual(expect.objectContaining({ type: "result_action_acknowledged", scenarioSessionId: "session_1", nextActionId: "select_gap" }));
    await submitRewrite();
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    expect((JSON.parse(made.calls.find((c) => c.key === r.START)!.init.body as string) as { input: unknown }).input).toEqual({ source_text: SOURCE, selected_gap: GAP });
    expect(made.calls.some((c) => c.key === d.QUOTA)).toBe(false);
    const buttons = screen.getAllByRole("button", { name: "Copy" });
    fireEvent.click(buttons[0]);
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith(rewriteOutput.rewrites[0].text));
    fireEvent.click(buttons[2]);
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith(rewriteOutput.rewrites[2].text));
    await waitFor(() => expect(made.calls.filter((c) => c.key === COPY)).toHaveLength(2));
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect((await screen.findByLabelText("Your draft") as HTMLTextAreaElement).value).toBe("");
  });
  it("renders weak input with tied weakest axes and a single duplicate choice", async () => {
    const made = makeClientCapturingRequests(routes({ source_text: "Can you help?", ...weakDetect.response_json, assessment: weakScore.response_json }));
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis("Can you help?");
    await screen.findByText("Weakest axes: Clarity, Actionability");
    expect(screen.getAllByRole("radio", { name: "Clarify what help is needed." })).toHaveLength(1);
    await choose("Clarify what help is needed.");
    await submitRewrite();
    expect((JSON.parse(made.calls.find((c) => c.key === r.START)!.init.body as string) as { input: unknown }).input).toEqual({ source_text: "Can you help?", selected_gap: "Clarify what help is needed." });
  });
  it.each(["\u200b\ufeff", "😀".repeat(4001)])("rejects invalid authored draft (case %#)", async (value) => {
    const made = makeClientCapturingRequests(routes());
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(value);
    expect(screen.getAllByRole("alert").length).toBeGreaterThan(0);
    expect(made.calls.some((c) => c.key === d.START)).toBe(false);
  });
  it("keeps the diagnosis and selection after checkpoint rejection", async () => {
    const made = makeClientCapturingRequests({ ...routes(), [ACK]: [errorResponse(409, "checkpoint_stale"), completed()] });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await choose();
    await screen.findByRole("alert");
    expect((screen.getByRole("radio", { name: GAP }) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByRole("button", { name: "Generate rewrites" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
    await screen.findByRole("button", { name: "Generate rewrites" });
  });
  it("ignores duplicate confirmations and a response arriving after reset", async () => {
    const made = makeClientWithDeferredCalls(routes(), { [ACK]: 1 });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await choose();
    fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
    expect(made.calls.filter((c) => c.key === ACK)).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    await act(async () => made.resolveCall(ACK, 0, completed()));
    expect(screen.queryByRole("button", { name: "Generate rewrites" })).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
  });
  it("preserves selected input on an injected authoritative 429", async () => {
    const made = makeClientCapturingRequests({ ...routes(), [r.START]: [errorResponse(429, "quota_exhausted")] });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await choose();
    await submitRewrite();
    await screen.findByText(/used all your/i);
    expect(screen.getByText(GAP)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
  });
  it("does not expose gap actions without an allowed checkpoint", async () => {
    const made = makeClientCapturingRequests({ ...routes(), [d.SESSION]: [completed({ allowed_next_actions: [] })] });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await screen.findByText("Review before sending");
    expect(screen.queryByRole("radio")).toBeNull();
  });
});

describe("Send-Ready result and recovery edges", () => {
  it("shows ready without gap selection and never starts rewriting", async () => {
    const ready = { ...diagnosis, issues: [], assessment: { ...score.response_json, scores: score.response_json.scores.map((s) => ({ ...s, score: 7 })) } };
    const made = makeClientCapturingRequests(routes(ready));
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await screen.findByText("Ready to send");
    expect(screen.queryByRole("radio")).toBeNull();
    expect(made.calls.filter((c) => c.key === r.START)).toHaveLength(0);
  });
  it.each(["failed session", "malformed artifact"])("keeps the draft after %s and exposes no selection", async (failure) => {
    const route = routes(failure === "malformed artifact" ? { ...diagnosis, assessment: {} } : diagnosis);
    if (failure === "failed session") route[d.SESSION] = [completed({ status: "failed", result_artifact_id: null })];
    const made = makeClientCapturingRequests(route);
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await screen.findByText(SEND_READY_MESSAGES.en.diagnose.runFailed);
    expect((screen.getByLabelText("Your draft") as HTMLTextAreaElement).value).toBe(SOURCE);
    expect(screen.queryByRole("radio")).toBeNull();
  });
  it("keeps the selected choice when switching locale", async () => {
    const made = makeClientCapturingRequests(routes());
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    const radio = await screen.findByRole("radio", { name: GAP });
    fireEvent.click(radio);
    fireEvent.change(screen.getByLabelText("Language"), { target: { value: "ru" } });
    expect((screen.getByLabelText("Ваш черновик") as HTMLTextAreaElement).value).toBe(SOURCE);
    expect((screen.getByRole("radio", { name: GAP }) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Подтвердить улучшение" }));
    await screen.findByRole("button", { name: "Создать варианты" });
    expect(screen.getByText(GAP)).toBeTruthy();
  });
  it("does not activate on clipboard refusal, and preserves copy feedback if recording fails", async () => {
    const made = makeClientCapturingRequests({ ...routes(), [COPY]: [errorResponse(503, "unavailable")] });
    vi.mocked(navigator.clipboard.writeText).mockRejectedValueOnce(new Error("clipboard refused"));
    Object.defineProperty(document, "execCommand", { configurable: true, value: vi.fn(() => false) });
    try {
      render(<SendReadyProduct client={made.client} />);
      await submitDiagnosis();
      await choose();
      await submitRewrite();
      await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
      fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
      await screen.findByRole("button", { name: "Select text" });
      expect(made.calls.filter((c) => c.key === COPY)).toHaveLength(0);
      fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
      await screen.findByRole("button", { name: "Copied" });
      await waitFor(() => expect(made.calls.filter((c) => c.key === COPY)).toHaveLength(1));
    } finally { Reflect.deleteProperty(document, "execCommand"); }
  });
  it.each(["diagnosis", "rewrite"])("restores an explicitly attached %s session without a start", async (mode) => {
    const route = routes();
    route[d.SESSION] = [completed(), completed()];
    route[SESSION2] = [rewritten(), rewritten()];
    const made = makeClientCapturingRequests(route);
    render(<SendReadyProduct client={made.client} attachSessionId={mode === "diagnosis" ? "session_1" : "session_2"} attachFromUrl />);
    if (mode === "diagnosis") await screen.findByRole("radio", { name: GAP });
    else {
      await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
      expect(screen.getByText(SEND_READY_MESSAGES.en.fields.reattachHint)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Back to details" }));
      await screen.findByLabelText("Your draft");
    }
    expect(made.calls.filter((c) => c.key === d.START || c.key === r.START)).toHaveLength(0);
  });
});

it("retries the same prepared rewrite input and idempotency key after an ambiguous start", async () => {
  const made = makeClientCapturingRequests({ ...routes(), [r.START]: [
    errorResponse(503, "unavailable"), errorResponse(503, "unavailable"),
    startResponse({ scenario_session_id: "session_2", job_id: "job_2" }),
  ] });
  render(<SendReadyProduct client={made.client} />);
  await submitDiagnosis();
  await choose();
  await submitRewrite();
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
  const starts = made.calls.filter((c) => c.key === r.START);
  expect(starts).toHaveLength(3);
  expect(idempotencyKeyOf(starts[0])).toBeTruthy();
  for (const start of starts.slice(1)) {
    expect(idempotencyKeyOf(start)).toBe(idempotencyKeyOf(starts[0]));
    expect(start.init.body).toBe(starts[0].init.body);
  }
});
