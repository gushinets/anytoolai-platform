// Client Update Writer's own meaning: its three modes (Update, ReplyDraft, PrepaidRequest), their
// field mappings to ANY-413's own input schemas, the shared compose_reply canonical result
// (`text` + optional `call_to_action`, composed per `renderer_contract.yaml`'s
// `append_after_blank_line`), and the mode switcher. The shared runtime behavior every mode rides
// on (polling, retry, quota, copy-activation ordering, event callbacks) is proven once in
// ProductRunPage.test.tsx -- not re-proven per mode here.
import { StrictMode } from "react";
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import { useAttachSession, readAttachSessionId } from "../src/products/runtime/attachSession";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { productDraftKey, readProductDraft, readProductDraftScenario, saveDraftRun, saveProductDraftScenario } from "../src/products/runtime/draftStorage";
import { ProductRunPage } from "../src/products/runtime/ProductRunPage";
import type { ProductDefinition, ProductRunEvent } from "../src/products/runtime/productDefinition";
import {
  ClientUpdateWriterProduct,
  prepaidRequestDefinition,
  replyDraftDefinition,
  updateDefinition,
} from "../src/products/clientUpdateWriter/ClientUpdateWriterProduct";
import {
  errorResponse,
  guestIdentityResponse,
  idempotencyKeyOf,
  makeClient,
  makeClientWithDeferredCalls,
  makeClientWithDeferredRoute,
  quotaResponse,
  resultResponse,
  routesFor,
  runtimeConfigResponse,
  sessionResponse,
  startResponse,
} from "./fixtures/platformResponses";
import { CLIENT_UPDATE_WRITER_MESSAGES } from "../src/products/clientUpdateWriter/messages";
import { blockDraftRemoval, blockDraftWrites, expectNoRunRequests } from "./support/draftRecovery";
import { makeRender } from "./support/renderWithI18n";
import { expectDataProcessingNotice } from "./support/expectDataProcessingNotice";
import { simulateBrowserTranslation } from "@anytoolai/shared-ui/test/support/simulateBrowserTranslation";
import { LOCALES } from "../src/i18n";
import { LOCALE_STORAGE_KEY } from "../src/i18n/localeStorage";

const render = makeRender(CLIENT_UPDATE_WRITER_MESSAGES);

/** `getByText`'s default matcher collapses whitespace (including the composed result's blank-line
 * separator) to a single space -- this matches against each element's raw `textContent` instead,
 * so the `text`/`call_to_action` blank-line composition is actually asserted, not normalized away. */
function byExactText(expected: string) {
  return (_: string, element: Element | null) => element?.textContent === expected;
}

const MODE_IDS = {
  update: { productId: "client_update_writer", scenarioId: "client_update_writer.update_v1" },
  reply_draft: { productId: "client_update_writer", scenarioId: "client_update_writer.reply_draft_v1" },
  prepaid_request: { productId: "client_update_writer", scenarioId: "client_update_writer.prepaid_request_v1" },
} as const;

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

function bootAndHappyPathRoutes(ids: (typeof MODE_IDS)[keyof typeof MODE_IDS], resultOutput: Record<string, unknown>) {
  const routes = routesFor(ids);
  return {
    routes,
    queues: {
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids)],
      [routes.START]: [startResponse()],
      [routes.SESSION]: [sessionResponse()],
      [routes.RESULT]: [resultResponse(ids, { output: resultOutput })],
      [routes.NEXT_ACTION]: [sessionResponse({ status: "completed" })],
    },
  };
}

type ModeScenario = {
  mode: string;
  // Each mode has its own values shape, so the list can only hold them loosely (as MODE_DEFINITIONS does).
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  definition: ProductDefinition<any, { text: string; callToAction?: string }>;
  ids: (typeof MODE_IDS)[keyof typeof MODE_IDS];
  /** Field label -> the value typed first; the first entry is also the field "New task" focuses. */
  fields: Array<[string, string]>;
  edited: [string, string];
  submit: string;
  regenerate: string;
  resultTitle: string;
};

const MODE_SCENARIOS: ModeScenario[] = [
  {
    mode: "update",
    definition: updateDefinition,
    ids: MODE_IDS.update,
    fields: [["Progress notes", "Finished the first milestone."]],
    edited: ["Progress notes", "Finished two milestones."],
    submit: "Write update",
    regenerate: "Rewrite update",
    resultTitle: "Update",
  },
  {
    mode: "reply_draft",
    definition: replyDraftDefinition,
    ids: MODE_IDS.reply_draft,
    fields: [
      ["Client message", "Where is my invoice?"],
      ["Reply goal", "Confirm it is on its way."],
    ],
    edited: ["Reply goal", "Confirm it was sent today."],
    submit: "Write reply",
    regenerate: "Rewrite reply",
    resultTitle: "Reply draft",
  },
  {
    mode: "prepaid_request",
    definition: prepaidRequestDefinition,
    ids: MODE_IDS.prepaid_request,
    fields: [
      ["Billing notes", "Work is ongoing."],
      ["Amount", "500 USD"],
    ],
    edited: ["Amount", "600 USD"],
    submit: "Write request",
    regenerate: "Rewrite request",
    resultTitle: "Prepaid request",
  },
];

it.each([
  { locale: "en", translated: true },
  { locale: "ru", translated: false },
  { locale: "ru", translated: true },
] as const)("keeps writing updates in $locale with translation=$translated (ANY-840)", async ({ locale, translated }) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  const labels = locale === "ru"
    ? { notes: "Заметки о ходе работы", submit: "Написать обновление", regenerate: "Переписать обновление", result: "Обновление" }
    : { notes: "Progress notes", submit: "Write update", regenerate: "Rewrite update", result: "Update" };
  const errorSpy = vi.spyOn(console, "error");
  try {
    const scenario = MODE_SCENARIOS[0]!;
    const { routes, queues } = bootAndHappyPathRoutes(scenario.ids, { text: "First update." });
    const { client, calls } = makeClient({
      ...queues,
      [routes.QUOTA]: Array.from({ length: 5 }, () => quotaResponse(scenario.ids)),
      [routes.START]: [startResponse(), startResponse()],
      [routes.SESSION]: [sessionResponse(), sessionResponse()],
      [routes.RESULT]: [
        resultResponse(scenario.ids, { output: { text: "First update." } }),
        resultResponse(scenario.ids, { output: { text: "Second update." } }),
      ],
    });
    render(<ClientUpdateWriterProduct client={client} />);
    fireEvent.change(await screen.findByLabelText(labels.notes), { target: { value: "Finished the first milestone." } });
    const button = screen.getByRole("button", { name: labels.submit });
    if (translated) simulateBrowserTranslation(button);
    fireEvent.click(button);
    await screen.findByText("First update.");
    expect(screen.getByRole("heading", { name: labels.result, level: 2 })).toBeTruthy();
    expect(screen.getByRole("button", { name: labels.regenerate })).toBe(button);

    if (translated) simulateBrowserTranslation(button);
    fireEvent.click(button);
    await screen.findByText("Second update.");
    expect(screen.getByRole("button", { name: labels.regenerate })).toBe(button);
    expect(calls.filter((call) => call.key === routes.START)).toHaveLength(2);
    expect(errorSpy).not.toHaveBeenCalled();
  } finally {
    errorSpy.mockRestore();
  }
});

