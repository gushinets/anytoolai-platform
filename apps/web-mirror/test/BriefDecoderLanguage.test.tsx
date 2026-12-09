import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { BriefDecoderProduct } from "../src/products/briefDecoder/BriefDecoderProduct";
import { BriefDecoderResultView } from "../src/products/briefDecoder/BriefDecoderResult";
import { BRIEF_DECODER_MESSAGES } from "../src/products/briefDecoder/messages";
import { extractBriefDecoderResult } from "../src/products/briefDecoder/parseBriefDecoder";
import { LOCALE_STORAGE_KEY } from "../src/i18n/localeStorage";
import {
  guestIdentityResponse, makeClient, quotaResponse, resultResponse, routesFor,
  runtimeConfigResponse, sessionResponse, startResponse,
} from "./fixtures/platformResponses";
import { makeRender } from "./support/renderWithI18n";
import { briefDocumentForDisplay } from "../src/products/briefDecoder/presentation";
import { LOCALES } from "../src/i18n";
import { LanguageSwitcher } from "../src/i18n/LanguageSwitcher";

const fixtures = JSON.parse(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../../tests/fixtures/brief_language_eval/canonical.json"), "utf8")) as Record<string, Record<string, unknown>>;
const render = makeRender(BRIEF_DECODER_MESSAGES);
afterEach(() => { cleanup(); window.localStorage.clear(); });

const summaryTitles = {
  ru: ["Обзор проекта", "Ключевые детали", "Пробелы и риски", "Вопросы клиенту"],
  es: ["Resumen del proyecto", "Detalles clave", "Información faltante y riesgos", "Preguntas para el cliente"],
  en: ["Project overview", "Key details", "Gaps and risks", "Questions to ask"],
} as const;

function expectTitles(heading: string, titles: readonly string[], language: string) {
  const summary = screen.getByRole("region", { name: heading });
  const headings = within(summary).getAllByText((text) => titles.some((title) => title === text));
  expect(headings.map((node) => node.textContent)).toEqual(titles);
  expect(headings.map((node) => node.getAttribute("lang"))).toEqual(titles.map(() => language));
  expect(within(summary).getByRole("heading").getAttribute("lang")).toBeNull();
  return within(summary);
}

it.each([
  { locale: "ru", tag: "RU-ru", prefix: "Результаты:" },
  { locale: "es", tag: "eS-MX", prefix: "Entregables:" },
  { locale: "en", tag: "en", prefix: "Deliverables:" },
] as const)("renders the four $locale summary titles in canonical order", ({ locale, tag, prefix }) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  const result = extractBriefDecoderResult(fixtures[`ANY761-BD-${locale.toUpperCase()}-basic`]!, {
    analysis_language: tag, ready: false,
  })!;
  render(<BriefDecoderResultView result={result} onCopy={vi.fn()} />);
  const summary = expectTitles(BRIEF_DECODER_MESSAGES[locale].result.document, summaryTitles[locale], locale);
  expect(summary.getByText((text) => text.startsWith(prefix))).toBeTruthy();
  if (locale !== "en") {
    for (const title of summaryTitles.en) expect(summary.queryByText(title, { exact: true })).toBeNull();
  }
});

it.each(["ru", "es", "en"] as const)("localizes fallback empty states and titles in %s", (locale) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  const result = extractBriefDecoderResult(fixtures[`ANY761-BD-${locale.toUpperCase()}-basic`]!, {
    analysis_language: null, ready: true,
  })!;
  result.brief = { values: { project_goal: "Goal", deliverables: ["PDF"], deadline: "Friday", budget: "500 EUR", target_audience: "Readers", constraints: ["One page"] }, missingFields: [] };
  result.issues = [];
  result.questions = [];
  render(<BriefDecoderResultView result={result} onCopy={vi.fn()} />);
  const messages = BRIEF_DECODER_MESSAGES[locale];
  const summary = expectTitles(messages.result.document, summaryTitles[locale], locale);
  expect(summary.getByText(messages.result.noIssues)).toBeTruthy();
  expect(summary.getByText(messages.result.noQuestions)).toBeTruthy();
  expect(screen.queryByRole("button", { name: messages.copy.questions })).toBeNull();
});

