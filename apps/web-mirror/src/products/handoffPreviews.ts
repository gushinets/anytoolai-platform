import type { HandoffPreview } from "@anytoolai/ce-kit";
import type { Locale } from "../i18n";
import { formatBriefConsentPreview } from "./briefDecoder/presentation";

const FORMATTERS = new Map([
  ["brief_decoder", formatBriefConsentPreview],
]);

export function formatHandoffPreview(preview: HandoffPreview, locale: Locale): Record<string, unknown> {
  return FORMATTERS.get(preview.sourceProductId)?.(preview.preview, locale) ?? preview.preview;
}