describe.each(MODE_SCENARIOS)("Client Update Writer $mode mode: one-screen workspace", (scenario) => {
  it("shows the shared processing notice and policy inside the selected mode form", async () => {
    vi.stubEnv("NEXT_PUBLIC_ANYTOOLAI_PRIVACY_POLICY_URL", "https://example.com/privacy");
    saveProductDraftScenario("client_update_writer", scenario.ids.scenarioId);
    const { queues } = bootAndHappyPathRoutes(scenario.ids, { text: "Draft." });
    const { client } = makeClient(queues);
    render(<ClientUpdateWriterProduct client={client} />);
    const form = await screen.findByRole("form");
    expect(within(form).getByRole("button", { name: scenario.submit })).toBeTruthy();
    expectDataProcessingNotice(form, "https://example.com/privacy");
  });

  it("keeps unmetered regeneration available without quota reads", async () => {
    const { queues, routes } = bootAndHappyPathRoutes(scenario.ids, { text: "First draft." });
    const routed = makeClient({
      ...queues,
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(scenario.ids, { quota_summary: null })],
      [routes.START]: [startResponse(), startResponse()],
      [routes.SESSION]: [sessionResponse(), sessionResponse()],
      [routes.RESULT]: [resultResponse(scenario.ids, { output: { text: "First draft." } }), resultResponse(scenario.ids, { output: { text: "Second draft." } })],
    });
    render(<ProductRunPage definition={scenario.definition} client={routed.client} />);
    await screen.findByRole("form");
    for (const [label, value] of scenario.fields) fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("First draft.");
    const regenerate = screen.getByRole("button", { name: scenario.regenerate }) as HTMLButtonElement;
    expect(regenerate.disabled).toBe(false);
    fireEvent.click(regenerate);
    await screen.findByText("Second draft.");
    expect(routed.calls.filter((call) => call.key === routes.START)).toHaveLength(2);
    expect(routed.calls.some((call) => call.key === routes.QUOTA)).toBe(false);
    expect(screen.queryByText("Checking remaining runs…")).toBeNull();
  });

  it("defaults to neutral and offers three exclusive tone radios", async () => {
    const { queues } = bootAndHappyPathRoutes(scenario.ids, { text: "Draft." });
    const { client } = makeClient(queues);
    render(<ProductRunPage definition={scenario.definition} client={client} />);
    const group = await screen.findByRole("radiogroup", { name: "Tone" });
    const radios = within(group).getAllByRole("radio") as HTMLInputElement[];
    expect(radios.map((radio) => radio.value)).toEqual(["neutral", "warm", "firm"]);
    expect(radios.filter((radio) => radio.checked).map((radio) => radio.value)).toEqual(["neutral"]);
    for (const name of ["warm", "firm", "neutral"]) {
      fireEvent.click(within(group).getByRole("radio", { name }));
      expect(radios.filter((radio) => radio.checked).map((radio) => radio.value)).toEqual([name]);
    }
    expect(screen.queryByText("Tone: required.")).toBeNull();
    expect(radios.every((radio) => radio.getAttribute("aria-invalid") === "false")).toBe(true);
    expect(radios.every((radio) => !radio.hasAttribute("aria-describedby"))).toBe(true);
  });

  it("keeps the inputs beside the result through edit, regeneration, copy and a new task", async () => {
    const routes = routesFor(scenario.ids);
    const routed = makeClientWithDeferredCalls(
      {
        [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(scenario.ids)],
        [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
        [routes.QUOTA]: [quotaResponse(scenario.ids)],
        [routes.START]: [startResponse(), startResponse()],
        [routes.SESSION]: [sessionResponse(), sessionResponse()],
        [routes.NEXT_ACTION]: [sessionResponse({ status: "completed" })],
      },
      { [routes.RESULT]: 2 },
    );
    render(<ProductRunPage definition={scenario.definition} client={routed.client} />);
    await waitFor(() => expect(screen.getByLabelText(scenario.fields[0]![0])).toBeTruthy());
    const first = screen.getByLabelText(scenario.fields[0]![0]) as HTMLTextAreaElement;
    for (const [label, value] of scenario.fields) {
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    }
    fireEvent.click(screen.getByRole("radio", { name: "warm" }));
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await waitFor(() => expect(routed.calls.filter((call) => call.key === routes.RESULT)).toHaveLength(1));
    for (const name of ["neutral", "warm", "firm"]) {
      expect((screen.getByRole("radio", { name }) as HTMLInputElement).disabled).toBe(true);
    }
    routed.resolveCall(routes.RESULT, 0, resultResponse(scenario.ids, { output: { text: "First draft." } }));

    // Generation: the result appears in its own card while every input keeps its value.
    await screen.findByText("First draft.");
    for (const name of ["neutral", "warm", "firm"]) {
      expect((screen.getByRole("radio", { name }) as HTMLInputElement).disabled).toBe(false);
    }
    const resultCard = screen.getByRole("heading", { name: scenario.resultTitle, level: 2 }).closest("section")!;
    expect(within(resultCard).getByText("First draft.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Your details", level: 2 })).toBeTruthy();
    for (const [label, value] of scenario.fields) {
      expect((screen.getByLabelText(label) as HTMLTextAreaElement).value).toBe(value);
    }
    expect((screen.getByRole("radio", { name: "warm" }) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText("Created from previous details")).toBeNull();

    // Edit: the old result stays and is marked as made from earlier details.
    fireEvent.change(screen.getByLabelText(scenario.edited[0]), { target: { value: scenario.edited[1] } });
    expect(within(resultCard).getByText("Created from previous details")).toBeTruthy();
    expect(within(resultCard).getByText("First draft.")).toBeTruthy();

    // Repeat: this mode's own action label, the previous text stays until the new one arrives.
    fireEvent.click(screen.getByRole("button", { name: scenario.regenerate }));
    await waitFor(() => expect(routed.calls.filter((call) => call.key === routes.RESULT)).toHaveLength(2));
    const starts = routed.calls.filter((call) => call.key === routes.START);
    expect(idempotencyKeyOf(starts[0]!)).not.toBe(idempotencyKeyOf(starts[1]!));
    expect(within(resultCard).getByText("First draft.")).toBeTruthy();
    routed.resolveCall(routes.RESULT, 1, resultResponse(scenario.ids, { output: { text: "Second draft." } }));
    await screen.findByText("Second draft.");
    expect(screen.queryByText("First draft.")).toBeNull();
    expect(screen.queryByText("Created from previous details")).toBeNull();

    // Copy: one group with "New task".
    const copy = screen.getByRole("button", { name: "Copy" });
    const newTask = screen.getByRole("button", { name: "New task" });
    expect(copy.parentElement).toBe(newTask.parentElement);
    fireEvent.click(copy);
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("Second draft.");

    // New task: form and result cleared, focus back on the first field.
    fireEvent.click(newTask);
    for (const [label] of scenario.fields) {
      expect((screen.getByLabelText(label) as HTMLTextAreaElement).value).toBe("");
    }
    expect((screen.getByRole("radio", { name: "neutral" }) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText("Second draft.")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(first));
    expect(screen.getByRole("button", { name: scenario.submit })).toBeTruthy();
  });
});

describe("Client Update Writer product definitions", () => {
  it("is registered under the client_update_writer product id, one scenario per mode", () => {
    expect(updateDefinition.productId).toBe("client_update_writer");
    expect(updateDefinition.scenarioId).toBe("client_update_writer.update_v1");
    expect(replyDraftDefinition.productId).toBe("client_update_writer");
    expect(replyDraftDefinition.scenarioId).toBe("client_update_writer.reply_draft_v1");
    expect(prepaidRequestDefinition.productId).toBe("client_update_writer");
    expect(prepaidRequestDefinition.scenarioId).toBe("client_update_writer.prepaid_request_v1");
  });

  it("treats a result with call_to_action as usable, appended after a blank line when copied/rendered", () => {
    expect(updateDefinition.extractResult({ text: "Thanks." })).toEqual({ text: "Thanks.", callToAction: undefined });
    expect(updateDefinition.extractResult({ text: "Thanks.", call_to_action: "Reply by Friday." })).toEqual({
      text: "Thanks.",
      callToAction: "Reply by Friday.",
    });
  });

  it("treats a result without a string `text` field as unusable rather than rendering something else", () => {
    expect(updateDefinition.extractResult({ call_to_action: "Reply by Friday." })).toBeNull();
    expect(updateDefinition.extractResult({ text: 42 })).toBeNull();
  });

  it("associates each validation error with its invalid control via aria-describedby", async () => {
    const { queues } = bootAndHappyPathRoutes(MODE_IDS.update, { text: "x" });
    const { client } = makeClient(queues);

    // An explicit empty tone still requires accessible validation, even with a neutral default.
    render(<ProductRunPage definition={{ ...updateDefinition, emptyValues: { progressNotes: "", tone: "" } }} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    expect(screen.getByLabelText("Progress notes").getAttribute("aria-describedby")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await screen.findByText("Progress notes: required.");

    for (const [label, message] of [
      ["Progress notes", "Progress notes: required."],
      ["neutral", "Tone: required."],
    ] as const) {
      const describedBy = screen.getByLabelText(label).getAttribute("aria-describedby");
      expect(describedBy, label).toBeTruthy();
      expect(document.getElementById(describedBy as string)?.textContent, label).toBe(message);
    }
  });

  it("trims pasted outer whitespace instead of rejecting it, and sends the trimmed values", async () => {
    const ids = MODE_IDS.update;
    const { routes, queues } = bootAndHappyPathRoutes(ids, { text: "Done.", call_to_action: "Reply." });
    const { client, calls } = makeClient(queues);

    render(<ProductRunPage definition={updateDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "  Redesign is done.\n\n" } });
    fireEvent.click(screen.getByRole("radio", { name: "warm" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));

    await waitFor(() => expect(calls.some((call) => call.key === routes.START)).toBe(true));
    const startCall = calls.find((call) => call.key === routes.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      input: { progress_notes: "Redesign is done.", tone: "warm", output_layout: "single_text" },
    });
  });

  it("Update mode validates progress_notes/tone and maps them to update_input_v1", async () => {
    const ids = MODE_IDS.update;
    const { routes, queues } = bootAndHappyPathRoutes(ids, {
      text: "Quick update: the homepage redesign is done and ready for review by Friday. Checkout flow work is in progress, no blockers so far.",
      call_to_action: "Let me know if you'd like any changes to the homepage.",
    });
    const { client, calls } = makeClient(queues);

    render(<ProductRunPage definition={updateDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    expect(await screen.findByText("Progress notes: required.")).toBeTruthy();
    expect(screen.queryByText("Tone: required.")).toBeNull();
    expect(calls.some((call) => call.key === routes.START)).toBe(false);

    fireEvent.change(screen.getByLabelText("Progress notes"), {
      target: { value: "Homepage redesign is done and ready for review by Friday." },
    });
    fireEvent.click(screen.getByRole("radio", { name: "warm" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));

    await waitFor(() =>
      expect(
        screen.getByText(
          byExactText(
            "Quick update: the homepage redesign is done and ready for review by Friday. Checkout flow work is in progress, no blockers so far.\n\nLet me know if you'd like any changes to the homepage.",
          ),
        ),
      ).toBeTruthy(),
    );
    const startCall = calls.find((call) => call.key === routes.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      input: {
        progress_notes: "Homepage redesign is done and ready for review by Friday.",
        tone: "warm",
        output_layout: "single_text",
      },
    });
  });

  it("Update mode's weak-input path still renders a safe, copy-ready result (text alone, no call_to_action)", async () => {
    const ids = MODE_IDS.update;
    const { queues } = bootAndHappyPathRoutes(ids, { text: "Quick update: work is still underway." });
    const { client } = makeClient(queues);

    render(<ProductRunPage definition={updateDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Still working on it." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));

    await waitFor(() => expect(screen.getByText("Quick update: work is still underway.")).toBeTruthy());
    expect(screen.queryByRole("alert")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
  });

  it("Reply Draft mode validates client_message/reply_goal/tone and maps them to reply_draft_input_v1", async () => {
    const ids = MODE_IDS.reply_draft;
    const { routes, queues } = bootAndHappyPathRoutes(ids, {
      text: "Thanks for the question about the timeline. The revised delivery date is next Wednesday, which covers both the copy edits and the final review pass.",
    });
    const { client, calls } = makeClient(queues);

    render(<ProductRunPage definition={replyDraftDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Client message")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Client message"), { target: { value: "When will this ship?" } });
    fireEvent.change(screen.getByLabelText("Reply goal"), { target: { value: "Give a concrete date." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write reply" }));

    await waitFor(() =>
      expect(
        screen.getByText(
          "Thanks for the question about the timeline. The revised delivery date is next Wednesday, which covers both the copy edits and the final review pass.",
        ),
      ).toBeTruthy(),
    );
    const startCall = calls.find((call) => call.key === routes.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      input: {
        client_message: "When will this ship?",
        reply_goal: "Give a concrete date.",
        tone: "neutral",
        output_layout: "single_text",
      },
    });

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    // `routes.NEXT_ACTION` (`POST /v1/scenario-sessions/session_1/next-actions/copy_result`) is
    // itself derived from the actual URL/method of whichever call matched it (see
    // makeRoutedFetchClient's `routeKey()`) -- this `calls.some(...)` match is already the real
    // assertion that the code called that exact endpoint. Code review finding: a second, now
    // removed line here compared `routes.NEXT_ACTION` against itself, asserting nothing new.
    await waitFor(() => expect(calls.some((call) => call.key === routes.NEXT_ACTION)).toBe(true));
  });

  it("Prepaid Request mode validates billing_context/tone (due_date optional) and maps them to prepaid_request_input_v1", async () => {
    const ids = MODE_IDS.prepaid_request;
    const { routes, queues } = bootAndHappyPathRoutes(ids, {
      text: "The design phase you approved wraps up this week, with phase 2 (development) starting next. Could you send the $500 prepayment for phase 2 by Friday?",
      call_to_action: "Please send the $500 prepayment and reply once it's on its way.",
    });
    const { client, calls } = makeClient(queues);

    render(<ProductRunPage definition={prepaidRequestDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Billing notes")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Billing notes"), {
      target: { value: "The approved design phase wraps up this week; phase 2 starts next." },
    });
    fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "$500" } });
    fireEvent.change(screen.getByLabelText("Due date (optional)"), { target: { value: "Friday" } });
    fireEvent.click(screen.getByRole("radio", { name: "firm" }));
    fireEvent.click(screen.getByRole("button", { name: "Write request" }));

    await waitFor(() =>
      expect(
        screen.getByText(
          byExactText(
            "The design phase you approved wraps up this week, with phase 2 (development) starting next. Could you send the $500 prepayment for phase 2 by Friday?\n\nPlease send the $500 prepayment and reply once it's on its way.",
          ),
        ),
      ).toBeTruthy(),
    );
    const startCall = calls.find((call) => call.key === routes.START);
    expect(JSON.parse(startCall?.init.body as string)).toMatchObject({
      input: {
        billing_context: {
          notes: "The approved design phase wraps up this week; phase 2 starts next.",
          amount: "$500",
          due_date: "Friday",
        },
        tone: "firm",
      },
    });
  });

  it("Prepaid Request mode omits due_date from the input payload when left blank", async () => {
    const ids = MODE_IDS.prepaid_request;
    const { routes, queues } = bootAndHappyPathRoutes(ids, { text: "Ok." });
    const { client, calls } = makeClient(queues);

    render(<ProductRunPage definition={prepaidRequestDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Billing notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Billing notes"), { target: { value: "Work is ongoing." } });
    fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "the agreed amount" } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write request" }));

    await waitFor(() => expect(screen.getByText("Ok.")).toBeTruthy());
    const startCall = calls.find((call) => call.key === routes.START);
    const body = JSON.parse(startCall?.init.body as string) as { input: { billing_context: unknown } };
    expect(body.input.billing_context).toEqual({ notes: "Work is ongoing.", amount: "the agreed amount" });
  });

  it("Prepaid Request mode blocks submit when amount or due date is over the 40-character schema cap", async () => {
    const ids = MODE_IDS.prepaid_request;
    const { routes, queues } = bootAndHappyPathRoutes(ids, { text: "Ok." });
    const { client, calls } = makeClient(queues);

    render(<ProductRunPage definition={prepaidRequestDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Billing notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Billing notes"), { target: { value: "Phase 2" } });
    fireEvent.change(screen.getByLabelText("Amount"), { target: { value: `USD ${"1".repeat(37)}` } });
    fireEvent.change(screen.getByLabelText("Due date (optional)"), { target: { value: "d".repeat(41) } });
    fireEvent.click(screen.getByRole("radio", { name: "firm" }));
    fireEvent.click(screen.getByRole("button", { name: "Write request" }));

    await waitFor(() => expect(screen.getAllByRole("alert").length).toBeGreaterThan(0));
    expect(calls.some((call) => call.key === routes.START)).toBe(false);
  });

  it("enters a quota-exhausted state from the advisory quota check: notice in the result card, submit disabled, no scenario started", async () => {
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, calls } = makeClient({
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids, { used_count: 3, remaining_count: 0, exhausted: true })],
    });

    render(<ProductRunPage definition={updateDefinition} client={client} />);

    await waitFor(() => expect(screen.getByText("You've used all your Client Update Writer runs for now.")).toBeTruthy());
    expect(screen.getByLabelText("Progress notes")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Write update" }) as HTMLButtonElement).disabled).toBe(true);
    expect(calls.some((call) => call.key === routes.START)).toBe(false);
  });

  it("lands on the safe terminal-error state when the scenario session itself fails", async () => {
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client } = makeClient({
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids)],
      [routes.START]: [startResponse()],
      [routes.SESSION]: [sessionResponse({ status: "failed" })],
    });

    render(<ProductRunPage definition={updateDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Still working on it." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));

    await waitFor(() =>
      expect(
        screen.getByText("Something went wrong writing your update. Please try again."),
      ).toBeTruthy(),
    );
  });

  it("also rejects an authoritative-start 429 even when the advisory quota check missed it", async () => {
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client } = makeClient({
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids)],
      [routes.START]: [errorResponse(429, "quota_exhausted")],
    });

    render(<ProductRunPage definition={updateDefinition} client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Still working on it." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));

    await waitFor(() => expect(screen.getByText("You've used all your Client Update Writer runs for now.")).toBeTruthy());
  });

  it("reports scenario_completed/copy_activated events with the started session's own id", async () => {
    const ids = MODE_IDS.update;
    const { queues } = bootAndHappyPathRoutes(ids, { text: "Quick update: work is still underway." });
    const { client } = makeClient(queues);
    const events: ProductRunEvent[] = [];

    render(<ProductRunPage definition={updateDefinition} client={client} onEvent={(event) => events.push(event)} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Still working on it." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() => expect(screen.getByText("Quick update: work is still underway.")).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());

    expect(events).toEqual([
      { type: "product_viewed", guestId: "guest_1" },
      { type: "form_started", guestId: "guest_1" },
      { type: "form_submitted", guestId: "guest_1" },
      { type: "scenario_completed", scenarioSessionId: "session_1", guestId: "guest_1", resultViewed: true },
      { type: "copy_activated", scenarioSessionId: "session_1", guestId: "guest_1" },
    ]);
  });
});

// The real backend's runtime-config endpoint is product-scoped, not scenario-scoped -- it lists
// all three modes' scenarios in one response (proven at the bundle level by
// apps/platform-api/tests/test_client_update_writer_bundle.py). Building that full response
// (rather than runtimeConfigResponse()'s single-scenario default) matters for any mode-switcher
// test, since ProductRunPage caches it per (client, productId): a mode switch reuses this same
// response rather than fetching a fresh, mode-specific one.
function fullRuntimeConfigResponse(ids: (typeof MODE_IDS)[keyof typeof MODE_IDS]) {
  return runtimeConfigResponse({ ...ids, scenarioIds: Object.values(MODE_IDS).map(mode => mode.scenarioId) });
}

describe("ClientUpdateWriterProduct (mode switcher)", () => {
  it("defaults to Update mode and switches its own form fields when another mode is selected", async () => {
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, calls } = makeClient({
      // RUNTIME_CONFIG is keyed by product id only, shared across all three modes. `key={modeId}`
      // still remounts ProductRunPage on switch (each mode's form values have an incompatible
      // shape), but ProductRunPage caches runtime config per (client, productId) -- code review
      // finding: it used to re-fetch identical runtime config on every mode switch -- so only one
      // RUNTIME_CONFIG response is needed. Identity and quota are deliberately NOT cached this way
      // (identity caches itself via guestStorage; an earlier attempt at caching quota the same way
      // went stale after a run actually consumed it -- code review finding), so those still queue
      // one response per mount.
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids), quotaResponse(MODE_IDS.reply_draft)],
    });

    render(<ClientUpdateWriterProduct client={client} />);

    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    expect((screen.getByRole("radio", { name: "Update" }) as HTMLInputElement).checked).toBe(true);

    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));

    await waitFor(() => expect(screen.getByLabelText("Client message")).toBeTruthy());
    expect(screen.queryByLabelText("Progress notes")).toBeNull();
    expect(calls.filter((call) => call.key === routes.RUNTIME_CONFIG)).toHaveLength(1);
  });

  it("reflects quota actually consumed by a run when switching modes, instead of a stale cached value", async () => {
    // Code review finding: an earlier attempt at caching quota across a mode switch never
    // invalidated after a run actually consumed it -- a guest who ran Update and then switched to
    // Reply Draft would still see the pre-run "3 of 3" forever. Quota is fetched fresh on every
    // mount here, so the second mount's own response (simulating what a backend with a quota
    // policy would report) must be what's shown. The mocked numbers are illustrative: this product
    // has no quota policy of its own today.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    // QUOTA/GUEST_IDENTITY are keyed by product id only (both modes share the same
    // client_update_writer product id), so each is one FIFO queue covering both mounts, not two
    // separate per-mode keys.
    const { client } = makeClient({
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [routes.QUOTA]: [
        quotaResponse(ids, { remaining_count: 3, used_count: 0 }),
        // Refetched once the run is accepted, so the banner already moves on the first mount.
        quotaResponse(ids, { remaining_count: 2, used_count: 1 }),
        quotaResponse(ids, { remaining_count: 2, used_count: 1 }),
        quotaResponse(MODE_IDS.reply_draft, { remaining_count: 1, used_count: 2 }),
      ],
      [routes.START]: [startResponse()],
      [routes.SESSION]: [sessionResponse()],
      [routes.RESULT]: [resultResponse(ids)],
    });

    render(<ClientUpdateWriterProduct client={client} />);
    await waitFor(() => expect(screen.getByText("3 of 3 Client Update Writer runs remaining.")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Still working on it." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copy" })).toBeTruthy());

    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await waitFor(() => expect(screen.getByText("1 of 3 Client Update Writer runs remaining.")).toBeTruthy());
  });

  it("opens an untouched mode with its own empty inputs and result workspace", async () => {
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client } = makeClient({
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids), quotaResponse(ids), quotaResponse(ids)],
      [routes.START]: [startResponse()],
      [routes.SESSION]: [sessionResponse()],
      [routes.RESULT]: [resultResponse(ids, { output: { text: "An update for the client." } })],
    });

    render(<ClientUpdateWriterProduct client={client} />);
    fireEvent.change(await screen.findByLabelText("Progress notes"), { target: { value: "Still working on it." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await screen.findByText("An update for the client.");

    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));

    expect((await screen.findByLabelText("Client message") as HTMLTextAreaElement).value).toBe("");
    expect(screen.queryByText("An update for the client.")).toBeNull();
    expect(screen.queryByText("Created from previous details")).toBeNull();
    expect(screen.getByRole("heading", { name: "Reply draft", level: 2 })).toBeTruthy();
    expect(screen.getByText("Your reply will appear here after you write it.")).toBeTruthy();
  });

  it("disables mode switching while a run is submitting or in progress, instead of abandoning it", async () => {
    // Code review finding [P1]: key={modeId} unmounts the active ProductRunPage the instant
    // another mode is picked -- its cleanup aborts the poll/result fetch, but the backend keeps
    // running an already-accepted scenario. A user could switch mode while "Writing…" and
    // permanently lose that run's result.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, resolveDeferred } = makeClientWithDeferredRoute(
      {
        // RUNTIME_CONFIG is cached per (client, productId) and must list all three modes'
        // scenarios (see fullRuntimeConfigResponse's own comment) -- only one is ever fetched.
        // GUEST_IDENTITY/QUOTA aren't cached, so the later switch to Reply Draft needs its own.
        [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
        [routes.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
        [routes.QUOTA]: [quotaResponse(ids), quotaResponse(MODE_IDS.reply_draft)],
        [routes.START]: [startResponse()],
        [routes.RESULT]: [resultResponse(ids, { output: { text: "Still going." } })],
      },
      routes.SESSION,
    );

    render(<ClientUpdateWriterProduct client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Working on it still." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toMatch(/writing your update/i));

    // The run is still in flight (SESSION deferred) -- every mode radio, including the
    // already-checked Update one, must be disabled so the active run can't be abandoned.
    for (const label of ["Update", "Reply Draft", "Prepaid Request"]) {
      expect((screen.getByRole("radio", { name: label }) as HTMLInputElement).disabled).toBe(true);
    }

    // A click on a disabled radio is a no-op in the DOM -- this proves the guard actually prevents
    // the switch, not just that the input looks disabled.
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    expect(screen.queryByLabelText("Client message")).toBeNull();
    expect(screen.getByLabelText("Progress notes")).toBeTruthy();

    resolveDeferred(sessionResponse());
    await waitFor(() => expect(screen.getByText("Still going.")).toBeTruthy());

    // The run settled -- mode switching is available again, and does switch mode now. Asserted
    // synchronously (no waitFor) right after the result text appears -- code review finding: an
    // earlier version notified the parent's busy state from a plain useEffect, which could still
    // be stale at this exact instant (result rendered, guard not yet lifted), silently dropping a
    // click landing in that window; onLockedChange now fires from a (isomorphic) layout effect, so
    // the whole child-settles -> parent-unblocks cascade is flushed before this line runs.
    expect((screen.getByRole("radio", { name: "Update" }) as HTMLInputElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await waitFor(() => expect(screen.getByLabelText("Client message")).toBeTruthy());
  });

  it("keeps mode switching blocked through an ambiguous poll failure, and Try again continues the same logical run", async () => {
    // Code review finding [P1]: an accepted start whose poll then fails (timeout/connection loss)
    // lands on retryable-error, not running/submitting -- busy used to go back to false there,
    // so a mode switch could still remount and abandon a session the backend might still be
    // running, destroying pendingStart/the Idempotency-Key reattachment path. busy now also covers
    // any retryable-error reached with a live pendingStart, this ambiguous-poll case included.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, calls } = makeClient({
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids)],
      // The start succeeds once; Try again follows its known session instead of starting again.
      [routes.START]: [startResponse()],
      // First poll GET fails outright (connection loss); the retry's poll GET then succeeds.
      [routes.SESSION]: [errorResponse(500, "internal_error"), sessionResponse()],
      [routes.RESULT]: [resultResponse(ids, { output: { text: "Reattached." } })],
    });

    render(<ClientUpdateWriterProduct client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Working on it still." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() =>
      expect(screen.getByText("Lost connection while waiting for your result. Please try again.")).toBeTruthy(),
    );

    // The accepted start's own session may still be running server-side -- mode switching stays
    // blocked, and the form itself (not just the "Try again" control) is gated too.
    for (const label of ["Update", "Reply Draft", "Prepaid Request"]) {
      expect((screen.getByRole("radio", { name: label }) as HTMLInputElement).disabled).toBe(true);
    }
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    expect(screen.queryByLabelText("Client message")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByText("Reattached.")).toBeTruthy());

    // Reattached to the same logical run by polling the session the start created, not by
    // sending the start again.
    expect(calls.filter((call) => call.key === routes.START)).toHaveLength(1);
    expect(calls.filter((call) => call.key === routes.SESSION)).toHaveLength(2);
    expect((screen.getByRole("radio", { name: "Update" }) as HTMLInputElement).disabled).toBe(false);
  });

  it("keeps mode switching blocked through an ambiguous /start failure itself, and Try again reuses the same Idempotency-Key", async () => {
    // Code review finding [P1]: the previous fix only covered the *poll* going ambiguous after an
    // already-accepted start. The start request itself can be just as ambiguous -- a network
    // failure/timeout/5xx on POST /start doesn't tell the client whether the backend already
    // created the session/job before the response was lost. runStart() lands on
    // retryable-error here too, without ever learning a scenarioSessionId, but pendingStart (with
    // its Idempotency-Key) is deliberately kept alive for exactly this case -- so `busy` must gate
    // on pendingStart itself, not on whether a session id happens to be known yet.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, calls } = makeClient({
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids)],
      // First START attempt is itself ambiguous (a lost/failed response, not a clean rejection);
      // the retry with the same Idempotency-Key is what the real backend would collapse onto
      // whatever it actually did with the first one.
      [routes.START]: [errorResponse(500, "internal_error"), errorResponse(500, "internal_error"), startResponse()],
      [routes.SESSION]: [sessionResponse()],
      [routes.RESULT]: [resultResponse(ids, { output: { text: "Reattached from start." } })],
    });

    render(<ClientUpdateWriterProduct client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Working on it still." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() =>
      expect(screen.getByText("Could not start Client Update Writer. Please try again.")).toBeTruthy(),
    );

    // The backend may have already accepted this start -- mode switching stays blocked even though
    // no scenarioSessionId was ever learned client-side.
    for (const label of ["Update", "Reply Draft", "Prepaid Request"]) {
      expect((screen.getByRole("radio", { name: label }) as HTMLInputElement).disabled).toBe(true);
    }
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    expect(screen.queryByLabelText("Client message")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByText("Reattached from start.")).toBeTruthy());

    const startCalls = calls.filter((call) => call.key === routes.START);
    // Two attempts from the automatic retry, then the user's "Try again": one key throughout.
    expect(startCalls).toHaveLength(3);
    expect(idempotencyKeyOf(startCalls[0]!)).toBeTruthy();
    expect(new Set(startCalls.map((call) => idempotencyKeyOf(call))).size).toBe(1);
    expect((screen.getByRole("radio", { name: "Update" }) as HTMLInputElement).disabled).toBe(false);
  });

  it("keeps mode switching blocked through a result-fetch-error, and Try again reveals the already-completed result", async () => {
    // Code review finding [P1]: result-fetch-error means the scenario session already completed
    // -- only the follow-up GET for the result failed. `busy` used to cover only
    // submitting/running/an ambiguous retryable-error, so a mode switch here could still remount
    // ProductRunPage and destroy the only handle (resultArtifactId) on an already-completed
    // result, permanently losing it.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client } = makeClient({
      [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids)],
      [routes.START]: [startResponse()],
      [routes.SESSION]: [sessionResponse()],
      [routes.RESULT]: [errorResponse(500, "internal_error"), resultResponse(ids, { output: { text: "Recovered." } })],
    });

    render(<ClientUpdateWriterProduct client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Working on it still." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() =>
      expect(screen.getByText("Your result is ready, but we couldn't load it. Please try again.")).toBeTruthy(),
    );

    for (const label of ["Update", "Reply Draft", "Prepaid Request"]) {
      expect((screen.getByRole("radio", { name: label }) as HTMLInputElement).disabled).toBe(true);
    }
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    expect(screen.queryByLabelText("Client message")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.getByText("Recovered.")).toBeTruthy());
    expect((screen.getByRole("radio", { name: "Update" }) as HTMLInputElement).disabled).toBe(false);
  });

  it("unblocks mode switching right away on a deterministic /start rejection, unlike an ambiguous one", async () => {
    // Code review finding [P1]: `pendingStart !== null` over-blocked the UI on every non-quota,
    // non-guest-identity /start failure, including definite 4xx rejections (scenario_not_found,
    // idempotency_key_conflict, scenario_input_invalid, ...) that the backend validated and
    // rejected before ever creating a session -- there is nothing ambiguous left to protect there.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client } = makeClient({
      // RUNTIME_CONFIG is cached per (client, productId) and must list all three modes' scenarios
      // (see fullRuntimeConfigResponse's own comment) -- the switch below mounts Reply Draft too.
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids), quotaResponse(MODE_IDS.reply_draft)],
      [routes.START]: [errorResponse(422, "scenario_input_invalid")],
    });

    render(<ClientUpdateWriterProduct client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Working on it still." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() =>
      expect(screen.getByText("Could not start Client Update Writer. Please try again.")).toBeTruthy(),
    );

    for (const label of ["Update", "Reply Draft", "Prepaid Request"]) {
      expect((screen.getByRole("radio", { name: label }) as HTMLInputElement).disabled).toBe(false);
    }
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await waitFor(() => expect(screen.getByLabelText("Client message")).toBeTruthy());
  });

  it("still records copy_result when the mode is switched right after clicking Copy", async () => {
    // Code review finding [P2]: `busy` is false once a result is showing, so the mode radios are
    // enabled during a copy, and switching remounts (unmounts) ProductRunPage. Its copy_result
    // activation used to share the page's abort signal, so a switch while the clipboard write was
    // still pending cancelled it -- the text reached the clipboard but the journey's required
    // `copy_result` was silently lost. `init.signal` is the client's per-request signal.
    let resolveClipboard!: () => void;
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn(() => new Promise<void>((resolve) => (resolveClipboard = resolve))) },
    });
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, calls } = makeClient({
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse()],
      [routes.QUOTA]: [quotaResponse(ids), quotaResponse(MODE_IDS.reply_draft)],
      [routes.START]: [startResponse()],
      [routes.SESSION]: [sessionResponse()],
      [routes.RESULT]: [resultResponse(ids)],
      [routes.NEXT_ACTION]: [sessionResponse({ status: "completed" })],
    });

    render(<ClientUpdateWriterProduct client={client} />);
    await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Still working on it." } });
    fireEvent.click(screen.getByRole("radio", { name: "neutral" }));
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copy" })).toBeTruthy());

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await waitFor(() => expect(screen.getByLabelText("Client message")).toBeTruthy());
    resolveClipboard();
    await waitFor(() => expect(calls.some((call) => call.key === routes.NEXT_ACTION)).toBe(true));

    expect(calls.find((call) => call.key === routes.NEXT_ACTION)!.init.signal?.aborted).toBe(false);
  });

  it("keeps one guest identity across a mode switch when localStorage is unavailable", async () => {
    // Code review finding [P2]: `key={modeId}` remounts ProductRunPage on every switch, and with no
    // localStorage each mount used to get its own fresh, empty in-memory guest storage -- so one
    // visit minted a new guest per mode and events (product_viewed/form_started on the first guest,
    // form_submitted/scenario_completed on the next) could no longer be joined. Two *different*
    // guests are queued here (unlike the other mode-switch tests, whose two identical responses
    // would hide the problem), and exactly one identity call must be made.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, calls } = makeClient({
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse("guest_A"), guestIdentityResponse("guest_B")],
      [routes.QUOTA]: [quotaResponse(ids), quotaResponse(MODE_IDS.reply_draft)],
    });
    const storageSpy = vi.spyOn(window, "localStorage", "get").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    try {
      render(<ClientUpdateWriterProduct client={client} />);
      await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

      fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
      await waitFor(() => expect(screen.getByLabelText("Client message")).toBeTruthy());
      fireEvent.click(screen.getByRole("radio", { name: "Prepaid Request" }));
      await waitFor(() => expect(screen.getByLabelText("Billing notes")).toBeTruthy());

      expect(calls.filter((call) => call.key === routes.GUEST_IDENTITY)).toHaveLength(1);
    } finally {
      cleanup();
      storageSpy.mockRestore();
    }
  });

  it("keeps one guest identity across mode switches when localStorage exists but its operations throw", async () => {
    // Code review finding [P2]: `window.localStorage` itself is reachable but getItem/setItem throw
    // (Safari private mode with a zero quota, storage denied after the fact). ce-kit treats a failed
    // read as a cache miss and a failed write as best-effort, so every remount used to mint a new
    // guest here even after the getter-only fallback existed.
    const ids = MODE_IDS.update;
    const routes = routesFor(ids);
    const { client, calls } = makeClient({
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse("guest_A"), guestIdentityResponse("guest_B")],
      [routes.QUOTA]: [quotaResponse(ids), quotaResponse(MODE_IDS.reply_draft)],
    });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("quota", "QuotaExceededError");
    });
    try {
      render(<ClientUpdateWriterProduct client={client} />);
      await waitFor(() => expect(screen.getByLabelText("Progress notes")).toBeTruthy());

      fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
      await waitFor(() => expect(screen.getByLabelText("Client message")).toBeTruthy());
      fireEvent.click(screen.getByRole("radio", { name: "Prepaid Request" }));
      await waitFor(() => expect(screen.getByLabelText("Billing notes")).toBeTruthy());

      expect(calls.filter((call) => call.key === routes.GUEST_IDENTITY)).toHaveLength(1);
    } finally {
      cleanup();
      vi.restoreAllMocks();
    }
  });
});