it.each(["ru", null, "ja", undefined])("preserves authored sections and ignores stale titles for %s", (tag) => {
  const result = extractBriefDecoderResult(fixtures["ANY761-BD-RU-borscht"]!,
    tag === undefined ? undefined : { analysis_language: tag, ready: false })!;
  const quoted = 'Клиент написал: "Project overview"\nPDF only';
  result.document.sections[0] = { id: "overview", title: "Stale", content: quoted };
  result.document.sections.push(
    { id: "toString", title: "Custom title", content: quoted },
    { title: "No ID", content: quoted },
  );
  const original = structuredClone(result);
  const displayed = briefDocumentForDisplay(result, "ru");
  expect(displayed.sections.slice(0, 4).map(({ title }) => title)).toEqual(summaryTitles.ru);
  expect(displayed.sections.slice(4)).toEqual(original.document.sections.slice(4));
  if (tag === "ru" || tag === undefined) {
    expect(displayed.sections.map(({ content }) => content)).toEqual(original.document.sections.map(({ content }) => content));
  }
  if (tag === undefined) expect(displayed.summary).toBe(original.document.summary);
  expect(result).toEqual(original);
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "ru");
  render(<BriefDecoderResultView result={result} onCopy={vi.fn()} />);
  const summary = expectTitles(BRIEF_DECODER_MESSAGES.ru.result.document, summaryTitles.ru, "ru");
  for (const title of ["Custom title", "No ID"]) {
    const heading = summary.getByText(title);
    expect(heading.getAttribute("lang")).toBe("");
    expect(heading.nextElementSibling?.getAttribute("lang")).toBeNull();
  }
  const readiness = tag === undefined ? original.document.summary : BRIEF_DECODER_MESSAGES.ru.result.notReady;
  expect(summary.getByText(readiness).getAttribute("lang")).toBe(tag === undefined ? "" : "ru");
});

for (const [locale, copyLabel] of [["ru", "Скопировать"], ["en", "Copy"], ["es", "Copiar"]] as const) {
  it(`Russian recipe: ${locale} UI copies the structured result verbatim`, async () => {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
    const result = extractBriefDecoderResult(fixtures["ANY761-BD-RU-borscht"]!);
    expect(result).not.toBeNull();
    const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
    render(<BriefDecoderResultView result={result!} onCopy={onCopy} />);
    fireEvent.click(screen.getByRole("button", { name: copyLabel }));
    await waitFor(() => expect(onCopy).toHaveBeenCalledTimes(1));
    const copy = onCopy.mock.calls[0]![0];
    for (const value of Object.values(result!.brief.values)) {
      for (const item of Array.isArray(value) ? value : [value]) expect(copy).toContain(item);
    }
    for (const question of result!.questions) expect(copy).toContain(question.question);
    expect(copy).not.toContain(result!.document.summary);
    expect(copy.startsWith(`${BRIEF_DECODER_MESSAGES[locale].result.brief}\n`)).toBe(true);
  });
}

it("updates a visible missing-task hint in every locale while keeping the Russian draft", async () => {
  const ids = { productId: "brief_decoder", scenarioId: "brief_decoder.decode_v1" } as const;
  const routes = routesFor(ids);
  const { client, calls } = makeClient({
    [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
    [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
    [routes.QUOTA]: [quotaResponse(ids)],
    [routes.START]: [startResponse()],
    [routes.SESSION]: [sessionResponse()],
    [routes.RESULT]: [resultResponse(ids, {
      output: {
        ...fixtures["ANY761-BD-RU-borscht"],
        issues: [{ category: "missing_task_description", severity: "high", description: "Нет задачи клиента." }],
      },
    })],
  });
  const brief = "Рецепт борща: свёкла, капуста, говядина. Варить два часа.";
  render(<BriefDecoderProduct client={client} />);
  const field = await screen.findByLabelText<HTMLTextAreaElement>("Client brief");
  const switcher = screen.getByRole("combobox", { name: "Language" });
  fireEvent.change(field, { target: { value: brief } });
  fireEvent.click(screen.getByRole("button", { name: "Decode brief" }));
  await screen.findByText(BRIEF_DECODER_MESSAGES.en.validation.missing_task_description);

  const translations = new Set<string>();
  for (const locale of LOCALES) {
    fireEvent.change(switcher, { target: { value: locale } });
    const message = BRIEF_DECODER_MESSAGES[locale].validation.missing_task_description;
    translations.add(message);
    const hint = await screen.findByText(message);
    expect(hint.getAttribute("role")).toBe("alert");
    expect(field.getAttribute("aria-describedby")?.split(" ")).toContain(hint.id);
    expect(field.value).toBe(brief);
  }
  expect(translations.size).toBe(LOCALES.length);
  expect(calls.filter((call) => call.key === routes.START)).toHaveLength(1);
});

it.each(LOCALES)("copies Russian questions unchanged with %s action labels", async (locale) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  const result = extractBriefDecoderResult(fixtures["ANY761-BD-RU-borscht"]!)!;
  const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
  const labels = BRIEF_DECODER_MESSAGES[locale].copy;
  render(<BriefDecoderResultView result={result} onCopy={onCopy} />);
  fireEvent.click(screen.getByRole("button", { name: labels.questions }));
  expect(await screen.findByRole("button", { name: labels.questionsCopied })).toBeTruthy();
  expect(onCopy).toHaveBeenCalledExactlyOnceWith(result.questions.map(({ question }) => question).join("\n"));
});

it("keeps the authored questions unchanged when the UI locale is switched", async () => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");
  const result = extractBriefDecoderResult(fixtures["ANY761-BD-RU-borscht"]!)!;
  const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
  render(<><LanguageSwitcher /><BriefDecoderResultView result={result} onCopy={onCopy} /></>);
  fireEvent.click(screen.getByRole("button", { name: "Copy questions" }));
  await screen.findByRole("button", { name: "Questions copied" });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "ru" } });
  fireEvent.click(await screen.findByRole("button", { name: "Вопросы скопированы" }));
  await screen.findByRole("button", { name: "Вопросы скопированы" });
  const expected = result.questions.map(({ question }) => question).join("\n");
  expect(onCopy.mock.calls).toEqual([[expected], [expected]]);
});

