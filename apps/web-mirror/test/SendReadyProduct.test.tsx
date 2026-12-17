import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import detect from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.detect_v1.json";
import score from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.score_v1.json";
import weakDetect from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.detect_v1.weak_input.json";
import weakScore from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.score_v1.weak_input.json";
import rewrite from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.rewrite_v1.json";
import { SendReadyProduct, diagnoseDefinition, rewriteDefinition } from "../src/products/sendReady/SendReadyProduct";
import { ProductRunPage } from "../src/products/runtime/ProductRunPage";
import { readAttachSessionId, useAttachSession } from "../src/products/runtime/attachSession";
import { SendReadyNavigation } from "../src/products/sendReady/SendReadyResult";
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
const rewritten = (overrides = {}) => sessionResponse({ scenario_id: rewriteDefinition.scenarioId, scenario_session_id: "session_2", job_id: "job_2", result_artifact_id: "result_2", current_checkpoint_id: "checkpoint_2", ...overrides });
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
    const discard = vi.spyOn(window, "confirm").mockReturnValue(true);
    const made = makeClientCapturingRequests(routes());
    const events: ProductRunEvent[] = [];
    render(<SendReadyProduct client={made.client} onEvent={(e) => { events.push(e); if (e.type === "result_action_acknowledged") throw Error("analytics down"); }} />);
    await submitDiagnosis();
    await screen.findByText("Review before sending");
    fireEvent.change(screen.getByLabelText("Your draft"), { target: { value: "Edited draft" } });
    await choose();
    expect(discard).toHaveBeenCalledTimes(1);
    await screen.findByRole("button", { name: "Generate rewrites" });
    expect(made.calls.filter((c) => c.key === r.START)).toHaveLength(0);
    expect(JSON.parse(made.calls.find((c) => c.key === ACK)!.init.body as string)).toEqual({ checkpoint_id: "checkpoint_1" });
    expect(events.filter(event => event.type === "result_action_acknowledged")).toEqual([{
      type: "result_action_acknowledged", scenarioSessionId: "session_1", guestId: "guest_1",
      nextActionId: "select_gap", webEventType: "web.gap_selected",
    }]);
    await submitRewrite();
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    expect((JSON.parse(made.calls.find((c) => c.key === r.START)!.init.body as string) as { input: unknown }).input).toEqual({ source_text: SOURCE, selected_gap: GAP });
    expect(made.calls.some((c) => c.key === d.QUOTA)).toBe(false);
    const buttons = screen.getAllByRole("button", { name: "Copy" });
    expect(buttons[2].parentElement).toBe(screen.getByRole("button", { name: "New task" }).parentElement);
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
  it.each([
    ["fresh", "New draft"], ["attached", "New draft"], ["attached", ` ${SOURCE} `],
  ])("keeps a different draft and selected gap if the user cancels (%s, case %#)", async (mode, draftText) => {
    const discard = vi.spyOn(window, "confirm").mockReturnValue(false);
    const onEvent = vi.fn();
    const onAttachEnd = vi.fn();
    const made = makeClientCapturingRequests({ ...routes(), [d.SESSION]: [completed(), completed()] });
    const attach = mode === "attached" ? { attachSessionId: "session_1", attachFromUrl: true } : {};
    render(<SendReadyProduct client={made.client} onEvent={onEvent} onAttachEnd={onAttachEnd} {...attach} />);
    if (mode === "fresh") await submitDiagnosis();
    const radio = await screen.findByRole<HTMLInputElement>("radio", { name: GAP });
    const draft = screen.getByLabelText<HTMLTextAreaElement>("Your draft");
    fireEvent.change(draft, { target: { value: draftText } });
    await choose();
    expect(discard).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Created from previous details")).toBeTruthy();
    expect(draft.value).toBe(draftText);
    expect(draft.disabled).toBe(false);
    expect(radio.checked).toBe(true);
    expect(made.calls.some(call => call.key === ACK)).toBe(false);
    expect(onAttachEnd).not.toHaveBeenCalled();
    expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "result_action_acknowledged" }));
    fireEvent.change(draft, { target: { value: SOURCE } });
    expect(screen.queryByText("Created from previous details")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
    await screen.findByRole("button", { name: "Generate rewrites" });
    expect(discard).toHaveBeenCalledTimes(1);
    expect(made.calls.filter(call => call.key === ACK)).toHaveLength(1);
    expect(made.calls.filter(call => call.key === r.START)).toHaveLength(0);
  });
  it("protects the draft until a delayed confirmation switches to the canonical source", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const made = makeClientWithDeferredCalls(routes(), { [ACK]: 1 });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await screen.findByRole("radio", { name: GAP });
    const draft = screen.getByLabelText<HTMLTextAreaElement>("Your draft");
    fireEvent.change(draft, { target: { value: "Before confirmation" } });
    await choose();
    expect(draft.disabled).toBe(true);
    fireEvent.change(draft, { target: { value: "While confirming" } });
    expect(draft.value).toBe("Before confirmation");
    await act(async () => made.resolveCall(ACK, 0, completed()));
    await screen.findByText(SOURCE, { normalizer: text => text });
    fireEvent.click(screen.getByRole("button", { name: "Back to diagnosis" }));
    const restored = await screen.findByLabelText<HTMLTextAreaElement>("Your draft");
    expect(restored.value).toBe(SOURCE);
    expect(restored.disabled).toBe(false);
    expect(made.calls.filter(call => call.key.endsWith("/start"))).toHaveLength(1);
  });
  it.each([false, true])("preserves selection and restores focus after checkpoint rejection unless moved (%s)", async (moved) => {
    let rejectConfirmation!: (response: Response) => void;
    const rejected = new Promise<Response>((resolve) => { rejectConfirmation = resolve; });
    let first = true;
    const made = makeClientCapturingRequests(routes(), (key) => {
      if (key !== ACK || !first) return undefined;
      first = false;
      return rejected;
    });
    render(<><button type="button">Outside control</button><SendReadyProduct client={made.client} /></>);
    await submitDiagnosis();
    fireEvent.click(await screen.findByRole("radio", { name: GAP }));
    const confirm = screen.getByRole("button", { name: "Confirm improvement" }) as HTMLButtonElement;
    const outside = screen.getByRole("button", { name: "Outside control" });
    confirm.focus();
    fireEvent.click(confirm);
    await waitFor(() => expect(confirm.disabled).toBe(true));
    const draft = screen.getByLabelText<HTMLTextAreaElement>("Your draft");
    expect(draft.disabled).toBe(true);
    // jsdom can retain a disabled focused element; Chromium instead drops focus to body.
    if (moved) outside.focus();
    else {
      document.body.tabIndex = -1;
      document.body.focus();
      document.body.removeAttribute("tabindex");
      expect(document.activeElement).toBe(document.body);
    }
    await act(async () => rejectConfirmation(errorResponse(409, "scenario_checkpoint_conflict")));
    await screen.findByRole("alert");
    await waitFor(() => expect(document.activeElement).toBe(moved ? outside : confirm));
    expect(draft.disabled).toBe(false);
    fireEvent.change(draft, { target: { value: "Editable again" } });
    expect(draft.value).toBe("Editable again");
    expect((screen.getByRole("radio", { name: GAP }) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByRole("button", { name: "Generate rewrites" })).toBeNull();
    const discard = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    confirm.focus();
    fireEvent.click(confirm);
    expect(made.calls.filter(call => call.key === ACK)).toHaveLength(1);
    expect(draft.value).toBe("Editable again");
    fireEvent.click(confirm);
    const generate = await screen.findByRole("button", { name: "Generate rewrites" });
    expect(discard).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(document.activeElement).toBe(generate));
  });
  it("ignores duplicate confirmations and a response arriving after reset", async () => {
    const made = makeClientWithDeferredCalls(routes(), { [ACK]: 1 });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis();
    await choose();
    fireEvent.click(screen.getByRole("button", { name: "Confirm improvement" }));
    expect(made.calls.filter((c) => c.key === ACK)).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(screen.getByLabelText<HTMLTextAreaElement>("Your draft").disabled).toBe(false);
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
  it.each([false, true])("retains a guest diagnosis across identity failure and reload (storage blocked=%s)", async (blocked) => {
    const discard = vi.spyOn(window, "confirm").mockReturnValue(false);
    const url = window.location.href;
    window.history.replaceState(null, "", "/products/send_ready?session=session_1");
    const write = Storage.prototype.setItem;
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
      if (blocked && key === "anytoolai.attach_session.send_ready") throw new Error("storage blocked");
      write.call(this, key, value);
    });
    function Attached({ client }: { client: PlatformApiClient }) {
      const attach = useAttachSession("send_ready", new URLSearchParams(location.search).get("session") ?? undefined);
      return <SendReadyProduct client={client} {...attach} />;
    }
    try {
      const first = makeClientCapturingRequests({
        ...routes(), [d.SESSION]: [completed(), completed()], [d.GUEST_IDENTITY]: [errorResponse(503, "unavailable")],
      });
      const view = render(<Attached client={first.client} />);
      await screen.findByText("Review before sending");
      expect(screen.getByRole("alert").textContent).toMatch(/verify your identity/);
      expect(screen.queryByRole("button", { name: "Confirm improvement" })).toBeNull();
      expect(first.calls.some(call => call.key === ACK || call.key.endsWith("/start"))).toBe(false);
      if (blocked) expect(location.search).toBe("?session=session_1");
      else expect(readAttachSessionId("send_ready")).toBe("session_1");
      view.unmount();
      const restored = makeClientCapturingRequests({ ...routes(), [d.SESSION]: [completed(), completed()] });
      render(<Attached client={restored.client} />);
      await choose();
      const generate = await screen.findByRole<HTMLButtonElement>("button", { name: "Generate rewrites" });
      expect(generate.disabled).toBe(false);
      expect(restored.calls.filter(call => call.key === ACK)).toHaveLength(1);
      expect(discard).not.toHaveBeenCalled();
      expect(restored.calls.some(call => call.key.endsWith("/start"))).toBe(false);
    } finally { window.history.replaceState(null, "", url); }
  });
  it.each(["diagnosis", "rewrite"])("restores an explicitly attached %s session without a start", async (mode) => {
    const route = routes();
    route[d.SESSION] = [completed(), completed()];
    route[SESSION2] = [rewritten(), rewritten()];
    const made = makeClientCapturingRequests(route);
    render(<SendReadyProduct client={made.client} attachSessionId={mode === "diagnosis" ? "session_1" : "session_2"} attachFromUrl />);
    if (mode === "diagnosis") {
      await screen.findByRole("radio", { name: GAP });
      // Editable restored forms must still allow a fresh submit and visible validation.
      const check = screen.getByRole("button", { name: "Check draft" }) as HTMLButtonElement;
      expect(check.disabled).toBe(false);
      fireEvent.click(check);
      expect(screen.getByText("Your draft: required.")).toBeTruthy();
    } else {
      await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
      expect(screen.getByText(SEND_READY_MESSAGES.en.fields.reattachHint)).toBeTruthy();
      expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
      fireEvent.submit(screen.getByRole("form"));
      expect(screen.queryByText("Your draft: required.")).toBeNull();
      expect(screen.queryByText("Selected improvement: required.")).toBeNull();
      fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
      await screen.findByRole("button", { name: "Copied" });
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(rewriteOutput.rewrites[0].text);
      fireEvent.click(screen.getByRole("button", { name: "Back to diagnosis" }));
      const field = await screen.findByLabelText("Your draft") as HTMLTextAreaElement;
      expect(field.value).toBe("");
      expect(screen.getByRole("button", { name: "Check draft" })).toBeTruthy();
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
  const retry = await screen.findByRole("button", { name: "Try again" });
  const back = screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
  expect(back.disabled).toBe(true);
  fireEvent.click(back);
  expect(screen.queryByLabelText("Your draft")).toBeNull();
  fireEvent.click(retry);
  await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
  const starts = made.calls.filter((c) => c.key === r.START);
  expect(starts).toHaveLength(3);
  expect(idempotencyKeyOf(starts[0])).toBeTruthy();
  for (const start of starts.slice(1)) {
    expect(idempotencyKeyOf(start)).toBe(idempotencyKeyOf(starts[0]));
    expect(start.init.body).toBe(starts[0].init.body);
  }
});

describe("artifact and visit lifetimes", () => {
  it("returns the exact diagnosed source before rewrite submit, with destination focus and no starts", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const source = "  Draft 😀\nPlease confirm.  ";
    const route = routes({ ...diagnosis, source_text: source });
    route[d.START].push(startResponse({ scenario_session_id: "second_diagnosis" }));
    route["GET /v1/scenario-sessions/second_diagnosis"] = [completed({ scenario_session_id: "second_diagnosis", result_artifact_id: "second_diagnosis_artifact" })];
    route["GET /v1/results/second_diagnosis_artifact"] = [resultResponse(diagnoseDefinition, { scenario_session_id: "second_diagnosis", result_artifact_id: "second_diagnosis_artifact", output: { ...diagnosis, source_text: source } })];
    route["GET /v1/scenario-sessions/missing_after_reset"] = [errorResponse(404, "session_not_found")];
    const made = makeClientCapturingRequests(route);
    const view = render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(source);
    await screen.findByRole("radio", { name: GAP });
    fireEvent.change(screen.getByLabelText("Your draft"), { target: { value: "edited after diagnosis" } });
    await choose();
    const generate = await screen.findByRole("button", { name: "Generate rewrites" });
    await waitFor(() => expect(document.activeElement).toBe(generate));
    const back = screen.getByRole("button", { name: "Back to diagnosis" });
    back.focus(); fireEvent.click(back);
    const field = await screen.findByLabelText("Your draft") as HTMLTextAreaElement;
    expect(field.value).toBe(source);
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(made.calls.filter((c) => c.key === d.START)).toHaveLength(1);
    expect(made.calls.filter((c) => c.key === r.START)).toHaveLength(0);
    expect(screen.queryByRole("radio")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Check draft" }));
    await waitFor(() => expect(made.calls.filter((c) => c.key === d.START)).toHaveLength(2));
    expect((JSON.parse(made.calls.filter((c) => c.key === d.START)[1].init.body as string) as { input: unknown }).input)
      .toEqual({ source_text: source });
    await screen.findByRole("radio", { name: GAP });
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect((screen.getByLabelText("Your draft") as HTMLTextAreaElement).value).toBe("");
    // A subsequent selection remount must not restore the original Back prefill.
    view.rerender(<SendReadyProduct client={made.client} attachFromUrl attachSessionId="missing_after_reset" />);
    await screen.findByRole("button", { name: "New task" });
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect((await screen.findByLabelText("Your draft") as HTMLTextAreaElement).value).toBe("");
  });
  it.each(["422", "quota", "terminal", "malformed", "wrong session", "wrong artifact"])("retains copy during replacement and after %s", async (failure) => {
    const route = routes();
    route["GET /v1/scenario-sessions/session_3"] = [rewritten({
      scenario_session_id: "session_3", result_artifact_id: failure === "terminal" ? null : "result_3",
      status: failure === "terminal" ? "failed" : "completed",
    })];
    route["GET /v1/results/result_3"] = [resultResponse(rewriteDefinition, {
      scenario_session_id: failure === "wrong session" ? "other" : "session_3",
      result_artifact_id: failure === "wrong artifact" ? "other" : "result_3",
      output: failure === "malformed" ? {} : { ...rewriteOutput, selected_gap: "Unrelated gap" },
    })];
    const made = makeClientWithDeferredCalls(route, { [r.START]: 2 });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(); await choose(); await submitRewrite();
    await act(async () => made.resolveCall(r.START, 0, startResponse({ scenario_session_id: "session_2", job_id: "job_2" })));
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    fireEvent.click(screen.getByRole("button", { name: "Generate again" }));
    await waitFor(() => expect(made.calls.filter((c) => c.key === r.START)).toHaveLength(2));
    expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(3);
    const back = screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
    expect(back.disabled).toBe(true);
    fireEvent.click(back);
    expect(screen.queryByLabelText("Your draft")).toBeNull();
    fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
    await waitFor(() => expect(made.calls.filter((c) => c.key === COPY)).toHaveLength(1));
    await act(async () => made.resolveCall(r.START, 1, failure === "422" ? errorResponse(422, "scenario_input_invalid")
      : failure === "quota" ? errorResponse(429, "quota_exhausted") : startResponse({ scenario_session_id: "session_3" })));
    if (failure.startsWith("wrong")) {
      await screen.findByRole("button", { name: "Try again" });
      expect(back.disabled).toBe(true);
      fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
      await waitFor(() => expect(made.calls.filter((c) => c.key === COPY)).toHaveLength(2));
    } else {
      await waitFor(() => expect(back.disabled).toBe(false));
    }
    expect(screen.getAllByRole("button", { name: /^(Copy|Copied)$/ })).toHaveLength(3);
    expect(screen.queryByText("Unrelated gap")).toBeNull();
  });
  it("focuses the new empty diagnosis after New task switches runtime", async () => {
    const made = makeClientCapturingRequests(routes());
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(); await choose(); await submitRewrite();
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    const reset = screen.getByRole("button", { name: "New task" });
    reset.focus(); fireEvent.click(reset);
    const field = await screen.findByLabelText("Your draft") as HTMLTextAreaElement;
    expect(field.value).toBe("");
    await waitFor(() => expect(document.activeElement).toBe(field));
  });
});

describe("rewrite exit safety", () => {
  it.each(["422", "quota", "capacity", "terminal", "malformed"])("allows Back after definite %s without losing the canonical draft", async (failure) => {
    const route = routes();
    if (failure === "422") route[r.START] = [errorResponse(422, "scenario_input_invalid")];
    if (failure === "quota") route[r.START] = [errorResponse(429, "quota_exhausted")];
    if (failure === "capacity") route[r.START] = [errorResponse(429, "quota_capacity_reserved")];
    if (failure === "terminal") route[SESSION2] = [rewritten({ status: "failed", result_artifact_id: null })];
    if (failure === "malformed") route[RESULT2] = [resultResponse(rewriteDefinition, {
      scenario_session_id: "session_2", result_artifact_id: "result_2", output: {},
    })];
    const made = makeClientCapturingRequests(route);
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(); await choose(); await submitRewrite();
    await waitFor(() => expect(made.calls.filter((c) => c.key === r.START)).toHaveLength(1));
    const back = screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
    await waitFor(() => expect(back.disabled).toBe(false));
    back.focus(); fireEvent.click(back);
    const field = await screen.findByLabelText("Your draft") as HTMLTextAreaElement;
    expect(field.value).toBe(SOURCE);
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(made.calls.filter((c) => c.key === d.START || c.key === r.START)).toHaveLength(2);
  });
  it.each(["quota_exhausted", "quota_capacity_reserved"])("does not release an earlier uncertain attempt on subsequent %s", async (code) => {
    const made = makeClientCapturingRequests({ ...routes(), [r.START]: [errorResponse(503, "unavailable"), errorResponse(429, code)] });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(); await choose(); await submitRewrite();
    await screen.findByRole("button", { name: "Try again" });
    const back = screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
    expect(back.disabled).toBe(true);
    fireEvent.click(back);
    expect(screen.queryByLabelText("Your draft")).toBeNull();
    const starts = made.calls.filter((c) => c.key === r.START);
    expect(starts).toHaveLength(2);
    expect(idempotencyKeyOf(starts[0])).toBe(idempotencyKeyOf(starts[1]));
  });
  it("keeps the old artifact during poll/result-fetch failure and switches attribution only when replayed result commits", async () => {
    const SESSION3 = "GET /v1/scenario-sessions/session_3";
    const RESULT3 = "GET /v1/results/result_3";
    const COPY3 = "POST /v1/scenario-sessions/session_3/next-actions/copy_result";
    const thirdSession = () => rewritten({ scenario_session_id: "session_3", result_artifact_id: "result_3", job_id: "job_3", current_checkpoint_id: "checkpoint_3" });
    const thirdOutput = { ...rewriteOutput, rewrites: rewriteOutput.rewrites.map((entry, index) => ({ ...entry, text: `Replacement ${index + 1}` })) };
    const route = routes();
    route[r.START].push(startResponse({ scenario_session_id: "session_3", job_id: "job_3" }));
    route[RESULT3] = [errorResponse(503, "unavailable"), resultResponse(rewriteDefinition, {
      scenario_session_id: "session_3", result_artifact_id: "result_3", job_id: "job_3", output: thirdOutput,
    })];
    route[COPY3] = [thirdSession()];
    const made = makeClientWithDeferredCalls(route, { [SESSION3]: 1 });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(); await choose(); await submitRewrite();
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    fireEvent.click(screen.getByRole("button", { name: "Generate again" }));
    await waitFor(() => expect(made.calls.some((c) => c.key === SESSION3)).toBe(true));
    const back = screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
    expect(back.disabled).toBe(true);
    expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(3);
    fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
    await waitFor(() => expect(made.calls.filter((c) => c.key === COPY)).toHaveLength(1));
    await act(async () => made.resolveCall(SESSION3, 0, thirdSession()));
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(back.disabled).toBe(true);
    let finishCopy!: () => void;
    vi.mocked(navigator.clipboard.writeText).mockImplementationOnce(() => new Promise<void>((resolve) => { finishCopy = resolve; }));
    fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
    expect(finishCopy).toBeDefined();
    fireEvent.click(retry);
    await screen.findByText("Replacement 1");
    await act(async () => finishCopy());
    await waitFor(() => expect(made.calls.filter((c) => c.key === COPY)).toHaveLength(2));
    expect(made.calls.filter((c) => c.key === COPY3)).toHaveLength(0);
    fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
    await waitFor(() => expect(made.calls.filter((c) => c.key === COPY3)).toHaveLength(1));
    expect(navigator.clipboard.writeText).toHaveBeenLastCalledWith("Replacement 1");
    expect(made.calls.filter((c) => c.key === r.START)).toHaveLength(2);
    expect(made.calls.filter((c) => c.key === RESULT3)).toHaveLength(2);
    expect(back.disabled).toBe(false);
  });
  it("copies a valid rewrite even with no copy capability, without posting activation", async () => {
    const made = makeClientCapturingRequests({ ...routes(), [SESSION2]: [rewritten({ allowed_next_actions: [] })] });
    render(<SendReadyProduct client={made.client} />);
    await submitDiagnosis(); await choose(); await submitRewrite();
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
    await screen.findByRole("button", { name: "Copied" });
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(rewriteOutput.rewrites[0].text);
    expect(made.calls.some((c) => c.key === COPY)).toBe(false);
  });
  it("keeps a selected attached rewrite locked before its poll completes", async () => {
    const made = makeClientWithDeferredCalls(routes(), { [SESSION2]: 2 });
    render(<SendReadyProduct client={made.client} attachSessionId="session_2" attachFromUrl />);
    await act(async () => made.resolveCall(SESSION2, 0, rewritten()));
    const back = await screen.findByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
    await waitFor(() => expect(made.calls.filter((c) => c.key === SESSION2)).toHaveLength(2));
    expect(back.disabled).toBe(true);
    await act(async () => made.resolveCall(SESSION2, 1, rewritten()));
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    expect(back.disabled).toBe(false);
    fireEvent.click(back);
    const field = await screen.findByLabelText("Your draft") as HTMLTextAreaElement;
    expect(field.value).toBe("");
    expect(made.calls.filter((c) => c.key === r.START || c.key === d.START)).toHaveLength(0);
  });
});

it("does not autofocus a fresh visit or steal focus moved during confirmation", async () => {
  const made = makeClientWithDeferredCalls(routes(), { [ACK]: 1 });
  render(<><button type="button">Outside control</button><SendReadyProduct client={made.client} /></>);
  const outside = screen.getByRole("button", { name: "Outside control" });
  outside.focus();
  await screen.findByLabelText("Your draft");
  expect(document.activeElement).toBe(outside);
  await submitDiagnosis();
  fireEvent.click(await screen.findByRole("radio", { name: GAP }));
  const confirm = screen.getByRole("button", { name: "Confirm improvement" });
  confirm.focus(); fireEvent.click(confirm);
  await waitFor(() => expect(made.calls.some((c) => c.key === ACK)).toBe(true));
  outside.focus();
  await act(async () => made.resolveCall(ACK, 0, completed()));
  await screen.findByRole("button", { name: "Generate rewrites" });
  expect(document.activeElement).toBe(outside);
});

describe("restored rewrite is read-only, but existing execution recovery remains available", () => {
  it.each(["poll", "artifact"])("retries the existing %s without offering a new start", async (stage) => {
    const route = routes();
    route[SESSION2] = [rewritten(), ...(stage === "poll" ? [errorResponse(503, "unavailable")] : []), rewritten()];
    if (stage === "artifact") route[RESULT2].unshift(errorResponse(503, "unavailable"));
    const made = makeClientCapturingRequests(route);
    render(<SendReadyProduct client={made.client} attachSessionId="session_2" attachFromUrl />);
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
    expect((screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(retry);
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    expect(made.calls.filter((c) => c.key === SESSION2)).toHaveLength(stage === "poll" ? 3 : 2);
    expect(made.calls.filter((c) => c.key === RESULT2)).toHaveLength(stage === "artifact" ? 2 : 1);
    expect(screen.getAllByRole("button", { name: "Copy" })).toHaveLength(3);
    expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
    expect(made.calls.some((c) => c.key === r.START || c.key === d.START)).toBe(false);
  });
  it.each(["failed", "expired", "missing session", "missing artifact", "malformed artifact"])("exposes no impossible submit or fresh retry after %s", async (failure) => {
    const route = routes();
    const terminal = failure === "failed" || failure === "expired";
    route[SESSION2] = [rewritten(), terminal ? rewritten({ status: failure, result_artifact_id: null })
      : failure === "missing session" ? errorResponse(404, "scenario_session_not_found") : rewritten()];
    if (failure === "missing artifact") route[RESULT2] = [errorResponse(404, "result_artifact_not_found")];
    if (failure === "malformed artifact") route[RESULT2] = [resultResponse(rewriteDefinition, {
      scenario_session_id: "session_2", result_artifact_id: "result_2", output: {},
    })];
    const made = makeClientCapturingRequests(route);
    render(<SendReadyProduct client={made.client} attachSessionId="session_2" attachFromUrl />);
    await screen.findByText(SEND_READY_MESSAGES.en.rewrite.runFailed);
    expect(screen.queryByRole("button", { name: /Generate (rewrites|again)/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    const back = screen.getByRole("button", { name: "Back to diagnosis" }) as HTMLButtonElement;
    expect(back.disabled).toBe(false);
    fireEvent.submit(screen.getByRole("form"));
    expect(screen.queryByText("Your draft: required.")).toBeNull();
    fireEvent.click(back);
    expect((await screen.findByLabelText("Your draft") as HTMLTextAreaElement).value).toBe("");
    expect(made.calls.some((c) => c.key === r.START || c.key === d.START)).toBe(false);
  });
});

describe("completed result identity", () => {
  it.each([{ schema_ref: "other.output_v1" }, { schema_version: 2 }])(
    "rejects a shape-compatible fresh result with a different output contract (%j)", async (mismatch) => {
      const made = makeClientCapturingRequests({
        ...routes(), [d.RESULT]: [resultResponse(diagnoseDefinition, { output: diagnosis, ...mismatch })],
      });
      const onEvent = vi.fn();
      render(<SendReadyProduct client={made.client} onEvent={onEvent} />);
      await submitDiagnosis();
      await screen.findByText(SEND_READY_MESSAGES.en.diagnose.runFailed);
      expect(screen.queryByRole("radio")).toBeNull();
      expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "scenario_completed" }));
    },
  );
  it.each(["scenario_session_id", "result_artifact_id"])("rejects a foreign %s before display or tracking", async (field) => {
    const route = routes();
    route[RESULT2].unshift(resultResponse(rewriteDefinition, {
      scenario_session_id: "session_2", result_artifact_id: "result_2", output: rewriteOutput, [field]: "foreign",
    }));
    const made = makeClientCapturingRequests(route);
    const events: ProductRunEvent[] = [];
    render(<SendReadyProduct client={made.client} onEvent={(event) => events.push(event)} />);
    await submitDiagnosis(); await choose(); await submitRewrite();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    expect(events.filter((event) => event.type === "scenario_completed")).toHaveLength(1);
    fireEvent.click(retry);
    await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
    expect(made.calls.filter((call) => call.key === RESULT2)).toHaveLength(2);
    expect(made.calls.filter((call) => call.key === r.START)).toHaveLength(1);
    expect(events.filter((event) => event.type === "scenario_completed")).toHaveLength(2);
  });

  it.each([
    ["missing session", () => errorResponse(404, "scenario_session_not_found")],
    ["inactive checkpoint", () => errorResponse(409, "scenario_checkpoint_not_actionable")],
    ["disallowed action", () => errorResponse(409, "scenario_next_action_not_allowed")],
    ["unrecognized conflict", () => errorResponse(409, "other_conflict")],
    ["timeout", () => errorResponse(408, "timeout")],
    ["malformed rejection", () => new Response(null, { status: 409 })],
    ["different artifact", () => completed({ result_artifact_id: "other" })],
    ["missing artifact", () => completed({ result_artifact_id: null })],
    ["unfinished session", () => completed({ status: "running" })],
    ["different session", () => completed({ scenario_session_id: "other" })],
    ["malformed success", () => Response.json({})],
    ["server failure", () => errorResponse(503, "unavailable")],
  ] as const)("keeps the diagnosis readable without retrying an unavailable or uncertain action (%s)", async (_, response) => {
    const made = makeClientCapturingRequests({ ...routes(), [ACK]: [response()] });
    const onEvent = vi.fn();
    render(<SendReadyProduct client={made.client} onEvent={onEvent} />);
    await submitDiagnosis(); await choose();
    await screen.findByText(SEND_READY_MESSAGES.en.result.continuationFailed);
    expect(screen.getByText("Review before sending")).toBeTruthy();
    expect(screen.getByLabelText<HTMLTextAreaElement>("Your draft").value).toBe(SOURCE);
    expect(screen.getByLabelText<HTMLTextAreaElement>("Your draft").disabled).toBe(false);
    expect(screen.queryByRole("button", { name: "Generate rewrites" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Confirm improvement" })).toBeNull();
    expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "result_action_acknowledged" }));
    expect(made.calls.filter((call) => call.key === ACK)).toHaveLength(1);
  });
});

it("reports a local continuation failure without resending the verified selection", async () => {
  const made = makeClientCapturingRequests(routes());
  const error = new Error("local transition failed");
  const report = vi.fn();
  const onEvent = vi.fn();
  vi.stubGlobal("reportError", report);
  try {
    render(<SendReadyNavigation.Provider value={{ confirmGap: () => { throw error; } }}>
      <ProductRunPage definition={diagnoseDefinition} client={made.client} onEvent={onEvent} />
    </SendReadyNavigation.Provider>);
    await submitDiagnosis(); await choose();
    await screen.findByText(SEND_READY_MESSAGES.en.result.continuationFailed);
    expect(report).toHaveBeenCalledWith(error);
    expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: "result_action_acknowledged" }));
    expect(screen.queryByRole("button", { name: "Confirm improvement" })).toBeNull();
    expect(made.calls.filter((call) => call.key === ACK)).toHaveLength(1);
  } finally { vi.unstubAllGlobals(); }
});