function AttachedClientUpdateWriterProduct({ client, sessionId }: { client: PlatformApiClient; sessionId?: string }) {
  const attach = useAttachSession("client_update_writer", sessionId);
  return <ClientUpdateWriterProduct client={client} {...attach} />;
}

it.each(MODE_SCENARIOS.flatMap((scenario) => [false, true].map((recover) => ({ scenario, recover }))))(
  "restores $scenario.mode and reloads without another start (poll recovery=$recover)", async ({ scenario, recover }) => {
  const r = routesFor(scenario.ids);
  const queues = {
    ...bootAndHappyPathRoutes(scenario.ids, { text: "Restored update." }).queues,
    [r.RESULT]: Array.from({ length: 2 }, () => resultResponse(scenario.ids, { output: { text: "Restored update." } })),
  };
  const { client, calls } = makeClient({
    ...queues,
    [r.RUNTIME_CONFIG]: Array.from({ length: 2 }, () => runtimeConfigResponse(scenario.ids)),
    [r.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(scenario.ids, { used_count: 1, remaining_count: 2 })),
    [r.SESSION]: [
      ...(recover ? [errorResponse(503, "internal_error")] : []),
      sessionResponse({ scenario_id: scenario.ids.scenarioId, status: "running" }),
    sessionResponse({ scenario_id: scenario.ids.scenarioId }),
    sessionResponse({ scenario_id: scenario.ids.scenarioId }),
    sessionResponse({ scenario_id: scenario.ids.scenarioId }),
    ],
  });
  const first = render(<AttachedClientUpdateWriterProduct client={client} sessionId="session_1" />);
  if (recover) {
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  }
  await screen.findByRole("button", { name: "New task" });
  expect(readAttachSessionId("client_update_writer")).toBe("session_1");
  expect((document.querySelector(`input[type="radio"][value="${scenario.mode}"]`) as HTMLInputElement).checked).toBe(true);
  first.unmount();
  render(<AttachedClientUpdateWriterProduct client={client} />);
  await screen.findByRole("button", { name: "New task" });
  expect(calls.filter((call) => call.key === r.SESSION)).toHaveLength(recover ? 5 : 4);
  expect(calls.some((call) => call.key.endsWith("/start"))).toBe(false);
  expect(screen.getByText(/2 of 3/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  expect(readAttachSessionId("client_update_writer")).toBeUndefined();
});

it("preserves an accepted session without identity for retry instead of guessing its mode", async () => {
  const { routes, queues } = bootAndHappyPathRoutes(MODE_IDS.update, { text: "Not shown." });
  const { client, calls } = makeClient({
    ...queues,
    [routes.SESSION]: [sessionResponse()],
  });
  render(<AttachedClientUpdateWriterProduct client={client} sessionId="session_1" />);
  await screen.findByRole("button", { name: "Try again" });
  expect(readAttachSessionId("client_update_writer")).toBeUndefined();
  expect(screen.queryByLabelText("Progress notes")).toBeNull();
  expect(screen.getAllByRole("radio").every((radio) => (radio as HTMLInputElement).disabled)).toBe(true);
  expect(calls.some((call) => call.key.endsWith("/start"))).toBe(false);
});

it("blocks every mode while resolving identity and ignores a late response after unmount", async () => {
  const { routes, queues } = bootAndHappyPathRoutes(MODE_IDS.reply_draft, { text: "Late result." });
  const made = makeClientWithDeferredRoute(queues, routes.SESSION);
  const view = render(<AttachedClientUpdateWriterProduct client={made.client} sessionId="session_1" />);
  await waitFor(() => expect(made.calls.filter((call) => call.key === routes.SESSION)).toHaveLength(1));
  expect(screen.getAllByRole("radio").every((radio) => (radio as HTMLInputElement).disabled)).toBe(true);
  expect(screen.queryByRole("button", { name: "Write update" })).toBeNull();
  view.unmount();
  made.resolveDeferred(sessionResponse({ scenario_id: MODE_IDS.reply_draft.scenarioId }));
  await waitFor(() => expect(made.calls.find((call) => call.key === routes.SESSION)!.init.signal!.aborted).toBe(true));
  expect(made.calls.some((call) => call.key === routes.RESULT || call.key.endsWith("/start"))).toBe(false);
});

describe.each(MODE_SCENARIOS)("Client Update Writer $mode draft recovery", (scenario) => {
  const r = routesFor(scenario.ids);
  const fields: Array<[string, string]> = [
    ...scenario.fields,
    ...(scenario.mode === "prepaid_request" ? [["Due date (optional)", "Next Friday"] as [string, string]] : []),
  ];

  function recoveryRoutes() {
    return {
      ...bootAndHappyPathRoutes(scenario.ids, { text: "Saved own result." }).queues,
      [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(scenario.ids)],
      [r.QUOTA]: Array.from({ length: 6 }, () => quotaResponse(scenario.ids)),
    };
  }

  async function selectAndFill() {
    await screen.findByLabelText("Progress notes");
    fireEvent.click(document.querySelector(`input[name="client-update-writer-mode"][value="${scenario.mode}"]`)!);
    await screen.findByLabelText(fields[0]![0]);
    for (const [label, value] of fields) fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fireEvent.click(screen.getByRole("radio", { name: "firm" }));
  }

  async function expectRestoredFields(edited = false) {
    await screen.findByLabelText(fields[0]![0]);
    for (const [label, value] of fields) {
      expect((screen.getByLabelText(label) as HTMLInputElement).value)
        .toBe(edited && label === scenario.edited[0] ? scenario.edited[1] : value);
    }
    expect((screen.getByRole("radio", { name: "firm" }) as HTMLInputElement).checked).toBe(true);
    expect((document.querySelector(`input[name="client-update-writer-mode"][value="${scenario.mode}"]`) as HTMLInputElement).checked).toBe(true);
  }

  it("restores the selected mode and every unsent field without polling or starting", async () => {
    render(<ClientUpdateWriterProduct client={makeClient(recoveryRoutes()).client} />);
    await selectAndFill();
    cleanup();
    const second = makeClient(recoveryRoutes());
    render(<ClientUpdateWriterProduct client={second.client} />);
    await expectRestoredFields();
    expect(second.calls.some((call) => call.key === r.SESSION || call.key.endsWith("/start"))).toBe(false);
  });

  it("resumes its accepted running session in the original mode without a second start", async () => {
    const first = makeClientWithDeferredCalls(recoveryRoutes(), { [r.SESSION]: 1 });
    render(<ClientUpdateWriterProduct client={first.client} />);
    await selectAndFill();
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await waitFor(() => expect(first.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1));
    cleanup();
    const second = makeClientWithDeferredCalls(recoveryRoutes(), { [r.SESSION]: 1 });
    const events: ProductRunEvent[] = [];
    render(<StrictMode><ClientUpdateWriterProduct client={second.client} onEvent={(event) => events.push(event)} /></StrictMode>);
    try {
      await waitFor(() => expect(second.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1));
      expect(screen.getAllByRole("radio").every((radio) => (radio as HTMLInputElement).disabled)).toBe(true);
      second.resolveCall(r.SESSION, 0, sessionResponse());
      await screen.findByText("Saved own result.");
      await expectRestoredFields();
      expect(first.calls.filter((call) => call.key.endsWith("/start"))).toHaveLength(1);
      expect(second.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
      await waitFor(() => expect(events).toContainEqual({
        type: "scenario_completed", scenarioSessionId: "session_1", guestId: undefined, resultViewed: true,
      }));
    } finally {
      first.resolveCall(r.SESSION, 0, sessionResponse());
      second.resolveCall(r.SESSION, 0, sessionResponse());
    }
  });

  it.each([false, true])("restores a completed run, then New task clears it across reload (edited=%s)", async (edited) => {
    render(<ClientUpdateWriterProduct client={makeClient(recoveryRoutes()).client} />);
    await selectAndFill();
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("Saved own result.");
    const key = productDraftKey(scenario.ids.productId, scenario.mode);
    const accepted = readProductDraft(key)?.run;
    expect(accepted?.startedAtMs).toEqual(expect.any(Number));
    if (edited) fireEvent.change(screen.getByLabelText(scenario.edited[0]), { target: { value: scenario.edited[1] } });
    cleanup();
    const second = makeClient(recoveryRoutes());
    render(<ClientUpdateWriterProduct client={second.client} />);
    await screen.findByText("Saved own result.");
    await expectRestoredFields(edited);
    expect(readProductDraft(key)?.run).toEqual(accepted);
    expect(screen.getByRole("button", { name: scenario.regenerate })).toBeTruthy();
    expect(screen.queryByText("Created from previous details") !== null).toBe(edited);
    expect(second.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    cleanup();
    const third = makeClient(recoveryRoutes());
    render(<ClientUpdateWriterProduct client={third.client} />);
    await screen.findByLabelText(fields[0]![0]);
    for (const [label] of fields) expect((screen.getByLabelText(label) as HTMLInputElement).value).toBe("");
    expect((screen.getByRole("radio", { name: "neutral" }) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText("Saved own result.")).toBeNull();
    expect(third.calls.some((call) => call.key === r.SESSION || call.key.endsWith("/start"))).toBe(false);
  });

  it.each(["getter", "write"])("keeps the form and generation working when storage %s fails", async (failure) => {
    const spy = failure === "getter"
      ? vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => { throw new Error("Storage blocked"); })
      : vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("Full", "QuotaExceededError"); });
    try {
      const made = makeClient(recoveryRoutes());
      render(<ClientUpdateWriterProduct client={made.client} />);
      await selectAndFill();
      fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
      await screen.findByText("Saved own result.");
      expect(made.calls.filter((call) => call.key.endsWith("/start"))).toHaveLength(1);
    } finally {
      spy.mockRestore();
    }
  });

  it("gives an attachment precedence without replacing the saved own mode or run", async () => {
    render(<ClientUpdateWriterProduct client={makeClient(recoveryRoutes()).client} />);
    await selectAndFill();
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("Saved own result.");
    cleanup();
    const other = scenario.mode === "update" ? MODE_IDS.reply_draft : MODE_IDS.update;
    const attached = makeClient({
      ...recoveryRoutes(),
      "GET /v1/scenario-sessions/attached": Array.from({ length: 2 }, () => sessionResponse({
        scenario_session_id: "attached", scenario_id: other.scenarioId, result_artifact_id: "attached_result",
      })),
      "GET /v1/results/attached_result": [resultResponse(other, {
        scenario_session_id: "attached", result_artifact_id: "attached_result", output: { text: "Attached result." },
      })],
    });
    render(<ClientUpdateWriterProduct client={attached.client} attachSessionId="attached" />);
    await screen.findByText("Attached result.");
    expect(attached.calls.some((call) => call.key === r.SESSION || call.key.endsWith("/start"))).toBe(false);
    expect(readProductDraftScenario("client_update_writer")).toBe(scenario.ids.scenarioId);
    cleanup();
    const restored = makeClient(recoveryRoutes());
    render(<ClientUpdateWriterProduct client={restored.client} />);
    await screen.findByText("Saved own result.");
    await expectRestoredFields();
    expect(restored.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
  });

  it("recovers a new own run started from an attached mode", async () => {
    const made = makeClient({
      ...recoveryRoutes(),
      "GET /v1/scenario-sessions/attached": Array.from({ length: 2 }, () => sessionResponse({
        scenario_session_id: "attached", scenario_id: scenario.ids.scenarioId, result_artifact_id: "attached_result",
      })),
      "GET /v1/results/attached_result": [resultResponse(scenario.ids, {
        scenario_session_id: "attached", result_artifact_id: "attached_result", output: { text: "Attached result." },
      })],
    });
    render(<ClientUpdateWriterProduct client={made.client} attachSessionId="attached" />);
    await screen.findByText("Attached result.");
    for (const [label, value] of fields) fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fireEvent.click(screen.getByRole("radio", { name: "firm" }));
    fireEvent.click(screen.getByRole("button", { name: scenario.submit }));
    await screen.findByText("Saved own result.");
    cleanup();
    const restored = makeClient(recoveryRoutes());
    render(<ClientUpdateWriterProduct client={restored.client} />);
    await screen.findByText("Saved own result.");
    await expectRestoredFields();
    expect(restored.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
  });

  it("validates stored values and defaults invalid fields without coercion", () => {
    const parse = scenario.definition.draft?.parseValues;
    expect(parse).toBeTypeOf("function");
    for (const raw of [null, [], "text", 5]) expect(parse?.(raw)).toBeNull();
    expect(parse?.({ tone: "toString", progressNotes: 42, clientMessage: [], replyGoal: false, billingNotes: null, billingAmount: {}, billingDueDate: 10 }))
      .toEqual(scenario.definition.emptyValues);
    const valid = Object.fromEntries(Object.keys(scenario.definition.emptyValues as Record<string, unknown>).map((key) => [key, key === "tone" ? "warm" : key === "language" ? "es" : "  Preserve whitespace  "]));
    expect(parse?.(valid)).toEqual(valid);
  });
});


it.each(["", "future", "__proto__", "acceptance_builder.check_v1"])("ignores an unknown or foreign stored CUW scenario %s", async (saved) => {
  saveProductDraftScenario("client_update_writer", saved);
  const ids = MODE_IDS.update;
  const { client, calls } = makeClient(bootAndHappyPathRoutes(ids, { text: "Unused" }).queues);
  render(<ClientUpdateWriterProduct client={client} />);
  expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("");
  expect(calls.some((call) => call.key.endsWith("/start") || call.key.includes("/scenario-sessions/"))).toBe(false);
});


it.each(["healthy", "getter", "write"] as const)("retains exact isolated mode fields with %s storage", async (failure) => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const made = makeClient({
    ...bootAndHappyPathRoutes(ids, { text: "Unused" }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: Array.from({ length: 9 }, () => quotaResponse(ids)),
  });
  const drafts = MODE_SCENARIOS.map((scenario, index) => ({
    ...scenario,
    tone: ["warm", "firm", "neutral"][index]!,
    fields: [
      ...scenario.fields.map(([label, value]) => [label, `  ${value}  `] as const),
      ...(scenario.mode === "prepaid_request" ? [["Due date (optional)", "Next Friday"] as const] : []),
    ],
  }));
  const getter = failure === "getter"
    ? vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => { throw new Error("Storage blocked"); })
    : undefined;
  const originalSetItem = Storage.prototype.setItem;
  const write = failure === "write" ? vi.spyOn(Storage.prototype, "setItem") : undefined;
  try {
    render(<ClientUpdateWriterProduct client={made.client} />);
    await screen.findByLabelText("Progress notes");
    for (const scenario of drafts) {
      fireEvent.click(screen.getByRole("radio", { name: CLIENT_UPDATE_WRITER_MESSAGES.en.modes[scenario.mode as keyof typeof MODE_IDS] }));
      await screen.findByLabelText(scenario.fields[0]![0]);
      if (failure === "write") {
        write!.mockImplementation(originalSetItem);
        for (const [label] of scenario.fields) fireEvent.change(screen.getByLabelText(label), { target: { value: "Older draft" } });
        write!.mockImplementation(() => { throw new DOMException("Full", "QuotaExceededError"); });
      }
      for (const [label, value] of scenario.fields) fireEvent.change(screen.getByLabelText(label), { target: { value } });
      fireEvent.click(screen.getByRole("radio", { name: scenario.tone }));
      if (scenario.mode === "prepaid_request") {
        fireEvent.change(screen.getByLabelText("Due date (optional)"), { target: { value: "" } });
      }
    }
    for (const scenario of drafts) {
      fireEvent.click(screen.getByRole("radio", { name: CLIENT_UPDATE_WRITER_MESSAGES.en.modes[scenario.mode as keyof typeof MODE_IDS] }));
      await screen.findByLabelText(scenario.fields[0]![0]);
      for (const [label, value] of scenario.fields) {
        expect((screen.getByLabelText(label) as HTMLInputElement).value).toBe(label === "Due date (optional)" ? "" : value);
      }
      expect((screen.getByRole("radio", { name: scenario.tone }) as HTMLInputElement).checked).toBe(true);
    }
    expect(made.calls.some((call) => call.key.endsWith("/start") || call.key.includes("/scenario-sessions/"))).toBe(false);
  } finally {
    getter?.mockRestore();
    write?.mockRestore();
  }
});

it.each([false, true])("retains an empty fallback only if the form was displayed (displayed=%s)", async (displayed) => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const key = "anytoolai.product_draft.client_update_writer.update";
  window.sessionStorage.setItem(key, JSON.stringify({
    v: 1, values: { progressNotes: "  Previously saved  ", tone: "warm" },
  }));
  const made = makeClientWithDeferredCalls({
    [r.GUEST_IDENTITY]: [guestIdentityResponse()],
    [r.QUOTA]: Array.from({ length: 6 }, () => quotaResponse(ids)),
  }, { [r.RUNTIME_CONFIG]: 1 });
  const getItem = Storage.prototype.getItem;
  const storage = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, item) {
    if (item === key) throw new Error("Draft temporarily unreadable");
    return getItem.call(this, item);
  });
  try {
    render(<ClientUpdateWriterProduct client={made.client} />);
    await waitFor(() => expect(made.calls.some((call) => call.key === r.RUNTIME_CONFIG)).toBe(true));
    if (displayed) {
      made.resolveCall(r.RUNTIME_CONFIG, 0, fullRuntimeConfigResponse(ids));
      expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("");
    } else {
      expect(screen.queryByLabelText("Progress notes")).toBeNull();
    }
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    storage.mockRestore();
    if (!displayed) made.resolveCall(r.RUNTIME_CONFIG, 0, fullRuntimeConfigResponse(ids));
    await screen.findByLabelText("Client message");
    fireEvent.click(screen.getByRole("radio", { name: "Update" }));
    expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value)
      .toBe(displayed ? "" : "  Previously saved  ");
    expect((screen.getByRole("radio", { name: displayed ? "neutral" : "warm" }) as HTMLInputElement).checked).toBe(true);
    expect(made.calls.some((call) => call.key.endsWith("/start") || call.key.includes("/scenario-sessions/"))).toBe(false);
  } finally {
    storage.mockRestore();
  }
});

