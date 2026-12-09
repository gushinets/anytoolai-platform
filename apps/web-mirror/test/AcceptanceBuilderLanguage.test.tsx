import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AcceptanceBuilderResultView } from "../src/products/acceptanceBuilder/AcceptanceBuilderResult";
import { ACCEPTANCE_BUILDER_MESSAGES } from "../src/products/acceptanceBuilder/messages";
import { ISSUE_CATEGORIES, composeCopyText, extractCheckResult, extractDraftResult } from "../src/products/acceptanceBuilder/parseAcceptanceBuilder";
import { WORDS } from "../src/products/acceptanceBuilder/presentation";
import { LOCALE_STORAGE_KEY } from "../src/i18n/localeStorage";
import { makeRender } from "./support/renderWithI18n";
import { LanguageSwitcher } from "../src/i18n/LanguageSwitcher";

const fixtures = JSON.parse(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../../tests/fixtures/brief_language_eval/canonical.json"), "utf8")) as Record<string, Record<string, unknown>>;
const render = makeRender(ACCEPTANCE_BUILDER_MESSAGES);
afterEach(() => { cleanup(); window.localStorage.clear(); });

for (const [language, expected] of [["RU", "В брифе указаны все три списка."], ["ES", "El encargo especifica las tres listas."], ["EN", "The brief states all three lists."]] as const) {
  for (const mode of ["D", "C"] as const) {
    it(`${language} ${mode}: English UI copies analysis-language prose and ignores untrusted recap`, async () => {
      window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");
      const output = structuredClone(fixtures[`ANY761-AB-${mode}-${language}-basic`]!);
      output.document = { summary: "UNTRUSTED false verdict", sections: [{ title: "wrong", content: "All lists are missing. UNTRUSTED" }] };
      const result = mode === "C" ? extractCheckResult(output) : extractDraftResult(output);
      expect(result).not.toBeNull();
      const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
      render(<AcceptanceBuilderResultView result={result!} onCopy={onCopy} />);
      fireEvent.click(screen.getByText("Structured recap"));
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
      await waitFor(() => expect(onCopy).toHaveBeenCalledWith(composeCopyText(result!)));
      const copy = onCopy.mock.calls[0]![0];
      expect(copy).toContain(mode === "C" ? expected : WORDS[language.toLowerCase()]!.listsPresent);
      expect(copy).toContain('Ready to ship');
      expect(copy).not.toContain("UNTRUSTED");
      expect(screen.queryByText(/UNTRUSTED/)).toBeNull();
      if (language !== "EN") {
        expect(copy).not.toContain("The brief states");
        expect(copy).not.toContain("Verdict: does not meet expectations");
        expect(copy).not.toContain("the client should confirm");
      }
      if (mode === "C") expect(copy).toContain(language === "RU" ? "Вердикт: не соответствует ожиданиям." : language === "ES" ? "Veredicto: no cumple las expectativas." : "Verdict: does not meet expectations.");
    });
  }
  it(`${language}: missing lists and recap derive solely from missing_fields`, () => {
    const output = structuredClone(fixtures[`ANY761-AB-D-${language}-weak`]!);
    output.document = { summary: "All lists provided", sections: [] };
    const result = extractDraftResult(output)!;
    const copy = composeCopyText(result);
    expect(result.document.summary).not.toContain("All lists provided");
    expect(copy).toContain(WORDS[language.toLowerCase()]!.missing);
    expect(copy).toContain(WORDS[language.toLowerCase()]!.confirm);
    expect(copy).not.toContain(expected);
  });
}

const missingFormat = {
  category: "missing_information", severity: "medium",
  description: "Формат файла не согласован.", evidence: "The file format is undecided.",
};
const formatQuestion = {
  category: "missing_information", priority: "medium", source_issue_index: 0,
  question: "Какой формат файла нужен?", rationale: "Формат нужно согласовать.",
};
const authoredGap = "- Не хватает сведений: Формат файла не согласован.\n  Из брифа: The file format is undecided.";
const structuredGaps = "- критерии приёмки: клиенту следует подтвердить.\n- допущения: клиенту следует подтвердить.\n- результаты работы: клиенту следует подтвердить.";

it.each([
  { name: "no gaps", issues: [], questions: [], expected: "Каждый из трёх списков содержит хотя бы один пункт из брифа.", lang: "ru" },
  { name: "authored evidence", issues: [missingFormat], questions: [], expected: authoredGap, lang: null },
  { name: "structured and authored gaps", fixture: "weak", issues: [missingFormat], questions: [], expected: `${structuredGaps}\n${authoredGap}`, lang: null },
  { name: "authored description without evidence", issues: [{ ...missingFormat, description: "The file format is undecided.", evidence: undefined }], questions: [], expected: "- Не хватает сведений: The file format is undecided.", lang: null },
  { name: "question count overrides authored gaps", issues: [missingFormat], questions: [formatQuestion], expected: "Вопросы клиенту: 1", expectedGap: authoredGap, lang: "ru" },
  { name: "risk count overrides authored gaps", issues: [missingFormat, { category: "scope_risk", severity: "medium", description: "Scope is unclear." }], questions: [], expected: "Риски и противоречия: 1", expectedGap: authoredGap, lang: "ru" },
  { name: "historical missing evidence overrides authored gaps", issues: [{ ...missingFormat, evidence: "\ufeff" }], questions: [], expected: "Сохранённый черновик неполон", expectedGap: authoredGap.replace("The file format is undecided.", "Текст отсутствует в сохранённом черновике."), lang: "ru" },
])("Draft summary language follows its source: $name", async ({ issues, questions, expected, lang, fixture = "basic", expectedGap = expected }) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");
  const result = extractDraftResult({ ...fixtures[`ANY761-AB-D-RU-${fixture}`], issues, questions })!;
  expect(result.document.summary).toBe(expected);
  const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
  render(<><LanguageSwitcher /><AcceptanceBuilderResultView result={result} onCopy={onCopy} /></>);
  const recap = screen.getByText("Structured recap");
  fireEvent.click(recap);
  const details = within(recap.closest("details")!);
  const paragraph = details.getByText((_text, node) => node?.textContent === expected, { selector: "p" });
  expect(paragraph.textContent).toBe(expected);
  expect(paragraph.getAttribute("lang")).toBe(lang);
  expect(paragraph.closest("[lang]")?.getAttribute("lang")).toBe(lang ?? "en");
  expect(details.getByText("Открытые вопросы").getAttribute("lang")).toBe("ru");
  expect(result.document.sections.at(-1)?.content).toBe(expectedGap);
  expect(details.getByText((_text, node) => node?.textContent === expectedGap, { selector: "div" }).textContent).toBe(expectedGap);
  fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  await waitFor(() => expect(onCopy).toHaveBeenCalledWith(composeCopyText(result)));
  expect(onCopy.mock.calls[0]![0]).toContain(`Открытые вопросы\n${expectedGap}`);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "es" } });
  expect(paragraph.getAttribute("lang")).toBe(lang);
  expect(paragraph.closest("[lang]")?.getAttribute("lang")).toBe(lang ?? "es");
  expect(details.getByText("Открытые вопросы").getAttribute("lang")).toBe("ru");
});

