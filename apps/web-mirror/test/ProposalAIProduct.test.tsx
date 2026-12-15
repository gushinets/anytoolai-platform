// ProposalAI's own meaning only -- fields and their validation copy, the mapping to
// `proposal_ai.generate_input_v1`, the canonical `text` field, and the `copy_result`
// activation. The shared runtime behavior it rides on is proven in ProductRunPage.test.tsx.
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import proposalInputSchema from "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/proposal_ai/schemas/generate_input.schema.json";
import { useAttachSession, readAttachSessionId } from "../src/products/runtime/attachSession";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProposalAIProduct, proposalAiDefinition } from "../src/products/proposalAi/ProposalAIProduct";
import { ResolvedProductRunPage, type VisitFormSnapshot } from "../src/products/runtime/ProductRunPage";
import {
  errorResponse,
  guestIdentityResponse,
  idempotencyKeyOf,
  jsonResponse,
  makeClient,
  makeClientCapturingRequests,
  makeClientWithDeferredCalls,
  quotaResponse,
  resultResponse,
  routesFor,
  runtimeConfigResponse,
  sessionResponse,
  startResponse,
} from "./fixtures/platformResponses";
import { getClientStorage } from "../src/products/runtime/clientStorage";
import { createProductRunEventTracker } from "../src/products/runtime/productRunEventTracking";
import { PROPOSAL_AI_MESSAGES } from "../src/products/proposalAi/messages";
import { readProductDraft } from "../src/products/runtime/draftStorage";
import { blockDraftWrites, expectNoRunRequests } from "./support/draftRecovery";
import { makeRender } from "./support/renderWithI18n";
import { expectDataProcessingNotice } from "./support/expectDataProcessingNotice";
import { simulateBrowserTranslation } from "@anytoolai/shared-ui/test/support/simulateBrowserTranslation";
import type { ProductRunEvent } from "../src/products/runtime/productDefinition";
import { LOCALES } from "../src/i18n";
import { LOCALE_STORAGE_KEY } from "../src/i18n/localeStorage";
import { OUTPUT_LANGUAGES } from "../src/products/shared/outputLanguages";

const render = makeRender(PROPOSAL_AI_MESSAGES);

const IDS = { productId: "proposal_ai", scenarioId: "proposal_ai.generate_v1" } as const;
const ROUTES = routesFor(IDS);
const PROPOSAL_TEXT = "Dear client, here is my proposal.";

afterEach(() => {
  vi.unstubAllEnvs();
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

function renderReady() {
  const routed = makeClient({
    [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.QUOTA]: [
      quotaResponse(IDS, { limit_count: 10, remaining_count: 10 }),
      quotaResponse(IDS, { limit_count: 10, used_count: 1, remaining_count: 9 }),
    ],
    [ROUTES.START]: [startResponse()],
    [ROUTES.SESSION]: [sessionResponse()],
    [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })],
    [ROUTES.NEXT_ACTION]: [sessionResponse()],
  });
  render(<ProposalAIProduct client={routed.client} />);
  return routed;
}