it("retains a restored draft when storage becomes unavailable before any edit", async () => {
  window.sessionStorage.setItem("anytoolai.product_draft.client_update_writer.update", JSON.stringify({
    v: 1, values: { progressNotes: "  Previously saved  ", tone: "warm" },
  }));
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const made = makeClient({
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.GUEST_IDENTITY]: [guestIdentityResponse()],
    [r.QUOTA]: Array.from({ length: 3 }, () => quotaResponse(ids)),
  });
  render(<ClientUpdateWriterProduct client={made.client} />);
  expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("  Previously saved  ");
  const getter = vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => { throw new Error("Storage blocked"); });
  try {
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await screen.findByLabelText("Client message");
    fireEvent.click(screen.getByRole("radio", { name: "Update" }));
    expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("  Previously saved  ");
    expect((screen.getByRole("radio", { name: "warm" }) as HTMLInputElement).checked).toBe(true);
    expect(made.calls.some((call) => call.key.endsWith("/start") || call.key.includes("/scenario-sessions/"))).toBe(false);
  } finally {
    getter.mockRestore();
  }
});

it.each(["healthy", "remove", "remove and write"] as const)("New task clears only its own mode with %s storage", async (failure) => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const made = makeClient({
    ...bootAndHappyPathRoutes(ids, { text: "Former result." }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: Array.from({ length: 15 }, () => quotaResponse(ids)),
    [r.START]: [startResponse(), startResponse({ scenario_session_id: "session_2" })],
    "GET /v1/scenario-sessions/session_2": [sessionResponse({ scenario_session_id: "session_2", result_artifact_id: "result_2" }), sessionResponse({ scenario_session_id: "session_2", result_artifact_id: "result_2" })],
    "GET /v1/results/result_2": Array.from({ length: 2 }, () => resultResponse(ids, {
      scenario_session_id: "session_2", result_artifact_id: "result_2", output: { text: "New result." },
    })),
  });
  render(<ClientUpdateWriterProduct client={made.client} />);
  await screen.findByLabelText("Progress notes");
  fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
  fireEvent.change(await screen.findByLabelText("Client message"), { target: { value: "Keep this reply" } });
  fireEvent.click(screen.getByRole("radio", { name: "Update" }));
  fireEvent.change(await screen.findByLabelText("Progress notes"), { target: { value: "Former note" } });
  fireEvent.click(screen.getByRole("radio", { name: "warm" }));
  fireEvent.click(screen.getByRole("button", { name: "Write update" }));
  await screen.findByText("Former result.");
  const removal = failure !== "healthy" ? vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => { throw new Error("Removal blocked"); }) : undefined;
  const write = failure === "remove and write" ? vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("Full", "QuotaExceededError"); }) : undefined;
  try {
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    expect((await screen.findByLabelText("Client message") as HTMLTextAreaElement).value).toBe("Keep this reply");
    fireEvent.click(screen.getByRole("radio", { name: "Update" }));
    expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("");
    expect((screen.getByRole("radio", { name: "neutral" }) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByText("Former result.")).toBeNull();
    expect(made.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1);
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "New note" } });
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await screen.findByLabelText("Client message");
    fireEvent.click(screen.getByRole("radio", { name: "Update" }));
    expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("New note");
    expect(made.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Write update" }));
    await screen.findByText("New result.");
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await screen.findByLabelText("Client message");
    fireEvent.click(screen.getByRole("radio", { name: "Update" }));
    if (failure === "remove and write") {
      await screen.findByLabelText("Progress notes");
      expect(screen.queryByText("New result.")).toBeNull();
      expect((screen.getByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("New note");
      expect(made.calls.filter((call) => call.key === "GET /v1/scenario-sessions/session_2")).toHaveLength(1);
    } else {
      await screen.findByText("New result.");
      expect(made.calls.filter((call) => call.key === "GET /v1/scenario-sessions/session_2")).toHaveLength(2);
    }
    expect(made.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1);
    expect(made.calls.filter((call) => call.key.endsWith("/start"))).toHaveLength(2);
  } finally {
    removal?.mockRestore();
    write?.mockRestore();
  }
});