it("uses the declared analysis override and regional tag, independently of UI", () => {
  const output = structuredClone(fixtures["ANY761-AB-C-RU-basic"]!) as { extracted: { values: { analysis_language: string } } };
  output.extracted.values.analysis_language = "es-MX";
  const result = extractCheckResult(output)!;
  expect(composeCopyText(result)).toContain("Veredicto: no cumple las expectativas.");
});

it("preserves unknown-language prose without English fallback sentences", () => {
  const output = { extracted: { values: { analysis_language: "ja", deliverables: ["報告書"] }, missing_fields: ["acceptance_criteria", "assumptions"] } };
  const result = extractDraftResult(output)!;
  expect(composeCopyText(result)).toContain("報告書");
  expect(composeCopyText(result)).not.toContain("Not specified in the brief");
  expect(composeCopyText(result)).not.toContain("the client should confirm");
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "ru");
  render(<AcceptanceBuilderResultView result={result} onCopy={vi.fn()} />);
  const recap = screen.getByText(ACCEPTANCE_BUILDER_MESSAGES.ru.result.recap);
  fireEvent.click(recap);
  const details = within(recap.closest("details")!);
  for (const { title } of result.document.sections) {
    expect(details.getByText(title).getAttribute("lang")).toBe("");
  }
  expect(details.getByText("報告書", { exact: false }).getAttribute("lang")).toBeNull();
  expect(details.getByText((_text, node) => node?.textContent === result.document.summary, { selector: "p" }).getAttribute("lang")).toBe("");
});