it.each(["scenario_session_id", "result_artifact_id"])("keeps the attachment and retries the same artifact after a foreign %s", async (field) => {
  const route = routes();
  route[SESSION2] = [rewritten(), rewritten({ scenario_session_id: "other", status: "failed" }), rewritten()];
  route[RESULT2].unshift(resultResponse(rewriteDefinition, {
    schema_ref: rewriteDefinition.outputSchema.schemaRef, scenario_session_id: "session_2",
    result_artifact_id: "result_2", output: rewriteOutput, [field]: "other",
  }));
  const made = makeClientCapturingRequests(route);
  const onEvent = vi.fn();
  const onAttachEnd = vi.fn();
  render(<SendReadyProduct client={made.client} onEvent={onEvent} onAttachEnd={onAttachEnd} attachSessionId="session_2" attachFromUrl />);
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await waitFor(() => expect(made.calls.filter((call) => call.key === RESULT2)).toHaveLength(1));
  expect(onAttachEnd).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
  expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "scenario_completed" }));
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await screen.findByRole("heading", { name: "Variant 2 — Recommended" });
  expect(onAttachEnd).not.toHaveBeenCalled();
  expect(made.calls.filter((call) => call.key === SESSION2)).toHaveLength(3);
  expect(made.calls.filter((call) => call.key === RESULT2)).toHaveLength(2);
  expect(made.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
  fireEvent.click(screen.getAllByRole("button", { name: "Copy" })[0]);
  await waitFor(() => expect(made.calls.filter((call) => call.key === COPY)).toHaveLength(1));
});
