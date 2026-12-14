"use client";

import { useMemo, type ChangeEvent } from "react";
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import type { AttachProps } from "../runtime/attachSession";
import { Input, TextArea } from "@anytoolai/shared-ui";
import { FieldErrorMessage } from "../../components/FieldErrorMessage";
import { ResultView } from "../../components/ResultView";
import { useLocale, useProductT } from "../../i18n";
import { useLatest } from "../runtime/useLatest";
import {
  collectFieldErrors,
  optionalBackendTrimmedFieldError,
  requiredBackendTrimmedFieldError,
  trimBackendWhitespace,
  type FieldError,
} from "../runtime/fieldValidation";
import type { ProductDefinition, ProductFieldsProps, ProductResultProps, ProductRunEvent } from "../runtime/productDefinition";
import { MultiModeProduct } from "../shared/MultiModeProduct";
import { isRecord } from "../shared/resultGuards";
import { isTone, TONE_OPTIONS, type Tone } from "../shared/tone";
import { ExampleDisclosure } from "../shared/ExampleDisclosure";
import { AUTO_LANGUAGE, isOutputLanguage, OutputLanguageField, type OutputLanguage } from "../shared/OutputLanguageField";
import styles from "./ClientUpdateWriterProduct.module.css";

const PRODUCT_ID = "client_update_writer";

// Mirrors each mode's own input schema maxLength (schemas/*.json under
// products/client_update_writer/) -- named once instead of as bare literals repeated at every
// field's validate() call (code review finding).
const LONG_FIELD_MAX_LENGTH = 4000;
// Prepaid Request caps amount/due_date at 40 (not 200) so the whole message fits max_length >= 160.
const SHORT_FIELD_MAX_LENGTH = 40;


function toneError(tone: Tone | ""): FieldError | undefined {
  return tone ? undefined : { code: "required" };
}

function ToneField({
  value,
  error,
  disabled,
  onChange,
}: {
  value: Tone | "";
  error?: FieldError;
  disabled: boolean;
  onChange: (tone: Tone) => void;
}) {
  const t = useProductT();
  return (
    <fieldset className={styles.toneGroup} role="radiogroup" aria-required="true">
      <legend className={styles.legend}>{t("fields.tone")}</legend>
      <div className={styles.toneOptions}>
        {TONE_OPTIONS.map((tone) => (
          <label key={tone} className={styles.toneOption} htmlFor={`client-update-writer-tone-${tone}`}>
            <input
              className={styles.radio}
              id={`client-update-writer-tone-${tone}`}
              type="radio"
              name="client-update-writer-tone"
              value={tone}
              checked={value === tone}
              onChange={() => onChange(tone)}
              disabled={disabled}
              aria-invalid={Boolean(error)}
              aria-describedby={error ? "client-update-writer-tone-error" : undefined}
            />
            {t(`tone.${tone}`)}
          </label>
        ))}
      </div>
      <FieldErrorMessage id="client-update-writer-tone-error" className={styles.error} error={error} label={t("fieldNames.tone")} />
    </fieldset>
  );
}

/**
 * All three modes produce `kernel.schemas.compose_reply_output_v1` (`renderer_contract.yaml`):
 * `text` verbatim, plus an optional `call_to_action`. There is no per-mode renderer variation.
 */
type ClientUpdateWriterResult = { text: string; callToAction?: string };

function extractComposeReplyResult(output: Record<string, unknown>): ClientUpdateWriterResult | null {
  if (typeof output.text !== "string") {
    return null;
  }
  return {
    text: output.text,
    callToAction: typeof output.call_to_action === "string" ? output.call_to_action : undefined,
  };
}

/** `renderer_contract.yaml`'s `call_to_action_composition: append_after_blank_line` -- `text`
 * alone when `call_to_action` is absent, otherwise `text` then one blank line then
 * `call_to_action`. Both the displayed and the copied text are this same composed string. */
function composeCopyText(result: ClientUpdateWriterResult): string {
  return result.callToAction ? `${result.text}\n\n${result.callToAction}` : result.text;
}

function ClientUpdateWriterResultView({ result, onCopy, secondaryAction }: ProductResultProps<ClientUpdateWriterResult>) {
  return <ResultView text={composeCopyText(result)} onCopy={onCopy} secondaryAction={secondaryAction} embedded />;
}

