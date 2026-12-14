// Acceptance Builder's own meaning: the two input mappings, the two result shapes, the contract's
// copy composition (structured fields only, never the narrative `document`), and the activation
// rule. Shared runtime behavior is proven in ProductRunPage*.test.tsx. Results are composed from
// the on-disk fake-provider fixtures exactly as the backend bundle composes them.
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AcceptanceBuilderProduct, checkDefinition, draftDefinition } from "../src/products/acceptanceBuilder/AcceptanceBuilderProduct";
import { hasAuthoredText } from "../src/products/shared/authoredText";
import { ACCEPTANCE_BUILDER_MESSAGES } from "../src/products/acceptanceBuilder/messages";
import {
  DELTA_CRITERIA,
  DELTA_STATUSES,
  LIST_FIELDS,
  VERDICTS,
  extractCheckResult,
  extractDraftResult, composeCopyText, ISSUE_CATEGORIES, LEVELS,
  hasCriteria,
} from "../src/products/acceptanceBuilder/parseAcceptanceBuilder";
import {
  errorResponse,
  guestIdentityResponse,
  idempotencyKeyOf,
  makeClientCapturingRequests,
  makeClientWithDeferredRoute,
  makeClientWithDeferredCalls,
  quotaResponse,
  resultResponse,
  routesFor,
  runtimeConfigResponse,
  sessionResponse,
  startResponse,
  type RouteQueues,
} from "./fixtures/platformResponses";
import { ProductPageShell } from "../src/products/ProductPageShell";
import { getRegisteredProduct } from "../src/products/registry";
import { ProductRunPage } from "../src/products/runtime/ProductRunPage";
import { AcceptanceBuilderResultView } from "../src/products/acceptanceBuilder/AcceptanceBuilderResult";
import { LOCALE_STORAGE_KEY } from "../src/i18n/localeStorage";
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import { readAttachSessionId, useAttachSession } from "../src/products/runtime/attachSession";
import { makeRender } from "./support/renderWithI18n";
import { simulateBrowserTranslation } from "@anytoolai/shared-ui/test/support/simulateBrowserTranslation";
import type { ProductRunEvent } from "../src/products/runtime/productDefinition";

const render = makeRender(ACCEPTANCE_BUILDER_MESSAGES);
const HERE = dirname(fileURLToPath(import.meta.url));
const FIXTURE_ROOT = resolve(HERE, "../../../tests/fixtures/provider/fake_provider_outputs");
const SCHEMA_ROOT = resolve(
  HERE,
  "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/acceptance_builder/schemas",
);

function fixture(action: string, suffix: string): Record<string, unknown> {
  const text = readFileSync(resolve(FIXTURE_ROOT, `acceptance_builder.${action}_v1${suffix}.json`), "utf8");
  return (JSON.parse(text) as { response_json: Record<string, unknown> }).response_json;
}

type CheckOutputSchema = {
  properties: {
    extracted: { properties: { values: { properties: Record<string, unknown> } } };
    comparison: { properties: { verdict: { enum: string[] }; deltas: { prefixItems: { $ref: string }[] } } };
  };
  $defs: Record<string, { properties: { status: { enum: string[] } } }>;
};
type InputSchema = { properties: { brief_text: { maxLength: number }; deliverable_text?: { maxLength: number } } };
function schema<T>(name: string): T {
  return JSON.parse(readFileSync(resolve(SCHEMA_ROOT, name), "utf8")) as T;
}

type Suffix = "" | ".weak_input";
const draftOutput = (suffix: Suffix = "") => ({
  extracted: fixture("extract", suffix),
  issues: fixture("detect_issues", suffix).issues,
  questions: suffix ? fixture("generate_questions", suffix).questions : [],
});
const checkOutput = (suffix: Suffix | ".insufficient_brief" = "") => ({
  extracted: fixture("extract", suffix),
  comparison: fixture("compare", suffix),
});

const emptyExtraction = { values: { analysis_language: "en" }, missing_fields: [...LIST_FIELDS], confidence: {} };

const checkCases = [
  { id: "W2", status: "mismatch", verdict: "does_not_meet", findings: ["Нет блока отзывов.", "Исходники Figma не переданы."] },
  { id: "W3", status: "mismatch", verdict: "does_not_meet", findings: ["Вместо сайта йога-студии переданы логотип и фирменные цвета для кафе."] },
  { id: "W4-DELIVERY", status: "partial", verdict: "partially_meets", findings: ["Срок запуска — 10 декабря. Работа сдана 23 декабря. Дата запуска не подтверждена."] },
  { id: "W4-LAUNCH", status: "mismatch", verdict: "does_not_meet", findings: ["Срок запуска — 10 декабря. Сайт запущен 23 декабря."] },
  { id: "FULL", status: "match", verdict: "meets_expectations", findings: [] },
] as const;

afterEach(() => {
  cleanup();
  window.sessionStorage.clear();
  window.localStorage.clear();
});

beforeEach(() => {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: vi.fn(() => Promise.resolve()) },
  });
});

describe("Acceptance Builder definitions", () => {
  it("maps each mode to its own scenario input", () => {
    expect(draftDefinition.scenarioId).toBe("acceptance_builder.draft_v1");
    expect(draftDefinition.toInput({ briefText: "brief" })).toEqual({ brief_text: "brief" });
    expect(checkDefinition.scenarioId).toBe("acceptance_builder.check_v1");
    expect(checkDefinition.toInput({ briefText: "brief", deliverableText: "work" })).toEqual({
      brief_text: "brief",
      deliverable_text: "work",
    });
  });

  it("copies the schemas' enums, delta order and text length limits (drift guard)", () => {
    const output = schema<CheckOutputSchema>("check_output.schema.json");
    expect([...LIST_FIELDS]).toEqual(Object.keys(output.properties.extracted.properties.values.properties).filter((key) => key !== "analysis_language"));
    const { comparison } = output.properties;
    expect([...VERDICTS]).toEqual(comparison.properties.verdict.enum);
    expect(DELTA_CRITERIA.map((id) => `#/$defs/delta_${id}`)).toEqual(
      comparison.properties.deltas.prefixItems.map((item) => item.$ref),
    );
    for (const id of DELTA_CRITERIA) {
      expect([...DELTA_STATUSES]).toEqual(output.$defs[`delta_${id}`].properties.status.enum);
    }
    const draftMax = schema<InputSchema>("draft_input.schema.json").properties.brief_text.maxLength;
    const checkProps = schema<InputSchema>("check_input.schema.json").properties;
    expect(checkProps.brief_text.maxLength).toBe(draftMax);
    expect(checkProps.deliverable_text?.maxLength).toBe(draftMax);

    const validate = (text: string) => draftDefinition.validate({ briefText: text }).briefText;
    expect(validate("a".repeat(draftMax))).toBeUndefined();
    expect(validate("a".repeat(draftMax + 1))).toEqual({ code: "max_length", maxLength: draftMax });
    expect(validate("  ")).toEqual({ code: "required" });
  });

  it("trims pasted outer whitespace instead of rejecting it, and sends the trimmed text", () => {
    expect(draftDefinition.validate({ briefText: "Brief text\n" })).toEqual({});
    expect(draftDefinition.toInput({ briefText: "\n Brief text \n" })).toEqual({ brief_text: "Brief text" });
    expect(checkDefinition.toInput({ briefText: "a\n", deliverableText: "\tb" })).toEqual({
      brief_text: "a",
      deliverable_text: "b",
    });
  });

  it("requires authored text in both Check fields without altering visible source text", () => {
    const vectors = JSON.parse(readFileSync(resolve(FIXTURE_ROOT, "../../acceptance_builder_eval/authored_text.json"), "utf8")) as { blank: string[], text: string[] };
    for (const value of vectors.blank) {
      expect(checkDefinition.validate({ briefText: value, deliverableText: "PDF" }).briefText).toEqual({ code: "required" });
      expect(checkDefinition.validate({ briefText: "PDF", deliverableText: value }).deliverableText).toEqual({ code: "required" });
    }
    const input = { briefText: "PDF\u200b", deliverableText: "\ufeffJSON" };
    expect(checkDefinition.validate(input)).toEqual({});
    expect(checkDefinition.toInput(input)).toEqual({ brief_text: input.briefText, deliverable_text: input.deliverableText });
  });

  it("requires both texts in check mode", () => {
    expect(Object.keys(checkDefinition.validate({ briefText: "", deliverableText: "" })).sort()).toEqual([
      "briefText",
      "deliverableText",
    ]);
    expect(checkDefinition.validate({ briefText: "a", deliverableText: "b" })).toEqual({});
  });
});