const updateKey = productDraftKey(MODE_IDS.update.productId, "update");

async function editAndReloadUpdate(tone: string) {
  const progressNotes = "  Corrected progress notes  ";
  fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: progressNotes } });
  expect(JSON.parse(window.sessionStorage.getItem(updateKey)!)).toEqual({ v: 1, values: { progressNotes, tone } });
  cleanup();
  const next = makeClient({
    ...bootAndHappyPathRoutes(MODE_IDS.update, { text: "Retired result." }).queues,
    [routesFor(MODE_IDS.update).RUNTIME_CONFIG]: [fullRuntimeConfigResponse(MODE_IDS.update)],
  });
  render(<ClientUpdateWriterProduct client={next.client} />);
  expect((await screen.findByLabelText<HTMLTextAreaElement>("Progress notes")).value).toBe(progressNotes);
  await act(async () => {});
  expect(screen.getByRole<HTMLInputElement>("radio", { name: "Update" }).checked).toBe(true);
  expect(screen.getByRole<HTMLInputElement>("radio", { name: tone }).checked).toBe(true);
  expect(screen.queryByText("Something went wrong writing your update. Please try again.")).toBeNull();
  expect(screen.queryByText("Retired result.")).toBeNull();
  expect(screen.queryByText("Created from previous details")).toBeNull();
  expectNoRunRequests(next.calls);
}

