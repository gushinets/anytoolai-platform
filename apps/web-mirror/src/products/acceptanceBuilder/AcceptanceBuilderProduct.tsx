"use client";

import type { PlatformApiClient } from "@anytoolai/ce-kit";
import { useProductT } from "../../i18n";
import {
  collectFieldErrors,
  requiredBackendTrimmedFieldError,
  trimBackendWhitespace,
} from "../runtime/fieldValidation";
import type { AttachProps } from "../runtime/attachSession";
import type { ProductDefinition, ProductFieldsProps, ProductRunEvent } from "../runtime/productDefinition";
import { MultiModeProduct } from "../shared/MultiModeProduct";
import { hasAuthoredText } from "../shared/authoredText";
import { TextAreaField } from "../shared/TextAreaField";
import { AcceptanceBuilderResultView } from "./AcceptanceBuilderResult";
import { extractCheckResult, extractDraftResult, hasCriteria, type AcceptanceBuilderResult } from "./parseAcceptanceBuilder";

// Mirrors `draft_input.schema.json` / `check_input.schema.json` maxLength.
const TEXT_MAX_LENGTH = 8000;

type DraftValues = { briefText: string };
type CheckValues = { briefText: string; deliverableText: string };

function BriefField({ values, errors, disabled, onChange }: ProductFieldsProps<DraftValues>) {
  const t = useProductT();
  return (
    <TextAreaField
      id="acceptance-builder-brief-text"
      label={t("fields.briefText")}
      placeholder={t("fields.briefTextPlaceholder")}
      help={t("fields.briefTextHelp")}
      value={values.briefText}
      error={errors.briefText}
      disabled={disabled}
      onChange={(value) => onChange("briefText", value)}
    />
  );
}

function CheckFields({ values, errors, disabled, onChange }: ProductFieldsProps<CheckValues>) {
  const t = useProductT();
  return (
    <>
      <BriefField values={values} errors={errors} disabled={disabled} onChange={onChange} />
      <TextAreaField
        id="acceptance-builder-deliverable-text"
        label={t("fields.deliverableText")}
        placeholder={t("fields.deliverableTextPlaceholder")}
        help={t("fields.deliverableTextHelp")}
        value={values.deliverableText}
        error={errors.deliverableText}
        disabled={disabled}
        onChange={(value) => onChange("deliverableText", value)}
      />
    </>
  );
}

const briefError = (values: DraftValues) => requiredBackendTrimmedFieldError(values.briefText, TEXT_MAX_LENGTH);

/** The two scenarios share one product namespace; `draft_v1` (brief -> criteria) counts as
 * activation only when it lists criteria (the draft has no verdict, see `renderer_contract.yaml`),
 * `check_v1` requires a meaningful brief before showing a verdict. */
export const draftDefinition: ProductDefinition<DraftValues, AcceptanceBuilderResult> = {
  productId: "acceptance_builder",
  scenarioId: "acceptance_builder.draft_v1",
  outputSchema: { schemaRef: "acceptance_builder.draft_output_v1", schemaVersion: 1 },
  messageScope: "draft",
  hasDescription: true,
  emptyValues: { briefText: "" },
  validate: (values) => collectFieldErrors<DraftValues>([["briefText", briefError(values)]]),
  toInput: (values) => ({ brief_text: trimBackendWhitespace(values.briefText) }),
  extractResult: extractDraftResult,
  emitsResultViewed: hasCriteria,
  Fields: BriefField,
  Result: AcceptanceBuilderResultView,
};

function normalizeCheckValues(values: CheckValues): CheckValues {
  return {
    briefText: trimBackendWhitespace(values.briefText),
    deliverableText: trimBackendWhitespace(values.deliverableText),
  };
}

function checkTextError(value: string) {
  return hasAuthoredText(value)
    ? requiredBackendTrimmedFieldError(value, TEXT_MAX_LENGTH)
    : { code: "required" as const };
}

export const checkDefinition: ProductDefinition<CheckValues, AcceptanceBuilderResult> = {
  productId: "acceptance_builder",
  scenarioId: "acceptance_builder.check_v1",
  outputSchema: { schemaRef: "acceptance_builder.check_output_v1", schemaVersion: 1 },
  messageScope: "check",
  hasDescription: true,
  emptyValues: { briefText: "", deliverableText: "" },
  validate: (values) =>
    collectFieldErrors<CheckValues>([
      ["briefText", checkTextError(values.briefText)],
      ["deliverableText", checkTextError(values.deliverableText)],
    ]),
  normalizeValues: normalizeCheckValues,
  toInput: (values) => {
    const { briefText, deliverableText } = normalizeCheckValues(values);
    return { brief_text: briefText, deliverable_text: deliverableText };
  },
  extractResult: extractCheckResult,
  resultFieldErrors: (result) => result.insufficientBrief
    ? { briefText: { code: "product", key: "validation.insufficient_brief" } } : {},
  emitsResultViewed: (result) => !result.insufficientBrief,
  Fields: CheckFields,
  Result: AcceptanceBuilderResultView,
};

export type AcceptanceBuilderProductProps = AttachProps & {
  client: PlatformApiClient;
  onEvent?: (event: ProductRunEvent) => void;
  visitId?: string;
};

/** One definition per mode; the backend session identity selects the restored mode. */
export function AcceptanceBuilderProduct({ client, onEvent, visitId, ...attach }: AcceptanceBuilderProductProps) {
  const t = useProductT();
  return (
    <MultiModeProduct
      client={client}
      onEvent={onEvent}
      visitId={visitId}
      retainModeInputsForVisit
      legend={t("modes.legend")}
      name="acceptance-builder-mode"
      modes={[
        { id: "draft", label: t("modes.draft"), definition: draftDefinition },
        { id: "check", label: t("modes.check"), definition: checkDefinition },
      ]}
      {...attach}
    />
  );
}