describe("Acceptance Builder result parsing", () => {
  it("accepts the happy and weak-input fixtures", () => {
    expect(extractDraftResult(draftOutput())?.lists.acceptance_criteria).toHaveLength(3);
    const weak = extractCheckResult(checkOutput(".weak_input"));
    expect(weak?.missingFields).toEqual(["acceptance_criteria", "assumptions"]);
    expect(weak?.comparison?.verdict).toBe("does_not_meet");
    expect(weak?.lists.acceptance_criteria).toBeUndefined();
  });

  it("pins risk enums and rejects invalid question references and shapes", () => {
    type Fields = Record<"category" | "severity" | "priority", { enum: string[] }>;
    const { properties } = schema<{ properties: Record<"issues" | "questions", { items: { properties: Fields } }> }>("draft_output.schema.json");
    expect(ISSUE_CATEGORIES).toEqual(properties.issues.items.properties.category.enum);
    expect(LEVELS).toEqual(properties.issues.items.properties.severity.enum);
    expect(LEVELS).toEqual(properties.questions.items.properties.priority.enum);
    const output = draftOutput(".weak_input");
    const [q] = output.questions as Record<string, unknown>[];
    for (const mutation of [
      { questions: [{ ...q, source_issue_index: 2 }] }, { questions: Array(6).fill(q) },
      { issues: [] }, { questions: [{ ...q, extra: true }] }, { issues: undefined },
    ]) expect(extractDraftResult({ ...output, ...mutation })).toBeNull();
    expect(extractCheckResult({ ...checkOutput(), issues: [] })).toBeNull();
  });

  it("shares the authored text boundary with the producing atoms", () => {
    const vectors = JSON.parse(readFileSync(resolve(FIXTURE_ROOT, "../../acceptance_builder_eval/authored_text.json"), "utf8")) as { blank: string[], text: string[] };
    expect(vectors.blank.some(hasAuthoredText)).toBe(false);
    expect(vectors.text.every(hasAuthoredText)).toBe(true);
  });

  it("matches the pinned Draft schema for every Unicode code point", () => {
    const { $defs } = schema<{ $defs: { authoredText: { pattern: string } } }>("draft_output.schema.json");
    const published = new RegExp($defs.authoredText.pattern, "u");
    for (let code = 0; code <= 0x10ffff; code++) {
      const character = String.fromCodePoint(code);
      if (hasAuthoredText(character) !== published.test(character)) {
        throw new Error(`Authored-text mismatch at U+${code.toString(16)}`);
      }
    }
  });

  it("keeps issue links and list positions when historical text is unavailable", () => {
    const output = draftOutput(".weak_input");
    const issues = output.issues as { evidence?: string, description: string }[];
    const questions = output.questions as { rationale: string, source_issue_index: number }[];
    issues[0]!.evidence = "\ufeff";
    questions[0]!.rationale = " \ufeff";
    const result = extractDraftResult(output)!;
    expect(result.questions![0]!.sourceIssueIndex).toBe(questions[0]!.source_issue_index);
    expect(composeCopyText(result)).toContain(issues[0]!.description);
    expect(result.document.summary).toBe("Incomplete saved draft");
    const legacy = { extracted: draftOutput().extracted };
    const values = legacy.extracted.values as { acceptance_criteria: string[] };
    const criteria = values.acceptance_criteria;
    criteria[0] = "\u0085\ufeff";
    expect(composeCopyText(extractDraftResult(legacy)!)).toContain(criteria[1]!);
    expect(composeCopyText(extractDraftResult(legacy)!)).toContain("Incomplete saved draft");
    criteria[0] = "\u0085";
    expect(extractDraftResult(legacy)).toBeNull();
  });

  it("counts only authored criteria in an otherwise readable saved Draft", () => {
    const legacy = { extracted: draftOutput().extracted };
    const values = legacy.extracted.values as { acceptance_criteria: string[] };
    values.acceptance_criteria = ["\u200b"];
    const incomplete = extractDraftResult(legacy)!;
    expect(hasCriteria(incomplete)).toBe(false);
    expect(incomplete.document.summary).toBe("Incomplete saved draft");
    expect(composeCopyText(incomplete)).not.toContain("\u200b");
    values.acceptance_criteria.push("Deliver 👩‍💻");
    const mixed = extractDraftResult(legacy)!;
    expect(hasCriteria(mixed)).toBe(true);
    expect(composeCopyText(mixed)).toContain("Deliver 👩‍💻");
  });

  it("restores legacy Draft lists without claiming risks were assessed", () => {
    const old = extractDraftResult({ extracted: draftOutput().extracted });
    expect(old?.lists.acceptance_criteria).toHaveLength(3);
    expect(old?.document.sections.map((section) => section.title)).not.toContain("Risks and contradictions");
  });

  it("renders the two Russian QA briefs from their structured outputs", () => {
    type DraftCase = {
      id: string;
      canonical: { issues: { evidence?: string }[]; questions: { question: string }[] };
    };
    const { cases } = JSON.parse(readFileSync(resolve(FIXTURE_ROOT, "../../acceptance_builder_eval/draft_risks_questions.json"), "utf8")) as { cases: DraftCase[] };
    const vague = cases.find((item) => item.id === "AB-894-B-RU")!.canonical;
    const vagueResult = extractDraftResult(vague)!;
    const vagueText = composeCopyText(vagueResult);
    expect(vagueResult.document.summary).toBe("Вопросы клиенту: 2");
    expect(vagueText).toContain("Рисков и противоречий в брифе не обнаружено.");
    expect(vagueText).toContain("2. " + vague.questions[1]!.question);
    expect(vagueText).toContain("критерии приёмки: клиенту следует подтвердить");

    const risky = cases.find((item) => item.id === "AB-894-C-RU")!.canonical;
    const riskyResult = extractDraftResult(risky)!;
    const text = composeCopyText(riskyResult);
    expect(riskyResult.document.summary).toBe("Риски и противоречия: 2");
    expect(text).toContain("Из брифа: " + risky.issues[0]!.evidence);
    expect(text).toContain("15 000 рублей");
    expect(text).toContain("1. " + risky.questions[0]!.question);
  });

  it("requires a comparison for check and none for draft", () => {
    const { comparison: _omitted, ...withoutComparison } = checkOutput();
    expect(extractCheckResult(withoutComparison)).toBeNull();
    expect(extractDraftResult(checkOutput())).toBeNull();
    expect(extractCheckResult(checkOutput())?.comparison?.verdict).toBe("partially_meets");
  });

  it("rejects an empty list, an unknown list key, out-of-order deltas and an unknown verdict", () => {
    const base = draftOutput();
    const extracted = base.extracted as { values: Record<string, unknown> };
    expect(extractDraftResult({ ...base, extracted: { ...extracted, values: { ...extracted.values, assumptions: [] } } })).toBeNull();
    expect(extractDraftResult({ ...base, extracted: { ...extracted, values: { ...extracted.values, risks: ["x"] } } })).toBeNull();

    const check = checkOutput();
    const comparison = check.comparison as { deltas: unknown[] };
    expect(extractCheckResult({ ...check, comparison: { ...comparison, deltas: [...comparison.deltas].reverse() } })).toBeNull();
    expect(extractCheckResult({ ...check, comparison: { ...comparison, verdict: "great" } })).toBeNull();
  });

  it.each([
    ["partial", "partial", "partial", "partial"],
    ["partial", "partial", "partial", "match"],
    ["mismatch", "match", "partial", "mismatch"],
  ])("recognizes an insufficient brief with statuses %s/%s/%s/%s", (...statuses) => {
    const output = checkOutput(".insufficient_brief");
    const deltas = DELTA_CRITERIA.map((criterion_id, index) => ({
      criterion_id, status: statuses[index], evidence: "No requirements."
    }));
    expect(extractCheckResult({ ...output, comparison: { ...output.comparison, deltas } })?.insufficientBrief).toBe(true);
  });

  it("requires four valid, ordered deltas even for an insufficient brief", () => {
    const output = checkOutput(".insufficient_brief");
    const deltas = output.comparison.deltas as Record<string, unknown>[];
    for (const invalid of [
      deltas.slice(1),
      [...deltas].reverse(),
      [{ ...deltas[0], status: "unknown" }, ...deltas.slice(1)],
    ]) {
      expect(extractCheckResult({ ...output, comparison: { ...output.comparison, deltas: invalid } })).toBeNull();
    }
  });

  it.each([
    ["meets_expectations", "match"],
    ["partially_meets", "partial"],
    ["does_not_meet", "mismatch"],
  ])("preserves %s when the extraction omits all lists", (verdict, status) => {
    const comparison = { ...fixture("compare", ""), verdict, deltas: DELTA_CRITERIA.map(
      (criterion_id) => ({ criterion_id, status, evidence: "Delivery evidence." })
    ) };
    const result = extractCheckResult({ extracted: emptyExtraction, comparison });
    expect(result?.comparison?.verdict).toBe(verdict);
    expect(result?.insufficientBrief).toBeUndefined();
  });

  it("counts a draft as viewed only when it lists criteria", () => {
    expect(hasCriteria(extractDraftResult(draftOutput())!)).toBe(true);
    expect(hasCriteria(extractDraftResult(draftOutput(".weak_input"))!)).toBe(false);
  });
});

