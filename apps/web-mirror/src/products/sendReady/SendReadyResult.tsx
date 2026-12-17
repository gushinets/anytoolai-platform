"use client";

import { createContext, useContext, useEffect, useRef, useState, type MouseEvent } from "react";
import { Button } from "@anytoolai/shared-ui";
import { ResultView } from "../../components/ResultView";
import { useHostT, useProductT } from "../../i18n";
import { assertNever, type ProductResultProps } from "../runtime/productDefinition";
import { MAX_SCORE, readyToSend, selectableGaps, type Diagnosis, type Rewrite } from "./parseSendReady";
import styles from "./SendReadyProduct.module.css";

export const SELECT_GAP_NEXT_ACTION_ID = "select_gap";

export const SendReadyNavigation = createContext<{
  confirmGap?: (source: string, gap: string, origin: Element | null) => void;
}>({});

export function DiagnosisResult({ result, checkpointActions, secondaryAction }: ProductResultProps<Diagnosis>) {
  const t = useProductT();
  const th = useHostT();
  const { confirmGap } = useContext(SendReadyNavigation);
  const [selected, setSelected] = useState<string | null>(null);
  const [status, setStatus] = useState<"idle" | "failed" | "transitionFailed">("idle");
  const pending = checkpointActions?.pending ?? false;
  const gaps = selectableGaps(result);
  const actionable = confirmGap && checkpointActions?.allowed.includes(SELECT_GAP_NEXT_ACTION_ID) &&
    status !== "transitionFailed";
  const refocusRef = useRef<HTMLButtonElement | null>(null);

  // Restore focus lost to the temporary disabled state, not focus moved by the user.
  useEffect(() => {
    if (status !== "failed" || pending) return;
    const button = refocusRef.current;
    refocusRef.current = null;
    if (actionable && button?.isConnected && !button.matches(":disabled") &&
      (!document.activeElement || document.activeElement === document.body)) button.focus();
  }, [status, actionable, pending]);

  async function confirm(event: MouseEvent<HTMLButtonElement>) {
    if (!selected || !actionable || !checkpointActions || pending) return;
    if (checkpointActions.draftChanged && !window.confirm(t("result.discardDraft"))) return;
    const origin = document.activeElement;
    refocusRef.current = origin === event.currentTarget ? event.currentTarget : null;
    setStatus("idle");
    try {
      const outcome = await checkpointActions.acknowledge(SELECT_GAP_NEXT_ACTION_ID, () => confirmGap(result.source, selected, origin));
      switch (outcome) {
        case "acknowledged":
        case "ignored":
          return;
        case "retryable":
          setStatus("failed");
          return;
        case "unavailable":
        case "unverified":
          setStatus("transitionFailed");
          return;
        default:
          return assertNever(outcome);
      }
    } catch (error) {
      // The server may already have recorded the action. Never turn a local exception into another POST.
      setStatus("transitionFailed");
      globalThis.reportError(error);
    }
  }
  return <div className={styles.result}>
    <section className={styles.section}>
      <h3>{t("result.verdict")}</h3>
      <p><strong>{t(readyToSend(result) ? "result.ready" : "result.review")}</strong></p>
    </section>
    <section className={styles.section}>
      <h3>{t("fields.source")}</h3>
      <p className={styles.source}>{result.source}</p>
    </section>
    <section className={styles.section}>
      <h3>{t("result.issues")}</h3>
      {result.issues.length === 0 ? <p>{t("result.noIssues")}</p> : <ul>{result.issues.map((issue, i) => <li key={i}>
        <strong>{t(`axes.${issue.category}`)} — {t(`severity.${issue.severity}`)}</strong>
        <p>{issue.description}</p>
        {issue.evidence === undefined ? null : <p>{t("result.evidence")}: <q>{issue.evidence}</q></p>}
      </li>)}</ul>}
    </section>
    <section className={styles.section}>
      <h3>{t("result.assessment")}</h3>
      <ul>{result.scores.map((score) => <li key={score.axis}>
        <strong>{t(`axes.${score.axis}`)}: {score.score}/{MAX_SCORE}</strong>
        <p>{score.commentary}</p>
      </li>)}</ul>
      <p>{t("result.dominant")}: {result.dominant.map((axis) => t(`axes.${axis}`)).join(", ")}</p>
      <p>{t("result.weakest")}: {result.weakest.map((axis) => t(`axes.${axis}`)).join(", ")}</p>
    </section>
    {gaps.length > 0 && actionable ? <fieldset className={styles.choices} disabled={pending}>
      <legend>{t("result.chooseGap")}</legend>
      {gaps.map((gap) => <label key={gap}>
        <input type="radio" name="send-ready-gap" checked={selected === gap} onChange={() => { setSelected(gap); setStatus("idle"); }} />
        <span>{gap}</span>
      </label>)}
      <Button type="button" disabled={selected === null || pending} loading={pending} onClick={(event) => void confirm(event)}>
        {t("result.confirm")}
      </Button>
      {status === "failed" ? <p role="alert">{th("errors.tryAgain")}</p> : null}
    </fieldset> : null}
    {status === "transitionFailed" ? <p role="alert">{t("result.continuationFailed")}</p> : null}
    {secondaryAction}
  </div>;
}

export function RewriteResult({ result, onCopy, secondaryAction }: ProductResultProps<Rewrite>) {
  const t = useProductT();
  return <div className={styles.result}>
    <section className={styles.section}>
      <h3>{t("fields.gap")}</h3>
      <p className={styles.source}>{result.gap}</p>
    </section>
    {result.variants.map((variant, index) => <section className={styles.section} key={index}>
      <h3>{t("result.variant", { number: index + 1 })}{index === result.bestPick ? <> — {t("result.recommended")}</> : null}</h3>
      <ResultView text={variant.text} onCopy={onCopy} embedded
        secondaryAction={index === result.variants.length - 1 ? secondaryAction : undefined} />
      <p>{t("result.explanation")}: {variant.explanation}</p>
      <p>{t("result.change")}: {variant.change}</p>
    </section>)}
  </div>;
}