it("shows neutral Check labels with the original finding when analysis wording is unavailable", () => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");
  const output = structuredClone(fixtures["ANY761-AB-C-RU-basic"]!) as {
    extracted: { values: { analysis_language: string } };
    comparison: { rationale: string };
  };
  output.extracted.values.analysis_language = "ja";
  output.comparison.rationale = "報告書が提出されていません。";
  const result = extractCheckResult(output)!;
  render(<AcceptanceBuilderResultView result={result} onCopy={() => Promise.resolve(true)} />);
  expect(screen.getByText("verdict: ✗.").getAttribute("lang")).toBe("");
  expect(screen.getByText("verdict: ✗.").nextElementSibling?.textContent).toBe(output.comparison.rationale);
  const recap = screen.getByText("Structured recap");
  fireEvent.click(recap);
  for (const { title } of result.document.sections) {
    expect(within(recap.closest("details")!).getByText(title).getAttribute("lang")).toBe("");
  }
  expect(composeCopyText(result)).toMatch(`verdict: ✗.\n- ${output.comparison.rationale}\n\nscope_coverage:`);
});

it.each([undefined, "", 42])("rejects missing or invalid analysis language: %s", (language) => {
  const output = structuredClone(fixtures["ANY761-AB-D-RU-basic"]!) as { extracted: { values: Record<string, unknown> } };
  output.extracted.values.analysis_language = language;
  expect(extractDraftResult(output)).toBeNull();
});