// ---- Update mode: progress_notes + tone -> client_update_writer.update_input_v1 ----

type UpdateValues = { progressNotes: string; tone: Tone | "" };

function normalizeUpdate(values: UpdateValues): UpdateValues {
  return { ...values, progressNotes: trimBackendWhitespace(values.progressNotes) };
}

function validateUpdate(values: UpdateValues): Partial<Record<keyof UpdateValues, FieldError>> {
  return collectFieldErrors<UpdateValues>([
    ["progressNotes", requiredBackendTrimmedFieldError(values.progressNotes, LONG_FIELD_MAX_LENGTH)],
    ["tone", toneError(values.tone)],
  ]);
}

function UpdateFields({ values, errors, disabled, onChange }: ProductFieldsProps<UpdateValues>) {
  const t = useProductT();
  return (
    <>
      <ExampleDisclosure
        intro={t("update.example.intro")}
        items={[
          { label: t("fields.progressNotes"), value: t("update.example.inputs.progressNotes") },
          { label: t("fields.tone"), value: t("tone.neutral") },
        ]}
        output={t("update.example.output")}
      />
      <div className={styles.fieldGroup}>
        <label htmlFor="client-update-writer-progress-notes">{t("fields.progressNotes")}</label>
        <TextArea
          id="client-update-writer-progress-notes"
          rows={5}
          value={values.progressNotes}
          onChange={(event: ChangeEvent<HTMLTextAreaElement>) => onChange("progressNotes", event.target.value)}
          disabled={disabled}
          aria-invalid={Boolean(errors.progressNotes)}
          aria-describedby={errors.progressNotes ? "client-update-writer-progress-notes-error" : undefined}
        />
        <FieldErrorMessage id="client-update-writer-progress-notes-error" className={styles.error} error={errors.progressNotes} label={t("fieldNames.progressNotes")} />
      </div>
      <ToneField value={values.tone} error={errors.tone} disabled={disabled} onChange={(tone) => onChange("tone", tone)} />
    </>
  );
}

export const updateDefinition: ProductDefinition<UpdateValues, ClientUpdateWriterResult> = {
  productId: PRODUCT_ID,
  scenarioId: "client_update_writer.update_v1",
  outputSchema: { schemaRef: "kernel.schemas.compose_reply_output_v1", schemaVersion: 1 },
  messageScope: "update",
  emptyValues: { progressNotes: "", tone: "neutral" },
  draft: {
    parseValues: (raw) => isRecord(raw) ? {
      progressNotes: typeof raw.progressNotes === "string" ? raw.progressNotes : "",
      tone: typeof raw.tone === "string" && isTone(raw.tone) ? raw.tone : "neutral",
    } : null,
  },
  validate: validateUpdate,
  normalizeValues: normalizeUpdate,
  parseInputValues: (input) => {
    if (!isRecord(input) || typeof input.progress_notes !== "string" ||
        typeof input.tone !== "string" || !isTone(input.tone)) return null;
    const values = { progressNotes: input.progress_notes, tone: input.tone };
    return Object.keys(validateUpdate(values)).length === 0 ? values : null;
  },
  toInput: (values) => ({
    progress_notes: normalizeUpdate(values).progressNotes,
    tone: values.tone,
    output_layout: "single_text",
  }),
  extractResult: extractComposeReplyResult,
  Fields: UpdateFields,
  Result: ClientUpdateWriterResultView,
};

// ---- Reply Draft mode: client_message + reply_goal + tone -> ...reply_draft_input_v1 ----

type ReplyDraftValues = { clientMessage: string; replyGoal: string; tone: Tone | "" };

function normalizeReplyDraft(values: ReplyDraftValues): ReplyDraftValues {
  return {
    ...values,
    clientMessage: trimBackendWhitespace(values.clientMessage),
    replyGoal: trimBackendWhitespace(values.replyGoal),
  };
}

function validateReplyDraft(values: ReplyDraftValues): Partial<Record<keyof ReplyDraftValues, FieldError>> {
  return collectFieldErrors<ReplyDraftValues>([
    ["clientMessage", requiredBackendTrimmedFieldError(values.clientMessage, LONG_FIELD_MAX_LENGTH)],
    ["replyGoal", requiredBackendTrimmedFieldError(values.replyGoal, LONG_FIELD_MAX_LENGTH)],
    ["tone", toneError(values.tone)],
  ]);
}