it.each(["ru", null] as const)("keeps the completed session and switches only UI-owned wording (%s)", async (tag) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "ru");
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  const ids = { productId: "brief_decoder", scenarioId: "brief_decoder.decode_v1" } as const;
  const routes = routesFor(ids);
  const output = fixtures["ANY761-BD-RU-basic"]!;
  const { client, calls } = makeClient({
    [routes.RUNTIME_CONFIG]: [runtimeConfigResponse(ids)],
    [routes.GUEST_IDENTITY]: [guestIdentityResponse()],
    [routes.QUOTA]: Array.from({ length: 5 }, () => quotaResponse(ids)),
    [routes.START]: [startResponse()],
    [routes.SESSION]: [sessionResponse()],
    [routes.RESULT]: [resultResponse(ids, { output, presentation: { analysis_language: tag, ready: false } })],
    [routes.NEXT_ACTION]: Array.from({ length: 4 }, () => sessionResponse()),
  });
  render(<BriefDecoderProduct client={client} />);
  fireEvent.change(await screen.findByLabelText("Бриф клиента"), { target: { value: "Напишите статью." } });
  fireEvent.click(screen.getByRole("button", { name: "Разобрать бриф" }));
  await screen.findByRole("button", { name: "Скопировать" });
  const ru = BRIEF_DECODER_MESSAGES.ru;
  const en = BRIEF_DECODER_MESSAGES.en;
  expectTitles(ru.result.document, summaryTitles.ru, "ru");
  const before = screen.getByRole("region", { name: ru.result.document }).textContent;
  fireEvent.click(screen.getByRole("button", { name: ru.copy.questions }));
  await screen.findByRole("button", { name: ru.copy.questionsCopied });
  fireEvent.click(screen.getByRole("button", { name: "Скопировать" }));
  await screen.findByRole("button", { name: "Скопировано" });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "en" } });
  await screen.findByRole("region", { name: en.result.document });
  const summary = expectTitles(en.result.document, tag ? summaryTitles.ru : summaryTitles.en, tag ?? "en");
  expect(summary.getByText((tag ? ru : en).result.notReady).getAttribute("lang")).toBe(tag ?? "en");
  if (tag) {
    expect(screen.getByRole("region", { name: en.result.document }).textContent).toBe(before!.replace(ru.result.document, en.result.document));
  } else {
    expect(summary.getByText(en.result.notReady)).toBeTruthy();
    expect(summary.getByText((text) => text.startsWith("Deliverables:"))).toBeTruthy();
  }
  fireEvent.click(screen.getByRole("button", { name: /^(Copy questions|Questions copied)$/ }));
  await waitFor(() => expect(writeText).toHaveBeenCalledTimes(3));
  fireEvent.click(screen.getByRole("button", { name: /^(Copy|Copied)$/ }));
  await waitFor(() => expect(writeText).toHaveBeenCalledTimes(4));
  expect(writeText.mock.calls[0]).toEqual(writeText.mock.calls[2]);
  expect(writeText.mock.calls[1]![0]).toMatch(/^Бриф\n/);
  expect(writeText.mock.calls[3]![0]).toMatch(/^Brief\n/);
  expect(calls.filter((call) => call.key === routes.START)).toHaveLength(1);
  expect(calls.filter((call) => call.key === routes.RESULT)).toHaveLength(1);
});