const IDS = { draft: { productId: "acceptance_builder", scenarioId: "acceptance_builder.draft_v1" }, check: { productId: "acceptance_builder", scenarioId: "acceptance_builder.check_v1" } } as const;

function routes(mode: "draft" | "check", output: Record<string, unknown>): RouteQueues {
  const r = routesFor(IDS[mode]);
  return {
    [r.RUNTIME_CONFIG]: [runtimeConfigResponse(IDS[mode])],
    [r.GUEST_IDENTITY]: [guestIdentityResponse()],
    [r.QUOTA]: [quotaResponse(IDS[mode])],
    [r.START]: [startResponse()],
    [r.SESSION]: Array.from({ length: 2 }, () => sessionResponse({ scenario_id: IDS[mode].scenarioId })),
    [r.RESULT]: [resultResponse(IDS[mode], { output })],
    [r.NEXT_ACTION]: [sessionResponse({ status: "completed" })],
  };
}

function bothModesConfig() {
  const scenario = (ids: { productId: string; scenarioId: string }) => ({
    scenario_id: ids.scenarioId,
    version: 1,
    allowed_next_actions: ["copy_result"],
    input_renderer_hint: { renderer: "json_schema", schema_ref: `${ids.productId}.input_v1`, schema_version: 1 },
    output_renderer_hint: { renderer: "json_schema", schema_ref: `${ids.productId}.output_v1`, schema_version: 1 },
  });
  return runtimeConfigResponse(IDS.draft, {
    scenario_ids: [IDS.draft.scenarioId, IDS.check.scenarioId],
    scenarios: [scenario(IDS.draft), scenario(IDS.check)],
  });
}

/** `routes()` for a page that boots twice (a mode switch remounts it) with both scenarios in the config. */
function bothModesRoutes(output: Record<string, unknown>): RouteQueues {
  const r = routesFor(IDS.draft);
  return {
    ...routes("draft", output),
    [r.RUNTIME_CONFIG]: [bothModesConfig()],
    [r.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse(), guestIdentityResponse()],
    [r.QUOTA]: [quotaResponse(IDS.draft), quotaResponse(IDS.draft), quotaResponse(IDS.draft)],
  };
}

it.each([false, true])("regenerates Russian criteria with translation=%s (ANY-840)", async (translated) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "ru");
  const errorSpy = vi.spyOn(console, "error");
  try {
    const r = routesFor(IDS.draft);
    const routed = makeClientWithDeferredCalls({
      ...routes("draft", draftOutput()),
      [r.QUOTA]: Array.from({ length: 5 }, () => quotaResponse(IDS.draft)),
      [r.START]: [startResponse(), startResponse()],
    }, { [r.RESULT]: 2 });
    render(<AcceptanceBuilderProduct client={routed.client} />);
    fireEvent.change(await screen.findByLabelText("Бриф клиента"), { target: { value: "Create course certificates." } });

    for (const [index, submit, suffix, resultText] of [
      [0, "Составить критерии", "", "Certificate template in brand colors"],
      [1, "Составить заново", ".weak_input", "A certificate"],
    ] as const) {
      const button = screen.getByRole("button", { name: submit }) as HTMLButtonElement;
      if (translated) simulateBrowserTranslation(button);
      fireEvent.click(button);
      await waitFor(() => expect(routed.calls.filter((call) => call.key === r.RESULT)).toHaveLength(index + 1));
      expect(button.disabled).toBe(true);
      expect(button.getAttribute("aria-busy")).toBe("true");
      routed.resolveCall(r.RESULT, index, resultResponse(IDS.draft, { output: draftOutput(suffix) }));
      await screen.findByText(resultText, { exact: false, selector: "p" });
      expect(screen.getByRole("button", { name: "Составить заново" })).toBe(button);
      expect(screen.getByRole("heading", { name: "Критерии приёмки", level: 2 })).toBeTruthy();
      expect(button.disabled).toBe(false);
      expect(button.hasAttribute("aria-busy")).toBe(false);
    }
    expect(errorSpy).not.toHaveBeenCalled();
  } finally {
    errorSpy.mockRestore();
  }
});

function resultText(): string {
  const paragraphs = document.querySelectorAll("main p, div p");
  return Array.from(paragraphs).map((p) => p.textContent ?? "").join("\n");
}

