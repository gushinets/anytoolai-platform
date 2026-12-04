import { isLocale, type Locale } from "../../i18n";
import { BRIEF_DECODER_MESSAGES } from "./messages";
import { BRIEF_FIELDS, readBriefPresentation, type BriefDecoderResult, type BriefPresentation } from "./parseBriefDecoder";

export function briefAnalysisLocale(presentation: BriefPresentation): Locale | undefined {
  const language = presentation.analysis_language?.split("-")[0]?.toLowerCase();
  return language && isLocale(language) ? language : undefined;
}

export function briefReadiness(presentation: BriefPresentation, locale: Locale): string {
  const result = BRIEF_DECODER_MESSAGES[locale].result;
  return presentation.ready ? result.ready : result.notReady;
}

export function briefMissingFields(fields: unknown, locale: Locale): string[] {
  return Array.isArray(fields)
    ? BRIEF_FIELDS.filter((field) => fields.includes(field)).map((field) => BRIEF_DECODER_MESSAGES[locale].briefFields[field])
    : [];
}

export function briefDocumentForDisplay(result: BriefDecoderResult, locale: Locale): BriefDecoderResult["document"] {
  const { brief, document, issues, questions, presentation } = result;
  const analysisLocale = presentation && briefAnalysisLocale(presentation);
  const messages = BRIEF_DECODER_MESSAGES[analysisLocale ?? locale];
  const titles = messages.documentSectionTitles;
  const isSectionId = (id: string | undefined): id is keyof typeof titles =>
    id !== undefined && Object.hasOwn(titles, id);
  const sections = document.sections.map((section) =>
    isSectionId(section.id) ? { ...section, title: titles[section.id] } : section
  );
  if (!presentation) {
    return { ...document, sections };
  }
  if (analysisLocale) {
    return { sections, summary: briefReadiness(presentation, analysisLocale) };
  }
  const { project_goal: goal, target_audience: audience } = brief.values;
  const overview = [
    goal,
    typeof audience === "string" ? `${messages.briefFields.target_audience}: ${audience}` : "",
  ].filter(Boolean).join("\n");
  const details = BRIEF_FIELDS.filter((field) => field !== "project_goal" && field !== "target_audience")
    .flatMap((field) => {
      const value = brief.values[field];
      const label = messages.briefFields[field];
      return value === undefined ? [] : Array.isArray(value)
        ? [`${label}:`, ...value.map((item) => `- ${item}`)]
        : [`${label}: ${value}`];
    });
  const gaps = issues.map((issue) => `- ${issue.description}`);
  const missing = briefMissingFields(brief.missingFields, locale);
  if (missing.length) {
    gaps.push(`${messages.copy.missingFields}: ${missing.join(", ")}`);
  }
  const contents: Record<string, string> = {
    overview: overview || messages.result.notProvided,
    "key-details": details.join("\n") || messages.result.notProvided,
    gaps: gaps.join("\n") || messages.result.noIssues,
    "next-steps": questions.map(({ question }) => `- ${question}`).join("\n") || messages.result.noQuestions,
  };
  return {
    summary: briefReadiness(presentation, locale),
    sections: sections.map((section) => (
      section.id && Object.hasOwn(contents, section.id)
        ? { ...section, content: contents[section.id] }
        : section
    )),
  };
}

export function formatBriefConsentPreview(
  preview: Record<string, unknown>, locale: Locale,
): Record<string, unknown> {
  const presentation = readBriefPresentation(preview.presentation);
  const analysisLocale = (presentation && briefAnalysisLocale(presentation)) ?? locale;
  const formatted = { ...preview };
  delete formatted.presentation;
  if (presentation && Object.hasOwn(formatted, "summary")) {
    formatted.summary = briefReadiness(presentation, analysisLocale);
  }
  if (Object.hasOwn(formatted, "missing_fields")) {
    formatted.missing_fields = briefMissingFields(formatted.missing_fields, analysisLocale).join(", ");
  }
  return formatted;
}