const languageTags = JSON.parse(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../../tests/fixtures/brief_language_eval/language_tags.json"), "utf8")) as { accepted: string[]; rejected: string[] };
for (const [language, tag] of [["RU", "RU-ru"], ["EN", "En-us"], ["ES", "eS-mX"]] as const) {
  for (const [mode, parse] of [["D", extractDraftResult], ["C", extractCheckResult]] as const) {
    for (const locale of ["ru", "en", "es"] as const) {
      it(`${mode} ${tag}: recap and Copy ignore tag casing and ${locale} UI`, async () => {
        window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
        const output = structuredClone(fixtures[`ANY761-AB-${mode}-${language}-basic`]!) as { extracted: { values: Record<string, unknown> } };
        const baseline = parse(output)!;
        output.extracted.values.analysis_language = tag;
        const result = parse(output)!;
        expect(result.analysisLanguage).toBe(tag);
        expect(result.document).toEqual(baseline.document);
        const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
        render(<><LanguageSwitcher /><AcceptanceBuilderResultView result={result} onCopy={onCopy} /></>);
        const recap = screen.getByText(ACCEPTANCE_BUILDER_MESSAGES[locale].result.recap);
        fireEvent.click(recap);
        const details = within(recap.closest("details")!);
        for (const { title } of result.document.sections) {
          expect(details.getByText(title).getAttribute("lang")).toBe(language.toLowerCase());
        }
        expect(recap.getAttribute("lang")).toBeNull();
        if (mode === "D") expect(details.getByText((_text, node) => node?.textContent === result.document.summary, { selector: "p" }).getAttribute("lang")).toBe(language.toLowerCase());
        else expect(screen.getByText(result.document.summary).getAttribute("lang")).toBe(language.toLowerCase());
        fireEvent.click(screen.getByRole("button", { name: { ru: "Скопировать", en: "Copy", es: "Copiar" }[locale] }));
        await waitFor(() => expect(onCopy).toHaveBeenCalledWith(composeCopyText(baseline)));
        const nextLocale = locale === "en" ? "ru" : "en";
        fireEvent.change(screen.getByRole("combobox"), { target: { value: nextLocale } });
        expect(screen.getByText(ACCEPTANCE_BUILDER_MESSAGES[nextLocale].result.recap).getAttribute("lang")).toBeNull();
        expect(document.documentElement.lang).toBe(nextLocale);
        for (const { title } of result.document.sections) {
          expect(details.getByText(title).getAttribute("lang")).toBe(language.toLowerCase());
        }
      });
    }
  }
}

for (const [mode, parse] of [["D", extractDraftResult], ["C", extractCheckResult]] as const) {
  for (const family of ["basic", "weak"]) {
    it(`${mode} ${family}: accepts case variants and regional tags, rejecting all trailing line endings`, () => {
      const output = structuredClone(fixtures[`ANY761-AB-${mode}-RU-${family}`]!) as { extracted: { values: Record<string, unknown> } };
      for (const tag of languageTags.accepted) {
        output.extracted.values.analysis_language = tag;
        expect(parse(output)?.analysisLanguage, JSON.stringify(tag)).toBe(tag);
      }
      for (const tag of languageTags.rejected) {
        output.extracted.values.analysis_language = tag;
        expect(parse(output), JSON.stringify(tag)).toBeNull();
      }
    });
  }
}

it("rejects contradictory structured verdict/status and missing-list partitions", () => {
  const output = structuredClone(fixtures["ANY761-AB-C-RU-basic"]!) as { comparison: { verdict: string }; extracted: { missing_fields: string[] } };
  output.comparison.verdict = "meets_expectations";
  expect(extractCheckResult(output)).toBeNull();
  output.comparison.verdict = "does_not_meet";
  output.extracted.missing_fields = ["deliverables"];
  expect(extractCheckResult(output)).toBeNull();
});

for (const [language, sentences] of [
  ["RU", ["соответствует ожиданиям", "частично соответствует ожиданиям", "не соответствует ожиданиям"]],
  ["ES", ["cumple las expectativas", "cumple parcialmente las expectativas", "no cumple las expectativas"]],
] as const) {
  for (const [verdict, firstStatus, index] of [
    ["meets_expectations", "match", 0],
    ["partially_meets", "partial", 1],
    ["does_not_meet", "mismatch", 2],
  ] as const) {
    it(`${language}: recap and Copy bind ${verdict} to the structured decision`, () => {
      const output = structuredClone(fixtures[`ANY761-AB-C-${language}-basic`]!) as {
        comparison: { verdict: string; rationale: string; deltas: { status: string }[] };
        document?: unknown;
      };
      output.comparison.verdict = verdict;
      output.comparison.rationale = language === "RU" ? "Проверено." : "Revisado.";
      output.comparison.deltas.forEach((delta, position) => { delta.status = position === 0 ? firstStatus : "match"; });
      output.document = { summary: "UNTRUSTED opposite verdict", sections: [] };
      const result = extractCheckResult(output)!;
      const expected = `${language === "RU" ? "Вердикт" : "Veredicto"}: ${sentences[index]}.`;
      expect(result.document.summary).toBe(expected);
      expect(composeCopyText(result)).toContain(expected);
      expect(composeCopyText(result)).not.toContain("UNTRUSTED");
    });
  }
}

it.each(Object.keys(WORDS))("supplies all Draft wording in %s", (language) => {
  const words = WORDS[language]!;
  expect(Object.keys(words.categories).sort()).toEqual([...ISSUE_CATEGORIES].sort());
  for (const word of [words.risks, words.questions, words.noRisks, words.noQuestions, words.listsPresent, words.evidence, ...Object.values(words.categories)]) {
    expect(word.trim()).not.toBe("");
  }
});

it("preserves foreign multiline source quotes with authored explanation outside the quotes", () => {
  const output = structuredClone(fixtures["ANY761-AB-C-RU-basic"]!) as {
    comparison: { deltas: { evidence: string; explanation?: string }[] };
  };
  const delta = output.comparison.deltas[0]!;
  delta.evidence = 'PDF "Ready"\nJSON missing';
  delta.explanation = "Файл JSON не предоставлен.";
  const result = extractCheckResult(output)!;
  const line = '“PDF "Ready"\nJSON missing” Файл JSON не предоставлен.';
  expect(result.document.check!.evidence[0]).toContain(line);
  expect(composeCopyText(result)).toContain(line);
  delete delta.explanation;
  expect(composeCopyText(extractCheckResult(output)!)).not.toContain('“PDF');
  delta.explanation = "\u200b";
  expect(extractCheckResult(output)).toBeNull();
});

it.each([
  {
    language: "RU", ui: "en", copy: "Copy", recap: "Structured recap",
    titles: ["Критерии приёмки", "Допущения", "Результаты работы", "Риски и противоречия", "Вопросы клиенту", "Открытые вопросы"],
    missing: "Не указано в брифе.", confirm: "клиенту следует подтвердить",
    empty: ["Рисков и противоречий в брифе не обнаружено.", "Уточняющих вопросов нет."],
  },
  {
    language: "EN", ui: "ru", copy: "Скопировать", recap: ACCEPTANCE_BUILDER_MESSAGES.ru.result.recap,
    titles: ["Acceptance criteria", "Assumptions", "Deliverables", "Risks and contradictions", "Questions for the client", "Open gaps"],
    missing: "Not specified in the brief.", confirm: "the client should confirm it",
    empty: ["No risks or contradictions detected in the brief.", "No clarifying questions."],
  },
])("$language Draft: absent lists, gaps and empty blocks agree in recap and Copy", async ({ language, ui, copy, recap, titles, missing, confirm, empty }) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, ui);
  const output = { ...fixtures[`ANY761-AB-D-${language}-weak`]!, issues: [], questions: [] };
  const result = extractDraftResult(output)!;
  const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
  render(<AcceptanceBuilderResultView result={result} onCopy={onCopy} />);
  const details = screen.getByText(recap).closest("details")!;
  fireEvent.click(screen.getByText(recap));
  expect(within(details).getAllByText((text) => titles.includes(text)).map((node) => node.textContent)).toEqual(titles);
  expect(within(details).getAllByText(missing)).toHaveLength(3);
  expect(within(details).getByText((_text, node) => node?.textContent === result.document.summary, { selector: "p" }).getAttribute("lang")).toBe(language.toLowerCase());
  for (const line of empty) expect(within(details).getByText(line)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: copy }));
  await waitFor(() => expect(onCopy).toHaveBeenCalledTimes(1));
  const text = onCopy.mock.calls[0]![0];
  for (const title of titles.slice(0, 3)) expect(text).toContain(`${title}\n${missing}`);
  expect(text).toContain(`${titles[3]}\n${empty[0]}\n\n${titles[4]}\n${empty[1]}`);
  expect(text).toContain(`${titles[5]}\n`);
  for (const title of titles.slice(0, 3)) expect(text).toContain(`- ${title.toLowerCase()}: ${confirm}.`);
});