it("resumes a later run saved while a reset mode is unmounted", async () => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const next = { scenario_session_id: "session_2", scenario_id: ids.scenarioId, result_artifact_id: "result_2" };
  const made = makeClient({
    ...bootAndHappyPathRoutes(ids, { text: "Former update." }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: Array.from({ length: 8 }, () => quotaResponse(ids)),
    "GET /v1/scenario-sessions/session_2": [sessionResponse(next)],
    "GET /v1/results/result_2": [resultResponse(ids, { ...next, output: { text: "Later update." } })],
  });
  render(<ClientUpdateWriterProduct client={made.client} />);
  fireEvent.change(await screen.findByLabelText("Progress notes"), { target: { value: "Former note" } });
  fireEvent.click(screen.getByRole("button", { name: "Write update" }));
  await screen.findByText("Former update.");
  fireEvent.click(screen.getByRole("button", { name: "New task" }));
  fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
  await screen.findByLabelText("Client message");

  const run = { scenarioSessionId: "session_2", input: { progressNotes: "Later note", tone: "neutral" } };
  saveDraftRun(updateKey, run);
  fireEvent.click(screen.getByRole("radio", { name: "Update" }));
  await screen.findByText("Later update.");
  expect(screen.getByLabelText<HTMLTextAreaElement>("Progress notes").value).toBe("");
  fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: "Edited note" } });
  expect(readProductDraft(updateKey)?.run).toEqual(run);
  expect(made.calls.filter(call => call.key === r.SESSION)).toHaveLength(1);
  expect(made.calls.filter(call => call.key === r.START)).toHaveLength(1);
});