function ReplyDraftFields({ values, errors, disabled, onChange }: ProductFieldsProps<ReplyDraftValues>) {
  const t = useProductT();
  return (
    <>
      <ExampleDisclosure
        intro={t("reply_draft.example.intro")}
        items={[
          { label: t("fields.clientMessage"), value: t("reply_draft.example.inputs.clientMessage") },
          { label: t("fields.replyGoal"), value: t("reply_draft.example.inputs.replyGoal") },
          { label: t("fields.tone"), value: t("tone.warm") },
        ]}
        output={t("reply_draft.example.output")}
      />
      <div className={styles.fieldGroup}>
        <label htmlFor="client-update-writer-client-message">{t("fields.clientMessage")}</label>
        <TextArea
          id="client-update-writer-client-message"
          rows={5}
          value={values.clientMessage}
          onChange={(event: ChangeEvent<HTMLTextAreaElement>) => onChange("clientMessage", event.target.value)}
          disabled={disabled}
          aria-invalid={Boolean(errors.clientMessage)}
          aria-describedby={errors.clientMessage ? "client-update-writer-client-message-error" : undefined}
        />
        <FieldErrorMessage id="client-update-writer-client-message-error" className={styles.error} error={errors.clientMessage} label={t("fieldNames.clientMessage")} />
      </div>

      <div className={styles.fieldGroup}>
        <label htmlFor="client-update-writer-reply-goal">{t("fields.replyGoal")}</label>
        <TextArea
          id="client-update-writer-reply-goal"
          rows={4}
          value={values.replyGoal}
          onChange={(event: ChangeEvent<HTMLTextAreaElement>) => onChange("replyGoal", event.target.value)}
          disabled={disabled}
          aria-invalid={Boolean(errors.replyGoal)}
          aria-describedby={errors.replyGoal ? "client-update-writer-reply-goal-error" : undefined}
        />
        <FieldErrorMessage id="client-update-writer-reply-goal-error" className={styles.error} error={errors.replyGoal} label={t("fieldNames.replyGoal")} />
      </div>
      <ToneField value={values.tone} error={errors.tone} disabled={disabled} onChange={(tone) => onChange("tone", tone)} />
    </>
  );
}

export const replyDraftDefinition: ProductDefinition<ReplyDraftValues, ClientUpdateWriterResult> = {
  productId: PRODUCT_ID,
  scenarioId: "client_update_writer.reply_draft_v1",
  outputSchema: { schemaRef: "kernel.schemas.compose_reply_output_v1", schemaVersion: 1 },
  messageScope: "reply_draft",
  emptyValues: { clientMessage: "", replyGoal: "", tone: "neutral" },
  draft: {
    parseValues: (raw) => isRecord(raw) ? {
      clientMessage: typeof raw.clientMessage === "string" ? raw.clientMessage : "",
      replyGoal: typeof raw.replyGoal === "string" ? raw.replyGoal : "",
      tone: typeof raw.tone === "string" && isTone(raw.tone) ? raw.tone : "neutral",
    } : null,
  },
  validate: validateReplyDraft,
  normalizeValues: normalizeReplyDraft,
  parseInputValues: (input) => {
    if (!isRecord(input) || typeof input.client_message !== "string" ||
        typeof input.reply_goal !== "string" || typeof input.tone !== "string" || !isTone(input.tone)) return null;
    const values = { clientMessage: input.client_message, replyGoal: input.reply_goal, tone: input.tone };
    return Object.keys(validateReplyDraft(values)).length === 0 ? values : null;
  },
  toInput: (values) => {
    const { clientMessage, replyGoal, tone } = normalizeReplyDraft(values);
    return { client_message: clientMessage, reply_goal: replyGoal, tone, output_layout: "single_text" };
  },
  extractResult: extractComposeReplyResult,
  Fields: ReplyDraftFields,
  Result: ClientUpdateWriterResultView,
};

// ---- Prepaid Request mode: billing_context{notes,amount,due_date?} + tone -> ...prepaid_request_input_v1 ----

type PrepaidRequestValues = {
  billingNotes: string; billingAmount: string; billingDueDate: string;
  tone: Tone | ""; language: OutputLanguage;
};

