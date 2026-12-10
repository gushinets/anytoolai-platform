"use client";

import { useContext, useState } from "react";
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import { Button } from "@anytoolai/shared-ui";
import { FieldErrorMessage } from "../../components/FieldErrorMessage";
import { useHostT, useProductT } from "../../i18n";
import type { AttachProps } from "../runtime/attachSession";
import { collectFieldErrors, type FieldError } from "../runtime/fieldValidation";
import { ResolvedProductRunPage } from "../runtime/ProductRunPage";
import type { ProductDefinition, ProductFieldsProps, ProductRunEvent } from "../runtime/productDefinition";
import { ProductSelectionStatus, useProductSelection } from "../runtime/useProductSelection";
import { TextAreaField } from "../shared/TextAreaField";
import { isRecord } from "../shared/resultGuards";
import { authored, validSource, SOURCE_MAX_LENGTH, parseDiagnosis, parseRewrite, type Diagnosis, type Rewrite } from "./parseSendReady";
import { DiagnosisResult, SendReadyNavigation, RewriteResult } from "./SendReadyResult";
import styles from "./SendReadyProduct.module.css";

type DiagnosisValues = { sourceText: string };
type RewriteValues = DiagnosisValues & { selectedGap: string };

function sourceError(source: string): FieldError | undefined {
  if (!authored(source)) return { code: "required" };
  if (!validSource(source)) return { code: "max_length", maxLength: SOURCE_MAX_LENGTH };
}
function DiagnosisFields({ values, errors, disabled, onChange }: ProductFieldsProps<DiagnosisValues>) {
  const t = useProductT();
  return <TextAreaField id="send-ready-source" label={t("fields.source")} placeholder={t("fields.placeholder")}
    help={t("fields.help")} value={values.sourceText} error={errors.sourceText}
    disabled={disabled} onChange={(value) => onChange("sourceText", value)} />;
}
function RewriteFields({ values, errors, disabled }: ProductFieldsProps<RewriteValues>) {
  const t = useProductT();
  const th = useHostT();
  const { reset } = useContext(SendReadyNavigation);
  // A rewrite artifact intentionally does not echo the original draft. An attached result can
  // be copied, but cannot be regenerated from an invented or empty source.
  if (!validSource(values.sourceText) || !authored(values.selectedGap)) return <div className={styles.result}>
    <p>{t("fields.reattachHint")}</p>
    <FieldErrorMessage id="send-ready-source-error" error={errors.sourceText} label={t("fields.source")} />
    <FieldErrorMessage id="send-ready-gap-error" error={errors.selectedGap} label={t("fields.gap")} />
    <Button type="button" variant="secondary" disabled={disabled} onClick={reset}>{th("workspace.backToInputs")}</Button>
  </div>;
  return <div className={styles.result}>
    <section className={styles.section}><h3>{t("fields.source")}</h3><p className={styles.source}>{values.sourceText}</p></section>
    <section className={styles.section}><h3>{t("fields.gap")}</h3><p className={styles.source}>{values.selectedGap}</p></section>
  </div>;
}

export const diagnoseDefinition: ProductDefinition<DiagnosisValues, Diagnosis> = {
  productId: "send_ready",
  scenarioId: "send_ready.diagnose_v1",
  outputSchema: { schemaRef: "send_ready.diagnose_output_v1", schemaVersion: 1 },
  messageScope: "diagnose",
  hasDescription: true,
  emptyValues: { sourceText: "" },
  validate: (values) => collectFieldErrors<DiagnosisValues>([["sourceText", sourceError(values.sourceText)]]),
  toInput: (values) => ({ source_text: values.sourceText }),
  parseInputValues: (raw) => isRecord(raw) && Object.keys(raw).length === 1 && validSource(raw.source_text) ? { sourceText: raw.source_text } : null,
  extractResult: parseDiagnosis,
  Fields: DiagnosisFields,
  Result: DiagnosisResult,
};
export const rewriteDefinition: ProductDefinition<RewriteValues, Rewrite> = {
  productId: "send_ready",
  scenarioId: "send_ready.rewrite_v1",
  outputSchema: { schemaRef: "send_ready.rewrite_output_v1", schemaVersion: 1 },
  messageScope: "rewrite",
  emptyValues: { sourceText: "", selectedGap: "" },
  validate: (values) => collectFieldErrors<RewriteValues>([
    ["sourceText", sourceError(values.sourceText)],
    ["selectedGap", authored(values.selectedGap) ? undefined : { code: "required" }],
  ]),
  toInput: (values) => ({ source_text: values.sourceText, selected_gap: values.selectedGap }),
  parseInputValues: (raw) => isRecord(raw) && Object.keys(raw).length === 2 && validSource(raw.source_text) && authored(raw.selected_gap)
    ? { sourceText: raw.source_text, selectedGap: raw.selected_gap } : null,
  extractResult: parseRewrite,
  Fields: RewriteFields,
  Result: RewriteResult,
};

export function SendReadyProduct({ client, onEvent, visitId, ...attach }: AttachProps & {
  client: PlatformApiClient; onEvent?: (event: ProductRunEvent) => void; visitId?: string;
}) {
  const selection = useProductSelection(client, [diagnoseDefinition, rewriteDefinition], attach);
  const [confirmed, setConfirmed] = useState<RewriteValues | undefined>();
  const { state } = selection;
  if (state.kind !== "ready") return <ProductSelectionStatus selection={selection} />;
  const props = { client, onEvent, visitId, selection: state.selection, onAttachBegin: attach.onAttachBegin, onAttachEnd: attach.onAttachEnd };
  const reset = () => { setConfirmed(undefined); selection.selectForm(diagnoseDefinition.scenarioId); };
  return <SendReadyNavigation.Provider value={{
    confirmGap: (sourceText, selectedGap) => {
      setConfirmed({ sourceText, selectedGap });
      selection.selectForm(rewriteDefinition.scenarioId);
    },
    reset,
  }}>
    {state.selection.scenarioId === rewriteDefinition.scenarioId ?
      <ResolvedProductRunPage key="rewrite" definition={rewriteDefinition} {...props}
        initialVisitForm={{ values: confirmed }} onStartAnother={reset} /> :
      <ResolvedProductRunPage key="diagnose" definition={diagnoseDefinition} {...props} />}
  </SendReadyNavigation.Provider>;
}