describe("ProposalAI product definition", () => {
  it.each(LOCALES)("example inputs pass the product validator in %s", (locale) => {
    const inputs = PROPOSAL_AI_MESSAGES[locale].generate.example.inputs;
    expect(proposalAiDefinition.validate({ ...inputs, tone: "warm", language: "auto", profileLanguage: "auto" })).toEqual({});
  });

  it("opening an example preserves typed input, draft and events, and never submits sample text", async () => {
    const onEvent = vi.fn<(event: ProductRunEvent) => void>();
    const routed = makeClientCapturingRequests({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS)],
      [ROUTES.START]: [startResponse()],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })],
    });
    render(<ProposalAIProduct client={routed.client} onEvent={onEvent} />);
    const task = await screen.findByLabelText<HTMLTextAreaElement>(/^Describe the task/);
    const profile = screen.getByLabelText<HTMLTextAreaElement>(/^Your experience and strengths/);
    const details = screen.getByTestId<HTMLDetailsElement>("first-run-example");
    fireEvent.change(task, { target: { value: "My own task" } });
    fireEvent.change(profile, { target: { value: "My own experience" } });
    const draft = { ...window.sessionStorage };
    const events = onEvent.mock.calls.slice();
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(task.value).toBe("My own task");
    expect(profile.value).toBe("My own experience");
    expect({ ...window.sessionStorage }).toEqual(draft);
    expect(onEvent.mock.calls).toEqual(events);
    expect(onEvent.mock.calls.filter(([event]) => event.type === "form_started")).toHaveLength(1);
    expect(onEvent.mock.calls.filter(([event]) => event.type === "form_submitted")).toHaveLength(0);
    expect(screen.getByText(PROPOSAL_AI_MESSAGES.en.generate.example.inputs.taskText)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await screen.findByText(PROPOSAL_TEXT);
    const request = routed.calls.find((call) => call.key === ROUTES.START);
    expect((JSON.parse(request!.init.body as string) as { input: unknown }).input).toEqual({
      result_contract: proposalInputSchema.properties.result_contract.const,
      task_text: "My own task", freelancer_positioning: "My own experience", tone: "warm",
    });
    expect(request!.init.body).not.toContain(PROPOSAL_AI_MESSAGES.en.generate.example.inputs.taskText);
  });

  it("shows the shared processing notice and policy inside the form", async () => {
    vi.stubEnv("NEXT_PUBLIC_ANYTOOLAI_PRIVACY_POLICY_URL", "https://example.com/privacy");
    renderReady();
    const form = await screen.findByRole("form");
    expectDataProcessingNotice(form, "https://example.com/privacy");
  });

  it.each([
    { locale: "en", translated: true },
    { locale: "ru", translated: false },
    { locale: "ru", translated: true },
  ] as const)("keeps submitting in $locale with translation=$translated (ANY-840)", async ({ locale, translated }) => {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
    const labels = locale === "ru"
      ? { task: /^Опишите задачу/, experience: /^Ваш опыт и сильные стороны/, submit: "Составить предложение", regenerate: "Пересоставить предложение" }
      : { task: /^Describe the task/, experience: /^Your experience and strengths/, submit: "Generate proposal", regenerate: "Regenerate proposal" };
    const errorSpy = vi.spyOn(console, "error");
    try {
      const routed = makeClientWithDeferredCalls({
        [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
        [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
        [ROUTES.QUOTA]: Array.from({ length: 5 }, () => quotaResponse(IDS)),
        [ROUTES.SESSION]: [sessionResponse(), sessionResponse()],
        [ROUTES.RESULT]: [
          resultResponse(IDS, { output: { text: PROPOSAL_TEXT } }),
          resultResponse(IDS, { output: { text: "Updated proposal." } }),
        ],
      }, { [ROUTES.START]: 2 });
      render(<ProposalAIProduct client={routed.client} />);
      fireEvent.change(await screen.findByLabelText(labels.task), { target: { value: "Build a landing page." } });
      fireEvent.change(screen.getByLabelText(labels.experience), { target: { value: "Frontend freelancer." } });
      if (locale === "ru") {
        expect(screen.getByRole("heading", { name: "Ваши данные" })).toBeTruthy();
        expect(screen.getByRole("option", { name: "Как в задаче" })).toBeTruthy();
        expect(screen.getByText(PROPOSAL_AI_MESSAGES.ru.fields.languageHelp)).toBeTruthy();
      }

      for (const [index, label, result] of [
        [0, labels.submit, PROPOSAL_TEXT],
        [1, labels.regenerate, "Updated proposal."],
      ] as const) {
        const button = screen.getByRole("button", { name: label }) as HTMLButtonElement;
        if (translated) simulateBrowserTranslation(button);
        fireEvent.click(button);
        await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(index + 1));
        expect(button.disabled).toBe(true);
        expect(button.getAttribute("aria-busy")).toBe("true");
        expect(button.querySelector('[aria-hidden="true"]')).not.toBeNull();
        if (locale === "ru") expect(button.textContent).toBe("Запускаем…");
        routed.resolveCall(ROUTES.START, index, startResponse());
        await screen.findByText(result);
        expect(screen.getByRole("button", { name: labels.regenerate })).toBe(button);
        expect(button.disabled).toBe(false);
        expect(button.hasAttribute("aria-busy")).toBe(false);
      }
      expect(errorSpy).not.toHaveBeenCalled();
    } finally {
      errorSpy.mockRestore();
    }
  });

  it("revalidates only the edited invalid field using its current product rules", async () => {
    const { calls } = renderReady();
    const task = await screen.findByLabelText(/^Describe the task/);
    const positioning = screen.getByLabelText(/^Your experience and strengths/);
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    expect(task.getAttribute("aria-invalid")).toBe("true");
    // Required, whitespace and maxLength are the actual product validator's rules.
    for (const [value, message] of [
      ["   ", "Task description: required."],
      ["x".repeat(4001), "Task description: 4,000 characters maximum."],
    ]) {
      fireEvent.change(task, { target: { value: "Build a landing page." } });
      expect(task.getAttribute("aria-invalid")).toBe("false");
      fireEvent.change(task, { target: { value } });
      fireEvent.blur(task);
      expect(task.getAttribute("aria-invalid")).toBe("true");
      expect(screen.getByText(message!)).toBeTruthy();
      expect(positioning.getAttribute("aria-invalid")).toBe("true");
    }
    fireEvent.change(task, { target: { value: "Build a landing page." } });
    fireEvent.blur(task);
    expect(task.getAttribute("aria-invalid")).toBe("false");
    expect(positioning.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText("Your experience and strengths: required.")).toBeTruthy();
    expect(calls.filter((call) => call.key === ROUTES.START)).toHaveLength(0);
  });

  it("is registered under its backend product id with ProposalAI copy", async () => {
    expect(proposalAiDefinition.productId).toBe("proposal_ai");
    renderReady();

    await waitFor(() => expect(screen.getByRole("heading", { name: "ProposalAI" })).toBeTruthy());
    expect(screen.getByRole("button", { name: "Generate proposal" })).toBeTruthy();
    expect(screen.getByText("10 of 10 proposals remaining.")).toBeTruthy();
    expect(
      screen.getByText("Turn a client brief and your relevant strengths into a proposal ready to send."),
    ).toBeTruthy();
    expect(screen.getByPlaceholderText("Paste the client's task, brief, or job post.")).toBeTruthy();
    expect(
      screen.getByPlaceholderText("Describe the experience and strengths that make you a good fit."),
    ).toBeTruthy();
    expect(screen.getByRole("radiogroup", { name: "Proposal style" })).toBeTruthy();
    expect((screen.getByRole("radio", { name: "Warm & personable" }) as HTMLInputElement).checked).toBe(true);
    const language = screen.getByLabelText("Language");
    expect(screen.getByRole("heading", { name: "ProposalAI" }).parentElement?.contains(language)).toBe(true);
    expect(screen.getByRole("form", { name: "ProposalAI form" }).contains(language)).toBe(false);
  });

  it("validates its own fields client-side, mirroring generate_input.schema.json", async () => {
    const { calls } = renderReady();
    await waitFor(() => expect(screen.getByLabelText(/^Describe the task/)).toBeTruthy());

    // Pasted text with outer whitespace is trimmed, not rejected (see the toInput test below).
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: " padded\n" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));

    expect(await screen.findByText("Task description: required.")).toBeTruthy();
    expect(screen.queryByText(/Your experience and strengths:/)).toBeNull();
    const taskField = screen.getByLabelText(/^Describe the task/);
    const positioningField = screen.getByLabelText(/^Your experience and strengths/);
    expect(taskField.getAttribute("aria-describedby")).toBe("proposal-ai-task-help proposal-ai-task-error");
    expect(positioningField.getAttribute("aria-describedby")).toBe("proposal-ai-positioning-help");
    for (const id of taskField.getAttribute("aria-describedby")!.split(" ")) {
      expect(document.getElementById(id)).toBeTruthy();
    }
    expect(calls.some((call) => call.key === ROUTES.START)).toBe(false);
  });

  it("maps the default warm style to the snake_case input schema and omits language", async () => {
    const { calls } = renderReady();
    await waitFor(() => expect(screen.getByLabelText(/^Describe the task/)).toBeTruthy());

    fireEvent.change(screen.getByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));

    await waitFor(() => expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy());
    const startCall = calls.find((call) => call.key === ROUTES.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      input: { result_contract: proposalInputSchema.properties.result_contract.const, task_text: "Build a landing page.", freelancer_positioning: "Frontend freelancer.", tone: "warm" },
    });
    expect(JSON.parse(startCall?.init.body as string)).not.toHaveProperty("input.language");
  });

  it("maps the selected confident style to the firm backend value", async () => {
    const { calls } = renderReady();
    await waitFor(() => expect(screen.getByLabelText(/^Describe the task/)).toBeTruthy());

    fireEvent.change(screen.getByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("radio", { name: "Confident & direct" }));
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));

    await waitFor(() => expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy());
    const startCall = calls.find((call) => call.key === ROUTES.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      input: { task_text: "Build a landing page.", freelancer_positioning: "Frontend freelancer.", tone: "firm" },
    });
    expect(JSON.parse(startCall?.init.body as string)).not.toHaveProperty("input.language");
  });

  it("renders the canonical `text` field and copies it through the copy_result next action", async () => {
    const { calls } = renderReady();
    await waitFor(() => expect(screen.getByLabelText(/^Describe the task/)).toBeTruthy());
    fireEvent.change(screen.getByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await waitFor(() => expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy());
    const copyButton = screen.getByRole("button", { name: "Copy" });
    const newTaskButton = screen.getByRole("button", { name: "New task" });
    expect(copyButton.parentElement).toBe(newTaskButton.parentElement);

    fireEvent.click(copyButton);

    await waitFor(() => expect(calls.some((call) => call.key === ROUTES.NEXT_ACTION)).toBe(true));
    const nextActionCall = calls.find((call) => call.key === ROUTES.NEXT_ACTION);
    expect(JSON.parse(nextActionCall?.init.body as string)).toEqual({ checkpoint_id: "checkpoint_1" });
  });

  it("keeps the task beside its result, shows when edits outdate it, and clears both for a new task", async () => {
    const routed = makeClientWithDeferredCalls({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [
        quotaResponse(IDS),
        quotaResponse(IDS, { used_count: 1, remaining_count: 2 }),
        quotaResponse(IDS, { used_count: 2, remaining_count: 1 }),
        quotaResponse(IDS, { used_count: 2, remaining_count: 1 }),
      ],
      [ROUTES.START]: [startResponse(), startResponse()],
      [ROUTES.SESSION]: [sessionResponse(), sessionResponse()],
      [ROUTES.NEXT_ACTION]: [],
    }, { [ROUTES.RESULT]: 2 });
    render(<ProposalAIProduct client={routed.client} />);
    const task = await screen.findByLabelText(/^Describe the task/) as HTMLTextAreaElement;
    const positioning = screen.getByLabelText(/^Your experience and strengths/) as HTMLTextAreaElement;
    fireEvent.change(task, { target: { value: "Build a landing page." } });
    fireEvent.change(positioning, { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(1));
    routed.resolveCall(ROUTES.RESULT, 0, resultResponse(IDS, { output: { text: PROPOSAL_TEXT } }));

    await screen.findByText(PROPOSAL_TEXT);
    expect(task.isConnected).toBe(true);
    expect(task.value).toBe("Build a landing page.");
    expect(positioning.value).toBe("Frontend freelancer.");
    fireEvent.change(task, { target: { value: "Build a mobile app." } });
    expect(screen.getByText("Created from previous details")).toBeTruthy();
    expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Regenerate proposal" }));
    await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(2));
    expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy();
    expect(task.value).toBe("Build a mobile app.");
    routed.resolveCall(ROUTES.RESULT, 1, resultResponse(IDS, { output: { text: "Updated proposal." } }));
    await screen.findByText("Updated proposal.");
    expect(screen.queryByText("Created from previous details")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(task.value).toBe("");
    expect(positioning.value).toBe("");
    expect(screen.queryByText("Updated proposal.")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(task));
  });

  it("regenerates unchanged details with a fresh start and one result-card progress notice", async () => {
    const routed = makeClientWithDeferredCalls({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [
        quotaResponse(IDS),
        quotaResponse(IDS, { used_count: 1, remaining_count: 2 }),
        quotaResponse(IDS, { used_count: 2, remaining_count: 1 }),
      ],
      [ROUTES.START]: [startResponse(), startResponse()],
      [ROUTES.SESSION]: [sessionResponse(), sessionResponse()],
    }, { [ROUTES.RESULT]: 2 });
    render(<ProposalAIProduct client={routed.client} />);
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(1));
    expect(screen.getAllByRole("status")).toHaveLength(1);
    routed.resolveCall(ROUTES.RESULT, 0, resultResponse(IDS, { output: { text: PROPOSAL_TEXT } }));
    await screen.findByText(PROPOSAL_TEXT);

    fireEvent.click(screen.getByRole("button", { name: "Regenerate proposal" }));
    await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.RESULT)).toHaveLength(2));
    const starts = routed.calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(2);
    expect(idempotencyKeyOf(starts[0]!)).not.toBe(idempotencyKeyOf(starts[1]!));
    expect(screen.queryByText("Created from previous details")).toBeNull();
    const resultSection = screen.getByRole("heading", { name: "Proposal", level: 2 }).closest("section")!;
    expect(within(resultSection).getByRole("status").textContent).toContain("Generating your proposal…");
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy();

    routed.resolveCall(ROUTES.RESULT, 1, resultResponse(IDS, { output: { text: "Updated proposal." } }));
    await screen.findByText("Updated proposal.");
  });

  it("shows a regeneration error above a retained long proposal", async () => {
    const longProposal = "A detailed proposal. ".repeat(300);
    const routed = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS, { used_count: 1, remaining_count: 2 })],
      [ROUTES.START]: [startResponse(), errorResponse(500, "internal_error")],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: longProposal } })],
    });
    render(<ProposalAIProduct client={routed.client} />);
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    const previousResult = await screen.findByText(/^A detailed proposal\./);

    fireEvent.click(screen.getByRole("button", { name: "Regenerate proposal" }));
    const error = await screen.findByText("Could not start ProposalAI. Please try again.");
    expect(error.compareDocumentPosition(previousResult) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(previousResult.isConnected).toBe(true);
  });

  it("refreshes quota after consecutive regenerations and blocks another run at known exhaustion", async () => {
    const routed = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [
        quotaResponse(IDS),
        quotaResponse(IDS, { used_count: 0, reserved_count: 1 }),
        quotaResponse(IDS, { used_count: 1, remaining_count: 2 }),
        quotaResponse(IDS, { used_count: 1, remaining_count: 2, reserved_count: 1 }),
        quotaResponse(IDS, { used_count: 2, remaining_count: 1 }),
        quotaResponse(IDS, { used_count: 2, remaining_count: 1, reserved_count: 1 }),
        quotaResponse(IDS, { used_count: 3, remaining_count: 0, exhausted: true }),
        quotaResponse(IDS, { used_count: 3, remaining_count: 0, exhausted: true }),
      ],
      [ROUTES.START]: [startResponse(), startResponse(), startResponse(), errorResponse(429, "quota_exhausted")],
      [ROUTES.SESSION]: [sessionResponse(), sessionResponse(), sessionResponse()],
      [ROUTES.RESULT]: [
        resultResponse(IDS, { output: { text: "Proposal 1" } }),
        resultResponse(IDS, { output: { text: "Proposal 2" } }),
        resultResponse(IDS, { output: { text: "Proposal 3" } }),
      ],
    });
    render(<ProposalAIProduct client={routed.client} />);
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });

    for (const [submitLabel, resultText, remaining] of [
      ["Generate proposal", "Proposal 1", 2],
      ["Regenerate proposal", "Proposal 2", 1],
      ["Regenerate proposal", "Proposal 3", 0],
    ] as const) {
      fireEvent.click(screen.getByRole("button", { name: submitLabel }));
      await screen.findByText(resultText);
      await screen.findByText(`${remaining} of 3 proposals remaining.`);
    }

    expect((screen.getByRole("button", { name: "Regenerate proposal" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(screen.getByRole("form"));
    expect(screen.getByText("0 of 3 proposals remaining.")).toBeTruthy();
    expect(screen.getByText("Proposal 3")).toBeTruthy();
    expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(3);
    expect(routed.calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(7);
  });

  it("ignores an older quota response that arrives after the accepted run's refresh", async () => {
    const routed = makeClientWithDeferredCalls({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(IDS, { used_count: 1, remaining_count: 2 })],
      [ROUTES.START]: [startResponse()],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })],
    }, { [ROUTES.QUOTA]: 1 });
    render(<ProposalAIProduct client={routed.client} />);
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(1));

    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await screen.findByText("2 of 3 proposals remaining.");
    await act(async () => routed.resolveCall(ROUTES.QUOTA, 0, quotaResponse(IDS)));
    expect(screen.getByText("2 of 3 proposals remaining.")).toBeTruthy();
  });

  it("treats a result without a string `text` field as unusable rather than rendering something else", () => {
    expect(proposalAiDefinition.extractResult({ text: "ok", gaps: [] })).toEqual({ text: "ok", gaps: [] });
    expect(proposalAiDefinition.extractResult({ angle: "x", rationale: "y" })).toBeNull();
    expect(proposalAiDefinition.extractResult({ text: 42, gaps: [] })).toBeNull();
  });

  it("reads legacy text-only results and valid experience gaps", () => {
    expect(proposalAiDefinition.extractResult({ text: "ok" })).toEqual({ text: "ok", gaps: [] });
    expect(
      proposalAiDefinition.extractResult({
        text: "ok",
        gaps: [{ category: "experience_gap", description: "No HubSpot.", severity: "high" }],
      }),
    ).toEqual({ text: "ok", gaps: [{ description: "No HubSpot." }] });
  });

  it.each([
    { category: "unknown", description: "x", severity: "high" },
    { category: "toString", description: "x", severity: "high" },
    { category: "missing_task_description", description: 3, severity: "high" },
    { category: "experience_gap", description: "x", severity: "urgent" },
    { description: "Missing category" }, null, "x",
  ])("rejects malformed or unknown issues: %j", (issue) => {
    expect(proposalAiDefinition.extractResult({ text: "ok", gaps: [issue] })).toBeNull();
  });

  it.each(["missing_task_description", "missing_profile_information"])("maps %s only to its own field", (category) => {
    const result = proposalAiDefinition.extractResult({ text: "Internal clarification", gaps: [{ category, description: "Missing input", severity: "high" }] });
    expect(result?.fieldErrors).toEqual({
      [category === "missing_task_description" ? "taskText" : "freelancerPositioning"]: { code: "product", key: `validation.${category}` },
    });
    expect(result?.gaps).toEqual([]);
  });

  it("sends independent proposal and experience-gap languages, and trims pasted outer whitespace", async () => {
    const { calls } = renderReady();
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Build a landing page.\n" } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "  Frontend freelancer.\n\n" } });
    const language = screen.getByLabelText("Proposal language") as HTMLSelectElement;
    expect(language.value).toBe("auto");
    expect(within(language).getAllByRole("option")).toHaveLength(OUTPUT_LANGUAGES.length + 1);
    fireEvent.change(language, { target: { value: "nl" } });
    const profileLanguage = screen.getByLabelText("Language of experience gaps") as HTMLSelectElement;
    expect(profileLanguage.value).toBe("auto");
    expect(within(profileLanguage).getAllByRole("option")).toHaveLength(OUTPUT_LANGUAGES.length + 1);
    fireEvent.change(profileLanguage, { target: { value: "sv" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));

    await waitFor(() => expect(calls.some((call) => call.key === ROUTES.START)).toBe(true));
    const startCall = calls.find((call) => call.key === ROUTES.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      input: {
        task_text: "Build a landing page.",
        freelancer_positioning: "Frontend freelancer.",
        tone: "warm",
        language: "nl",
        profile_language: "sv",
      },
    });
  });

  it("marks both text fields required, caps them, and shows a counter only near the limit", async () => {
    renderReady();
    const task = (await screen.findByLabelText(/^Describe the task/)) as HTMLTextAreaElement;
    const positioning = screen.getByLabelText(/^Your experience and strengths/) as HTMLTextAreaElement;
    for (const field of [task, positioning]) {
      expect(field.getAttribute("aria-required")).toBe("true");
      // no hard cap: a paste over the limit must stay visible and get the counter and the error
      expect(field.maxLength).toBe(-1);
    }
    expect(screen.getAllByText("(required)")).toHaveLength(2);
    expect(screen.queryByText(/\/ 4000/)).toBeNull();

    fireEvent.change(task, { target: { value: "x".repeat(3501) } });
    expect(screen.getByText("3501 / 4000")).toBeTruthy();
    // the visible number is not a live region; a hidden status announces the state change only
    expect(screen.getByText("3501 / 4000").getAttribute("aria-hidden")).toBe("true");
    expect(screen.getByText("Approaching the limit of 4000 characters.").getAttribute("aria-live")).toBe("polite");

    fireEvent.change(task, { target: { value: "x".repeat(3999) } });
    expect(screen.getByText("Approaching the limit of 4000 characters.")).toBeTruthy();

    fireEvent.change(task, { target: { value: "x".repeat(4100) } });
    expect(task.value).toHaveLength(4100);
    expect(screen.getByText("4100 / 4000")).toBeTruthy();
    expect(screen.getByText("Over the limit of 4000 characters.")).toBeTruthy();

    // counted like the validation: code points of the trimmed text, not UTF-16 units or padding
    fireEvent.change(task, { target: { value: "\u{1F600}".repeat(3000) + "\n\n" } });
    expect(screen.queryByText(/\/ 4000/)).toBeNull();
    expect(screen.queryByText("Approaching the limit of 4000 characters.")).toBeNull();
  });

  it("shows the experience gaps under the proposal and copies only the proposal text", async () => {
    const routed = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(IDS, { limit_count: 10, remaining_count: 10 }), quotaResponse(IDS, { limit_count: 10, remaining_count: 9 })],
      [ROUTES.START]: [startResponse()],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [
        resultResponse(IDS, {
          output: {
            text: PROPOSAL_TEXT,
            gaps: [{ category: "experience_gap", description: "The task needs HubSpot, which is not in your experience.", severity: "high" }],
          },
        }),
      ],
      [ROUTES.NEXT_ACTION]: [sessionResponse()],
    });
    render(<ProposalAIProduct client={routed.client} />);
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));

    const gaps = await screen.findByRole("region", { name: "Not covered by your experience" });
    expect(within(gaps).getByText("The task needs HubSpot, which is not in your experience.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith(PROPOSAL_TEXT));
  });

  it("hides the gaps block when the list is empty", async () => {
    renderReady();
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Build a landing page." } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Frontend freelancer." } });
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));

    await waitFor(() => expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy());
    expect(screen.queryByRole("region", { name: "Not covered by your experience" })).toBeNull();
  });
});

