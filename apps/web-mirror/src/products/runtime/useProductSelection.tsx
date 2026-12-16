import { useEffect, useRef, useState } from "react";
import { forgetPaidStart, getScenarioSession, readPaidStartRecovery,
  type PlatformApiClient, type PreparedScenarioStart, type ScenarioSession } from "@anytoolai/ce-kit";
import { Button, Card } from "@anytoolai/shared-ui";
import { ErrorState } from "../../components/ErrorState";
import { useHostT, useProductT } from "../../i18n";
import { getPaidPersistence } from "../../lib/portalSession";
import { createSessionDismissals, readAttachmentSelection, type AttachProps } from "./attachSession";
import {
  createModeChoice, productDraftKey, readProductDraftScenario, readProductDraftScenarioChoice, reconcileDraft,
  retryDraftChanges, scenarioFromChoice, type DraftRecovery,
} from "./draftStorage";
import { callSafely } from "./callSafely";
import styles from "../../components/cardStack.module.css";

type SelectionScenario = { productId: string; scenarioId: string; messageScope: string; draft?: unknown };
export type VisitDraft = DraftRecovery & { key: string; mode?: ReturnType<typeof createModeChoice>; beforeStart?: () => void };

export function createVisitPaidStart() {
  type Rejection = "definite" | "key-conflict";
  let exposed: { prepared: PreparedScenarioStart; rejection?: Rejection } | undefined;
  const uncertain = new WeakSet<PreparedScenarioStart>();
  const sessions = new WeakMap<PreparedScenarioStart, string>();

  function settle(rejection = exposed?.rejection) {
    const start = exposed;
    if (!start || (rejection === "definite" && uncertain.has(start.prepared))) return;
    if (!rejection) {
      if (sessions.has(start.prepared)) callSafely(() => { start.prepared.confirmRecovery(); });
      return;
    }
    try {
      start.prepared.forgetRecovery();
      exposed = undefined;
    } catch {
      start.rejection = rejection;
    }
  }

  return {
    uncertain,
    sessions,
    expose(prepared: PreparedScenarioStart) { exposed = { prepared }; },
    isExposed(prepared: PreparedScenarioStart) { return exposed?.prepared === prepared; },
    takeSession(sessionId: string) {
      if (!exposed || sessions.get(exposed.prepared) !== sessionId) return undefined;
      const { prepared } = exposed;
      exposed = undefined;
      return prepared;
    },
    releaseRejected: settle,
    leave() {
      settle();
      // Another document can replay any pending operation still exposed when this page leaves.
      if (!exposed || sessions.has(exposed.prepared) || uncertain.has(exposed.prepared)) return false;
      uncertain.add(exposed.prepared);
      return true;
    },
  };
}

export type VisitPaidStart = ReturnType<typeof createVisitPaidStart>;

/** A product visit outlives its active form. Inactive modes can have unresolved changes too. */
function useVisitRecovery(client: PlatformApiClient, scenarios: readonly SelectionScenario[], attach: AttachProps) {
  const [dismissals] = useState(() => attach.dismissals ?? createSessionDismissals(
    scenarios[0].productId, attach.attachFromUrl ? attach.attachSessionId : undefined,
  ));
  const [paidStart] = useState(createVisitPaidStart);
  const [, setPaidStartExitCount] = useState(0);
  const [{ drafts, choice }] = useState(() => {
    const entries = new Map<string, VisitDraft>();
    const choice = createModeChoice(scenarios[0].productId, client.portalIdentity?.owner);
    function beforeStart() {
      for (const draft of entries.values()) if (draft.binding?.target?.confirm) retryDraftChanges(draft.key, draft);
      dismissals.flush();
    }
    for (const { productId, scenarioId, messageScope, draft } of scenarios) {
      if (!draft) continue;
      const key = productDraftKey(productId, messageScope, client.portalIdentity?.owner);
      entries.set(scenarioId, { key, mode: choice, beforeStart });
    }
    return { drafts: entries, choice };
  });

  useEffect(() => {
    function reconcile() {
      if (client.portalIdentity && !client.portalIdentity.isCurrent()) return false;
      // On a hard navigation pagehide is the final chance to bind the confirmed session.
      const exposed = paidStart.leave();
      choice.retry(true);
      for (const draft of drafts.values()) reconcileDraft(draft.key, draft);
      dismissals.flush();
      return exposed;
    }
    function onPageHide() {
      if (reconcile()) setPaidStartExitCount(count => count + 1);
    }
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      // The All tools link leaves the product without unloading the document.
      reconcile();
    };
  }, [client, drafts, dismissals, paidStart, choice]);
  return { drafts, dismissals, paidStart };
}