it("keeps a sibling run through a failed reset, mode round trip, edit and reload", async () => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const siblingKey = productDraftKey(ids.productId, "reply_draft");
  const values = { clientMessage: "When is delivery?", replyGoal: "Confirm Friday.", tone: "firm" };
  const sibling = { v: 1, values, run: { scenarioSessionId: "reply_session", input: values } };
  window.sessionStorage.setItem(siblingKey, JSON.stringify(sibling));
  const reply = { scenario_session_id: "reply_session", scenario_id: MODE_IDS.reply_draft.scenarioId, result_artifact_id: "reply_result" };
  const first = makeClient({
    ...bootAndHappyPathRoutes(ids, { text: "Original update." }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: Array.from({ length: 8 }, () => quotaResponse(ids)),
    "GET /v1/scenario-sessions/reply_session": [sessionResponse(reply)],
    "GET /v1/results/reply_result": [resultResponse(MODE_IDS.reply_draft, { ...reply, output: { text: "Saved reply." } })],
  });
  render(<ClientUpdateWriterProduct client={first.client} />);
  fireEvent.change(await screen.findByLabelText("Progress notes"), { target: { value: "Former note" } });
  fireEvent.click(screen.getByRole("button", { name: "Write update" }));
  await screen.findByText("Original update.");
  const removal = blockDraftRemoval(updateKey);
  try {
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    expect(readProductDraft(updateKey)?.run?.scenarioSessionId).toBe("session_1");
  } finally {
    removal.mockRestore();
  }
  fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
  await screen.findByText("Saved reply.");
  expect(screen.getByLabelText<HTMLTextAreaElement>("Client message").value).toBe(values.clientMessage);
  expect(screen.getByRole<HTMLInputElement>("radio", { name: "firm" }).checked).toBe(true);
  fireEvent.click(screen.getByRole("radio", { name: "Update" }));
  expect((await screen.findByLabelText<HTMLTextAreaElement>("Progress notes")).value).toBe("");
  expect(first.calls.filter(call => call.key === r.SESSION)).toHaveLength(1);
  await editAndReloadUpdate("neutral");
  expect(JSON.parse(window.sessionStorage.getItem(siblingKey)!)).toEqual(sibling);
  expect(readProductDraftScenario(ids.productId)).toBe(ids.scenarioId);
});

it.each([
  { name: "failed session", session: () => sessionResponse({ status: "failed" }) },
  { name: "expired session", session: () => sessionResponse({ status: "expired" }) },
  { name: "missing artifact", session: () => sessionResponse({ result_artifact_id: null }) },
  { name: "unavailable result", session: () => sessionResponse(), result: () => errorResponse(404, "result_artifact_unavailable") },
  { name: "malformed result", session: () => sessionResponse(), result: () => resultResponse(MODE_IDS.update, { output: {} }) },
])("retires $name before switching modes even if clearing the saved run fails", async ({ session, result }) => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const made = makeClientWithDeferredCalls({
    ...bootAndHappyPathRoutes(ids, { text: "Unused" }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: Array.from({ length: 8 }, () => quotaResponse(ids)),
    [r.RESULT]: result ? [result()] : [],
  }, { [r.SESSION]: 1 });
  render(<ClientUpdateWriterProduct client={made.client} />);
  fireEvent.change(await screen.findByLabelText("Progress notes"), { target: { value: "  Keep my draft  " } });
  fireEvent.click(screen.getByRole("radio", { name: "warm" }));
  fireEvent.click(screen.getByRole("button", { name: "Write update" }));
  await waitFor(() => expect(made.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1));
  // With values present, clearing only the run rewrites the draft rather than removing its key.
  expect(readProductDraft(updateKey)?.run?.scenarioSessionId).toBe("session_1");
  const storage = blockDraftWrites(updateKey, "values-only");
  try {
    made.resolveCall(r.SESSION, 0, session());
    await screen.findByText("Something went wrong writing your update. Please try again.");
    expect(storage.mock.calls.filter(([key]) => key === updateKey)).toHaveLength(1);
    expect(readProductDraft(updateKey)?.run?.scenarioSessionId).toBe("session_1");
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await screen.findByLabelText("Client message");
    fireEvent.click(screen.getByRole("radio", { name: "Update" }));
    expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("  Keep my draft  ");
    expect((screen.getByRole("radio", { name: "warm" }) as HTMLInputElement).checked).toBe(true);
    expect(made.calls.filter((call) => call.key === r.SESSION)).toHaveLength(1);
    expect(made.calls.filter((call) => call.key.endsWith("/start"))).toHaveLength(1);
  } finally {
    storage.mockRestore();
  }
  await editAndReloadUpdate("warm");
});