function AttachedProposalAIProduct({ client, sessionId }: { client: PlatformApiClient; sessionId?: string }) {
  const attach = useAttachSession("proposal_ai", sessionId);
  return <ProposalAIProduct client={client} {...attach} />;
}

it.each([false, true])("restores an accepted session and reloads without another start (poll recovery=%s)", async (recover) => {
  const { client, calls } = makeClient({
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.RESULT]: Array.from({ length: 2 }, () => resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })),
    [ROUTES.RUNTIME_CONFIG]: Array.from({ length: 2 }, () => runtimeConfigResponse(IDS)),
    [ROUTES.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(IDS, { used_count: 1, remaining_count: 2 })),
    [ROUTES.SESSION]: [
      ...(recover ? [errorResponse(503, "internal_error")] : []),
      sessionResponse({ scenario_id: IDS.scenarioId }), sessionResponse({ scenario_id: IDS.scenarioId }), sessionResponse({ scenario_id: IDS.scenarioId }),
    ],
  });
  const first = render(<AttachedProposalAIProduct client={client} sessionId="session_1" />);
  if (recover) {
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  }
  await screen.findByRole("button", { name: "New task" });
  expect(readAttachSessionId("proposal_ai")).toBe("session_1");
  first.unmount();
  render(<AttachedProposalAIProduct client={client} />);
  await screen.findByRole("button", { name: "New task" });
  expect(calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(recover ? 4 : 3);
  expect(calls.some((call) => call.key.endsWith("/start"))).toBe(false);
  expect(screen.getByText(/2 of 3/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  expect(readAttachSessionId("proposal_ai")).toBeUndefined();
});

describe("ProposalAI draft and run restore (ANY-841)", () => {
  const key = "anytoolai.product_draft.proposal_ai.generate";
  const values = { taskText: "Build a landing page.", freelancerPositioning: "Frontend freelancer.", tone: "firm", language: "de" };

  function seedRun(input: unknown = values) {
    window.sessionStorage.setItem(key, JSON.stringify({ v: 1, values, run: { scenarioSessionId: "session_1", input } }));
  }

  function recoveryClient(session = sessionResponse(), result = resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })) {
    return makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(IDS)),
      [ROUTES.SESSION]: [session],
      [ROUTES.RESULT]: [result],
    });
  }

  async function fillDraft() {
    fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: values.taskText } });
    fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: values.freelancerPositioning } });
    fireEvent.click(document.getElementById("proposal-ai-tone-firm")!);
    fireEvent.change(screen.getByLabelText("Proposal language"), { target: { value: "de" } });
  }

  async function expectDraft() {
    expect((await screen.findByLabelText(/^Describe the task/) as HTMLTextAreaElement).value).toBe(values.taskText);
    expect((screen.getByLabelText(/^Your experience and strengths/) as HTMLTextAreaElement).value).toBe(values.freelancerPositioning);
    expect((document.getElementById("proposal-ai-tone-firm") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Proposal language") as HTMLSelectElement).value).toBe("de");
  }

  it.each(["cleared", "unavailable"])("derives restored result-viewed identity from the session after localStorage is %s", async (storageState) => {
    const first = makeClientWithDeferredCalls({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse("guest_before_reload")],
      [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS)],
      [ROUTES.START]: [startResponse()],
    }, { [ROUTES.SESSION]: 1 });
    render(<ProposalAIProduct client={first.client} />);
    await fillDraft();
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await waitFor(() => expect(first.calls.some((call) => call.key === ROUTES.SESSION)).toBe(true));
    expect(JSON.parse(first.calls.find((call) => call.key === ROUTES.START)!.init.body as string)).toMatchObject({ guest_id: "guest_before_reload" });
    cleanup();
    const identityStorage = window.localStorage;
    identityStorage.clear();
    const storageSpy = storageState === "unavailable"
      ? vi.spyOn(window, "localStorage", "get").mockImplementation(() => { throw new DOMException("blocked", "SecurityError"); })
      : undefined;
    const viewedKey = "anytoolai.result_viewed.session_1";
    const eventRoute = "POST /v1/client-events";
    const makeReloadClient = (guestId: string) => makeClientCapturingRequests({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse(guestId)],
      [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS)],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })],
    }, (route, init) => {
      if (route !== eventRoute) return undefined;
      const body = JSON.parse(init.body as string) as { event_id: string; event_type: string; guest_id?: string };
      // Match the backend's session-owner check: the new page guest cannot claim the old run.
      if (body.event_type === "web.result_viewed" && body.guest_id !== undefined && body.guest_id !== "guest_before_reload") {
        return errorResponse(404, "scenario_session_not_found");
      }
      return jsonResponse(200, { event_id: body.event_id, event_type: body.event_type });
    });
    try {
      const second = makeReloadClient("guest_after_reload");
      render(<ProposalAIProduct client={second.client} onEvent={createProductRunEventTracker(second.client, IDS.productId, getClientStorage(second.client))} />);
      await screen.findByText(PROPOSAL_TEXT);
      await waitFor(() => expect(JSON.parse(window.sessionStorage.getItem(viewedKey) ?? "null")).toMatchObject({ accepted: true }));
      const viewed = second.calls.filter((call) => call.key === eventRoute).map((call) => JSON.parse(call.init.body as string) as { event_type: string; guest_id?: string; scenario_session_id?: string });
      expect(viewed.find((event) => event.event_type === "web.product_viewed")).toMatchObject({ guest_id: "guest_after_reload" });
      const resultEvents = viewed.filter((event) => event.event_type === "web.result_viewed");
      expect(resultEvents).toHaveLength(1);
      expect(resultEvents[0]).toMatchObject({ scenario_session_id: "session_1" });
      expect(resultEvents[0]).not.toHaveProperty("guest_id");
      expect(second.calls.some((call) => call.key === ROUTES.START)).toBe(false);
      cleanup();
      identityStorage.clear();
      const third = makeReloadClient("guest_third_load");
      render(<ProposalAIProduct client={third.client} onEvent={createProductRunEventTracker(third.client, IDS.productId, getClientStorage(third.client))} />);
      await screen.findByText(PROPOSAL_TEXT);
      await waitFor(() => expect(third.calls.some((call) => call.key === eventRoute)).toBe(true));
      const duplicateViews = third.calls.filter((call) => call.key === eventRoute).filter((call) => (JSON.parse(call.init.body as string) as { event_type: string }).event_type === "web.result_viewed");
      expect(duplicateViews).toHaveLength(0);
      expect(JSON.parse(window.sessionStorage.getItem(viewedKey)!)).toMatchObject({ accepted: true });
      expect(third.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    } finally {
      cleanup();
      storageSpy?.mockRestore();
      first.resolveCall(ROUTES.SESSION, 0, sessionResponse());
    }
  });

  it("restores all four draft fields before submit", async () => {
    renderReady();
    await fillDraft();
    cleanup();
    const second = recoveryClient();
    render(<ProposalAIProduct client={second.client} />);
    await expectDraft();
    expect(second.calls.some((call) => call.key === ROUTES.START || call.key === ROUTES.SESSION)).toBe(false);
  });

  it("resumes an accepted running session after remount without another start", async () => {
    const first = makeClientWithDeferredCalls({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS)],
      [ROUTES.START]: [startResponse()],
    }, { [ROUTES.SESSION]: 1 });
    render(<ProposalAIProduct client={first.client} />);
    await fillDraft();
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await waitFor(() => expect(first.calls.some((call) => call.key === ROUTES.SESSION)).toBe(true));
    cleanup();
    const second = recoveryClient();
    render(<ProposalAIProduct client={second.client} />);
    expect(await screen.findByText(PROPOSAL_TEXT)).toBeTruthy();
    await expectDraft();
    expect(second.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
    expect(second.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    first.resolveCall(ROUTES.SESSION, 0, sessionResponse());
  });

  it.each([false, true])("restores a completed result and its original input (edited: %s)", async (edited) => {
    renderReady();
    await fillDraft();
    fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
    await screen.findByText(PROPOSAL_TEXT);
    const accepted = readProductDraft(key)?.run;
    expect(accepted?.startedAtMs).toEqual(expect.any(Number));
    if (edited) fireEvent.change(screen.getByLabelText(/^Describe the task/), { target: { value: "A different brief" } });
    cleanup();
    const second = recoveryClient();
    render(<ProposalAIProduct client={second.client} />);
    expect(await screen.findByText(PROPOSAL_TEXT)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Regenerate proposal" })).toBeTruthy();
    expect(readProductDraft(key)?.run).toEqual(accepted);
    expect(screen.queryByText(/previous details/i) !== null).toBe(edited);
    if (edited) {
      expect((screen.getByLabelText(/^Describe the task/) as HTMLTextAreaElement).value).toBe("A different brief");
    } else await expectDraft();
    expect(second.calls.some((call) => call.key === ROUTES.START)).toBe(false);
  });

  it("New task clears draft and run across remount", async () => {
    seedRun();
    render(<ProposalAIProduct client={recoveryClient().client} />);
    await screen.findByText(PROPOSAL_TEXT);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(window.sessionStorage.getItem(key)).toBeNull();
    cleanup();
    const second = recoveryClient();
    render(<ProposalAIProduct client={second.client} />);
    expect((await screen.findByLabelText(/^Describe the task/) as HTMLTextAreaElement).value).toBe("");
    expect(screen.queryByText(PROPOSAL_TEXT)).toBeNull();
    expect(second.calls.some((call) => call.key === ROUTES.SESSION)).toBe(false);
  });

  it("forgets a missing session while retaining the draft without an alert", async () => {
    seedRun();
    const second = recoveryClient(errorResponse(404, "scenario_session_not_found"));
    render(<ProposalAIProduct client={second.client} />);
    await waitFor(() => expect((JSON.parse(window.sessionStorage.getItem(key)!) as { run?: unknown }).run).toBeUndefined());
    await expectDraft();
    expect(screen.queryByRole("alert")).toBeNull();
    expect((screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it.each([
    { schema_ref: "other.output_v1" },
    { schema_version: 2 },
    { output: { wrong: "payload" } },
  ])("drops a run with an incompatible result %j", async (overrides) => {
    seedRun();
    render(<ProposalAIProduct client={recoveryClient(sessionResponse(), resultResponse(IDS, overrides)).client} />);
    await waitFor(() => expect((JSON.parse(window.sessionStorage.getItem(key)!) as { run?: unknown }).run).toBeUndefined());
    expect(screen.queryByText(PROPOSAL_TEXT)).toBeNull();
  });

  it("keeps polling a restored healthy run beyond 60 seconds and shows its result", async () => {
    seedRun();
    const second = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(IDS)),
      [ROUTES.SESSION]: [
        ...Array.from({ length: 32 }, () => () => sessionResponse({ status: "running" })),
        sessionResponse(),
      ],
      [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })],
    });
    vi.useFakeTimers();
    try {
      render(<ProposalAIProduct client={second.client} />);
      await act(async () => { await vi.advanceTimersByTimeAsync(100); });
      await act(async () => {
        for (let elapsed = 0; elapsed < 61_000; elapsed += 50) await vi.advanceTimersByTimeAsync(50);
      });
      expect((screen.getByLabelText(/^Describe the task/) as HTMLTextAreaElement).disabled).toBe(true);
      expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
      expect(second.calls.filter((call) => call.key === ROUTES.SESSION).length).toBeGreaterThan(30);
      expect((JSON.parse(window.sessionStorage.getItem(key)!) as { run?: unknown }).run).toBeTruthy();
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
      expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy();
      expect(second.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(33);
      expect(second.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    } finally {
      cleanup();
      vi.useRealTimers();
    }
  });

  const attachmentFailures: Array<{ name: string; session?: () => Response; result?: () => Response }> = [
    { name: "missing session", session: () => errorResponse(404, "scenario_session_not_found") },
    { name: "failed session", session: () => sessionResponse({ scenario_session_id: "attached_1", status: "failed" }) },
    { name: "expired session", session: () => sessionResponse({ scenario_session_id: "attached_1", status: "expired" }) },
    { name: "missing artifact id", session: () => sessionResponse({ scenario_session_id: "attached_1", result_artifact_id: null }) },
    { name: "missing result", result: () => errorResponse(404, "result_artifact_not_found") },
    { name: "unavailable result", result: () => errorResponse(404, "result_artifact_unavailable") },
    { name: "wrong schema ref", result: () => resultResponse(IDS, { scenario_session_id: "attached_1", schema_ref: "other.output_v1" }) },
    { name: "wrong schema version", result: () => resultResponse(IDS, { scenario_session_id: "attached_1", schema_version: 2 }) },
    { name: "unusable result", result: () => resultResponse(IDS, { scenario_session_id: "attached_1", output: {} }) },
  ];

  it.each(attachmentFailures)("preserves the saved own run after an unrelated attachment has $name", async ({ session = () => sessionResponse({ scenario_session_id: "attached_1" }), result }) => {
    seedRun();
    const stored = window.sessionStorage.getItem(key);
    const attachedSession = "GET /v1/scenario-sessions/attached_1";
    const first = makeClient({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS)],
      [attachedSession]: [session()],
      [ROUTES.RESULT]: result ? [result()] : [],
    });
    const onAttachEnd = vi.fn();
    render(<ProposalAIProduct client={first.client} attachSessionId="attached_1" onAttachEnd={onAttachEnd} />);
    await waitFor(() => expect(onAttachEnd).toHaveBeenCalledOnce());
    expect(window.sessionStorage.getItem(key)).toBe(stored);
    expect(first.calls.filter((call) => call.key === attachedSession)).toHaveLength(1);
    expect(first.calls.some((call) => call.key === ROUTES.START || call.key === ROUTES.SESSION)).toBe(false);
    cleanup();
    const second = recoveryClient();
    render(<ProposalAIProduct client={second.client} />);
    expect(await screen.findByText(PROPOSAL_TEXT)).toBeTruthy();
    await expectDraft();
    expect(second.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
    expect(second.calls.some((call) => call.key === ROUTES.START)).toBe(false);
  });

  it("forgets a failed attachment only when it matches the saved run", async () => {
    seedRun();
    const first = recoveryClient(errorResponse(404, "scenario_session_not_found"));
    const onAttachEnd = vi.fn();
    render(<ProposalAIProduct client={first.client} attachSessionId="session_1" onAttachEnd={onAttachEnd} />);
    await waitFor(() => expect(onAttachEnd).toHaveBeenCalledOnce());
    expect(JSON.parse(window.sessionStorage.getItem(key)!)).toEqual({ v: 1, values });
  });

  it("keeps a restored run locked after a request timeout and retries only that session", async () => {
    seedRun();
    let timedOut = false;
    const second = makeClientCapturingRequests({
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS)],
      [ROUTES.SESSION]: [sessionResponse()],
      [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })],
    }, (route, init) => {
      if (route !== ROUTES.SESSION || timedOut) return undefined;
      timedOut = true;
      return new Promise<Response>((_resolve, reject) => {
        init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
      });
    });
    vi.useFakeTimers();
    try {
      render(<ProposalAIProduct client={second.client} />);
      await act(async () => { await vi.advanceTimersByTimeAsync(100); });
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
      expect((screen.getByLabelText(/^Describe the task/) as HTMLTextAreaElement).disabled).toBe(true);
      expect((JSON.parse(window.sessionStorage.getItem(key)!) as { run?: unknown }).run).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await act(async () => { await vi.advanceTimersByTimeAsync(100); });
      expect(screen.getByText(PROPOSAL_TEXT)).toBeTruthy();
      expect(second.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(2);
      expect(second.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    } finally {
      cleanup();
      vi.useRealTimers();
    }
  });

  it("still generates when storage reads and writes throw", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
    try {
      renderReady();
      await fillDraft();
      fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
      expect(await screen.findByText(PROPOSAL_TEXT)).toBeTruthy();
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("defaults invalid stored fields and drops an unusable run input", async () => {
    seedRun(null);
    window.sessionStorage.setItem(key, JSON.stringify({ v: 1, values: { taskText: 5, tone: "loud", language: "xx" }, run: { scenarioSessionId: "session_1", input: null } }));
    const second = recoveryClient();
    render(<ProposalAIProduct client={second.client} />);
    expect((await screen.findByLabelText(/^Describe the task/) as HTMLTextAreaElement).value).toBe("");
    expect((screen.getByLabelText("Proposal language") as HTMLSelectElement).value).toBe("auto");
    expect((document.getElementById("proposal-ai-tone-warm") as HTMLInputElement).checked).toBe(true);
    await waitFor(() => expect(JSON.parse(window.sessionStorage.getItem(key)!)).not.toHaveProperty("run"));
    expect(second.calls.some((call) => call.key === ROUTES.SESSION)).toBe(false);
  });
});