function normalizePrepaidRequest(values: PrepaidRequestValues): PrepaidRequestValues {
  return {
    ...values,
    billingNotes: trimBackendWhitespace(values.billingNotes),
    billingAmount: trimBackendWhitespace(values.billingAmount),
    billingDueDate: trimBackendWhitespace(values.billingDueDate),
  };
}

function validatePrepaidRequest(values: PrepaidRequestValues): Partial<Record<keyof PrepaidRequestValues, FieldError>> {
  return collectFieldErrors<PrepaidRequestValues>([
    ["billingNotes", requiredBackendTrimmedFieldError(values.billingNotes, LONG_FIELD_MAX_LENGTH)],
    ["billingAmount", requiredBackendTrimmedFieldError(values.billingAmount, SHORT_FIELD_MAX_LENGTH)],
    ["billingDueDate", optionalBackendTrimmedFieldError(values.billingDueDate, SHORT_FIELD_MAX_LENGTH)],
    ["tone", toneError(values.tone)],
  ]);
}

function PrepaidRequestFields({ values, errors, disabled, onChange }: ProductFieldsProps<PrepaidRequestValues>) {
  const t = useProductT();
  return (
    <>
      <ExampleDisclosure
        intro={t("prepaid_request.example.intro")}
        items={[
          { label: t("fields.billingNotes"), value: t("prepaid_request.example.inputs.billingNotes") },
          { label: t("fields.billingAmount"), value: t("prepaid_request.example.inputs.billingAmount") },
          { label: t("fields.billingDueDate"), value: t("prepaid_request.example.inputs.billingDueDate") },
          { label: t("fields.tone"), value: t("tone.neutral") },
        ]}
        output={t("prepaid_request.example.output")}
      />
      <div className={styles.fieldGroup}>
        <label htmlFor="client-update-writer-billing-notes">{t("fields.billingNotes")}</label>
        <TextArea
          id="client-update-writer-billing-notes"
          rows={5}
          value={values.billingNotes}
          onChange={(event: ChangeEvent<HTMLTextAreaElement>) => onChange("billingNotes", event.target.value)}
          disabled={disabled}
          aria-invalid={Boolean(errors.billingNotes)}
          aria-describedby={errors.billingNotes ? "client-update-writer-billing-notes-error" : undefined}
        />
        <FieldErrorMessage id="client-update-writer-billing-notes-error" className={styles.error} error={errors.billingNotes} label={t("fieldNames.billingNotes")} />
      </div>

      <div className={styles.fieldGroup}>
        <label htmlFor="client-update-writer-billing-amount">{t("fields.billingAmount")}</label>
        <Input
          id="client-update-writer-billing-amount"
          value={values.billingAmount}
          onChange={(event: ChangeEvent<HTMLInputElement>) => onChange("billingAmount", event.target.value)}
          disabled={disabled}
          aria-invalid={Boolean(errors.billingAmount)}
          aria-describedby={`client-update-writer-billing-amount-help${errors.billingAmount ? " client-update-writer-billing-amount-error" : ""}`}
        />
        <p id="client-update-writer-billing-amount-help" className={styles.help}>{t("fields.billingAmountHelp")}</p>
        <FieldErrorMessage id="client-update-writer-billing-amount-error" className={styles.error} error={errors.billingAmount} label={t("fieldNames.billingAmount")} />
      </div>

      <div className={styles.fieldGroup}>
        <label htmlFor="client-update-writer-billing-due-date">{t("fields.billingDueDate")}</label>
        <Input
          id="client-update-writer-billing-due-date"
          value={values.billingDueDate}
          onChange={(event: ChangeEvent<HTMLInputElement>) => onChange("billingDueDate", event.target.value)}
          disabled={disabled}
          aria-invalid={Boolean(errors.billingDueDate)}
          aria-describedby={errors.billingDueDate ? "client-update-writer-billing-due-date-error" : undefined}
        />
        <FieldErrorMessage id="client-update-writer-billing-due-date-error" className={styles.error} error={errors.billingDueDate} label={t("fieldNames.billingDueDate")} />
      </div>
      <OutputLanguageField id="client-update-writer-prepaid-language" label={t("fields.languageLabel")}
        autoLabel={t("fields.languageAuto")} help={t("fields.languageHelp")}
        value={values.language} error={errors.language} errorClassName={styles.error} disabled={disabled} onChange={value => onChange("language", value)}
        className={styles.fieldGroup} helpClassName={styles.help} />
      <ToneField value={values.tone} error={errors.tone} disabled={disabled} onChange={(tone) => onChange("tone", tone)} />
    </>
  );
}