it.each(["missing session", "invalid input"] as const)("retires a saved run with %s despite failed storage cleanup", async (kind) => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const key = "anytoolai.product_draft.client_update_writer.update";
  window.sessionStorage.setItem(key, JSON.stringify({ v: 1,
    run: { scenarioSessionId: "session_1", input: kind === "invalid input" ? null : { progressNotes: "Old run", tone: "warm" } },
  }));
  const made = makeClient({
    ...bootAndHappyPathRoutes(ids, { text: "Unused" }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: Array.from({ length: 8 }, () => quotaResponse(ids)),
    [r.SESSION]: [errorResponse(404, "scenario_session_not_found")],
  });
  const storage = blockDraftRemoval(key);
  try {
    render(<ClientUpdateWriterProduct client={made.client} />);
    await screen.findByLabelText("Progress notes");
    await waitFor(() => expect((screen.getByRole("radio", { name: "Reply Draft" }) as HTMLInputElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
    await screen.findByLabelText("Client message");
    fireEvent.click(screen.getByRole("radio", { name: "Update" }));
    expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe("");
    expect(made.calls.filter((call) => call.key === r.SESSION)).toHaveLength(kind === "invalid input" ? 0 : 1);
    expect(storage.mock.calls.filter(([item]) => item === key)).toHaveLength(1);
    expect(made.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
  } finally {
    storage.mockRestore();
  }
  expect(readProductDraft(key)?.run?.scenarioSessionId).toBe("session_1");
  await editAndReloadUpdate("neutral");
});

it.each([
  { matching: true, edit: false }, { matching: false, edit: false },
  { matching: true, edit: true }, { matching: false, edit: true },
])("a failed attachment retires only its own saved identity (matching=$matching, edit=$edit)", async ({ matching, edit }) => {
  const ids = MODE_IDS.update;
  const r = routesFor(ids);
  const key = "anytoolai.product_draft.client_update_writer.update";
  const values = { progressNotes: "Saved own draft", tone: "warm" };
  window.sessionStorage.setItem(key, JSON.stringify({
    v: 1, values, run: { scenarioSessionId: matching ? "attached" : "session_1", input: values },
  }));
  const made = makeClient({
    ...bootAndHappyPathRoutes(ids, { text: "Saved own result." }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: Array.from({ length: 8 }, () => quotaResponse(ids)),
    "GET /v1/scenario-sessions/attached": Array.from({ length: 2 }, () => sessionResponse({
      scenario_session_id: "attached", scenario_id: ids.scenarioId, status: "failed",
    })),
  });
  const getItem = Storage.prototype.getItem;
  const storage = vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, item) {
    if (item === key) throw new Error("Draft temporarily unreadable");
    return getItem.call(this, item);
  });
  try {
    render(<ClientUpdateWriterProduct client={made.client} attachSessionId="attached" />);
    await screen.findByText("Something went wrong writing your update. Please try again.");
  } finally {
    storage.mockRestore();
  }
  const edited = "Revised after the attachment failed";
  if (edit) {
    fireEvent.change(screen.getByLabelText("Progress notes"), { target: { value: edited } });
    expect(readProductDraft(key)?.run).toEqual(matching ? undefined : { scenarioSessionId: "session_1", input: values });
  }
  fireEvent.click(screen.getByRole("radio", { name: "Reply Draft" }));
  await screen.findByLabelText("Client message");
  fireEvent.click(screen.getByRole("radio", { name: "Update" }));
  expect((await screen.findByLabelText("Progress notes") as HTMLTextAreaElement).value).toBe(edit ? edited : values.progressNotes);
  if (!matching) await screen.findByText("Saved own result.");
  expect(made.calls.filter((call) => call.key === "GET /v1/scenario-sessions/attached")).toHaveLength(2);
  expect(made.calls.filter((call) => call.key === r.SESSION)).toHaveLength(matching ? 0 : 1);
  expect(made.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
});

it("resolves the saved mode before mounting any other mode's saved run", async () => {
  const ids = MODE_IDS.reply_draft;
  const r = routesFor(ids);
  for (const scenario of MODE_SCENARIOS) {
    window.sessionStorage.setItem(`anytoolai.product_draft.client_update_writer.${scenario.mode}`, JSON.stringify({
      v: 1, values: scenario.definition.emptyValues as Record<string, unknown>,
      run: { scenarioSessionId: scenario.mode === "reply_draft" ? "session_1" : "must_not_poll", input: scenario.definition.emptyValues as Record<string, unknown> },
    }));
  }
  saveProductDraftScenario("client_update_writer", ids.scenarioId);
  const made = makeClient({
    ...bootAndHappyPathRoutes(ids, { text: "Saved reply." }).queues,
    [r.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [r.QUOTA]: [quotaResponse(ids), quotaResponse(ids)],
  });
  render(<StrictMode><ClientUpdateWriterProduct client={made.client} /></StrictMode>);
  await screen.findByText("Saved reply.");
  expect(made.calls.filter((call) => call.key.includes("/scenario-sessions/")).map((call) => call.key)).toEqual([r.SESSION]);
  expect(made.calls.some((call) => call.key.endsWith("/start"))).toBe(false);
});


describe("first-run examples", () => {
  it.each(LOCALES)("all mode samples pass validation and short fields fit in %s", (locale) => {
    const messages = CLIENT_UPDATE_WRITER_MESSAGES[locale];
    expect(updateDefinition.validate({ ...messages.update.example.inputs, tone: "neutral" })).toEqual({});
    expect(replyDraftDefinition.validate({ ...messages.reply_draft.example.inputs, tone: "warm" })).toEqual({});
    const prepaid = messages.prepaid_request.example.inputs;
    expect(prepaid.billingAmount.length).toBeLessThanOrEqual(40);
    expect(prepaid.billingDueDate.length).toBeLessThanOrEqual(40);
    expect(prepaidRequestDefinition.validate({ ...prepaid, tone: "neutral", language: "auto" })).toEqual({});
  });

  it("each mode shows only its own example and opening it preserves typed fields", async () => {
    const routes = routesFor(MODE_IDS.update);
    const { client } = makeClient({
      [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(MODE_IDS.update)],
      [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
      [routes.QUOTA]: Object.values(MODE_IDS).map((ids) => quotaResponse(ids)),
    });
    render(<ClientUpdateWriterProduct client={client} />);
    await screen.findByLabelText("Progress notes");
    for (const [index, scenario] of MODE_SCENARIOS.entries()) {
      if (index > 0) fireEvent.click(screen.getByRole("radio", { name: CLIENT_UPDATE_WRITER_MESSAGES.en.modes[scenario.mode as keyof typeof MODE_IDS] }));
      const example = CLIENT_UPDATE_WRITER_MESSAGES.en[scenario.mode as keyof typeof MODE_IDS].example;
      await screen.findByText(example.intro);
      for (const other of MODE_SCENARIOS.filter((item) => item !== scenario)) {
        expect(screen.queryByText(CLIENT_UPDATE_WRITER_MESSAGES.en[other.mode as keyof typeof MODE_IDS].example.intro)).toBeNull();
      }
      for (const [label, value] of scenario.fields) {
        fireEvent.change(screen.getByLabelText(label), { target: { value } });
      }
      const details = screen.getByTestId<HTMLDetailsElement>("first-run-example");
      details.open = true;
      fireEvent(details, new Event("toggle"));
      for (const [label, value] of scenario.fields) {
        expect(screen.getByLabelText<HTMLInputElement | HTMLTextAreaElement>(label).value).toBe(value);
      }
    }
    const amount = screen.getByLabelText("Amount");
    expect(amount.getAttribute("aria-describedby")).toContain("client-update-writer-billing-amount-help");
    expect(screen.getByText(CLIENT_UPDATE_WRITER_MESSAGES.en.fields.billingAmountHelp)).toBeTruthy();
    fireEvent.change(amount, { target: { value: "x".repeat(41) } });
    fireEvent.click(screen.getByRole("button", { name: "Write request" }));
    expect(amount.getAttribute("aria-describedby")).toBe("client-update-writer-billing-amount-help client-update-writer-billing-amount-error");
  });
});


it.each([
  { locale: "ru", notes: "Please request the deposit.", text: "Please confirm the payment currency." },
  { locale: "en", notes: "Necesito un anticipo.", text: "¿En qué moneda debo solicitar el pago?" },
  { locale: "ru", notes: "asdf ;;;; 12345 !!!", text: "Уточните валюту платежа." },
] as const)("submits Prepaid UI locale $locale without overriding the notes language", async ({ locale, notes, text }) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  saveProductDraftScenario("client_update_writer", MODE_IDS.prepaid_request.scenarioId);
  const ids = MODE_IDS.prepaid_request;
  const { routes, queues } = bootAndHappyPathRoutes(ids, { text });
  const { client, calls } = makeClient({
    ...queues,
    [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [routes.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(ids)),
  });
  const messages = CLIENT_UPDATE_WRITER_MESSAGES[locale];
  render(<ClientUpdateWriterProduct client={client} />);
  fireEvent.change(await screen.findByLabelText(messages.fields.billingNotes), { target: { value: notes } });
  fireEvent.change(screen.getByLabelText(messages.fields.billingAmount), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("button", { name: messages.prepaid_request.submit }));
  await screen.findByText(byExactText(text));
  const start = calls.find((call) => call.key === routes.START);
  expect((JSON.parse(start?.init.body as string) as { input: unknown }).input).toEqual({
    billing_context: { notes, amount: "10" },
    tone: "neutral",
    ui_locale: locale,
  });
});


it("keeps an explicitly selected Prepaid request language independent of the UI locale", async () => {
  const ids = MODE_IDS.prepaid_request;
  saveProductDraftScenario("client_update_writer", ids.scenarioId);
  const { routes, queues } = bootAndHappyPathRoutes(ids, { text: "Please confirm the payment currency." });
  const { client, calls } = makeClient({
    ...queues,
    [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [routes.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(ids)),
  });
  render(<ClientUpdateWriterProduct client={client} />);
  fireEvent.change(await screen.findByLabelText("Billing notes"), { target: { value: "Request deposit." } });
  fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "10" } });
  const language = screen.getByLabelText("Request language") as HTMLSelectElement;
  expect(language.value).toBe("auto");
  fireEvent.change(language, { target: { value: "en" } });
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "ru");
  window.dispatchEvent(new StorageEvent("storage", {
    key: LOCALE_STORAGE_KEY, newValue: "ru", storageArea: window.localStorage,
  }));
  const ru = CLIENT_UPDATE_WRITER_MESSAGES.ru;
  expect((await screen.findByLabelText(ru.fields.languageLabel) as HTMLSelectElement).value).toBe("en");
  fireEvent.click(screen.getByRole("button", { name: ru.prepaid_request.submit }));
  await screen.findByText(byExactText("Please confirm the payment currency."));
  const input = (JSON.parse(
    calls.find(call => call.key === routes.START)!.init.body as string
  ) as { input: Record<string, unknown> }).input;
  expect(input).toEqual({
    billing_context: { notes: "Request deposit.", amount: "10" },
    tone: "neutral", ui_locale: "ru", constraints: { language: "en" },
  });
  expect(prepaidRequestDefinition.parseInputValues?.(input)?.language).toBe("en");
  expect(prepaidRequestDefinition.parseInputValues?.({ ...input, constraints: { language: "auto" } })).toBeNull();
});

it("preserves Prepaid form values across a locale switch and snapshots the new locale on submit", async () => {
  const ids = MODE_IDS.prepaid_request;
  saveProductDraftScenario("client_update_writer", ids.scenarioId);
  const { routes, queues } = bootAndHappyPathRoutes(ids, { text: "Уточните валюту платежа." });
  const { client, calls } = makeClient({
    ...queues,
    [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [routes.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(ids)),
  });
  render(<ClientUpdateWriterProduct client={client} />);
  fireEvent.change(await screen.findByLabelText("Billing notes"), { target: { value: "asdf ;;;; 12345 !!!" } });
  fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("radio", { name: "warm" }));
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "ru");
  window.dispatchEvent(new StorageEvent("storage", {
    key: LOCALE_STORAGE_KEY, newValue: "ru", storageArea: window.localStorage,
  }));
  const ru = CLIENT_UPDATE_WRITER_MESSAGES.ru;
  expect((await screen.findByLabelText(ru.fields.billingNotes) as HTMLTextAreaElement).value).toBe("asdf ;;;; 12345 !!!");
  expect((screen.getByLabelText(ru.fields.billingAmount) as HTMLInputElement).value).toBe("10");
  expect((screen.getByRole("radio", { name: ru.tone.warm }) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: ru.prepaid_request.submit }));
  await screen.findByText(byExactText("Уточните валюту платежа."));
  expect((JSON.parse(calls.find((call) => call.key === routes.START)?.init.body as string) as { input: unknown }).input).toEqual({
    billing_context: { notes: "asdf ;;;; 12345 !!!", amount: "10" },
    tone: "warm", ui_locale: "ru",
  });
});


it("replays the original Prepaid POST and idempotency key after switching UI language", async () => {
  const ids = MODE_IDS.prepaid_request;
  saveProductDraftScenario("client_update_writer", ids.scenarioId);
  const { routes, queues } = bootAndHappyPathRoutes(ids, { text: "Please confirm the payment currency." });
  const { client, calls } = makeClient({
    ...queues,
    [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [routes.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(ids)),
    [routes.START]: [errorResponse(500, "internal_error"), errorResponse(500, "internal_error"), startResponse()],
  });
  render(<ClientUpdateWriterProduct client={client} />);
  fireEvent.change(await screen.findByLabelText("Billing notes"), { target: { value: "asdf ;;;; 12345 !!!" } });
  fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("button", { name: "Write request" }));
  await screen.findByRole("button", { name: "Try again" });
  const original = calls.find((call) => call.key === routes.START)!;
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "ru");
  window.dispatchEvent(new StorageEvent("storage", {
    key: LOCALE_STORAGE_KEY, newValue: "ru", storageArea: window.localStorage,
  }));
  fireEvent.click(await screen.findByRole("button", { name: "Попробовать ещё раз" }));
  await screen.findByText(byExactText("Please confirm the payment currency."));
  const starts = calls.filter((call) => call.key === routes.START);
  expect(starts).toHaveLength(3);
  expect(starts.every((call) => call.init.body === original.init.body)).toBe(true);
  expect(starts.every((call) => idempotencyKeyOf(call) === idempotencyKeyOf(original))).toBe(true);
  expect((JSON.parse(original.init.body as string) as { input: unknown }).input).toMatchObject({
    ui_locale: "en",
  });
});

it("rechecks only actual Prepaid language dependencies after a rejected Auto source", async () => {
  const ids = MODE_IDS.prepaid_request;
  saveProductDraftScenario("client_update_writer", ids.scenarioId);
  const { routes, queues } = bootAndHappyPathRoutes(ids, { text: "Please confirm the payment currency." });
  const { client, calls } = makeClient({
    ...queues,
    [routes.RUNTIME_CONFIG]: [fullRuntimeConfigResponse(ids)],
    [routes.QUOTA]: Array.from({ length: 6 }, () => quotaResponse(ids)),
    [routes.START]: [startResponse(), startResponse()],
    [routes.SESSION]: [
      sessionResponse({ status: "failed", result_artifact_id: null, input_error: "language_source_unresolved", input_error_step_id: "compose_persuasive_text" }),
      sessionResponse(),
    ],
  });
  render(<ClientUpdateWriterProduct client={client} />);
  const notes = await screen.findByLabelText("Billing notes");
  const amount = screen.getByLabelText("Amount");
  const date = screen.getByLabelText(/Due date/);
  const language = screen.getByLabelText("Request language");
  const submit = screen.getByRole("button", { name: "Write request" }) as HTMLButtonElement;
  fireEvent.change(notes, { target: { value: "Diseña catálogo rápido" } });
  fireEvent.change(amount, { target: { value: "10" } });
  fireEvent.click(submit);
  await waitFor(() => expect(language.getAttribute("aria-invalid")).toBe("true"));
  fireEvent.change(notes, { target: { value: "  Disen\u0303a cata\u0301logo ra\u0301pido " } });
  fireEvent.click(screen.getByRole("radio", { name: "warm" }));
  expect(submit.disabled).toBe(true);
  fireEvent.submit(submit.form!);
  expect(calls.filter(call => call.key === routes.START)).toHaveLength(1);
  for (const [field, replacement, original] of [[amount, "20", "10"], [date, "Friday", ""]] as const) {
    fireEvent.change(field, { target: { value: replacement } });
    expect(language.getAttribute("aria-invalid")).toBe("false");
    expect(submit.disabled).toBe(false);
    fireEvent.change(field, { target: { value: original } });
    expect(language.getAttribute("aria-invalid")).toBe("true");
    expect(submit.disabled).toBe(true);
  }
  fireEvent.change(language, { target: { value: "nl" } });
  fireEvent.click(submit);
  await screen.findByText(byExactText("Please confirm the payment currency."));
  const starts = calls.filter(call => call.key === routes.START);
  expect(starts).toHaveLength(2);
  const recoveredInput = (JSON.parse(starts[1]!.init.body as string) as { input: Record<string, unknown> }).input;
  expect(recoveredInput).toMatchObject({ constraints: { language: "nl" } });
  expect(prepaidRequestDefinition.parseInputValues?.(recoveredInput)?.language).toBe("nl");
});

it("renders and copies the verbatim formatted Prepaid artifact when attached", async () => {
  const text = "<p>Please confirm the payment currency.</p>";
  const ids = MODE_IDS.prepaid_request;
  const { routes, queues } = bootAndHappyPathRoutes(ids, { text });
  const { client } = makeClient({
    ...queues,
    [routes.SESSION]: [
      sessionResponse({ scenario_id: ids.scenarioId }),
      sessionResponse({ scenario_id: ids.scenarioId }),
    ],
  });
  render(<AttachedClientUpdateWriterProduct client={client} sessionId="session_1" />);
  await screen.findByText(byExactText(text));
  fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
  await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith(text));
});