describe("ProposalAI missing source information (ANY-843)", () => {
  const draftKey = "anytoolai.product_draft.proposal_ai.generate";
  const rejectedOutput = {
    text: "Internal clarification, never a proposal.",
    gaps: ["missing_task_description", "missing_profile_information"].map((category) => ({
      category, description: "Internal model explanation.", severity: "high",
    })),
  };
  const input = { taskText: "№№№", freelancerPositioning: "hello", tone: "firm", language: "es", profileLanguage: "auto" };
  function responses(outputs = [rejectedOutput]) {
    return {
      [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
      [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
      [ROUTES.QUOTA]: Array.from({ length: 8 }, () => quotaResponse(IDS)),
      [ROUTES.START]: outputs.map(() => startResponse()),
      [ROUTES.SESSION]: outputs.map(() => sessionResponse()),
      [ROUTES.RESULT]: outputs.map((output) => resultResponse(IDS, { output })),
    };
  }
  async function fillAndSubmit(values = input) {
    await screen.findByRole("form");
    fireEvent.change(document.getElementById("proposal-ai-task-text")!, { target: { value: values.taskText } });
    fireEvent.change(document.getElementById("proposal-ai-positioning")!, { target: { value: values.freelancerPositioning } });
    fireEvent.click(document.getElementById(`proposal-ai-tone-${values.tone}`)!);
    fireEvent.change(document.getElementById("proposal-ai-language")!, { target: { value: values.language } });
    fireEvent.submit(screen.getByRole("form"));
  }

  describe.each(["before-result", "after-result"] as const)("quota refresh %s", (order) => {
    it.each(["exhausted", "available", "unavailable"] as const)("keeps rejection hints and handles %s quota", async (state) => {
      const routes = responses([rejectedOutput, { text: PROPOSAL_TEXT, gaps: [] }]);
      routes[ROUTES.RESULT] = [resultResponse(IDS, { output: { text: PROPOSAL_TEXT, gaps: [] } })];
      const routed = makeClientWithDeferredCalls(routes, { [ROUTES.QUOTA]: 3, [ROUTES.RESULT]: 1 });
      render(<ProposalAIProduct client={routed.client} />);
      await screen.findByRole("form");
      await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(1));
      await act(async () => routed.resolveCall(ROUTES.QUOTA, 0, quotaResponse(IDS, {
        used_count: state === "available" ? 1 : 2, remaining_count: state === "available" ? 2 : 1,
      })));
      await fillAndSubmit();
      await waitFor(() => expect(routed.calls.filter((call) => call.key === ROUTES.QUOTA)).toHaveLength(3));
      const settleQuota = async () => {
        await act(async () => routed.resolveCall(ROUTES.QUOTA, 2, state === "unavailable"
          ? errorResponse(503, "temporarily_unavailable")
          : quotaResponse(IDS, { used_count: state === "exhausted" ? 3 : 2, remaining_count: state === "exhausted" ? 0 : 1, exhausted: state === "exhausted" })));
        // A stale accepted-run read must not replace the newer completed-run quota.
        await act(async () => routed.resolveCall(ROUTES.QUOTA, 1, quotaResponse(IDS, {
          used_count: state === "exhausted" ? 0 : 3, remaining_count: state === "exhausted" ? 3 : 0, exhausted: state !== "exhausted",
        })));
      };
      if (order === "before-result") await settleQuota();
      await act(async () => routed.resolveCall(ROUTES.RESULT, 0, resultResponse(IDS, { output: rejectedOutput })));
      await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
      expect(screen.getByText(PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information)).toBeTruthy();
      if (order === "after-result") {
        const button = screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement;
        expect(button.disabled).toBe(true);
        expect(screen.getByText("Checking remaining runs…")).toBeTruthy();
        fireEvent.change(document.getElementById("proposal-ai-task-text")!, { target: { value: "Write a recipe." } });
        fireEvent.change(document.getElementById("proposal-ai-positioning")!, { target: { value: "I write recipes." } });
        fireEvent.submit(screen.getByRole("form"));
        await act(async () => {});
        expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
        await settleQuota();
      }
      const button = screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement;
      expect(button.disabled).toBe(state === "exhausted");
      if (state === "exhausted") {
        expect(screen.getByText("0 of 3 proposals remaining.")).toBeTruthy();
        expect(screen.getByText("You've used all your ProposalAI runs for now.")).toBeTruthy();
      }
      fireEvent.change(document.getElementById("proposal-ai-task-text")!, { target: { value: "Write a recipe." } });
      fireEvent.change(document.getElementById("proposal-ai-positioning")!, { target: { value: "I write recipes." } });
      fireEvent.submit(screen.getByRole("form"));
      await act(async () => {});
      expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(state === "exhausted" ? 1 : 2);
      if (state !== "exhausted") await screen.findByText(PROPOSAL_TEXT);
    });
  });

  it.each([
    ["missing_task_description", "proposal-ai-task-text", "Write a recipe."],
    ["missing_profile_information", "proposal-ai-positioning", "I write recipes."],
  ] as const)("keeps a corrected %s blocked until terminal quota settles", async (category, fieldId, corrected) => {
    const output = { ...rejectedOutput, gaps: rejectedOutput.gaps.filter((gap) => gap.category === category) };
    const routed = makeClientWithDeferredCalls(responses([output]), { [ROUTES.QUOTA]: 3 });
    render(<ProposalAIProduct client={routed.client} />);
    await fillAndSubmit();
    await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation[category]);
    const field = document.getElementById(fieldId) as HTMLTextAreaElement;
    expect(field.disabled).toBe(false);
    fireEvent.change(field, { target: { value: corrected } });
    fireEvent.submit(screen.getByRole("form"));
    await act(async () => {});
    expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
    await act(async () => routed.resolveCall(ROUTES.QUOTA, 2, quotaResponse(IDS, {
      used_count: 3, remaining_count: 0, exhausted: true,
    })));
    expect((screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement).disabled).toBe(true);
    expect(field.value).toBe(corrected);
    fireEvent.submit(screen.getByRole("form"));
    expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
  });

  describe.each([
    { field: "taskText", id: "proposal-ai-task-text", apiField: "task_text", category: "missing_task_description" },
    { field: "freelancerPositioning", id: "proposal-ai-positioning", apiField: "freelancer_positioning", category: "missing_profile_information" },
  ] as const)("normalized rejection for $field", ({ field, id, apiField, category }) => {
    const initial = { ...input, taskText: "Build a landing page.", freelancerPositioning: "Frontend developer.", [field]: "hello" };
    const output = { ...rejectedOutput, gaps: rejectedOutput.gaps.filter((gap) => gap.category === category) };
    const hint = PROPOSAL_AI_MESSAGES.en.validation[category];

    it.each([
      ["space", "hello", "hello "],
      ["newline", "hello", "hello\n"],
      ["tab", "hello", "\thello"],
      ["NBSP", "hello", "\u00a0hello\u00a0"],
      ["next line", "hello", "hello\u0085"],
      ["separator", "hello", "\u001chello"],
      ["ideographic space", "hello", "hello\u3000"],
      ["removed padding", " \nhello\t", "hello"],
    ])("retains errors for %s and permits a corrected value", async (_label, before, after) => {
      const routed = makeClientCapturingRequests(responses([output, { text: PROPOSAL_TEXT, gaps: [] }]));
      const onEvent = vi.fn();
      render(<ProposalAIProduct client={routed.client} onEvent={onEvent} />);
      await fillAndSubmit({ ...initial, [field]: before });
      await screen.findByText(hint);
      const element = document.getElementById(id) as HTMLTextAreaElement;
      fireEvent.change(element, { target: { value: after } });
      expect(element.getAttribute("aria-invalid")).toBe("true");
      expect(screen.getByText(hint)).toBeTruthy();
      expect(element.value).toBe(after);
      expect(JSON.parse(window.sessionStorage.getItem(draftKey)!)).toMatchObject({ values: { [field]: after } });
      onEvent.mockClear();
      fireEvent.submit(screen.getByRole("form"));
      await act(async () => {});
      expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
      expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "form_submitted" }));
      await waitFor(() => expect(document.activeElement).toBe(element));
      fireEvent.change(element, { target: { value: "Write a recipe." } });
      expect(element.getAttribute("aria-invalid")).toBe("false");
      fireEvent.submit(screen.getByRole("form"));
      await screen.findByText(PROPOSAL_TEXT);
      const starts = routed.calls.filter((call) => call.key === ROUTES.START);
      expect(starts).toHaveLength(2);
      expect(JSON.parse(starts[0]!.init.body as string)).toMatchObject({ input: { [apiField]: "hello" } });
      expect(JSON.parse(starts[1]!.init.body as string)).toMatchObject({ input: { [apiField]: "Write a recipe." } });
      expect(idempotencyKeyOf(starts[0]!)).not.toBe(idempotencyKeyOf(starts[1]!));
    });

    it.each(["hel\nlo", "hello\uFEFF"])("permits an actual backend value change to %j", async (after) => {
      const routed = makeClientCapturingRequests(responses([output, { text: PROPOSAL_TEXT, gaps: [] }]));
      render(<ProposalAIProduct client={routed.client} />);
      await fillAndSubmit(initial);
      await screen.findByText(hint);
      const element = document.getElementById(id)!;
      fireEvent.change(element, { target: { value: after } });
      expect(element.getAttribute("aria-invalid")).toBe("false");
      fireEvent.submit(screen.getByRole("form"));
      await screen.findByText(PROPOSAL_TEXT);
      const starts = routed.calls.filter((call) => call.key === ROUTES.START);
      expect(starts).toHaveLength(2);
      expect(JSON.parse(starts[1]!.init.body as string)).toMatchObject({ input: { [apiField]: after } });
    });

    it("retains errors for equivalent values in a recovered draft", async () => {
      const values = { ...initial, [field]: "\thello\n" };
      window.sessionStorage.setItem(draftKey, JSON.stringify({ v: 1, values, run: { scenarioSessionId: "session_1", input: initial } }));
      const routed = makeClient(responses([output]));
      render(<ProposalAIProduct client={routed.client} />);
      await screen.findByText(hint);
      expect((document.getElementById(id) as HTMLTextAreaElement).value).toBe(values[field]);
      fireEvent.submit(screen.getByRole("form"));
      await act(async () => {});
      expect(routed.calls.some((call) => call.key === ROUTES.START)).toBe(false);
      expect(JSON.parse(window.sessionStorage.getItem(draftKey)!)).toEqual({ v: 1, values });
    });
  });

  it.each(["task", "profile", "unchanged", "tone", "language", "task-reverted", "profile-reverted"])(
    "blocks another start for unchanged rejected fields after %s edits",
    async (edited) => {
      const routed = makeClientCapturingRequests(responses([rejectedOutput, rejectedOutput]));
      const onEvent = vi.fn();
      render(<ProposalAIProduct client={routed.client} onEvent={onEvent} />);
      await fillAndSubmit();
      await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
      const task = document.getElementById("proposal-ai-task-text")!;
      const profile = document.getElementById("proposal-ai-positioning")!;
      if (edited === "task" || edited === "task-reverted") {
        fireEvent.change(task, { target: { value: "Write a recipe." } });
      }
      if (edited === "profile" || edited === "profile-reverted") {
        fireEvent.change(profile, { target: { value: "I write recipes." } });
      }
      if (edited === "task-reverted") fireEvent.change(task, { target: { value: input.taskText } });
      if (edited === "profile-reverted") fireEvent.change(profile, { target: { value: input.freelancerPositioning } });
      if (edited === "tone") fireEvent.click(document.getElementById("proposal-ai-tone-warm")!);
      if (edited === "language") fireEvent.change(document.getElementById("proposal-ai-language")!, { target: { value: "en" } });
      expect(task.getAttribute("aria-invalid")).toBe(String(edited !== "task"));
      expect(profile.getAttribute("aria-invalid")).toBe(String(edited !== "profile"));
      const invalid = edited === "task" ? profile : task;
      const hint = edited === "task"
        ? PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information
        : PROPOSAL_AI_MESSAGES.en.validation.missing_task_description;
      expect(screen.getByText(hint)).toBeTruthy();
      onEvent.mockClear();
      for (let attempt = 0; attempt < 2; attempt++) {
        fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
        await act(async () => {});
        expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
        expect(invalid.getAttribute("aria-invalid")).toBe("true");
        expect(screen.getByText(hint)).toBeTruthy();
        await waitFor(() => expect(document.activeElement).toBe(invalid));
      }
      expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "form_submitted" }));
    },
  );

  it("retains semantic errors alongside structural errors and allows a fresh run after both are corrected", async () => {
    const routed = makeClientCapturingRequests(responses([rejectedOutput, { text: PROPOSAL_TEXT, gaps: [] }]));
    render(<ProposalAIProduct client={routed.client} />);
    await fillAndSubmit();
    await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
    const task = document.getElementById("proposal-ai-task-text")!;
    const profile = document.getElementById("proposal-ai-positioning")!;
    fireEvent.change(task, { target: { value: "   " } });
    fireEvent.submit(screen.getByRole("form"));
    expect(screen.getByText("Task description: required.")).toBeTruthy();
    expect(screen.getByText(PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information)).toBeTruthy();
    expect(routed.calls.filter((call) => call.key === ROUTES.START)).toHaveLength(1);
    fireEvent.change(task, { target: { value: "Write a recipe." } });
    fireEvent.change(profile, { target: { value: "I write recipes." } });
    fireEvent.submit(screen.getByRole("form"));
    await screen.findByText(PROPOSAL_TEXT);
    const starts = routed.calls.filter((call) => call.key === ROUTES.START);
    expect(starts).toHaveLength(2);
    expect(idempotencyKeyOf(starts[0]!)).not.toBe(idempotencyKeyOf(starts[1]!));
    fireEvent.change(task, { target: { value: input.taskText } });
    fireEvent.change(profile, { target: { value: input.freelancerPositioning } });
    expect(task.getAttribute("aria-invalid")).toBe("false");
    expect(profile.getAttribute("aria-invalid")).toBe("false");
  });

  it.each([
    ["missing_task_description", "proposal-ai-task-text", "proposal-ai-positioning"],
    ["missing_profile_information", "proposal-ai-positioning", "proposal-ai-task-text"],
  ])("focuses only the field reported by %s", async (category, invalidId, validId) => {
    const routed = makeClient(responses([{ ...rejectedOutput, gaps: rejectedOutput.gaps.filter((gap) => gap.category === category) }]));
    render(<ProposalAIProduct client={routed.client} />);
    await fillAndSubmit();
    await waitFor(() => expect(document.activeElement?.id).toBe(invalidId));
    expect(document.getElementById(invalidId)!.getAttribute("aria-invalid")).toBe("true");
    expect(document.getElementById(validId)!.getAttribute("aria-invalid")).toBe("false");
  });

  it.each(["en", "ru", "es", "de", "fr", "it", "pt"] as const)("shows hints in UI locale %s, preserves input and has no result activation", async (locale) => {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
    const routed = makeClient(responses());
    const onEvent = vi.fn();
    render(<ProposalAIProduct client={routed.client} onEvent={onEvent} />);
    await fillAndSubmit();
    await screen.findByText(PROPOSAL_AI_MESSAGES[locale].validation.missing_task_description);
    expect(screen.getByText(PROPOSAL_AI_MESSAGES[locale].validation.missing_profile_information)).toBeTruthy();
    const task = document.getElementById("proposal-ai-task-text") as HTMLTextAreaElement;
    await waitFor(() => expect(document.activeElement).toBe(task));
    expect(task.value).toBe(input.taskText);
    expect(task.disabled).toBe(false);
    expect(task.getAttribute("aria-describedby")).toContain("proposal-ai-task-error");
    expect((document.getElementById("proposal-ai-positioning") as HTMLTextAreaElement).value).toBe(input.freelancerPositioning);
    expect((document.getElementById("proposal-ai-language") as HTMLSelectElement).value).toBe("es");
    expect((document.getElementById("proposal-ai-tone-firm") as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText(rejectedOutput.text)).toBeNull();
    expect(screen.queryByText("Internal model explanation.")).toBeNull();
    expect(navigator.clipboard.writeText).not.toHaveBeenCalled();
    expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "scenario_completed" }));
    expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "copy_activated" }));
    expect(JSON.parse(window.sessionStorage.getItem(draftKey)!)).toEqual({ v: 1, values: input });
  });

  it("clears a previous result and uses a fresh request after correction", async () => {
    const routed = makeClientCapturingRequests(responses([
      { text: PROPOSAL_TEXT, gaps: [] }, rejectedOutput, { text: "Corrected proposal", gaps: [] },
    ]));
    render(<ProposalAIProduct client={routed.client} />);
    await fillAndSubmit();
    await screen.findByText(PROPOSAL_TEXT);
    fireEvent.submit(screen.getByRole("form"));
    await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
    expect(screen.queryByText(PROPOSAL_TEXT)).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    const task = document.getElementById("proposal-ai-task-text")!;
    fireEvent.change(task, { target: { value: "Write a recipe." } });
    expect(task.getAttribute("aria-invalid")).toBe("false");
    expect(document.getElementById("proposal-ai-positioning")!.getAttribute("aria-invalid")).toBe("true");
    fireEvent.change(document.getElementById("proposal-ai-positioning")!, { target: { value: "I write recipes." } });
    fireEvent.submit(screen.getByRole("form"));
    await screen.findByText("Corrected proposal");
    const starts = routed.calls.filter((request) => request.key === ROUTES.START);
    expect(starts).toHaveLength(3);
    expect(new Set(starts.map(idempotencyKeyOf)).size).toBe(3);
  });

  it.each([false, true])("resumes rejection without marking corrected draft fields (edited=%s)", async (edited) => {
    const values = edited ? { ...input, freelancerPositioning: "I write recipes." } : input;
    window.sessionStorage.setItem(draftKey, JSON.stringify({ v: 1, values, run: { scenarioSessionId: "session_1", input } }));
    const routed = makeClient(responses());
    render(<ProposalAIProduct client={routed.client} />);
    await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
    expect(document.getElementById("proposal-ai-positioning")!.getAttribute("aria-invalid")).toBe(String(!edited));
    expect(routed.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    expect(JSON.parse(window.sessionStorage.getItem(draftKey)!)).toEqual({ v: 1, values });
    if (edited) {
      fireEvent.change(document.getElementById("proposal-ai-positioning")!, { target: { value: input.freelancerPositioning } });
      expect(screen.getByText(PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information)).toBeTruthy();
    }
    fireEvent.submit(screen.getByRole("form"));
    await act(async () => {});
    expect(routed.calls.some((call) => call.key === ROUTES.START)).toBe(false);
    expect(screen.getByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description)).toBeTruthy();
    cleanup();
    const remount = makeClient(responses());
    render(<ProposalAIProduct client={remount.client} />);
    await screen.findByRole("form");
    expect(remount.calls.some((call) => call.key === ROUTES.SESSION || call.key === ROUTES.START)).toBe(false);
  });

  it("retires a rejected saved run in the shared visit snapshot if storage cannot clear it", async () => {
    window.sessionStorage.setItem(draftKey, JSON.stringify({ v: 1, values: input, run: { scenarioSessionId: "session_1", input } }));
    const draft = { key: draftKey, retiredIds: new Set<string>() };
    let snapshot: VisitFormSnapshot<typeof proposalAiDefinition.emptyValues> = {};
    const change = (next: typeof snapshot | null) => { snapshot = next === null ? {} : { ...snapshot, ...next }; };
    const selection = { kind: "form", scenarioId: IDS.scenarioId } as const;
    const storage = blockDraftWrites(draftKey, "values-only");
    try {
      const first = makeClient(responses());
      const page = render(<ResolvedProductRunPage client={first.client} definition={proposalAiDefinition}
        selection={selection} draft={draft} initialVisitForm={snapshot} onVisitFormChange={change} />);
      await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
      expect(first.calls.filter((call) => call.key === ROUTES.SESSION)).toHaveLength(1);
      expect(draft.retiredIds).toEqual(new Set(["session_1"]));
      expect(JSON.parse(window.sessionStorage.getItem(draftKey)!)).toMatchObject({ run: { scenarioSessionId: "session_1" } });
      page.unmount();
      const second = makeClient(responses());
      render(<ResolvedProductRunPage client={second.client} definition={proposalAiDefinition}
        selection={selection} draft={draft} initialVisitForm={snapshot} onVisitFormChange={change} />);
      await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
      expect(second.calls.some((call) => call.key === ROUTES.SESSION || call.key === ROUTES.START)).toBe(false);
    } finally {
      storage.mockRestore();
    }

    const taskText = "  Write a product description for a bakery.  ";
    fireEvent.change(screen.getByLabelText(/^Describe the task/), { target: { value: taskText } });
    expect(JSON.parse(window.sessionStorage.getItem(draftKey)!)).toEqual({ v: 1, values: { ...input, taskText } });
    cleanup();
    const fresh = makeClient(responses());
    render(<ProposalAIProduct client={fresh.client} />);
    expect((await screen.findByLabelText<HTMLTextAreaElement>(/^Describe the task/)).value).toBe(taskText);
    await act(async () => {});
    expect(screen.getByLabelText<HTMLTextAreaElement>(/^Your experience and strengths/).value).toBe(input.freelancerPositioning);
    expect(screen.queryByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description)).toBeNull();
    expect(screen.queryByText(PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information)).toBeNull();
    expect(screen.queryByText("Created from previous details")).toBeNull();
    expectNoRunRequests(fresh.calls);
  });

  it("ends rejection of an attachment without deleting another saved run", async () => {
    const saved = { v: 1, values: input, run: { scenarioSessionId: "other_session", input } };
    window.sessionStorage.setItem(draftKey, JSON.stringify(saved));
    const routed = makeClient(responses());
    const onAttachEnd = vi.fn();
    render(<ProposalAIProduct client={routed.client} attachSessionId="session_1" onAttachEnd={onAttachEnd} />);
    await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
    expect(onAttachEnd).toHaveBeenCalledOnce();
    expect(JSON.parse(window.sessionStorage.getItem(draftKey)!)).toEqual(saved);
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
  });

  it("ignores rejected output after unmount", async () => {
    const routes = responses();
    routes[ROUTES.RESULT] = [];
    const routed = makeClientWithDeferredCalls(routes, { [ROUTES.RESULT]: 1 });
    const onAttachEnd = vi.fn();
    const view = render(<ProposalAIProduct client={routed.client} attachSessionId="session_1" onAttachEnd={onAttachEnd} />);
    await waitFor(() => expect(routed.calls.some((call) => call.key === ROUTES.RESULT)).toBe(true));
    view.unmount();
    await act(async () => routed.resolveCall(ROUTES.RESULT, 0, resultResponse(IDS, { output: rejectedOutput })));
    expect(onAttachEnd).not.toHaveBeenCalled();
  });
});