export const prepaidRequestDefinition: ProductDefinition<PrepaidRequestValues, ClientUpdateWriterResult> = {
  productId: PRODUCT_ID,
  scenarioId: "client_update_writer.prepaid_request_v1",
  outputSchema: { schemaRef: "kernel.schemas.compose_reply_output_v1", schemaVersion: 1 },
  messageScope: "prepaid_request",
  emptyValues: { billingNotes: "", billingAmount: "", billingDueDate: "", tone: "neutral", language: AUTO_LANGUAGE },
  draft: {
    parseValues: (raw) => isRecord(raw) ? {
      billingNotes: typeof raw.billingNotes === "string" ? raw.billingNotes : "",
      billingAmount: typeof raw.billingAmount === "string" ? raw.billingAmount : "",
      billingDueDate: typeof raw.billingDueDate === "string" ? raw.billingDueDate : "",
      tone: typeof raw.tone === "string" && isTone(raw.tone) ? raw.tone : "neutral",
      language: isOutputLanguage(raw.language) ? raw.language : AUTO_LANGUAGE,
    } : null,
  },
  validate: validatePrepaidRequest,
  normalizeValues: normalizePrepaidRequest,
  languageCorrection: {
    compose_persuasive_text: { field: "language", dependsOn: ["billingNotes", "language", "billingAmount", "billingDueDate"] },
  },
  parseInputValues: (input) => {
    if (!isRecord(input) || !isRecord(input.billing_context) ||
        typeof input.tone !== "string" || !isTone(input.tone)) return null;
    const { notes, amount, due_date: dueDate } = input.billing_context;
    if (typeof notes !== "string" || typeof amount !== "string" ||
        (dueDate !== undefined && typeof dueDate !== "string")) return null;
    const language = isRecord(input.constraints) ? input.constraints.language : undefined;
    if (language !== undefined && (!isOutputLanguage(language) || language === AUTO_LANGUAGE)) return null;
    const values: PrepaidRequestValues = { billingNotes: notes, billingAmount: amount, billingDueDate: dueDate ?? "",
      tone: input.tone, language: language ?? AUTO_LANGUAGE };
    return Object.keys(validatePrepaidRequest(values)).length === 0 ? values : null;
  },
  toInput: (values) => {
    const { billingNotes, billingAmount, billingDueDate, tone, language } = normalizePrepaidRequest(values);
    return {
      billing_context: {
        notes: billingNotes,
        amount: billingAmount,
        ...(billingDueDate ? { due_date: billingDueDate } : {}),
      },
      tone,
      ...(language === AUTO_LANGUAGE ? {} : { constraints: { language } }),
    };
  },
  extractResult: extractComposeReplyResult,
  Fields: PrepaidRequestFields,
  Result: ClientUpdateWriterResultView,
};

export type ClientUpdateWriterProductProps = AttachProps & {
  client: PlatformApiClient;
  onEvent?: (event: ProductRunEvent) => void;
  visitId?: string;
};

/** One `ProductDefinition` per mode; the mode selector and its run-safety rules are `MultiModeProduct`. */
export function ClientUpdateWriterProduct({ client, onEvent, visitId, ...attach }: ClientUpdateWriterProductProps) {
  const t = useProductT();
  const { locale } = useLocale();
  const localeRef = useLatest(locale);
  // Keep definition identity stable so a locale switch does not restart the form runtime.
  const localizedPrepaidDefinition = useMemo(() => ({
    ...prepaidRequestDefinition,
    toInput: (values: PrepaidRequestValues) => ({
      ...prepaidRequestDefinition.toInput(values),
      ui_locale: localeRef.current,
    }),
  }), [localeRef]);
  return (
    <MultiModeProduct
      client={client}
      onEvent={onEvent}
      visitId={visitId}
      legend={t("modes.legend")}
      {...attach}
      name="client-update-writer-mode"
      retainModeInputsForVisit
      modes={[
        { id: "update", label: t("modes.update"), definition: updateDefinition },
        { id: "reply_draft", label: t("modes.reply_draft"), definition: replyDraftDefinition },
        { id: "prepaid_request", label: t("modes.prepaid_request"), definition: localizedPrepaidDefinition },
      ]}
    />
  );
}
