"use client";

import { useRef, useState } from "react";
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import { Button } from "@anytoolai/shared-ui";
import { FieldErrorMessage } from "../../components/FieldErrorMessage";
import { useProductT } from "../../i18n";
import type { AttachProps } from "../runtime/attachSession";
import { collectFieldErrors, type FieldError } from "../runtime/fieldValidation";
import { ResolvedProductRunPage, type VisitFormSnapshot } from "../runtime/ProductRunPage";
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
function RewriteFields({ values, errors }: ProductFieldsProps<RewriteValues>) {
  const t = useProductT();
  // A rewrite artifact intentionally does not echo the original draft. An attached result can
  // be copied, but cannot be regenerated from an invented or empty source.
  if (!validSource(values.sourceText) || !authored(values.selectedGap)) return <div className={styles.result}>
    <p>{t("fields.reattachHint")}</p>
    <FieldErrorMessage id="send-ready-source-error" error={errors.sourceText} label={t("fields.source")} />
    <FieldErrorMessage id="send-ready-gap-error" error={errors.selectedGap} label={t("fields.gap")} />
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
  const t = useProductT();
  const selection = useProductSelection(client, [diagnoseDefinition, rewriteDefinition], attach);
  const [confirmed, setConfirmed] = useState<RewriteValues | undefined>();
  const [locked, setLocked] = useState(false);
  const diagnosisForm = useRef<VisitFormSnapshot<DiagnosisValues> | undefined>(undefined);
  const { state } = selection;
  if (state.kind !== "ready") return <ProductSelectionStatus selection={selection} />;
  const activeSelection = state.selection;
  const props = { client, onEvent, visitId, selection: activeSelection, onAttachBegin: attach.onAttachBegin, onAttachEnd: attach.onAttachEnd,
    onLockedChange: setLocked, takeFormFocus: selection.takeFormFocus };
  function returnToDiagnosis(preserveSource: boolean) {
    if (locked || (client.portalIdentity && !client.portalIdentity.isCurrent())) return;
    diagnosisForm.current = preserveSource && activeSelection.kind === "form" && confirmed ? { values: { sourceText: confirmed.sourceText } } : undefined;
    setConfirmed(undefined);
    selection.selectForm(diagnoseDefinition.scenarioId, document.activeElement);
  }
  return <SendReadyNavigation.Provider value={{
    confirmGap: (sourceText, selectedGap, origin) => {
      if (locked || (client.portalIdentity && !client.portalIdentity.isCurrent())) return;
      diagnosisForm.current = undefined;
      setConfirmed({ sourceText, selectedGap });
      selection.selectForm(rewriteDefinition.scenarioId, origin);
    },
  }}>
    {activeSelection.scenarioId === rewriteDefinition.scenarioId ? <>
      <Button type="button" variant="secondary" disabled={locked} onClick={() => returnToDiagnosis(true)}>{t("rewrite.backToDiagnosis")}</Button>
      <ResolvedProductRunPage key="rewrite" definition={rewriteDefinition} {...props}
        initialVisitForm={{ values: confirmed }} onStartAnother={() => returnToDiagnosis(false)} />
    </> :
      <ResolvedProductRunPage key="diagnose" definition={diagnoseDefinition} {...props}
        initialVisitForm={diagnosisForm.current}
        onVisitFormChange={(change) => {
          if (change === null) diagnosisForm.current = undefined;
          else if (change.values) diagnosisForm.current = { values: change.values };
        }} />}
  </SendReadyNavigation.Provider>;
}