it("keeps independent source verdicts, including normalized reversion and direct form submit", async () => {
  const { client, calls } = makeClient({
    [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.QUOTA]: Array.from({ length: 8 }, () => quotaResponse(IDS, { limit_count: 10, remaining_count: 9 })),
    [ROUTES.START]: [startResponse(), startResponse(), startResponse()],
    [ROUTES.SESSION]: [
      sessionResponse({ status: "failed", result_artifact_id: null, input_error: "language_source_unresolved", input_error_step_id: "detect_gaps" }),
      sessionResponse({ status: "failed", result_artifact_id: null, input_error: "language_source_unresolved", input_error_step_id: "compose_persuasive_text" }),
      sessionResponse(),
    ],
    [ROUTES.RESULT]: [resultResponse(IDS, { output: { text: PROPOSAL_TEXT } })],
  });
  render(<ProposalAIProduct client={client} />);
  const profile = await screen.findByLabelText(/^Your experience and strengths/);
  const task = screen.getByLabelText(/^Describe the task/);
  const profileLanguage = screen.getByLabelText("Language of experience gaps");
  const language = screen.getByLabelText("Proposal language");
  const form = screen.getByRole("form", { name: "ProposalAI form" });
  const submit = screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement;
  const starts = () => calls.filter(call => call.key === ROUTES.START).length;
  fireEvent.change(profile, { target: { value: "Diseñé catálogos" } });
  fireEvent.change(task, { target: { value: "Need website" } });
  fireEvent.click(submit);
  await waitFor(() => expect(profileLanguage.getAttribute("aria-invalid")).toBe("true"));
  expect(language.getAttribute("aria-invalid")).toBe("false");
  fireEvent.change(language, { target: { value: "en" } });
  fireEvent.change(profile, { target: { value: "  Disen\u0303e\u0301 cata\u0301logos\n" } });
  fireEvent.click(screen.getByRole("radio", { name: "Confident & direct" }));
  expect(submit.disabled).toBe(true);
  fireEvent.submit(form);
  expect(starts()).toBe(1);
  fireEvent.change(language, { target: { value: "auto" } });
  fireEvent.change(profileLanguage, { target: { value: "es" } });
  fireEvent.click(submit);
  await waitFor(() => expect(language.getAttribute("aria-invalid")).toBe("true"));
  expect(profileLanguage.getAttribute("aria-invalid")).toBe("false");
  fireEvent.change(profileLanguage, { target: { value: "auto" } });
  expect(profileLanguage.getAttribute("aria-invalid")).toBe("true");
  fireEvent.change(language, { target: { value: "en" } });
  expect(submit.disabled).toBe(true);
  fireEvent.submit(form);
  expect(starts()).toBe(2);
  fireEvent.change(profileLanguage, { target: { value: "es" } });
  fireEvent.click(submit);
  await screen.findByText(PROPOSAL_TEXT);
  expect(starts()).toBe(3);
});