// Each mode is a `ProductRunPage` over its own definition; the mode switch itself is covered below.
async function run(mode: "draft" | "check", output: Record<string, unknown>, events: ProductRunEvent[] = []) {
  const made = makeClientCapturingRequests(routes(mode, output));
  const onEvent = (e: ProductRunEvent) => events.push(e);
  render(
    mode === "draft" ? (
      <ProductRunPage definition={draftDefinition} client={made.client} onEvent={onEvent} />
    ) : (
      <ProductRunPage definition={checkDefinition} client={made.client} onEvent={onEvent} />
    ),
  );
  await waitFor(() => expect(screen.getByLabelText("Client brief")).toBeTruthy());
  if (mode === "check") {
    fireEvent.change(screen.getByLabelText("Finished work"), { target: { value: "We delivered it." } });
  }
  fireEvent.change(screen.getByLabelText("Client brief"), { target: { value: "Issue certificates." } });
  fireEvent.click(screen.getByRole("button", { name: mode === "draft" ? "Draft criteria" : "Check deliverable" }));
  return made;
}

describe("Acceptance Builder page", () => {
  it("draft: shows the structured copy text, copies exactly it, and never the narrative", async () => {
    const events: ProductRunEvent[] = [];
    const { calls } = await run("draft", draftOutput(), events);
    await waitFor(() => expect(screen.getAllByText("Acceptance criteria")[0]).toBeTruthy());

    const expected = [
      "Acceptance criteria\n- A student who finishes a course automatically receives a PDF certificate\n- The certificate is issued for every existing course\n- The certificate uses the brand colors",
      "Assumptions\n- Course completion data already exists in the database",
      "Deliverables\n- Certificate template in brand colors\n- Automated PDF generation service\n- Email that delivers the certificate",
      "Risks and contradictions\nNo risks or contradictions detected in the brief.",
      "Questions for the client\nNo clarifying questions.",
      "Open gaps\nEach of the three lists has at least one item in the brief.",
    ].join("\n\n");
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalledWith(expected));
    await waitFor(() => expect(calls.some((c) => c.key.endsWith("/next-actions/copy_result"))).toBe(true));

    const narrative = (fixture("draft_document", "") as { summary: string }).summary;
    expect(expected).not.toContain(narrative);
    await waitFor(() => expect(events.find((e) => e.type === "scenario_completed")).toMatchObject({ resultViewed: true }));
  });

  it("shows the surviving text and marks both projections of a saved incomplete draft", async () => {
    const output = draftOutput(".weak_input");
    const questions = output.questions as { question: string }[];
    questions[0]!.question = "\ufeff";
    const extracted = draftOutput().extracted;
    const values = extracted.values as { acceptance_criteria: string[] };
    values.acceptance_criteria = ["\u200b"];
    const events: ProductRunEvent[] = [];
    await run("draft", { ...output, extracted }, events);
    const recap = await screen.findByText("Structured recap");
    fireEvent.click(recap);
    expect(recap.closest("details")?.textContent).toContain("Incomplete saved draft");
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalled());
    const copied = vi.mocked(navigator.clipboard.writeText).mock.calls[0]![0];
    expect(copied).toContain("Incomplete saved draft");
    expect(copied).toContain("1. Text unavailable in the saved draft.");
    expect(copied).not.toContain("\u200b");
    expect(events.find((e) => e.type === "scenario_completed")).toMatchObject({ resultViewed: false });
    expect(copied).toContain((output.issues as { description: string }[])[0]!.description);
  });

  it("shows every missing-information finding in recap and copy with the question limit reached", async () => {
    type Issue = { category: string; description: string };
    type Output = { issues: Issue[]; questions: { source_issue_index: number }[] };
    const raw = readFileSync(resolve(FIXTURE_ROOT, "../../acceptance_builder_eval/any-894-live-acceptance.evidence.json"), "utf8");
    const { runs } = JSON.parse(raw) as { runs: { case_id: string; run: number; output: Output }[] };
    const { output } = runs.find((entry) => entry.case_id === "AB-894-C-EN" && entry.run === 1)!;
    const referenced = new Set(output.questions.map((question) => question.source_issue_index));
    const missing = output.issues.filter((issue) => issue.category === "missing_information");
    expect(output.questions).toHaveLength(5);
    expect(output.issues.length).toBeGreaterThan(output.questions.length);
    expect(output.issues.some((issue, index) => issue.category === "missing_information" && !referenced.has(index))).toBe(true);

    await run("draft", output);
    const recap = await screen.findByText("Structured recap");
    fireEvent.click(recap);
    const gaps = screen.getByText("Open gaps", { exact: true }).nextElementSibling;
    expect(recap.closest("details")?.open).toBe(true);
    for (const { description } of missing) expect(gaps?.textContent).toContain(description);

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalled());
    const copied = vi.mocked(navigator.clipboard.writeText).mock.calls[0]?.[0];
    const openGaps = copied?.split("\n\n").at(-1);
    expect(openGaps).toMatch(/^Open gaps\n/);
    for (const { description } of missing) expect(openGaps).toContain(description);
  });

  it("check: an empty finding leaves the verdict, scope note and full evidence accessible", async () => {
    const output = checkOutput();
    await run("check", { ...output, comparison: { ...output.comparison, rationale: "\r\n \u200b" } });
    await waitFor(() => expect(screen.getAllByText(/judged on four general review criteria/i).length).toBeGreaterThan(0));
    expect(screen.getByText("Verdict: partially meets expectations.").nextElementSibling?.tagName).toBe("P");

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalled());
    const copied = (navigator.clipboard.writeText as ReturnType<typeof vi.fn>).mock.calls[0][0] as string;
    expect(copied.startsWith("Verdict: partially meets expectations.\n\nScope coverage: not fully confirmed. ")).toBe(true);
    expect(copied).toContain("\nRequirement fit: confirmed. ");
    expect(copied).toContain("\n\nAcceptance criteria\n- ");
  });

  it.each(checkCases)("check $id leads with findings and keeps full evidence in the recap and Copy", async ({ status, verdict, findings }) => {
    const output = {
      extracted: { ...emptyExtraction, values: { analysis_language: "ru" } },
      comparison: {
        verdict, confidence: 1,
        rationale: findings.length ? [...findings, "", `  ${findings[0]}  `].join("\r\n") : "Все условия подтверждены.",
        deltas: DELTA_CRITERIA.map((criterion_id, index) => ({
          criterion_id, status: index === 0 ? status : "match", evidence: `Подробное основание ${index + 1}.`,
        })),
      },
    };
    expect(extractCheckResult(output)?.comparison?.verdict).toBe(verdict);
    await run("check", output);
    const copy = await screen.findByRole("button", { name: "Copy" });
    const recap = screen.getByText("Structured recap");
    const details = recap.closest("details")!;
    const lead = details.parentElement!.firstElementChild!;
    const verdictText = `Вердикт: ${verdict === "meets_expectations" ? "соответствует ожиданиям" : verdict === "partially_meets" ? "частично соответствует ожиданиям" : "не соответствует ожиданиям"}.`;
    expect(lead.textContent).toBe(verdictText);
    expect(details.open).toBe(false);
    if (findings.length) {
      const list = lead.nextElementSibling as HTMLElement;
      expect(list.tagName).toBe("UL");
      expect(within(list).getAllByRole("listitem").map((item) => item.textContent)).toEqual(findings);
      expect(list.nextElementSibling?.nextElementSibling).toBe(details);
    } else {
      expect(lead.nextElementSibling?.nextElementSibling).toBe(details);
      expect(within(details).getByText(output.comparison.rationale)).toBeTruthy();
    }
    fireEvent.click(recap);
    expect(details.open).toBe(true);
    const evidence = within(details).getAllByText(/Подробное основание/).map((row) => row.textContent!);
    expect(evidence).toHaveLength(4);
    expect(evidence.map((row) => row.split(". ").at(-1))).toEqual(output.comparison.deltas.map((delta) => delta.evidence));
    fireEvent.click(copy);
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalled());
    const copied = vi.mocked(navigator.clipboard.writeText).mock.calls[0]![0];
    const copiedLead = [verdictText, ...findings.map((line) => `- ${line}`)].join("\n");
    const copiedEvidence = findings.length ? evidence : [...evidence, output.comparison.rationale];
    expect(copied).toMatch(`${copiedLead}\n\n${copiedEvidence.join("\n")}\n\n`);
    for (const line of findings) expect(copied.split(line)).toHaveLength(2);
  });

  it("check: clipboard failure reveals the full selectable text", async () => {
    vi.mocked(navigator.clipboard.writeText).mockRejectedValueOnce(new Error("clipboard blocked"));
    await run("check", checkOutput());
    const copy = await screen.findByRole("button", { name: "Copy" });
    expect(screen.queryByText(/Scope coverage: not fully confirmed/, { selector: "p" })?.closest("details")).toBeTruthy();
    fireEvent.click(copy);
    const select = await screen.findByRole("button", { name: "Select text" });
    fireEvent.click(select);
    expect(window.getSelection()?.toString()).toContain("Scope coverage: not fully confirmed.");
  });

  it.each([false, true])("focuses the brief for an insufficient result, including attachment=%s", async (attached) => {
    const r = routesFor(IDS.check);
    const output = checkOutput(".insufficient_brief");
    const made = makeClientCapturingRequests({
      ...routes("check", output),
      [r.RESULT]: [resultResponse(IDS.check, { output }), resultResponse(IDS.check, { output: checkOutput() })],
      [r.START]: [startResponse(), startResponse()],
      [r.SESSION]: Array.from({ length: 4 }, () => sessionResponse({ scenario_id: IDS.check.scenarioId })),
      [r.QUOTA]: Array.from({ length: 4 }, () => quotaResponse(IDS.check)),
    });
    const onEvent = vi.fn();
    if (attached) {
      render(<AcceptanceBuilderProduct client={made.client} attachSessionId="session_1" onEvent={onEvent} />);
    } else {
      render(<ProductRunPage definition={checkDefinition} client={made.client} onEvent={onEvent} />);
      fireEvent.change(await screen.findByLabelText("Client brief"), { target: { value: " hello" } });
      fireEvent.change(screen.getByLabelText("Finished work"), { target: { value: "Delivered a site." } });
      fireEvent.click(screen.getByRole("button", { name: "Check deliverable" }));
    }
    const hintText = ACCEPTANCE_BUILDER_MESSAGES.en.validation.insufficient_brief;
    const hint = await screen.findByText(hintText);
    const brief = document.getElementById("acceptance-builder-brief-text")!;
    expect(brief.getAttribute("aria-describedby")?.split(" ")).toContain(hint.id);
    await waitFor(() => expect(document.activeElement).toBe(brief));
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    expect(resultText()).not.toContain("Verdict:");
    expect(onEvent).not.toHaveBeenCalledWith(expect.objectContaining({ type: "scenario_completed" }));
    if (!attached) {
      const form = screen.getByRole("form");
      const startCalls = () => made.calls.filter((call) => call.key === r.START);
      for (const value of ["hello ", "\nhello", "hello\u0085"]) {
        fireEvent.change(brief, { target: { value } });
        expect((brief as HTMLTextAreaElement).value).toBe(value);
        expect(brief.getAttribute("aria-describedby")?.split(" ")).toContain(screen.getByText(hintText).id);
        fireEvent.submit(form);
        expect(startCalls()).toHaveLength(1);
      }
      fireEvent.change(screen.getByLabelText("Finished work"), { target: { value: " Updated delivery.\n" } });
      fireEvent.submit(form);
      expect(screen.getByText(hintText)).toBeTruthy();
      expect(startCalls()).toHaveLength(1);

      fireEvent.change(brief, { target: { value: "Deliver a website." } });
      expect(screen.queryByText(hintText)).toBeNull();
      fireEvent.change(brief, { target: { value: "hello" } });
      expect(screen.getByText(hintText)).toBeTruthy();
      fireEvent.submit(form);
      expect(startCalls()).toHaveLength(1);
      fireEvent.change(brief, { target: { value: " Deliver a website.\n" } });
      fireEvent.click(screen.getByRole("button", { name: "Check deliverable" }));
      await screen.findByRole("button", { name: "Copy" });
      expect(resultText()).toContain("Verdict: partially meets expectations.");
      const starts = startCalls();
      const inputs = starts.map((call) => (JSON.parse(call.init.body as string) as { input: unknown }).input);
      expect(inputs).toEqual([
        { brief_text: "hello", deliverable_text: "Delivered a site." },
        { brief_text: "Deliver a website.", deliverable_text: "Updated delivery." },
      ]);
      expect(idempotencyKeyOf(starts[0]!)).not.toBe(idempotencyKeyOf(starts[1]!));
    }
  });

  it("retains the rejected Check brief across mode switches until a successful correction", async () => {
    const r = routesFor(IDS.check);
    const made = makeClientCapturingRequests({
      ...bothModesRoutes(draftOutput()),
      [r.START]: Array.from({ length: 3 }, () => startResponse()),
      [r.SESSION]: Array.from({ length: 6 }, () => sessionResponse({ scenario_id: IDS.check.scenarioId })),
      [r.RESULT]: [resultResponse(IDS.check, { output: checkOutput(".insufficient_brief") }),
        resultResponse(IDS.check, { output: checkOutput() }), resultResponse(IDS.check, { output: checkOutput() })],
      [r.QUOTA]: Array.from({ length: 20 }, () => quotaResponse(IDS.check)),
    });
    const hint = ACCEPTANCE_BUILDER_MESSAGES.en.validation.insufficient_brief;
    const starts = () => made.calls.filter((call) => call.key === r.START);
    const brief = () => screen.getByLabelText<HTMLTextAreaElement>("Client brief");
    const changeBrief = (value: string) => fireEvent.change(brief(), { target: { value } });
    const submit = () => fireEvent.submit(screen.getByRole("form"));
    async function switchTo(mode: "Draft criteria" | "Check deliverable") {
      fireEvent.click(screen.getByRole("radio", { name: mode }));
      await screen.findByRole("button", { name: mode });
    }

    render(<AcceptanceBuilderProduct client={made.client} />);
    await screen.findByLabelText("Client brief");
    await switchTo("Check deliverable");
    changeBrief(" hello");
    fireEvent.change(screen.getByLabelText("Finished work"), { target: { value: "Delivered a site." } });
    submit();
    await screen.findByText(hint);
    submit();
    expect(starts()).toHaveLength(1);

    await switchTo("Draft criteria");
    changeBrief("hello");
    expect(screen.queryByText(hint)).toBeNull();
    await switchTo("Check deliverable");
    expect(brief().value).toBe(" hello");
    expect(screen.getByText(hint)).toBeTruthy();
    submit();
    expect(starts()).toHaveLength(1);
    expect(screen.getByText(hint)).toBeTruthy();

    changeBrief("hello\u0085");
    fireEvent.change(screen.getByLabelText("Finished work"), { target: { value: "Updated delivery." } });
    submit();
    expect(starts()).toHaveLength(1);
    expect(screen.getByText(hint)).toBeTruthy();

    changeBrief("Deliver a website.");
    expect(screen.queryByText(hint)).toBeNull();
    await switchTo("Draft criteria");
    await switchTo("Check deliverable");
    expect(screen.queryByText(hint)).toBeNull();
    changeBrief("hello");
    expect(screen.getByText(hint)).toBeTruthy();
    submit();
    expect(starts()).toHaveLength(1);
    changeBrief("Deliver a website.");
    submit();
    await screen.findByRole("button", { name: "New task" });
    expect(starts()).toHaveLength(2);

    await switchTo("Draft criteria");
    await switchTo("Check deliverable");
    changeBrief("hello");
    expect(screen.queryByText(hint)).toBeNull();
    submit();
    await screen.findByRole("button", { name: "New task" });
    expect(starts()).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    await switchTo("Draft criteria");
    await switchTo("Check deliverable");
    expect(brief().value).toBe("");
    expect(screen.queryByText(hint)).toBeNull();
  });

  it.each(["fresh visit", "unknown attachment"] as const)("does not retain a rejection for a %s", async (kind) => {
    const attached = kind === "unknown attachment";
    const r = routesFor(IDS.check);
    const made = makeClientCapturingRequests({
      ...bothModesRoutes(draftOutput()),
      [r.START]: [startResponse(), startResponse()],
      [r.SESSION]: Array.from({ length: 4 }, () => sessionResponse({ scenario_id: IDS.check.scenarioId })),
      [r.RESULT]: [resultResponse(IDS.check, { output: checkOutput(".insufficient_brief") }),
        resultResponse(IDS.check, { output: checkOutput() })],
      [r.QUOTA]: Array.from({ length: 10 }, () => quotaResponse(IDS.check)),
    });
    const hint = ACCEPTANCE_BUILDER_MESSAGES.en.validation.insufficient_brief;
    const fillCheck = async () => {
      fireEvent.change(await screen.findByLabelText("Finished work"), { target: { value: "Delivered a site." } });
      fireEvent.change(screen.getByLabelText("Client brief"), { target: { value: "hello" } });
    };
    const { unmount } = render(<AcceptanceBuilderProduct client={made.client} attachSessionId={attached ? "session_1" : undefined} />);
    if (!attached) {
      await screen.findByLabelText("Client brief");
      fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
      await fillCheck();
      fireEvent.submit(screen.getByRole("form"));
    }
    await screen.findByText(hint);
    if (attached) {
      fireEvent.click(screen.getByRole("radio", { name: "Draft criteria" }));
    } else {
      unmount();
      render(<AcceptanceBuilderProduct client={made.client} />);
    }
    await screen.findByRole("button", { name: "Draft criteria" });
    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Finished work")).value).toBe("");
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("");
    expect(screen.queryByText(hint)).toBeNull();
    await fillCheck();
    fireEvent.submit(screen.getByRole("form"));
    await screen.findByRole("button", { name: "New task" });
    expect(made.calls.filter((call) => call.key === r.START)).toHaveLength(attached ? 1 : 2);
  });

  it("renders the negative verdict with the explicitly missing item", async () => {
    const output = checkOutput(".weak_input");
    const deltas = output.comparison.deltas as { status: string; evidence: string; explanation?: string }[];
    deltas[0] = { ...deltas[0]!, status: "mismatch", evidence: "Required Figma sources were explicitly withheld.", explanation: "This contradicts the required source file handoff." };
    await run("check", output);
    await screen.findByRole("button", { name: "Copy" });
    expect(resultText()).toContain("Verdict: does not meet expectations.");
    expect(resultText()).toContain("Scope coverage: not met. “Required Figma sources were explicitly withheld.” This contradicts the required source file handoff.");
  });

  it("shows and counts an approval violation even if extraction finds no lists", async () => {
    const evidence = "The freelancer started without requesting the required approval.";
    const output = {
      extracted: emptyExtraction,
      comparison: {
        verdict: "does_not_meet", rationale: evidence, confidence: 1,
        deltas: DELTA_CRITERIA.map((criterion_id) => ({
          criterion_id, status: criterion_id === "requirement_fit" ? "mismatch" : "partial", evidence,
        })),
      },
    };
    const events: ProductRunEvent[] = [];
    await run("check", output, events);
    await screen.findByRole("button", { name: "Copy" });
    expect(resultText()).toContain("Verdict: does not meet expectations.");
    expect(resultText()).toContain(evidence);
    await waitFor(() => expect(events.find((e) => e.type === "scenario_completed")).toMatchObject({ resultViewed: true }));
  });

  it("weak input: renders the documented gaps instead of an error, and does not count a draft as viewed", async () => {
    const events: ProductRunEvent[] = [];
    await run("draft", draftOutput(".weak_input"), events);
    await waitFor(() => expect(screen.getAllByText(/Open gaps/).length).toBeGreaterThan(0));
    expect(screen.getAllByText(/Not specified in the brief\./).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/- acceptance criteria: the client should confirm it\./).length).toBeGreaterThan(0);
    await waitFor(() => expect(events.find((e) => e.type === "scenario_completed")).toMatchObject({ resultViewed: false }));
    expect(resultText()).not.toMatch(/went wrong/i);
  });

  it("keeps English analysis output in English when UI locale differs", () => {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, "fr");
    const result = extractDraftResult(draftOutput())!;
    render(<AcceptanceBuilderResultView result={result} onCopy={() => Promise.resolve(true)} />);
    expect(document.body.textContent).toContain("Acceptance criteria\n- A student");
    expect(document.body.textContent).toContain("Open gaps\nEach of the three lists has at least one item in the brief.");
    expect(screen.getByText(/Récapitulatif/)).toBeTruthy();
  });

  it("retains each mode's raw unsent inputs across switches without starting a run", async () => {
    const r = routesFor(IDS.draft);
    const made = makeClientCapturingRequests({
      ...bothModesRoutes(draftOutput()),
      [r.QUOTA]: Array.from({ length: 9 }, () => quotaResponse(IDS.draft)),
    });
    const { unmount } = render(<AcceptanceBuilderProduct client={made.client} />);
    const draft = "  Draft brief A\nLine two  ";
    fireEvent.change(await screen.findByLabelText("Client brief"), { target: { value: draft } });

    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    const finished = await screen.findByLabelText<HTMLTextAreaElement>("Finished work");
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("");
    expect(finished.value).toBe("");
    fireEvent.change(screen.getByLabelText("Client brief"), { target: { value: "Check brief B" } });
    fireEvent.change(finished, { target: { value: "Delivery B" } });

    fireEvent.click(screen.getByRole("radio", { name: "Draft criteria" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Client brief")).value).toBe(draft);
    expect(screen.queryByLabelText("Finished work")).toBeNull();

    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Finished work")).value).toBe("Delivery B");
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("Check brief B");
    fireEvent.change(screen.getByLabelText("Finished work"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("radio", { name: "Draft criteria" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Client brief")).value).toBe(draft);
    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Finished work")).value).toBe("");
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("Check brief B");

    unmount();
    render(<AcceptanceBuilderProduct client={made.client} />);
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Client brief")).value).toBe("");
    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Finished work")).value).toBe("");
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("");
    expect(made.calls.filter((c) => c.key.endsWith("/start"))).toHaveLength(0);
    expect(made.calls.filter((c) => c.key.startsWith("GET /v1/scenario-sessions/"))).toHaveLength(0);
  });

  it("New task clears only the active mode's retained inputs", async () => {
    const r = routesFor(IDS.draft);
    const made = makeClientCapturingRequests({
      ...bothModesRoutes(draftOutput()),
      [r.QUOTA]: Array.from({ length: 10 }, () => quotaResponse(IDS.draft)),
    });
    render(<AcceptanceBuilderProduct client={made.client} />);
    fireEvent.change(await screen.findByLabelText("Client brief"), { target: { value: "Draft brief A" } });
    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    fireEvent.change(await screen.findByLabelText("Finished work"), { target: { value: "Delivery B" } });
    fireEvent.change(screen.getByLabelText("Client brief"), { target: { value: "Check brief B" } });
    fireEvent.click(screen.getByRole("radio", { name: "Draft criteria" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Client brief")).value).toBe("Draft brief A");
    fireEvent.click(screen.getByRole("button", { name: "Draft criteria" }));
    fireEvent.click(await screen.findByRole("button", { name: "New task" }));
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("");

    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Finished work")).value).toBe("Delivery B");
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("Check brief B");
    fireEvent.click(screen.getByRole("radio", { name: "Draft criteria" }));
    expect((await screen.findByLabelText<HTMLTextAreaElement>("Client brief")).value).toBe("");
    expect(made.calls.filter((c) => c.key.endsWith("/start"))).toHaveLength(1);
  });

  it("attaches once: a mode round trip does not re-poll or re-report the handoff session", async () => {
    const events: ProductRunEvent[] = [];
    const base = routes("draft", draftOutput());
    const r = routesFor(IDS.draft);
    // Each remount boots again: give the boot routes a second response.
    const made = makeClientCapturingRequests({
      ...base,
      [r.RUNTIME_CONFIG]: [
        runtimeConfigResponse(IDS.draft, { scenario_ids: [IDS.draft.scenarioId, IDS.check.scenarioId], scenarios: [IDS.draft, IDS.check].map((ids) => ({
          scenario_id: ids.scenarioId,
          version: 1,
          allowed_next_actions: ["copy_result"],
          input_renderer_hint: { renderer: "json_schema", schema_ref: `${ids.productId}.input_v1`, schema_version: 1 },
          output_renderer_hint: { renderer: "json_schema", schema_ref: `${ids.productId}.output_v1`, schema_version: 1 },
        })) }),
      ],
      [r.GUEST_IDENTITY]: [guestIdentityResponse(), guestIdentityResponse(), guestIdentityResponse()],
      [r.QUOTA]: [quotaResponse(IDS.draft), quotaResponse(IDS.draft), quotaResponse(IDS.draft)],
    });
    const ended = vi.fn();
    render(<AcceptanceBuilderProduct client={made.client} attachSessionId="session_1" onEvent={(e) => events.push(e)} onAttachEnd={ended} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "New task" })).toBeTruthy());
    expect(screen.getByLabelText<HTMLTextAreaElement>("Client brief").value).toBe("");
    expect(made.calls.filter((c) => c.key.endsWith("/start"))).toHaveLength(0);

    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    await waitFor(() => expect(screen.getByLabelText("Finished work")).toBeTruthy());
    fireEvent.click(screen.getByRole("radio", { name: "Draft criteria" }));
    await waitFor(() => expect(screen.getByLabelText("Client brief")).toBeTruthy());

    expect(screen.queryByRole("button", { name: "New task" })).toBeNull();
    // Leaving the attached result is reported once, so the route stops restoring it on reload.
    expect(ended).toHaveBeenCalledTimes(1);
    expect(made.calls.filter((c) => c.key === "GET /v1/scenario-sessions/session_1")).toHaveLength(2);
    expect(events.filter((e) => e.type === "scenario_completed")).toHaveLength(1);
  });

  it("keeps the mode switch blocked when the attached session's poll fails ambiguously, and Try again finishes the same session", async () => {
    const r = routesFor(IDS.draft);
    const made = makeClientCapturingRequests({
      ...bothModesRoutes(draftOutput()),
      [r.SESSION]: [errorResponse(500, "internal_error"), sessionResponse({ scenario_id: IDS.draft.scenarioId }), sessionResponse({ scenario_id: IDS.draft.scenarioId })],
    });
    render(<AcceptanceBuilderProduct client={made.client} attachSessionId="session_1" />);
    await waitFor(() => expect(screen.getByRole("button", { name: /try again/i })).toBeTruthy());
    expect((screen.getByRole("radio", { name: "Check deliverable" }) as HTMLInputElement).disabled).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: "New task" })).toBeTruthy());
    expect((screen.getByRole("radio", { name: "Check deliverable" }) as HTMLInputElement).disabled).toBe(false);
    expect(made.calls.filter((c) => c.key === "GET /v1/scenario-sessions/session_1")).toHaveLength(3);
    expect(made.calls.some((c) => c.key.endsWith("/start"))).toBe(false);
  });

  it.each([
    ["throws synchronously", () => { throw new Error("handler broke"); }],
    ["rejects asynchronously", () => Promise.reject(new Error("handler broke")) as unknown as void],
  ])("still switches mode when the event handler %s", async (_name, handler) => {
    const made = makeClientCapturingRequests(bothModesRoutes(draftOutput()));
    render(<AcceptanceBuilderProduct client={made.client} attachSessionId="session_1" onEvent={handler} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "New task" })).toBeTruthy());

    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    await waitFor(() => expect(screen.getByLabelText("Finished work")).toBeTruthy());
  });

  it("keeps the mode switch locked while the attached session is still booting, and releases it once it started", async () => {
    const r = routesFor(IDS.draft);
    const { client, resolveDeferred } = makeClientWithDeferredRoute(routes("draft", draftOutput()), r.RUNTIME_CONFIG);
    render(<AcceptanceBuilderProduct client={client} attachSessionId="session_1" />);

    // Runtime config / identity still loading: the paid-for session has not started polling yet.
    const checkMode = screen.getByRole("radio", { name: "Check deliverable" }) as HTMLInputElement;
    expect(checkMode.disabled).toBe(true);

    resolveDeferred(bothModesConfig());
    await waitFor(() => expect(screen.getByRole("button", { name: "New task" })).toBeTruthy());
    expect(checkMode.disabled).toBe(false);
  });

  /** The route's real wiring: `useAttachSession` persists the id per tab and its callbacks forget it. */
  function Harness({ client }: { client: PlatformApiClient }) {
    const attach = useAttachSession("acceptance_builder", "session_1");
    return <AcceptanceBuilderProduct client={client} {...attach} />;
  }


  it("releases the lock when the boot of an attached session fails, and keeps the persisted session (a reload retries it)", async () => {
    const r = routesFor(IDS.draft);
    const { client, resolveDeferred } = makeClientWithDeferredRoute(bothModesRoutes(draftOutput()), r.RUNTIME_CONFIG);
    render(<Harness client={client} />);
    const checkMode = screen.getByRole("radio", { name: "Check deliverable" }) as HTMLInputElement;
    expect(checkMode.disabled).toBe(true); // booting
    await waitFor(() => expect(readAttachSessionId("acceptance_builder")).toBe("session_1"));

    resolveDeferred(errorResponse(500, "internal_error"));
    await waitFor(() => expect(screen.getByText(/unavailable right now/i)).toBeTruthy());
    expect(checkMode.disabled).toBe(false); // nothing is running: not locked for good

    fireEvent.click(checkMode);
    // The attach never began, so nothing forgot the paid-for session: a reload still has it.
    expect(readAttachSessionId("acceptance_builder")).toBe("session_1");
  });

  it("forgets the persisted session when own work's result replaces the attached one on screen (not at submit)", async () => {
    const r = routesFor(IDS.draft);
    const output = draftOutput();
    const made = makeClientCapturingRequests({
      ...bothModesRoutes(output),
      [r.START]: [startResponse()],
      [r.SESSION]: Array.from({ length: 3 }, () => sessionResponse({ scenario_id: IDS.draft.scenarioId })),
      [r.RESULT]: [resultResponse(IDS.draft, { output }), resultResponse(IDS.draft, { output })],
    });
    render(<Harness client={made.client} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "New task" })).toBeTruthy());
    expect(readAttachSessionId("acceptance_builder")).toBe("session_1");

    // Typing alone leaves it (the attached result is still on screen) ...
    fireEvent.change(screen.getByLabelText("Client brief"), { target: { value: "My own brief." } });
    expect(readAttachSessionId("acceptance_builder")).toBe("session_1");
    // ... and so does starting the run: it is forgotten once the own result replaced the attached one.
    fireEvent.click(screen.getByRole("button", { name: /Draft criteria/ }));
    await waitFor(() => expect(readAttachSessionId("acceptance_builder")).toBeUndefined());
  });

  it("forgets the persisted session on a mode switch only once the attached result was shown", async () => {
    const made = makeClientCapturingRequests(bothModesRoutes(draftOutput()));
    render(<Harness client={made.client} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "New task" })).toBeTruthy());
    expect(readAttachSessionId("acceptance_builder")).toBe("session_1");

    fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
    await waitFor(() => expect(screen.getByLabelText("Finished work")).toBeTruthy());
    expect(readAttachSessionId("acceptance_builder")).toBeUndefined();
  });

  it("does not show an attached check session as a draft result", async () => {
    const made = makeClientCapturingRequests(routes("draft", checkOutput()));
    render(<AcceptanceBuilderProduct client={made.client} attachSessionId="session_1" />);
    await waitFor(() => expect(screen.getByText(/went wrong drafting/i)).toBeTruthy());
  });

  it.each(["draft", "check"] as const)("restores an attached %s session in its own mode", async (mode) => {
    const made = makeClientCapturingRequests(routes(mode, mode === "draft" ? draftOutput() : checkOutput()));
    render(<AcceptanceBuilderProduct client={made.client} attachSessionId="session_1" />);
    await screen.findByRole("button", { name: "New task" });
    expect((screen.getByRole("radio", { name: mode === "draft" ? "Draft criteria" : "Check deliverable" }) as HTMLInputElement).checked).toBe(true);
    expect(made.calls.some((c) => c.key.endsWith("/start"))).toBe(false);
    if (mode === "check") {
      const finding = await screen.findByRole("listitem");
      expect(finding.textContent).toBe(checkOutput().comparison.rationale);
      expect(finding.closest("details")).toBeNull();
    }
  });

  it("switches mode, and disables the switch while a run is active", async () => {
    const made = makeClientCapturingRequests(bothModesRoutes(draftOutput()));
    render(<AcceptanceBuilderProduct client={made.client} />);
    await waitFor(() => expect(screen.getByLabelText("Client brief")).toBeTruthy());
    expect(screen.queryByLabelText("Finished work")).toBeNull();

    fireEvent.change(screen.getByLabelText("Client brief"), { target: { value: "Issue certificates." } });
    fireEvent.click(screen.getByRole("button", { name: "Draft criteria" }));
    const checkMode = screen.getByRole("radio", { name: "Check deliverable" }) as HTMLInputElement;
    await waitFor(() => expect(checkMode.disabled).toBe(true));
    await waitFor(() => expect(screen.getByRole("button", { name: "New task" })).toBeTruthy());
    expect(checkMode.disabled).toBe(false);
  });
});