export type ProductSelection =
  | { kind: "form" | "pending"; scenarioId: string }
  | { kind: "session"; scenarioId: string; sessionId: string };
type SelectionState =
  | { kind: "ready"; selection: ProductSelection }
  | { kind: "loading" | "error" }
  | { kind: "unavailable" | "identity-missing"; sessionId: string };
const terminal = (session: ScenarioSession) =>
  session.status === "completed" || session.status === "failed" || session.status === "expired";

function savedDraftScenario(scenarios: readonly SelectionScenario[], choice: string | undefined) {
  return scenarios.find(scenario => scenario.draft && scenario.scenarioId === choice);
}

/** Resolve the mode and attachment once, before the runtime restores a form or starts polling. */
export function useProductSelection(client: PlatformApiClient, scenarios: readonly SelectionScenario[], attach: AttachProps) {
  const { drafts, dismissals, paidStart } = useVisitRecovery(client, scenarios, attach);
  const [state, setState] = useState<SelectionState>({ kind: "loading" });
  const [available, setAvailableScenarios] = useState<readonly string[]>();
  const [locked, setLocked] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const latest = useRef({ scenarios, attach });
  latest.current = { scenarios, attach };
  const controllerRef = useRef<AbortController | null>(null);
  const discardedRef = useRef(false);
  const formFocus = useRef<{ client: PlatformApiClient; scenarioId: string; origin: Element | null } | null>(null);
  const { attachSessionId, attachFromUrl } = attach;

  useEffect(() => {
    setAvailableScenarios(undefined);
    const controller = new AbortController();
    controllerRef.current = controller;
    const { scenarios, attach } = latest.current;
    const productId = scenarios[0].productId;
    const persistence = getPaidPersistence(client);
    const current = () => !controller.signal.aborted && (!client.portalIdentity || client.portalIdentity.isCurrent());
    if (!current()) { formFocus.current = null; return; }
    if (formFocus.current && formFocus.current.client !== client) formFocus.current = null;
    const owner = client.portalIdentity?.owner;
    const savedChoice = readProductDraftScenarioChoice(productId, owner);
    const saved = savedDraftScenario(scenarios, scenarioFromChoice(savedChoice));
    const linkedId = attachFromUrl && !discardedRef.current ? attachSessionId : undefined;
    const readRemembered = () => discardedRef.current ? null : readAttachmentSelection(productId);
    const remembered = linkedId ? null : readRemembered();
    if (linkedId) dismissals.beginLinkedLookup();
    else dismissals.observeAttachment(remembered);
    const directId = attach.dismissals || discardedRef.current ? undefined : attachSessionId;
    const chosenId = remembered?.role === "active" ? remembered.id : undefined;
    let recovery: ReturnType<typeof readPaidStartRecovery> = null;
    let recoveryBasis: string | undefined;
    try {
      recovery = persistence ? readPaidStartRecovery(persistence, productId) : null;
      recoveryBasis = JSON.stringify(recovery);
    } catch {
      // An explicit read is still allowed; the runtime refuses new sends with unreadable recovery.
      if (!linkedId) {
        const scenarioId = (saved ?? scenarios[0]).scenarioId;
        if (formFocus.current?.scenarioId !== scenarioId) formFocus.current = null;
        setState({ kind: "ready", selection: { kind: "form", scenarioId } });
        return;
      }
    }
    function unchanged() {
      try {
        const fresh = readRemembered();
        if ((recoveryBasis !== undefined && JSON.stringify(persistence ? readPaidStartRecovery(persistence, productId) : null) !== recoveryBasis) ||
          readProductDraftScenarioChoice(productId, owner) !== savedChoice ||
          fresh?.id !== remembered?.id || fresh?.role !== remembered?.role) {
          setAttempt((previous) => previous + 1);
          return false;
        }
      } catch { setState({ kind: "error" }); return false; }
      return true;
    }
    function ready(selection: ProductSelection) {
      if (!current()) return;
      // Discard can trigger a second resolution of this same form when the URL attachment changes.
      if (selection.kind !== "form" || formFocus.current?.scenarioId !== selection.scenarioId) formFocus.current = null;
      setState({ kind: "ready", selection });
    }
    async function load(sessionId: string, allowMissing = false) {
      const result = await getScenarioSession(client, sessionId, { signal: controller.signal });
      if (!current() || (!linkedId && !unchanged())) return null;
      if (!result.ok) {
        // A missing older recovery cannot block another explicitly selected result.
        // Undefined permits that fallback; null stops resolution on every other failure.
        if (allowMissing && result.error.type === "backend_error" && result.error.status === 404) return undefined;
        setState(result.error.type === "backend_error" && result.error.status === 404
          ? { kind: "unavailable", sessionId } : { kind: "error" });
        return null;
      }
      const scenarioId = result.value.scenarioId;
      if (scenarioId === undefined || !scenarios.some((s) => s.scenarioId === scenarioId)) {
        setState({ kind: result.value.scenarioId === undefined ? "identity-missing" : "unavailable", sessionId });
        return null;
      }
      return { ...result.value, scenarioId };
    }
    async function resolve() {
      if (linkedId) {
        const session = await load(linkedId);
        if (!session || !current()) return;
        if (savedChoice !== undefined && readProductDraftScenarioChoice(productId, owner) === savedChoice) {
          const rememberMode = () => drafts.get(session.scenarioId)?.mode?.select(session.scenarioId);
          if (attach.onAttachResolved) callSafely(() => attach.onAttachResolved?.(linkedId, rememberMode));
          else rememberMode();
        }
        ready({ kind: "session", sessionId: linkedId, scenarioId: session.scenarioId });
        return;
      }
      if (recovery?.kind === "pending") {
        if (scenarios.some((s) => s.scenarioId === recovery.scenarioId)) {
          ready({ kind: "pending", scenarioId: recovery.scenarioId });
        } else setState({ kind: "error" });
        return;
      }
      const acceptedId = recovery?.scenarioSessionId;
      const sessionId = chosenId ?? acceptedId ?? directId ?? remembered?.id;
      if (!sessionId) {
        ready({ kind: "form", scenarioId: (saved ?? scenarios[0]).scenarioId });
        return;
      }
      // The runtime poll verifies sessions in single-mode products. The competing paid
      // operation must be checked first, and multi-mode products need the server's mode.
      if (scenarios.length === 1 && (!recovery || recovery.scenarioId === scenarios[0].scenarioId) &&
        (!acceptedId || acceptedId === sessionId)) {
        ready({ kind: "session", sessionId, scenarioId: scenarios[0].scenarioId });
        return;
      }
      let session;
      if (acceptedId) {
        const accepted = await load(acceptedId, sessionId !== acceptedId);
        if (accepted === null) return;
        if (accepted && !terminal(accepted)) {
          ready({ kind: "session", sessionId: acceptedId, scenarioId: accepted.scenarioId });
          return;
        }
        if (sessionId === acceptedId) session = accepted;
      }
      session ??= await load(sessionId);
      if (!session) return;
      const directGuestAttachment = !persistence && sessionId === directId && sessionId !== remembered?.id;
      if (terminal(session) && !chosenId && !directGuestAttachment && saved && saved.scenarioId !== session.scenarioId) {
        ready({ kind: "form", scenarioId: saved.scenarioId });
      } else {
        ready({ kind: "session", sessionId, scenarioId: session.scenarioId });
      }
    }
    void resolve();
    return () => controller.abort();
  }, [client, attachSessionId, attachFromUrl, attempt, dismissals, drafts]);

  function requestFormFocus(scenarioId: string, origin: Element | null | undefined) {
    formFocus.current = origin === undefined ? null : { client, scenarioId, origin };
  }
  function takeFormFocus(scenarioId: string): boolean {
    const request = formFocus.current;
    if (request?.scenarioId !== scenarioId) return false;
    formFocus.current = null;
    if (request.client !== client || (client.portalIdentity && !client.portalIdentity.isCurrent())) return false;
    const active = document.activeElement;
    return active === null || active === document.body || active === request.origin;
  }
  // An attachment can be readable even when its destination cannot accept a new run.
  function canSelectForm(scenarioId: string) {
    // Before the first config a fresh form can switch modes without abandoning a result.
    return state.kind === "ready" && !locked && (available?.includes(scenarioId) ?? !client.portalIdentity) &&
      (!client.portalIdentity || client.portalIdentity.isCurrent());
  }
  function selectForm(scenarioId: string, focusOrigin?: Element | null) {
    if (!canSelectForm(scenarioId)) return;
    paidStart.releaseRejected();
    controllerRef.current?.abort();
    drafts.get(scenarioId)?.mode?.select(scenarioId);
    // A protected running operation may have temporarily hidden an older explicit result.
    // Choosing a form now also leaves that old choice; background accepted sessions stay recoverable.
    if (client.portalIdentity) dismissals.leaveChoice();
    if (available && state.kind === "ready" && state.selection.kind === "session") {
      const sessionId = state.selection.sessionId;
      callSafely(() => latest.current.attach.onAttachEnd?.(sessionId));
    }
    requestFormFocus(scenarioId, focusOrigin);
    setState({ kind: "ready", selection: { kind: "form", scenarioId } });
  }
  function discard() {
    if (state.kind !== "unavailable" && state.kind !== "identity-missing") return;
    const productId = latest.current.scenarios[0].productId;
    const persistence = getPaidPersistence(client);
    if (client.portalIdentity && !client.portalIdentity.isCurrent()) return;
    let nextRecovery: ReturnType<typeof readPaidStartRecovery> = null;
    try {
      const recovery = persistence ? readPaidStartRecovery(persistence, productId) : null;
      if (persistence && recovery?.kind === "accepted" && recovery.scenarioSessionId === state.sessionId) {
        dismissals.dismiss(() => forgetPaidStart(persistence, recovery));
      } else nextRecovery = recovery;
    } catch { setState({ kind: "error" }); return; }
    if (!latest.current.attach.dismissals) dismissals.attachment(state.sessionId);
    // A discarded link starts a fresh form in this visit. A different paid operation can still resume.
    discardedRef.current = true;
    callSafely(() => latest.current.attach.onAttachDiscard?.(state.sessionId));
    controllerRef.current?.abort();
    if (nextRecovery) {
      retry();
    } else {
      // Clearing the attachment resolves the form again. Target the same saved mode on both renders.
      const { scenarios } = latest.current;
      const saved = attachSessionId === state.sessionId
        ? savedDraftScenario(scenarios, readProductDraftScenario(productId, client.portalIdentity?.owner))
        : undefined;
      const scenarioId = (saved ?? scenarios[0]).scenarioId;
      requestFormFocus(scenarioId, document.activeElement);
      setState({ kind: "ready", selection: { kind: "form", scenarioId } });
    }
  }
  function retry() { formFocus.current = null; setState({ kind: "loading" }); setAttempt((value) => value + 1); }
  return {
    state, selectForm, canSelectForm, setAvailableScenarios, setLocked, discard, retry, takeFormFocus,
    dismissals, paidStart, draft: state.kind === "ready" ? drafts.get(state.selection.scenarioId) : undefined,
  };
}

export function ProductSelectionStatus({ selection }: { selection: ReturnType<typeof useProductSelection> }) {
  const th = useHostT();
  const t = useProductT();
  const { state, retry, discard } = selection;
  if (state.kind === "loading") return <p role="status">{th("loading", { product: t("title") })}</p>;
  if (state.kind === "error") return <ErrorState message={th("errors.connectionLost")} onRetry={retry} />;
  if (state.kind === "ready") return null;
  return <Card className={styles.stack}>
    <ErrorState message={th(state.kind === "identity-missing" ? "errors.attachmentUnrecognized" : "errors.attachmentUnavailable")}
      onRetry={state.kind === "identity-missing" ? retry : undefined} embedded />
    <Button variant="secondary" onClick={() => discard()}>{th("workspace.newTask")}</Button>
  </Card>;
}