it.each([undefined, "unknown_step"])("keeps generic guidance for an old or unknown failure step (%s)", async (stepId) => {
  const { client } = makeClient({
    [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS)],
    [ROUTES.START]: [startResponse()],
    [ROUTES.SESSION]: [sessionResponse({
      status: "failed", result_artifact_id: null,
      input_error: "language_source_unresolved", input_error_step_id: stepId,
    })],
  });
  render(<ProposalAIProduct client={client} />);
  fireEvent.change(await screen.findByLabelText(/^Describe the task/), { target: { value: "Need website" } });
  fireEvent.change(screen.getByLabelText(/^Your experience and strengths/), { target: { value: "Freelancer" } });
  fireEvent.click(screen.getByRole("button", { name: "Generate proposal" }));
  await screen.findByText(/Could not determine the language/);
  expect(screen.getByLabelText("Proposal language").getAttribute("aria-invalid")).toBe("false");
  expect(screen.getByLabelText("Language of experience gaps").getAttribute("aria-invalid")).toBe("false");
  expect((screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement).disabled).toBe(true);
});

it("does not invent a submitted baseline for a failed unowned attachment", async () => {
  const { client, calls } = makeClient({
    [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.QUOTA]: [quotaResponse(IDS), quotaResponse(IDS), quotaResponse(IDS)],
    [ROUTES.SESSION]: Array.from({ length: 2 }, () => sessionResponse({
      scenario_id: IDS.scenarioId, status: "failed", result_artifact_id: null,
      input_error: "language_source_unresolved", input_error_step_id: "detect_gaps",
    })),
  });
  render(<AttachedProposalAIProduct client={client} sessionId="session_1" />);
  await screen.findByText(/Could not determine the language/);
  expect(screen.getByLabelText("Language of experience gaps").getAttribute("aria-invalid")).toBe("false");
  expect(calls.some(call => call.key === ROUTES.START)).toBe(false);
  expect((screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement).disabled).toBe(false);
});