it.each(["pending-exhausted", "known-exhausted", "pending-available"] as const)("retains %s product quota across a real mode remount", async (state) => {
  const exhausted = state !== "pending-available";
  const r = routesFor(IDS.draft);
  const checkRoutes = routesFor(IDS.check);
  const routed = makeClientWithDeferredCalls({
    ...bothModesRoutes(draftOutput()),
    [checkRoutes.START]: [startResponse()],
    [r.SESSION]: [sessionResponse({ scenario_id: IDS.draft.scenarioId }), sessionResponse({ scenario_id: IDS.check.scenarioId })],
    [r.RESULT]: [resultResponse(IDS.draft, { output: draftOutput() }), resultResponse(IDS.check, { output: checkOutput() })],
  }, { [r.QUOTA]: 5 });
  const product = getRegisteredProduct("acceptance_builder")!;
  render(<ProductPageShell product={product} client={routed.client} />);
  fireEvent.change(await screen.findByLabelText("Client brief"), { target: { value: "Create course certificates." } });
  await act(async () => routed.resolveCall(r.QUOTA, 0, quotaResponse(IDS.draft, { used_count: 2, remaining_count: 1 })));
  fireEvent.click(screen.getByRole("button", { name: "Draft criteria" }));
  await screen.findByRole("button", { name: "Copy" });
  if (state === "known-exhausted") {
    await act(async () => routed.resolveCall(r.QUOTA, 2, quotaResponse(IDS.draft, {
      used_count: 3, remaining_count: 0, exhausted: true,
    })));
    await screen.findByText("0 of 3 runs remaining.");
  }
  fireEvent.click(screen.getByRole("radio", { name: "Check deliverable" }));
  const deliverable = await screen.findByLabelText("Finished work");
  fireEvent.change(screen.getByLabelText("Client brief"), { target: { value: "Create course certificates." } });
  fireEvent.change(deliverable, { target: { value: "Completed certificate template." } });
  const button = screen.getByRole("button", { name: "Check deliverable" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.submit(screen.getByRole("form"));
  await act(async () => {});
  expect(routed.calls.filter((call) => call.key === checkRoutes.START)).toHaveLength(0);
  if (state !== "known-exhausted") {
    expect(routed.calls.filter((call) => call.key === r.QUOTA)).toHaveLength(3);
    await act(async () => routed.resolveCall(r.QUOTA, 2, quotaResponse(IDS.draft, {
      used_count: exhausted ? 3 : 2, remaining_count: exhausted ? 0 : 1, exhausted,
    })));
  } else {
    // A failed advisory refresh on the new mode must preserve the known zero.
    await act(async () => routed.resolveCall(r.QUOTA, 3, errorResponse(503, "temporarily_unavailable")));
  }
  await screen.findByText(`${exhausted ? 0 : 1} of 3 runs remaining.`);
  expect(button.disabled).toBe(exhausted);
  fireEvent.submit(screen.getByRole("form"));
  await act(async () => {});
  expect(routed.calls.filter((call) => call.key === checkRoutes.START)).toHaveLength(exhausted ? 0 : 1);
  if (!exhausted) await screen.findByRole("button", { name: "Copy" });
});