it.each([
  { language: "RU", ui: "en", button: "Copy", verdict: "Вердикт: не соответствует ожиданиям.", deltas: ["Охват объёма работ: подтверждено не полностью.", "Соответствие требованиям: подтверждено не полностью.", "Полнота: не выполнено.", "Ясность: подтверждено."] },
  { language: "EN", ui: "ru", button: "Скопировать", verdict: "Verdict: does not meet expectations.", deltas: ["Scope coverage: not fully confirmed.", "Requirement fit: not fully confirmed.", "Completeness: not met.", "Clarity: confirmed."] },
] as const)("$language Check: verdict, delta order and multiline evidence agree in recap and Copy", async ({ language, ui, button, verdict, deltas }) => {
  window.localStorage.setItem(LOCALE_STORAGE_KEY, ui);
  const output = structuredClone(fixtures[`ANY761-AB-C-${language}-basic`]!) as {
    comparison: { deltas: { evidence: string; explanation: string }[] };
  };
  const quote = 'PDF "Ready to ship"\nJSON missing';
  output.comparison.deltas[0]!.evidence = quote;
  const result = extractCheckResult(output)!;
  const onCopy = vi.fn<(text: string) => Promise<boolean>>().mockResolvedValue(true);
  render(<AcceptanceBuilderResultView result={result} onCopy={onCopy} />);
  expect(screen.getByText(verdict)).toBeTruthy();
  const recap = screen.getByText(ACCEPTANCE_BUILDER_MESSAGES[ui].result.recap);
  const details = recap.closest("details")!;
  fireEvent.click(recap);
  const rows = within(details).getAllByText((text) => deltas.some((delta) => text.startsWith(delta)));
  expect(rows.map((row, index) => row.textContent?.startsWith(deltas[index]!))).toEqual([true, true, true, true]);
  expect(rows[0]?.textContent).toContain(quote);
  fireEvent.click(screen.getByRole("button", { name: button }));
  await waitFor(() => expect(onCopy).toHaveBeenCalledTimes(1));
  const text = onCopy.mock.calls[0]![0];
  expect(text).toContain(verdict);
  expect(text).toContain(rows.map((row) => row.textContent).join("\n"));
});