it("invalidates a detect_gaps language verdict when taskText changes to a recovery input and restores on revert", async () => {
  const { client, calls } = makeClient({
    [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.QUOTA]: Array.from({ length: 6 }, () => quotaResponse(IDS, { limit_count: 10, remaining_count: 9 })),
    [ROUTES.START]: [startResponse(), startResponse()],
    [ROUTES.SESSION]: [
      sessionResponse({ status: "failed", result_artifact_id: null, input_error: "language_source_unresolved", input_error_step_id: "detect_gaps" }),
      sessionResponse(),
    ],
    [ROUTES.RESULT]: [resultResponse(IDS, {
      output: {
        text: "Please describe the task.",
        gaps: [{ category: "missing_task_description", description: "Task description is missing.", severity: "high" }],
      },
    })],
  });
  render(<ProposalAIProduct client={client} />);
  const task = await screen.findByLabelText(/^Describe the task/);
  const profile = screen.getByLabelText(/^Your experience and strengths/);
  const profileLanguage = screen.getByLabelText("Language of experience gaps");
  const language = screen.getByLabelText("Proposal language");
  const submit = screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement;
  const starts = () => calls.filter(call => call.key === ROUTES.START).length;

  fireEvent.change(task, { target: { value: "Please build a website for our local business." } });
  fireEvent.change(profile, { target: { value: "website" } });
  fireEvent.click(submit);
  await waitFor(() => expect(profileLanguage.getAttribute("aria-invalid")).toBe("true"));
  expect(submit.disabled).toBe(true);

  // Unrelated fields (proposal language, tone) do not invalidate detect_gaps verdict.
  fireEvent.change(language, { target: { value: "en" } });
  fireEvent.click(screen.getByRole("radio", { name: "Confident & direct" }));
  expect(profileLanguage.getAttribute("aria-invalid")).toBe("true");
  expect(submit.disabled).toBe(true);

  // Editing taskText to a missing-task recovery case clears the stale detect_gaps verdict.
  fireEvent.change(task, { target: { value: "asdf ;;;; 12345 !!!" } });
  expect(profileLanguage.getAttribute("aria-invalid")).toBe("false");
  expect(submit.disabled).toBe(false);

  // Reverting taskText (even with surrounding whitespace) restores the verdict.
  fireEvent.change(task, { target: { value: "  Please build a website for our local business.\n" } });
  expect(profileLanguage.getAttribute("aria-invalid")).toBe("true");
  expect(submit.disabled).toBe(true);

  // Submitting the missing-task recovery input now reaches the backend.
  fireEvent.change(task, { target: { value: "asdf ;;;; 12345 !!!" } });
  fireEvent.click(submit);
  await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_task_description);
  expect(starts()).toBe(2);
});

it("invalidates a compose_persuasive_text verdict when freelancerPositioning or profileLanguage changes and restores on revert", async () => {
  const { client, calls } = makeClient({
    [ROUTES.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS)],
    [ROUTES.GUEST_IDENTITY]: [guestIdentityResponse()],
    [ROUTES.QUOTA]: Array.from({ length: 6 }, () => quotaResponse(IDS, { limit_count: 10, remaining_count: 9 })),
    [ROUTES.START]: [startResponse(), startResponse()],
    [ROUTES.SESSION]: [
      sessionResponse({ status: "failed", result_artifact_id: null, input_error: "language_source_unresolved", input_error_step_id: "compose_persuasive_text" }),
      sessionResponse(),
    ],
    [ROUTES.RESULT]: [resultResponse(IDS, {
      output: {
        text: "Please describe your experience.",
        gaps: [{ category: "missing_profile_information", description: "Profile information is missing.", severity: "high" }],
      },
    })],
  });
  render(<ProposalAIProduct client={client} />);
  const task = await screen.findByLabelText(/^Describe the task/);
  const profile = screen.getByLabelText(/^Your experience and strengths/);
  const profileLanguage = screen.getByLabelText("Language of experience gaps");
  const language = screen.getByLabelText("Proposal language");
  const submit = screen.getByRole("button", { name: "Generate proposal" }) as HTMLButtonElement;
  const starts = () => calls.filter(call => call.key === ROUTES.START).length;

  fireEvent.change(task, { target: { value: "website" } });
  fireEvent.change(profile, { target: { value: "I have extensive experience developing websites for local businesses." } });
  fireEvent.click(submit);
  await waitFor(() => expect(language.getAttribute("aria-invalid")).toBe("true"));
  expect(submit.disabled).toBe(true);

  // Tone is not a language dependency and keeps the verdict active.
  fireEvent.click(screen.getByRole("radio", { name: "Confident & direct" }));
  expect(language.getAttribute("aria-invalid")).toBe("true");
  expect(submit.disabled).toBe(true);

  // Changing profileLanguage invalidates compose_persuasive_text's verdict (recovery dependency); reverting restores it.
  fireEvent.change(profileLanguage, { target: { value: "en" } });
  expect(language.getAttribute("aria-invalid")).toBe("false");
  expect(submit.disabled).toBe(false);
  fireEvent.change(profileLanguage, { target: { value: "auto" } });
  expect(language.getAttribute("aria-invalid")).toBe("true");
  expect(submit.disabled).toBe(true);

  // Editing freelancerPositioning to a missing-profile recovery case clears the stale verdict; reverting restores it.
  fireEvent.change(profile, { target: { value: "asdf ;;;; 12345 !!!" } });
  expect(language.getAttribute("aria-invalid")).toBe("false");
  expect(submit.disabled).toBe(false);
  fireEvent.change(profile, { target: { value: "  I have extensive experience developing websites for local businesses.  " } });
  expect(language.getAttribute("aria-invalid")).toBe("true");
  expect(submit.disabled).toBe(true);

  // Submitting the missing-profile recovery input now reaches the backend.
  fireEvent.change(profile, { target: { value: "asdf ;;;; 12345 !!!" } });
  fireEvent.click(submit);
  await screen.findByText(PROPOSAL_AI_MESSAGES.en.validation.missing_profile_information);
  expect(starts()).toBe(2);
});

