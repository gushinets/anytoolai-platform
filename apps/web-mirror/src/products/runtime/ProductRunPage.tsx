"use client";

import { useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import { useIsomorphicLayoutEffect } from "../../lib/useIsomorphicLayoutEffect";
import { Button, Card, preventRepeatedEnter } from "@anytoolai/shared-ui";
import {
  copyResultAndRecordActivation,
  COPY_RESULT_NEXT_ACTION_ID,
  createHandoff,
  createWindowNavigator,
  getResult,
  getRuntimeConfig,
  isAmbiguousFailure,
  isGuestIdentityNotFound,
  isIdempotencyKeyConflict,
  isPaidAccessDenied,
  isPaidAccessUnavailable,
  isQuotaExhausted,
  isQuotaCapacityReserved,
  isResultNotFound,
  isResultUnavailable,
  isScenarioActionConflict,
  isScenarioCheckpointConflict,
  openHandoffConsent,
  nextAction,
  pollScenarioSession,
  prepareScenarioStart,
  readPaidStartRecovery,
  restorePaidScenarioStart,
  clearPaidStartRecovery,
  refreshGuestIdentity,
  type AsyncStorage,
  type PlatformApiClient,
  type PlatformApiError,
  type PreparedScenarioStart,
  type RuntimeQuotaSummary,
  type RuntimeRendererHint,
  type ScenarioSession,
} from "@anytoolai/ce-kit";
import { ErrorState } from "../../components/ErrorState";
import { DataProcessingNotice, DATA_NOTICE_ID } from "../../components/DataProcessingNotice";
import { LanguageSwitcher, PORTAL_ACCOUNT_PRODUCTS_TITLES, useHostT, useProductT } from "../../i18n";
import { getClientStorage } from "./clientStorage";
import { webBaseUrlFromProductLocation } from "../../lib/hostUrls";
import { forgetChosenAttachSession, preferSavedOwnRun, type AttachProps } from "./attachSession";
import { productDraftKey, readProductDraft, readProductDraftScenario, saveDraftValues, saveDraftRun, saveProductDraftScenario, clearProductDraft } from "./draftStorage";
import { callSafely } from "./callSafely";
import { ProductSelectionStatus, useProductSelection, type ProductSelection } from "./useProductSelection";
import { isProductEnabled } from "./enabledProducts";
import { useLatest } from "./useLatest";
import { portalPaidDenialDestination } from "../../lib/portalUrls";
import { getPaidPersistence } from "../../lib/portalSession";
import type { FieldError } from "./fieldValidation";
import { ProductQuotaStore, UNKNOWN_QUOTA, type QuotaAdmission } from "./quotaAdmission";
import { ProductShellContext } from "./ProductShellContext";
import { RunProgress } from "./RunProgress";
import { assertNever, type CheckpointOutcome, type ProductDefinition, type ProductRunEvent } from "./productDefinition";
import styles from "./ProductRunPage.module.css";

export type ProductRunPageProps<V extends Record<string, unknown>, R> = AttachProps & {
  definition: ProductDefinition<V, R>;
  client: PlatformApiClient;
  quotaStore?: ProductQuotaStore;
  /**
   * Generic event integration point (ANY-453's "The foundation exposes callbacks/integration
   * points and tests them with injected handlers; product integration verifies the real event
   * path after both prerequisites are ready" -- ANY-17 owns that real event path). No real
   * dispatch is wired here; this only exposes and tests the callback contract.
   */
  onEvent?: (event: ProductRunEvent) => void;
  /**
   * Fires whenever this mount's locked state changes: a run in flight (submitting/running, an ambiguous
   * failure that may still be running server-side), a handoff being created or navigated to, or an
   * attached session or selected pending recovery that is still booting. A multi-mode caller disables
   * its mode switch while `true`.
   * (It is not what the shell's "a run is in progress" warning follows: that one is driven by the run
   * alone.)
   *
   * Why it exists -- code review finding: a multi-mode product (Client Update Writer) that remounts
   * `ProductRunPage` on every mode switch (`key={modeId}`) could switch mode mid-run, abandoning an
   * already-accepted, quota-consuming scenario run: the remount's cleanup aborts the poll/result fetch, but
   * the backend keeps running it and the result is lost to the UI. This lets a multi-mode caller disable its
   * own mode switch while `true`, without the shared runtime needing to know what "mode switching" means
   * for any particular product. Single-mode products (ProposalAI) have nothing to gate on this.
   */
  onLockedChange?: (locked: boolean) => void;
  /** Optional continuation to a product's initial form after the shared reset. */
  onStartAnother?: (() => void) | null; // null when the destination form is unavailable
  /**
   * Scopes the `product_viewed`/`form_started` once-per-visit dedupe below to one real page visit
   * -- code review finding: keying that dedupe by `(client, productId)` alone meant it lived for
   * as long as the `client` instance did, not for one visit. `apps/web-mirror/src/app/products/
   * [productId]/page.tsx` uses the page-load-wide `getPlatformApiClient()`, so a client-side
   * navigation between products (none exists in the app today, but the client would survive one) and
   * a genuine A -> B -> A revisit share that same client -- without a
   * visit-scoped key, the second visit to A silently emitted neither event. The route wrapper
   * mints a fresh `visitId` per landing on a product (see its own comment); a multi-mode product's
   * several `ProductRunPage` mounts (one per mode switch) all receive the *same* `visitId` from
   * their shared parent, so switching modes still doesn't refire either event. Falls back to
   * `productId` alone when omitted, matching the previous (lifetime-of-client-scoped) behavior --
   * every existing test constructs `ProductRunPage` directly without a route wrapper.
   */
  visitId?: string;
};

/**
 * Invokes a caller-supplied event handler defensively: neither a synchronous throw nor an async
 * handler's later rejection (TS's `() => void` return type structurally accepts `() => Promise<void>`,
 * so an `async` handler is a legal `onEvent`) may break the product page (ANY-453: "keep analytics
 * failure non-blocking"). `Promise.resolve(...)` correctly adopts a genuine thenable and just
 * wraps a plain sync return value otherwise, so no manual `.then`-sniffing is needed.
 */
function emitEvent(handler: ((event: ProductRunEvent) => void) | undefined, event: ProductRunEvent): void {
  callSafely(() => handler?.(event));
}

/**
 * A per-(client, key) cache that only remembers a *successful* (`ok: true`) resolution --
 * code review finding: an earlier version cached the raw pending promise unconditionally, so a
 * single transient network failure got remembered forever (`getRuntimeConfig`/`getQuota` resolve
 * `{ok: false}` on failure rather than rejecting, so nothing ever naturally evicted it). A
 * `{ok: false}` result is left uncached, so the next caller retries instead of replaying the same
 * dead failure until a full page reload.
 */
function cacheSuccessOnly<T extends { ok: boolean }>(
  cache: WeakMap<PlatformApiClient, Map<string, Promise<T>>>,
  client: PlatformApiClient,
  key: string,
  fetch: () => Promise<T>,
): Promise<T> {
  let byKey = cache.get(client);
  if (!byKey) {
    byKey = new Map();
    cache.set(client, byKey);
  }
  const cached = byKey.get(key);
  if (cached) {
    return cached;
  }
  const pending = fetch();
  byKey.set(key, pending);
  const settledByKey = byKey;
  function evictIfCurrent() {
    if (settledByKey.get(key) === pending) {
      settledByKey.delete(key);
    }
  }
  // Code review finding: `fetch` is only documented to resolve `{ok: false}` on failure, not to
  // reject -- but nothing enforces that (a thrown error inside it, e.g. from response parsing,
  // still rejects this `async function`'s promise). Without a rejection handler here, that promise
  // stayed cached forever for `(client, key)`, defeating this function's whole purpose; evicting
  // on rejection too, not just on `{ok: false}`, closes that gap. The caller's own subscription to
  // `pending` (returned below) still sees the rejection independently -- this only stops it being
  // replayed to the next caller.
  void pending.then((result) => {
    if (!result.ok) {
      evictIfCurrent();
    }
  }, evictIfCurrent);
  return pending;
}

// The start request creates the session and job; on a slow backend it can take longer than the
// client's 10 s default, and an aborted request cannot be told apart from a lost response.
const START_TIMEOUT_MS = 20_000;

/** Clipboard write for browsers or embedded views that block `navigator.clipboard`: the legacy
 * `execCommand("copy")` through a temporary textarea. Rejects when neither path works. */
async function writeTextToClipboard(value: string): Promise<void> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return;
    }
  } catch {
    // fall through to the legacy path
  }
  if (typeof document.execCommand !== "function") {
    throw new Error("Clipboard unavailable.");
  }
  // The temporary textarea steals focus and the selection; give both back so a keyboard user does
  // not lose their place after a copy.
  const previouslyFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const textarea = document.createElement("textarea");
  textarea.value = value;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  try {
    textarea.select();
    if (!document.execCommand("copy")) {
      throw new Error("Clipboard unavailable.");
    }
  } finally {
    document.body.removeChild(textarea);
    previouslyFocused?.focus();
  }
}

// Runtime config is immutable per (client, productId) for the lifetime of a page load -- caching
// it here means a product that mounts several ProductRunPage instances for the same productId in
// sequence (e.g. Client Update Writer's mode switcher, which remounts on every mode change since
// each mode's form values have an incompatible shape) doesn't re-fetch identical data on every
// switch. Keyed by the client instance (not a bare module-level cache) so distinct clients --
// different tests, or a real app with more than one client -- never share entries.
//
// Guest identity caches through guestStorage. Mutable quota lives in the page-owned store,
// separately scoped by guest/policy and refreshed after execution.
const runtimeConfigCache = new WeakMap<PlatformApiClient, Map<string, ReturnType<typeof getRuntimeConfig>>>();

function getCachedRuntimeConfig(client: PlatformApiClient, productId: string) {
  return cacheSuccessOnly(runtimeConfigCache, client, productId, () => getRuntimeConfig(client, productId));
}

function canRetryRuntimeConfig(error: PlatformApiError): boolean {
  // A timed-out or rate-limited GET can be retried manually without replaying a start.
  return isAmbiguousFailure(error) || ("status" in error && (error.status === 408 || error.status === 429));
}

/**
 * Tracks which top-of-funnel events have already fired for a given (client, scope key) -- not a
 * per-component-instance `useRef`, because a product whose page remounts `ProductRunPage` for the
 * same product (Client Update Writer's mode switcher, via `key={modeId}`) would otherwise refire
 * `product_viewed`/`form_started` once per mode visited instead of once per real visit to that
 * product (code review finding). Survives across those remounts the same way `getCachedRuntimeConfig`
 * does, by living outside the component instance; StrictMode's mount -> cleanup -> remount replay
 * still only fires each event once, same as before.
 *
 * The scope key is `visitId ?? productId` (see `ProductRunPageProps.visitId`'s own docstring):
 * a bare `productId` key alone (an earlier version of this cache) lived for as long as the
 * `client` instance did, not for one visit -- `apps/web-mirror/src/app/products/[productId]/
 * page.tsx` uses the page-load-wide `getPlatformApiClient()`, so a client-side navigation between
 * products (none exists in the app today, but the client would survive one) shares that same client
 * and a genuine A -> B -> A revisit silently
 * undercounted the second visit to A (code review finding). `visitId` closes that gap for the
 * real production route; direct `ProductRunPage` construction (every current test) has no route
 * wrapper to mint one and keeps the old, simpler `productId`-only scoping.
 */
const firedEventTypesCache = new WeakMap<PlatformApiClient, Map<string, Set<string>>>();

function hasEventFired(client: PlatformApiClient, scopeKey: string, eventType: string): boolean {
  return firedEventTypesCache.get(client)?.get(scopeKey)?.has(eventType) ?? false;
}

function markEventFired(client: PlatformApiClient, scopeKey: string, eventType: string): void {
  let byScopeKey = firedEventTypesCache.get(client);
  if (!byScopeKey) {
    byScopeKey = new Map();
    firedEventTypesCache.set(client, byScopeKey);
  }
  let fired = byScopeKey.get(scopeKey);
  if (!fired) {
    fired = new Set();
    byScopeKey.set(scopeKey, fired);
  }
  fired.add(eventType);
}


function shallowEqualValues(a: Record<string, unknown>, b: unknown): boolean {
  if (typeof b !== "object" || b === null || Array.isArray(b)) return false;
  const entries = Object.entries(b);
  return Object.keys(a).length === entries.length && entries.every(([key, value]) => Object.hasOwn(a, key) && Object.is(a[key], value));
}

type OutputSchema = Pick<RuntimeRendererHint, "schemaRef" | "schemaVersion">;

type BootState =
  | { kind: "loading" }
  | { kind: "boot-error"; retryable: boolean }
  | { kind: "recovery"; outputSchema: OutputSchema; configRetry?: "available" | "loading" }
  | {
    kind: "ready";
    scenarioId: string;
    frontendId: string;
    quotaPolicy: RuntimeQuotaSummary | null;
    quotaAdmission: QuotaAdmission | null;
    outputSchema: OutputSchema;
  };

/** Why a run is retryable. A closed reason -- not finished English prose -- so an error already on
 * screen re-renders in the new language when the UI locale changes (`host.errors.<reason>`). */
type RetryReason = "startFailed" | "paidAccessUnavailable" | "timeout" | "connectionLost" | "tryAgain" | "quotaCapacityReserved" | "storageUnavailable" | "savedOperationPending";

// Settings retries may change admission for future runs. The current run keeps its original contract.
type PendingStart<V> = { prepared: PreparedScenarioStart; input: V; outputSchema: OutputSchema };
type SessionTarget = { scenarioSessionId: string; outputSchema: OutputSchema };
type ResultTarget = SessionTarget & {
  resultArtifactId: string;
  checkpointId: string | null;
  allowedNextActions: readonly string[];
};

type Phase<R, K extends PropertyKey> =
  | { kind: "idle" }
  | { kind: "submitting" }
  | { kind: "running"; scenarioSessionId: string }
  | { kind: "result"; scenarioSessionId: string; checkpointId: string | null; result: R }
  | { kind: "quota-exhausted" }
  | { kind: "paid-access-denied" }
  | { kind: "retryable-error"; reason: RetryReason }
  /**
   * The scenario session itself completed successfully (we have a `resultArtifactId`) but the
   * `GET /v1/results/{id}` call failed -- a transient/ambiguous fetch problem, not a backend
   * conclusion about the run. Distinct from "unknown-error": retrying here only re-fetches the
   * same artifact, it never starts a new scenario run (see `fetchResult`/`handleRetryResult`).
   */
  | { kind: "result-fetch-error"; target: ResultTarget }
  | { kind: "unknown-error"; inputError?: ScenarioSession["inputError"]; correctionField?: K };

/**
 * The shared, product-neutral web product runtime: guest identity + runtime config + advisory
 * quota on mount, the product's own form, an idempotent scenario start, bounded polling, the
 * canonical result handed to the product's renderer, and copy activation via the product's next
 * action. Contains no product meaning and imports no product module -- everything
 * product-specific arrives through `definition` (see `productDefinition.ts`).
 *
 * Extracted from the first real product (ProposalAI) once that product had proven which parts
 * were genuinely product-neutral, per ANY-453's team-lead guidance (docs/exec-plans/active/
 * any-453-shared-web-product-runtime-foundation.md) -- not designed up front.
 */
export function ProductRunPage<V extends Record<string, unknown>, R>(props: ProductRunPageProps<V, R>) {
  const selection = useProductSelection(props.client, [props.definition], props);
  if (selection.state.kind !== "ready") return <ProductSelectionStatus selection={selection} />;
  return <ResolvedProductRunPage {...props} selection={selection.state.selection} takeFormFocus={selection.takeFormFocus} />;
}

type RejectedInput<V> = Partial<Record<keyof V, { input: Partial<V>; error: FieldError }>>;

type VisitRunRecovery =
  | { kind: "unselected"; retiredIds: readonly string[] }
  | { kind: "selected"; sessionId: string | null };

/** Form-owned data that must survive a mode remount, not a fresh product visit. */
export type VisitFormSnapshot<V> = {
  values?: V;
  rejectedInput?: RejectedInput<V> | null;
  /** Before an own run is selected, a terminal attachment must not exclude unrelated saved runs. */
  runRecovery?: VisitRunRecovery;
};

export function ResolvedProductRunPage<V extends Record<string, unknown>, R>({
  definition,
  client,
  quotaStore: inheritedQuotaStore,
  onEvent,
  onLockedChange,
  onStartAnother,
  visitId,
  selection,
  onAttachBegin,
  onAttachEnd,
  initialVisitForm,
  onVisitFormChange,
  takeFormFocus,
  onAvailableScenarios,
}: ProductRunPageProps<V, R> & {
  selection: ProductSelection;
  onAvailableScenarios?: (ids: readonly string[]) => void;
  takeFormFocus?: (scenarioId: string) => boolean;
  initialVisitForm?: VisitFormSnapshot<V>;
  /** Merge edits and known-input verdicts; null resets the active form. */
  onVisitFormChange?: (change: VisitFormSnapshot<V> | null) => void;
}) {
  const attachSessionId = selection.kind === "session" ? selection.sessionId : undefined;
  const { Fields, Result } = definition;
  const paid = client.portalIdentity !== undefined;
  const draftOwner = client.portalIdentity?.owner;
  const visitRunRecoveryRef = useRef(initialVisitForm?.runRecovery);
  const [paidPersistence] = useState(() => getPaidPersistence(client));
  const [recoveryState] = useState(() => {
    try {
      return { recovery: paidPersistence ? readPaidStartRecovery(paidPersistence, definition.productId) : null, failed: false };
    } catch { return { recovery: null, failed: true }; }
  });
  const recovery = selection.kind !== "form" && recoveryState.recovery?.scenarioId === definition.scenarioId ? recoveryState.recovery : null;
  const restoredStartRef = useRef<PreparedScenarioStart | null>(null);
  const th = useHostT();
  const tp = useProductT();
  const title = tp("title");
  const shell = useContext(ProductShellContext);
  const inProductShell = shell !== null;
  const [localQuotaStore] = useState(() => new ProductQuotaStore());
  const quotaStore = shell?.quotaStore ?? inheritedQuotaStore ?? localQuotaStore;
  // Inside ProductPageShell the shell owns the one <main> (heading, product controls such as a
  // mode selector, and this run content share it); standalone, this page is its own landmark.
  const Root = inProductShell ? "div" : "main";

  // Always-current `onEvent` behind a ref, refreshed after every render. Used by every
  // emitEvent() call site below, not just the mount effect: `handleSubmit`/`handleRetry`/
  // `updateField` are genuinely synchronous DOM-event-handler closures where using the `onEvent`
  // prop directly would already be safe, but `runPoll` (a multi-second async continuation) and
  // `handleCopy` (invoked from the product renderer's own copy-button handler, itself async) are
  // not -- either can run after a re-render has already handed the parent a new
  // `onEvent` identity, and a closure captured before that await would fire the stale one. Using
  // the ref uniformly, rather than trying to classify each call site as "safe," avoids
  // re-introducing this exact bug: an earlier version used `onEvent` directly in `runPoll`.
  const onEventRef = useLatest(onEvent);
  // The attach callbacks are read from async continuations too (a terminal failure after a poll), so they
  // get the same always-current treatment.
  const onAttachBeginRef = useLatest(() => onAttachBegin?.(attachSessionId));
  const onAttachEndRef = useLatest(() => onAttachEnd?.(attachSessionId));
  // Bumped by every fetchResult() call; see that function's own comment for why.
  const resultFetchGenerationRef = useRef(0);
  // True once any concurrent fetchResult() call for the current session has reached a definitive,
  // artifact-deterministic outcome (a usable result, a malformed one, or a permanently-unavailable
  // rejection); reset per session at the top of runPoll(). See fetchResult()'s own comment.
  const resultFetchSettledRef = useRef(false);
  // The scenarioSessionId runPoll() is currently polling/fetching a result for -- set at the top
  // of runPoll(), alongside resultFetchSettledRef's own reset. `controllerRef`'s AbortController
  // lives for the whole component, not per logical run, so a fetchResult() call from an *older*
  // session (still in flight when the user starts a brand new one) never gets aborted on its own;
  // this is what fetchResult() checks to recognize and discard such a call, however it resolves.
  const activeSessionRef = useRef<SessionTarget | null>(null);

  const [boot, setBoot] = useState<BootState>({ kind: "loading" });
  const quotaAdmission = boot.kind === "ready" ? boot.quotaAdmission : null;
  const quotaSnapshot = useSyncExternalStore(
    quotaAdmission?.subscribe ?? subscribeWithoutQuota,
    quotaAdmission?.getSnapshot ?? unknownQuotaSnapshot,
    unknownQuotaSnapshot,
  );
  const quota = quotaSnapshot.quota;
  const [guestId, setGuestId] = useState<string | undefined>(undefined);
  const identityUnavailable = !paid && guestId === undefined;
  // See `getClientStorage`: one storage per client, so a remount never mints a new guest.
  const [guestStorage] = useState<AsyncStorage>(() => getClientStorage(client));
  // Fresh AbortController created inside the effect itself, not a `useState` singleton: aborts
  // every component-owned read (identity/runtime-config on mount, poll/result while a run is
  // active) on unmount so none of them can call setState after this component is gone. A
  // `useState`-held controller would be the SAME instance across React StrictMode's double-invoke
  // of effects (mount -> cleanup -> remount): that cleanup's abort() would permanently kill the
  // single shared instance before the remount's own effects (or any later user action) ever got
  // to use it, leaving every subsequent request short-circuited by `signal.aborted` forever.
  // Recreating the controller inside the effect gives each invocation, including a StrictMode
  // replay, its own independent, un-aborted controller.
  const controllerRef = useRef<AbortController | null>(null);
  const formRef = useRef<HTMLFormElement | null>(null);
  const formHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const pendingErrorFocusRef = useRef<(() => boolean) | null>(null);
  const resultHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const lastFocusedResultRef = useRef<string | null>(null);
  const activeInputRef = useRef<V | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    controllerRef.current = controller;
    return () => {
      controller.abort();
    };
  }, []);

  const [values, setValues] = useState<V>(
    selection.kind === "form" ? initialVisitForm?.values ?? definition.emptyValues : definition.emptyValues,
  );
  const canStartFromValues = definition.canStartFromValues?.(values) ?? true;
  const valuesRef = useLatest(values);
  const initialRejection = selection.kind === "form" ? initialVisitForm?.rejectedInput ?? null : null;
  const rejectedInputRef = useRef(initialRejection);
  const liveValidationFieldsRef = useRef(new Set<keyof V>(Object.keys(initialRejection ?? {})));
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<keyof V, FieldError>>>(() => {
    const errors: Partial<Record<keyof V, FieldError>> = {};
    if (initialRejection !== null) {
      const validated = validateFields(values);
      for (const field in initialRejection) {
        if (validated[field]) errors[field] = validated[field];
      }
    }
    return errors;
  });
  const [phase, setPhase] = useState<Phase<R, keyof V>>({ kind: "idle" });
  const quotaExhausted = quotaSnapshot.status === "exhausted" || (quotaAdmission === null && phase.kind === "quota-exhausted");
  // Ambiguous/accepted retries retain timing; a definite rejection lets the next start reset it.
  const [runStartedAtMs, setRunStartedAtMs] = useState<number | null>(null);
  const [displayedResult, setDisplayedResult] = useState<ResultTarget & {
    result: R;
    // Null for a result attached from an already-queued session (no local input to compare).
    input: V | null;
    // True for the attached (handoff) session's result, false for the person's own run.
    attached: boolean;
    // Retain the session-owned identity after resumedRunRef clears on success.
    resumed: boolean;
  } | null>(null);
  // Reading an attached result does not require the identity needed to continue to a new run.
  const checkpointTarget = boot.kind === "ready" && !identityUnavailable && phase.kind === "result" &&
    displayedResult?.checkpointId ? displayedResult : null;
  const actionableResultRef = useRef<typeof displayedResult>(null);
  const acknowledgementInFlight = useRef<typeof displayedResult>(null);
  const [acknowledgingResult, setAcknowledgingResult] = useState<typeof displayedResult>(null);
  const confirmationPending = checkpointTarget !== null && acknowledgingResult === checkpointTarget;
  useIsomorphicLayoutEffect(() => {
    actionableResultRef.current = checkpointTarget;
    return () => { actionableResultRef.current = null; };
  }, [checkpointTarget]);
  // Opt-out runs and failed persistence keep the attachment until the replacement result commits.
  const previousDisplayedRef = useRef(displayedResult);
  useEffect(() => {
    if (previousDisplayedRef.current?.attached && displayedResult && !displayedResult.attached) {
      callSafely(onAttachEndRef.current);
    }
    previousDisplayedRef.current = displayedResult;
  }, [displayedResult, onAttachEndRef]);
  useEffect(() => {
    if (phase.kind === "paid-access-denied" || (phase.kind === "retryable-error" && phase.reason === "paidAccessUnavailable")) {
      resultHeadingRef.current?.focus();
      return;
    }
    if (phase.kind !== "result" || lastFocusedResultRef.current === phase.scenarioSessionId) {
      return;
    }
    lastFocusedResultRef.current = phase.scenarioSessionId;
    resultHeadingRef.current?.focus();
  }, [phase]);
  // Emits `scenario_completed` once per scenario session, after the `result` phase has actually
  // committed (ANY-17/ANY-248: `web.result_viewed` is the first *successful rendering*). The ref
  // dedupes across re-renders, StrictMode's effect replay and `guestId`/`definition` identity changes.
  const resultEventSessionRef = useRef<string | null>(null);
  useEffect(() => {
    if (phase.kind !== "result" || resultEventSessionRef.current === phase.scenarioSessionId) {
      return;
    }
    resultEventSessionRef.current = phase.scenarioSessionId;
    let resultViewed: boolean;
    try {
      resultViewed = definition.emitsResultViewed?.(phase.result) ?? true;
    } catch {
      // A product hook must not break the page (ANY-453: analytics failure is non-blocking).
      resultViewed = false;
    }
    emitEvent(onEventRef.current, {
      type: "scenario_completed",
      scenarioSessionId: phase.scenarioSessionId,
      // Recovered sessions own their identity; a reload may have minted a different page guest.
      guestId: displayedResult?.attached || displayedResult?.resumed ? undefined : guestId,
      resultViewed,
    });
  }, [phase, guestId, definition, displayedResult, onEventRef]);
  // Holds the one Idempotency-Key-bound handle for the current logical submission (ANY-150): a
  // "Try again" after a retryable failure reuses `.execute()` on this same handle so the backend
  // can collapse a duplicate submit into the original session instead of spending quota twice.
  // Editing after a definite rejection makes the next submit build a new handle instead.
  // Declared before `busy` below, which reads it.
  const [pendingStart, setPendingStart] = useState<PendingStart<V> | null>(null);
  const reusesStart = pendingStart !== null && shallowEqualValues(pendingStart.input, values);
  const unchangedLanguageInput = Object.values(validateFields(values)).some(error => error?.code === "language_source_unresolved") ||
    (phase.kind === "unknown-error" && phase.inputError === "language_source_unresolved" &&
    activeInputRef.current !== null && shallowEqualValues(normalizeValues(activeInputRef.current), normalizeValues(values)));
  const activePreparedRef = useRef<PreparedScenarioStart | null>(null);
  // A later rejection settles only that attempt. Earlier unresolved sends of the same key may
  // still accept, so keep their lock and recovery handle across automatic and manual retries.
  const uncertainStartsRef = useRef(new WeakSet<PreparedScenarioStart>());
  const startInFlightRef = useRef(false);
  // Once accepted, retry polls this session instead of sending another start.
  const startedSessionsRef = useRef(new WeakMap<PreparedScenarioStart, string>());
  function quotaBlocksSubmit(): boolean {
    // A definitely capacity-rejected key can still create its first execution; only recovery bypasses admission.
    const recoveringStart = reusesStart && pendingStart !== null &&
      (uncertainStartsRef.current.has(pendingStart.prepared) || startedSessionsRef.current.has(pendingStart.prepared));
    return !recoveringStart && (quotaAdmission?.blocksNewRun() ?? (phase.kind === "quota-exhausted"));
  }
  // True while the run on screen is the attached session (no local submit since): "Try again"
  // re-polls it instead of validating an empty form or starting a second, quota-spending run.
  const attachActiveRef = useRef(false);
  // A restored own run retries polling instead of spending quota on a new start.
  const resumedRunRef = useRef<string | null>(null);
  const resumeCheckedRef = useRef(false);
  // The session id this mount has started polling (see the attach effect below).
  const attachedSessionRef = useRef<string | null>(null);
  // Render-visible twin of the ref above: true once polling of the attached session has started. Both stay:
  // the effect that starts the poll needs a value that is current in the same tick (a StrictMode replay of the
  // effect would otherwise poll twice), while `busy` needs one that re-renders.
  const [attachBegun, setAttachBegun] = useState(false);
  // A handoff being created (`POST /v1/handoffs`) is a pending navigation: it must exclude a new run,
  // or the navigation would land on the previous result's consent over the run just started.
  // One state, mirrored in a ref so every handler (not only the disabled DOM) sees the same value in the
  // same tick: "creating" while the POST is pending, "navigating" once the same-tab navigation started
  // (the page is about to unload, so it stays locked, with a visible status, until it does or a bfcache
  // return resets it), "failed" for a safe message. No timer: how long a navigation takes is a guess.
  const [handoffStatus, setHandoffState] = useState<HandoffUiStatus>("idle");
  const handoffStatusRef = useRef(handoffStatus);
  function setHandoffStatus(next: HandoffUiStatus) {
    handoffStatusRef.current = next;
    setHandoffState(next);
  }
  // Copy activations whose `copy_result` POST has not settled (it outlives the "Copied" feedback): see "Stay".
  const [copyActivationsInFlight, setCopyActivationsInFlight] = useState(0);
  const handoffLocked = HANDOFF_STATUS_IS_LOCKED[handoffStatus];
  const isHandoffLocked = () => HANDOFF_STATUS_IS_LOCKED[handoffStatusRef.current];
  // Ambiguous start/poll failures keep the execution locked: remounting would lose its only
  // reattachment handle. Capacity rejection permits editing/mode changes only when every earlier
  // send of that key also had a definite rejection. Retain the key for an unchanged retry.
  const capacityRejectedSafely = phase.kind === "retryable-error" &&
    phase.reason === "quotaCapacityReserved" && pendingStart !== null &&
    !uncertainStartsRef.current.has(pendingStart.prepared);
  //
  // Code review finding: `result-fetch-error` needs the same "unsafe to abandon" treatment for a
  // different reason -- that phase means the scenario session already completed and consumed its
  // quota unit, and only the follow-up `GET /results/{id}` failed. There's no `pendingStart` to
  // reattach to (a fresh submit was never on the table), but remounting would still destroy the
  // only handle the UI has left on a completed result (`resultArtifactId`), stranding it
  // just as permanently as abandoning an ambiguous start would. It never renders the form (see the
  // phase switch below), so this has no effect on the Submit button/fields.
  const busy =
    phase.kind === "submitting" ||
    phase.kind === "running" ||
    phase.kind === "result-fetch-error" ||
    // An ambiguous failure keeps the run "live": a started run through its Idempotency-Key
    // (`pendingStart`), an attached handoff session through the session itself. Both may still be
    // running server-side, so abandoning this mount (a mode switch) would lose the only handle.
    (phase.kind === "retryable-error" && !capacityRejectedSafely &&
      (pendingStart !== null || attachActiveRef.current || resumedRunRef.current !== null));
  // An attached (already queued and reserved) session that has not started polling yet (runtime config and
  // identity still loading): a mode switch would drop it before it could attach. A failed boot releases the
  // lock: nothing is running, and a mode switch before the attach began does not forget the persisted
  // session (`useAttachSession`), so a reload still retries it.
  const attachBooting = Boolean(attachSessionId) && !attachBegun && boot.kind !== "boot-error";
  // What disables the form and locks the mode switch (`onLockedChange`): a run in flight, an attached
  // session or selected replay about to start, or a handoff being created or navigated to (its navigation
  // must not race a new run). Kept apart from `busy`, which alone drives the shell's "a run is in progress" warning: neither a
  // booting attach nor a handoff request is a run on screen yet.
  // A selected durable pending start is protected even before the replay effect claims it.
  // An explicitly selected historical session may have its own background pending recovery.
  const pendingReplayBooting = selection.kind === "pending" && recovery?.kind === "pending" && restoredStartRef.current === null;
  const locked = busy || attachBooting || pendingReplayBooting || handoffLocked;
  useIsomorphicLayoutEffect(() => {
    if (locked || !pendingErrorFocusRef.current) return;
    const shouldFocus = pendingErrorFocusRef.current;
    pendingErrorFocusRef.current = null;
    if (shouldFocus()) formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [fieldErrors, locked]);
  // The destination consumes the visit-owned request only after its own controls mount.
  useIsomorphicLayoutEffect(() => {
    if (selection.kind !== "form" || !takeFormFocus) return;
    if (boot.kind === "boot-error") {
      takeFormFocus(selection.scenarioId);
      return;
    }
    const form = formRef.current;
    if (locked || !form || !takeFormFocus(selection.scenarioId)) return;
    const target = form.querySelector<HTMLElement>('textarea:not(:disabled):not([readonly]), input:not([type="hidden"]):not(:disabled):not([readonly])') ??
      form.querySelector<HTMLElement>('button[type="submit"]:not(:disabled)') ?? formHeadingRef.current;
    target?.focus();
  }, [selection, boot.kind, locked, takeFormFocus]);
  // Always-current, same reasoning as `onEventRef` above -- `onLockedChange` itself is not a
  // dependency of the effect below (a new identity every render must not re-fire it).
  const onLockedChangeRef = useLatest(onLockedChange);
  useIsomorphicLayoutEffect(() => {
    onLockedChangeRef.current?.(locked);
  }, [locked]);
  // The shell's "All tools" warning follows the same `busy`; on unmount it must not keep claiming a
  // run is in flight (e.g. a mode switch remounts this page).
  useIsomorphicLayoutEffect(() => {
    shell?.reportBusy(busy);
  }, [busy, shell]);
  useIsomorphicLayoutEffect(() => () => shell?.reportBusy(false), [shell]);

  const productId = definition.productId;
  const draftKey = definition.draft ? productDraftKey(productId, definition.messageScope, draftOwner) : null;
  const parseStoredValues = useCallback((raw: unknown): V | null => {
    if (!definition.draft || raw === undefined) return null;
    try {
      return definition.draft.parseValues(raw);
    } catch {
      return null;
    }
  }, [definition]);
  function rememberRunRecovery(recovery: VisitRunRecovery) {
    visitRunRecoveryRef.current = recovery;
    onVisitFormChange?.({ runRecovery: recovery });
  }

  function retireDraftRun(sessionId: string) {
    if (draftKey === null) return;
    const recovery = visitRunRecoveryRef.current;
    if (recovery?.kind === "selected") {
      if (recovery.sessionId === sessionId) rememberRunRecovery({ kind: "selected", sessionId: null });
    } else {
      const retiredIds = recovery?.retiredIds ?? [];
      if (!retiredIds.includes(sessionId)) rememberRunRecovery({ kind: "unselected", retiredIds: [...retiredIds, sessionId] });
    }
    // The visit decision is authoritative even if reading or clearing the disk record fails.
    if (readProductDraft(draftKey)?.run?.scenarioSessionId === sessionId) saveDraftRun(draftKey, null);
  }

  const restoredDraftRef = useRef(false);
  const pendingVisitValuesRef = useRef<V | null>(null);
  const [manualDraft, setManualDraft] = useState<V | null>(null);
  useEffect(() => {
    if (restoredDraftRef.current || draftKey === null || (client.portalIdentity && !client.portalIdentity.isCurrent())) return;
    restoredDraftRef.current = true;
    const stored = readProductDraft(draftKey);
    if (paid && attachSessionId && stored?.run?.scenarioSessionId === attachSessionId) {
      activeInputRef.current = parseStoredValues(stored.run.input);
    }
    const restored = parseStoredValues(stored?.values);
    if (selection.kind === "form") {
      if (initialVisitForm?.values !== undefined) return;
      const visibleValues = restored ?? definition.emptyValues;
      pendingVisitValuesRef.current = visibleValues;
      setValues(visibleValues);
      return;
    }
    if (restored === null) return;
    if (!attachSessionId || (paid && stored?.run?.scenarioSessionId === attachSessionId)) {
      pendingVisitValuesRef.current = restored;
      setValues(restored);
    } else if (paid) {
      // An older draft has no proof of belonging to this result. Restore only on request.
      setManualDraft(restored);
    }
  }, [client, draftKey, parseStoredValues, attachSessionId, paid, selection.kind, initialVisitForm, definition.emptyValues]);
  useIsomorphicLayoutEffect(() => {
    // A mode can be left during boot; only committed form values may supersede storage.
    if ((boot.kind !== "ready" && boot.kind !== "recovery") || !formRef.current ||
      pendingVisitValuesRef.current !== values || (client.portalIdentity && !client.portalIdentity.isCurrent())) return;
    pendingVisitValuesRef.current = null;
    onVisitFormChange?.({ values });
  }, [boot.kind, values, client, onVisitFormChange]);
  const scenarioId = definition.scenarioId;
  const { schemaRef, schemaVersion } = definition.outputSchema;
  function forgetPaidRecovery() {
    if (!paidPersistence || !paidPersistence.isCurrent()) return;
    try {
      if (activePreparedRef.current) {
        activePreparedRef.current.forgetRecovery();
        activePreparedRef.current = null;
        return;
      }
      const saved = readPaidStartRecovery(paidPersistence, productId);
      // Ending a selected historical result only forgets that result, never another operation.
      if (!attachActiveRef.current || saved?.kind !== "accepted" || saved.scenarioSessionId !== attachedSessionRef.current) return;
      clearPaidStartRecovery(paidPersistence.storage, productId);
    } catch { /* Retain recovery if tab storage cannot safely read or remove it. */ }
  }
  // See `ProductRunPageProps.visitId`'s own docstring: falls back to `productId` alone (the old
  // behavior) when no route wrapper supplies a per-visit id.
  const eventScopeKey = visitId ?? productId;
  const loadRuntime = useCallback(() => {
    // Snapshotted once per effect invocation (including StrictMode's replay), not re-read from
    // controllerRef inside the .then() continuations below: by the time those run, the ref could
    // already point at a newer controller from a later invocation, which would wrongly report
    // "not aborted" for a continuation that belongs to an already-superseded one.
    const controller = controllerRef.current;
    // Deduped via the shared (client, eventScopeKey) cache above, not a per-instance ref --
    // guards both React StrictMode's dev-only double-invoke of effects (mount -> cleanup ->
    // remount) and a Client Update Writer-style mode-switch remount from double-counting this
    // top-of-funnel event. Retrying configuration belongs to the same visit.
    function emitProductViewed(resolvedGuestId: string | undefined) {
      if (hasEventFired(client, eventScopeKey, "product_viewed")) {
        return;
      }
      markEventFired(client, eventScopeKey, "product_viewed");
      emitEvent(onEventRef.current, { type: "product_viewed", guestId: resolvedGuestId });
    }
    function unavailableBoot(retryable = false) {
      // Current admission metadata cannot revoke an existing paid operation. The bundled
      // renderer pins its own compatible output; this state never enables a fresh start.
      setBoot(paid && (recovery || attachSessionId)
        ? { kind: "recovery", outputSchema: { schemaRef, schemaVersion }, configRetry: retryable ? "available" : undefined }
        : { kind: "boot-error", retryable });
    }
    Promise.all([getCachedRuntimeConfig(client, productId), paid ? Promise.resolve(null) : client.createGuestIdentity({ storage: guestStorage })]).then(
      ([runtimeResult, guestResult]) => {
        if (controller?.signal.aborted || (client.portalIdentity && !client.portalIdentity.isCurrent())) {
          return;
        }
        const resolvedGuestId = guestResult?.ok ? guestResult.value.guestId : undefined;
        setGuestId(resolvedGuestId);
        emitProductViewed(resolvedGuestId);
        if (!runtimeResult.ok || runtimeResult.value.productId !== productId) {
          if (paid || runtimeResult.ok) onAvailableScenarios?.([]);
          unavailableBoot(paid && !runtimeResult.ok && canRetryRuntimeConfig(runtimeResult.error));
          return;
        }
        // Resolved by id, not position: runtime config's `scenarios` array isn't guaranteed to be
        // a singleton (see `ProductDefinition.scenarioId`'s own docstring) or ordered to match
        // this product's meaning.
        const scenario = runtimeResult.value.scenarios.find((candidate) => candidate.scenarioId === scenarioId);
        // No fallback to frontends[0]: that could silently select a disabled frontend or a
        // non-web one, letting a disabled/wrong-type frontend still expose the form/start flow.
        // No enabled web frontend means this product isn't actually available here.
        const frontend = runtimeResult.value.frontends.find(
          (candidate) => candidate.type === "web" && candidate.enabled,
        );
        onAvailableScenarios?.(frontend ? runtimeResult.value.scenarioIds : []);
        if (!scenario || !frontend) {
          unavailableBoot();
          return;
        }
        const quotaPolicy = paid ? null : runtimeResult.value.quotaSummary;
        const admission = resolvedGuestId && quotaPolicy
          ? quotaStore.get(client, { productId, guestId: resolvedGuestId, scenarioId: scenario.scenarioId }, quotaPolicy)
          : null;
        setBoot({
          kind: "ready",
          scenarioId: scenario.scenarioId,
          frontendId: frontend.frontendId,
          quotaPolicy,
          quotaAdmission: admission,
          outputSchema: scenario.outputRendererHint,
        });

        admission?.refresh("advisory");
      },
      () => {
        if (!controller?.signal.aborted && (!client.portalIdentity || client.portalIdentity.isCurrent())) {
          if (paid) onAvailableScenarios?.([]);
          unavailableBoot(paid);
          emitProductViewed(undefined);
        }
      },
    );
  }, [client, guestStorage, productId, scenarioId, eventScopeKey, quotaStore, onEventRef, paid, recovery, attachSessionId, schemaRef, schemaVersion, onAvailableScenarios]);
  useEffect(loadRuntime, [loadRuntime]);

  const configRetryButtonRef = useRef<HTMLButtonElement>(null);
  const restoreConfigRetryFocus = useRef(false);
  const configRetry = boot.kind === "recovery" ? boot.configRetry
    : boot.kind === "boot-error" && boot.retryable ? "available" : undefined;
  useIsomorphicLayoutEffect(() => {
    // Boot removes the button and recovery disables it. Both can drop focus to the body.
    if (!restoreConfigRetryFocus.current || boot.kind === "loading" || configRetry === "loading") return;
    restoreConfigRetryFocus.current = false;
    if (configRetry === "available" && (!document.activeElement || document.activeElement === document.body)) {
      configRetryButtonRef.current?.focus();
    }
  }, [boot, configRetry]);

  function retryConfig() {
    if (!client.portalIdentity?.isCurrent() || configRetry !== "available") return;
    restoreConfigRetryFocus.current = document.activeElement === configRetryButtonRef.current;
    // Keep recovery mounted. Retrying selection would re-read the session or replay a saved start.
    setBoot(boot.kind === "recovery" ? { ...boot, configRetry: "loading" } : { kind: "loading" });
    loadRuntime();
  }

  useEffect(() => {
    if (!paidPersistence || recovery?.kind !== "pending" || (boot.kind !== "ready" && boot.kind !== "recovery") || restoredStartRef.current || attachSessionId) return;
    const compatibleInput = definition.recoverLegacyInput?.(recovery.request.input) ?? undefined;
    const prepared = restorePaidScenarioStart(recovery, paidPersistence, compatibleInput);
    restoredStartRef.current = prepared;
    const storedValues = draftKey === null ? null : parseStoredValues(readProductDraft(draftKey)?.values);
    // The submitted baseline must survive edits to the current draft and accepted-session reload.
    if (definition.parseInputValues) {
      activeInputRef.current = definition.parseInputValues(compatibleInput ?? recovery.request.input);
    } else if (storedValues !== null && shallowEqualValues(definition.toInput(storedValues), recovery.request.input)) {
      activeInputRef.current = storedValues;
    }
    uncertainStartsRef.current.add(prepared);
    beginStart({ prepared, input: values, outputSchema: boot.outputSchema });
    // The stored wire request is authoritative; empty UI values must never replace it on recovery.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [boot.kind, recovery, paidPersistence, attachSessionId]);

  // Attach once per session id, after boot (including recovery without new admission), so
  // StrictMode's effect replay cannot poll twice.
  useEffect(() => {
    if (!attachSessionId || (boot.kind !== "ready" && boot.kind !== "recovery") || attachedSessionRef.current === attachSessionId) {
      return;
    }
    attachedSessionRef.current = attachSessionId;
    setAttachBegun(true);
    attachActiveRef.current = true;
    const ownRun = paid && draftKey !== null ? readProductDraft(draftKey)?.run : undefined;
    setRunStartedAtMs(ownRun?.scenarioSessionId === attachSessionId ? ownRun.startedAtMs ?? Date.now() : Date.now());
    setPhase({ kind: "running", scenarioSessionId: attachSessionId });
    void runPoll({ scenarioSessionId: attachSessionId, outputSchema: boot.outputSchema });
    callSafely(onAttachBeginRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runPoll is a per-render closure over stable refs/props; the callbacks come from always-current refs
  }, [attachSessionId, boot.kind]);

  useEffect(() => {
    // Paid starts have one owner-bound recovery record, including unresolved requests.
    if (paid || boot.kind !== "ready" || draftKey === null || attachSessionId || resumeCheckedRef.current) return;
    resumeCheckedRef.current = true;
    const run = readProductDraft(draftKey)?.run;
    const recovery = visitRunRecoveryRef.current;
    if (!run || (recovery?.kind === "selected" ? recovery.sessionId !== run.scenarioSessionId
      : recovery?.retiredIds.includes(run.scenarioSessionId))) return;
    rememberRunRecovery({ kind: "selected", sessionId: run.scenarioSessionId });
    const input = parseStoredValues(run.input);
    if (input === null) {
      retireDraftRun(run.scenarioSessionId);
      return;
    }
    activeInputRef.current = input;
    resumedRunRef.current = run.scenarioSessionId;
    setRunStartedAtMs(run.startedAtMs ?? Date.now());
    setPhase({ kind: "running", scenarioSessionId: run.scenarioSessionId });
    void runPoll({ scenarioSessionId: run.scenarioSessionId, outputSchema: boot.outputSchema });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- resume once after boot, like the attach effect above
  }, [boot.kind]);

  async function runStart({ prepared, outputSchema }: PendingStart<V>, startedAtMs: number, selectOwnStart: boolean) {
    // Snapshotted once: this call's own controller, checked consistently across every await below
    // regardless of which controller (if any) controllerRef points to by the time each resolves.
    const controller = controllerRef.current;
    const startOptions = { signal: controller?.signal, timeoutMs: START_TIMEOUT_MS };
    let result = await prepared.execute(client, {
      ...startOptions,
      // A failed write keeps the old URL recoverable. Only this explicit attempt changes
      // selection; automatic replay/retry and late acceptance must not do so.
      onRecoveryPersisted: selectOwnStart ? () => {
        forgetChosenAttachSession(productId);
        callSafely(onAttachEndRef.current);
      } : undefined,
    });
    // One automatic retry of an ambiguous failure (network, timeout, 5xx). It reuses the prepared
    // handle, so the same Idempotency-Key makes it safe: the backend returns the session it already
    // created instead of spending quota twice. A definite 4xx is not retried automatically.
    if (!controller?.signal.aborted && !result.ok && isAmbiguousFailure(result.error)) {
      uncertainStartsRef.current.add(prepared);
      result = await prepared.execute(client, startOptions);
    }
    if (controller?.signal.aborted || (client.portalIdentity && !client.portalIdentity.isCurrent())) {
      return;
    }
    const quotaRejected = !result.ok && isQuotaExhausted(result.error);
    const capacityReserved = !result.ok && isQuotaCapacityReserved(result.error);
    if (result.ok || capacityReserved) quotaAdmission?.refresh("execution");
    if (!result.ok) {
      if (result.error.type === "local_error") {
        if (result.error.code === "paid_recovery_pending") {
          setPendingStart(null);
          setPhase({ kind: "retryable-error", reason: "savedOperationPending" });
        } else {
          setPhase({ kind: "retryable-error", reason: "storageUnavailable" });
        }
        return;
      }
      if (capacityReserved) {
        // This attempt created no execution. Earlier uncertain sends of this key may still
        // accept; busy retains their lock while the same-key retry remains available.
        // Otherwise release the tab slot for mode changes; the handle retains its retry key.
        if (!uncertainStartsRef.current.has(prepared)) forgetPaidRecovery();
        setPhase({ kind: "retryable-error", reason: "quotaCapacityReserved" });
        return;
      }
      // Even an enveloped 4xx may reject before an earlier send commits. Do not abandon its
      // key, enter a paywall, or replace its guest identity while that outcome is unresolved.
      // A key/hash conflict proves this immutable request cannot own the accepted execution.
      if (uncertainStartsRef.current.has(prepared) && !isIdempotencyKeyConflict(result.error)) {
        const reason = paid && isPaidAccessUnavailable(result.error) ? "paidAccessUnavailable" : "startFailed";
        setPhase({ kind: "retryable-error", reason });
        return;
      }
      if (quotaRejected) {
        quotaAdmission?.markExhausted();
        quotaAdmission?.refresh("advisory");
        setPendingStart(null);
        forgetPaidRecovery();
        setPhase({ kind: "quota-exhausted" });
        return;
      }
      if (!paid && isGuestIdentityNotFound(result.error)) {
        // Deterministic and permanent for the stale guest id -- self-heal so a plain resubmit
        // (not a special "retry" action) can succeed. The stale handle's request body carries the
        // old guest_id, so it can't be reused: clearing it forces a fresh prepareScenarioStart().
        const fresh = await refreshGuestIdentity(client, guestStorage);
        if (controller?.signal.aborted) {
          return;
        }
        const freshGuestId = fresh.ok ? fresh.value.guestId : undefined;
        setGuestId(freshGuestId);
        if (boot.kind === "ready") {
          const admission = freshGuestId && boot.quotaPolicy
            ? quotaStore.get(client, { productId, guestId: freshGuestId, scenarioId }, boot.quotaPolicy)
            : null;
          setBoot({ ...boot, quotaAdmission: admission });
          admission?.refresh("advisory");
        }
        setPendingStart(null);
        forgetPaidRecovery();
        setPhase({ kind: "retryable-error", reason: "tryAgain" });
        return;
      }
      if (
        (result.error.type === "backend_error" || result.error.type === "invalid_response") &&
        result.error.status >= 400 &&
        result.error.status < 500
      ) {
        // No earlier send is unresolved, or the key belongs to a different request. Editing
        // and a fresh key are safe, including after a sequence of definite capacity rejections.
        setPendingStart(null);
        forgetPaidRecovery();
        setPhase(paid && isPaidAccessDenied(result.error)
          ? { kind: "paid-access-denied" }
          : { kind: "retryable-error", reason: "startFailed" });
        return;
      }
      // Ambiguous, not necessarily a clean rejection: a network failure/timeout/5xx on the start
      // request itself doesn't tell us whether the backend actually accepted it (created the
      // session/job and reserved capacity) before the response was lost -- `pendingStart` (with its
      // Idempotency-Key) stays exactly as set by the caller, so a retry collapses onto whatever the
      // backend actually did rather than risk a second, capacity-reserving start. See `busy`'s own
      // comment for why this is also why a mode switch must stay blocked here.
      uncertainStartsRef.current.add(prepared);
      setPhase({ kind: "retryable-error", reason: "startFailed" });
      return;
    }
    startedSessionsRef.current.set(prepared, result.value.scenarioSessionId);
    if (!paid && draftKey !== null) saveProductDraftScenario(productId, scenarioId, draftOwner);
    // Guest own-run recovery starts after acceptance; paid recovery already persisted the exact request/key.
    if (draftKey !== null) {
      rememberRunRecovery({ kind: "selected", sessionId: result.value.scenarioSessionId });
      saveDraftRun(draftKey, { scenarioSessionId: result.value.scenarioSessionId, input: activeInputRef.current, startedAtMs });
      if (!paid && readProductDraftScenario(productId) === scenarioId && preferSavedOwnRun(productId, draftKey, result.value.scenarioSessionId)) {
        // Reload follows the accepted own run even while the old result remains on screen.
        if (displayedResult?.attached) callSafely(onAttachEndRef.current);
      }
    }
    setPhase({ kind: "running", scenarioSessionId: result.value.scenarioSessionId });
    void runPoll({ scenarioSessionId: result.value.scenarioSessionId, outputSchema });
  }

  async function runPoll(target: SessionTarget) {
    const { scenarioSessionId } = target;
    // Fresh per logical run: this session's result-fetch lifecycle (this call plus any later
    // handleRetryResult() retries against the same artifact) hasn't settled yet, and it's now the
    // one fetchResult() calls are allowed to act for.
    resultFetchSettledRef.current = false;
    activeSessionRef.current = target;
    const controller = controllerRef.current;
    let polled;
    do {
      polled = await pollScenarioSession(client, scenarioSessionId, { signal: controller?.signal });
      if (controller?.signal.aborted || activeSessionRef.current !== target ||
        (client.portalIdentity && !client.portalIdentity.isCurrent())) {
        return;
      }
      // A healthy started/running snapshot at the SDK deadline is still the same accepted run.
      // The poller's final interval keeps successive windows spaced without a second poller.
    } while (
      polled.reason === "timeout" && polled.result.ok &&
      (polled.result.value.status === "started" || polled.result.value.status === "running")
    );
    if (!polled.result.ok) {
      // A definite 404 for an attached id (stale, foreign or mistyped `?session=`) can never
      // succeed on retry: end in the run-failed state instead of offering an endless re-poll.
      if (polled.result.error.type === "backend_error" && polled.result.error.status === 404) {
        quotaAdmission?.refresh("execution");
        if (attachActiveRef.current) {
          enterUnknownError(scenarioSessionId);
          return;
        }
        if (resumedRunRef.current === scenarioSessionId) {
          resumedRunRef.current = null;
          activeInputRef.current = null;
          retireDraftRun(scenarioSessionId);
          setPhase({ kind: "idle" });
          return;
        }
      }
      setPhase({ kind: "retryable-error", reason: polled.reason === "timeout" ? "timeout" : "connectionLost" });
      return;
    }
    const session = polled.result.value;
    quotaAdmission?.refresh("execution");
    if (session.status !== "completed") {
      // Mid-workflow waiting_for_user is not a completed result and is not supported here.
      enterUnknownError(scenarioSessionId, session.inputError, session.inputErrorStepId);
      return;
    }
    if (!session.resultArtifactId) {
      enterUnknownError(scenarioSessionId);
      return;
    }
    await fetchResult({
      ...target, resultArtifactId: session.resultArtifactId,
      checkpointId: session.currentCheckpointId, allowedNextActions: session.allowedNextActions,
    });
  }

  // Any transition into "unknown-error" means the backend already reached a definitive terminal
  // outcome for that specific session -- reusing the old PreparedScenarioStart/Idempotency-Key
  // would just replay that same dead session forever (the backend collapses a repeated key into
  // the existing session's snapshot, it never starts a new run). Clearing pendingStart right here,
  // at the single place this phase is ever entered, is what guarantees that invariant regardless
  // of *how* the user gets back to a fresh submit: "unknown-error" is grouped with the
  // form-showing phases below (its retry isn't the only path back to the submit button), so
  // invalidating the stale start only inside one specific "Try again" handler previously left the
  // ordinary form Submit button able to silently replay it too.
  function enterUnknownError(scenarioSessionId: string, inputError?: ScenarioSession["inputError"], stepId?: string) {
    retireDraftRun(scenarioSessionId);
    resumedRunRef.current = null;
    setPendingStart(null);
    forgetPaidRecovery();
    if (attachActiveRef.current) {
      // A terminal failure of the attached session (failed/expired, unknown id, unusable result): the
      // route must stop restoring it, or every reload would just show the same error again.
      attachActiveRef.current = false;
      callSafely(onAttachEndRef.current);
    }
    const correction = inputError === "language_source_unresolved" && stepId &&
      Object.hasOwn(definition.languageCorrection ?? {}, stepId) ? definition.languageCorrection?.[stepId] : undefined;
    if (correction && activeInputRef.current !== null) {
      const submitted = normalizeValues(activeInputRef.current);
      const input: Partial<V> = {};
      for (const key of correction.dependsOn) input[key] = submitted[key];
      const rejected: RejectedInput<V> = Object.assign({}, rejectedInputRef.current);
      rejected[correction.field] = { input, error: { code: "language_source_unresolved" } };
      rejectedInputRef.current = rejected;
      onVisitFormChange?.({ rejectedInput: rejectedInputRef.current });
      liveValidationFieldsRef.current.add(correction.field);
      const errors = liveFieldErrors(valuesRef.current);
      setFieldErrors(errors);
      if (errors[correction.field]?.code === "language_source_unresolved") {
        pendingErrorFocusRef.current = () => activeSessionRef.current?.scenarioSessionId === scenarioSessionId;
        setPhase({ kind: "idle" });
      } else {
        setPhase({ kind: "unknown-error", inputError, correctionField: correction.field });
      }
      return;
    }
    setPhase({ kind: "unknown-error", inputError });
  }

  // Shared by runPoll and handleRetryResult: the session already completed server-side (we have
  // its resultArtifactId); this only fetches the canonical result for it, and never starts a new
  // scenario run -- see the "result-fetch-error" Phase variant's docstring.
  async function fetchResult(target: ResultTarget) {
    const { scenarioSessionId, resultArtifactId, checkpointId, outputSchema } = target;
    // handleRetryResult()'s button isn't disabled while a fetch is in flight, so a double-click
    // (or click-during-the-initial-poll-driven-call, in principle) can start a second, overlapping
    // fetchResult() for the same artifact. A per-call generation, checked after the await, stops a
    // *stale* completion from re-showing a superseded transient error -- but generation order
    // (who started last) and resolution order (who finishes last) aren't the same thing, and every
    // concurrent call reads the exact same immutable artifact. So a plain "last-started wins" rule
    // has its own bug: an *older* call's success, resolving after a *newer* call already started,
    // would be discarded outright by that rule, and a subsequent transient failure from the newer
    // call would then be the only thing shown -- clobbering a result that was, in fact, already
    // successfully fetched. `resultFetchSettledRef` fixes this: any definitive, artifact-
    // deterministic outcome (success, permanently-unavailable, or malformed) is applied the moment
    // it arrives, from whichever call got there first, and marks the fetch settled so every other
    // concurrent completion -- of any generation, resolving before or after -- becomes a no-op.
    // Only a genuinely transient/ambiguous failure (a property of that one network call, not of
    // the artifact) still needs the generation check, to avoid a stale duplicate error replacing a
    // more recent one.
    const generation = ++resultFetchGenerationRef.current;
    const controller = controllerRef.current;
    const resultResult = await getResult(client, resultArtifactId, { signal: controller?.signal });
    if (
      controller?.signal.aborted || (client.portalIdentity && !client.portalIdentity.isCurrent()) ||
      // `controllerRef`'s controller lives for the whole component, not per logical run, so it
      // never aborts a call like this one on its own just because a *newer* session has since
      // started -- a call belonging to any session other than the currently active one is stale
      // by definition, whatever it resolved with (including a "deterministic" outcome below: that
      // determinism only holds within one session's own artifact, not across a completely
      // different, superseding one).
      scenarioSessionId !== activeSessionRef.current?.scenarioSessionId ||
      resultFetchSettledRef.current
    ) {
      return;
    }
    if (!resultResult.ok && (isResultNotFound(resultResult.error) || isResultUnavailable(resultResult.error))) {
      // The backend definitively rejected the requested artifact. Retrying this GET cannot recover it.
      resultFetchSettledRef.current = true;
      enterUnknownError(scenarioSessionId);
      return;
    }
    const artifact = resultResult.ok ? resultResult.value : null;
    if (!artifact || artifact.scenarioSessionId !== scenarioSessionId || artifact.resultArtifactId !== resultArtifactId) {
      // A foreign response says nothing about this target. Keep it retryable and let a concurrent valid GET win.
      if (generation === resultFetchGenerationRef.current) {
        setPhase({ kind: "result-fetch-error", target });
      }
      return;
    }
    if (artifact.schemaRef !== outputSchema.schemaRef ||
      (outputSchema.schemaVersion !== null && artifact.schemaVersion !== outputSchema.schemaVersion)) {
      resultFetchSettledRef.current = true;
      enterUnknownError(scenarioSessionId);
      return;
    }
    const { output, presentation } = artifact;
    const extracted = definition.extractResult(output, presentation);
    if (extracted === null) {
      // The backend returned a genuinely unusable/malformed result -- an unexpected terminal
      // state, not a fetch problem, so this one *does* mean starting over.
      resultFetchSettledRef.current = true;
      enterUnknownError(scenarioSessionId);
      return;
    }
    resultFetchSettledRef.current = true;
    const inputErrors: Partial<Record<keyof V, FieldError>> = definition.resultFieldErrors?.(extracted) ?? {};
    if (Object.keys(inputErrors).length > 0) {
      const recoveredInput = definition.submittedInputFromResult?.(extracted) ?? null;
      const submittedInput = recoveredInput ?? activeInputRef.current;
      const submittedValues = normalizeValues(submittedInput ?? definition.emptyValues);
      if (submittedInput !== null) {
        const rejected: RejectedInput<V> = {};
        for (const field in rejectedInputRef.current) {
          const prior = rejectedInputRef.current[field];
          if (prior?.error.code === "language_source_unresolved") rejected[field] = prior;
        }
        for (const field in inputErrors) {
          const error = inputErrors[field];
          if (error) {
            const input: Partial<V> = {};
            input[field] = submittedValues[field];
            rejected[field] = { input, error };
          }
        }
        rejectedInputRef.current = rejected;
        onVisitFormChange?.({ rejectedInput: rejected });
      }

      const draft = valuesRef.current;
      // The original state object identifies an untouched form. Edits, including clearing
      // the field again, create a different draft.
      const restoredInput = draft === definition.emptyValues ? recoveredInput : null;
      if (restoredInput !== null) setValues(restoredInput);
      const currentValues = normalizeValues(restoredInput ?? draft);
      const currentErrors = liveFieldErrors(restoredInput ?? draft);
      for (const field in inputErrors) {
        liveValidationFieldsRef.current.add(field);
        if (currentValues[field] === submittedValues[field]) {
          currentErrors[field] = inputErrors[field];
        }
      }
      retireDraftRun(scenarioSessionId);
      forgetPaidRecovery();
      if (attachActiveRef.current || displayedResult?.attached) callSafely(onAttachEndRef.current);
      attachActiveRef.current = false;
      resumedRunRef.current = null;
      activeInputRef.current = null;
      setPendingStart(null);
      setDisplayedResult(null);
      setHandoffStatus("idle");
      pendingErrorFocusRef.current = () =>
        !controller?.signal.aborted && activeSessionRef.current?.scenarioSessionId === scenarioSessionId;
      setFieldErrors(currentErrors);
      setPhase({ kind: "idle" });
      return;
    }
    rejectedInputRef.current = null;
    if (activeInputRef.current !== null) onVisitFormChange?.({ rejectedInput: null });
    // `scenario_completed` is emitted by the commit-time effect on `phase` below, not here:
    // `setPhase` only queues the update, so emitting here would report a result that never
    // rendered (unmount, navigation, a renderer that throws).
    setDisplayedResult({
      ...target,
      result: extracted,
      input: activeInputRef.current,
      attached: attachActiveRef.current,
      resumed: resumedRunRef.current === scenarioSessionId,
    });
    setHandoffStatus("idle");
    // A completed run must not lend its Idempotency-Key to a later regeneration.
    setPendingStart(null);
    resumedRunRef.current = null;
    setPhase({ kind: "result", scenarioSessionId, checkpointId, result: extracted });
  }

  // Shared by handleSubmit/handleRetry: both begin a (new or reused) prepared start the same way.
  function beginStart(start: PendingStart<V>, selectOwnStart = false) {
    if (startInFlightRef.current) return;
    const { prepared } = start;
    setPendingStart(start);
    actionableResultRef.current = null;
    activePreparedRef.current = prepared;
    const startedAtMs = pendingStart?.prepared === prepared && !capacityRejectedSafely
      ? runStartedAtMs ?? Date.now()
      : Date.now();
    setRunStartedAtMs(startedAtMs);
    resumedRunRef.current = null;
    // Not the end of the attach yet: if this start fails, the attached result is still what is on screen.
    attachActiveRef.current = false;
    startInFlightRef.current = true;
    setPhase({ kind: "submitting" });
    emitEvent(onEventRef.current, { type: "form_submitted", guestId });
    void runStart(start, startedAtMs, selectOwnStart).finally(() => { startInFlightRef.current = false; });
  }

  function normalizeValues(next: V): V {
    return definition.normalizeValues?.(next) ?? next;
  }

  function validateFields(next: V): Partial<Record<keyof V, FieldError>> {
    const errors = definition.validate(next);
    const rejected = rejectedInputRef.current;
    if (rejected !== null) {
      const normalized = normalizeValues(next);
      // Editing another field or submitting again cannot invalidate this field's server verdict.
      for (const field in rejected) {
        const verdict = rejected[field];
        if (!verdict || errors[field]) continue;
        const canonical = (value: unknown) =>
          verdict.error.code === "language_source_unresolved" && typeof value === "string" ? value.normalize("NFC") : value;
        if (Object.keys(verdict.input).every(key => canonical(normalized[key]) === canonical(verdict.input[key]))) {
          errors[field] = verdict.error;
        }
      }
    }
    return errors;
  }

  function liveFieldErrors(next: V): Partial<Record<keyof V, FieldError>> {
    const validated = validateFields(next);
    const errors: Partial<Record<keyof V, FieldError>> = {};
    for (const field of liveValidationFieldsRef.current) {
      if (validated[field]) errors[field] = validated[field];
    }
    return errors;
  }

  // Shared by handleSubmit and handleRetry (the "Try again" button on retryable-error): always
  // validates and reuses-or-rebuilds against the *current* values, never blindly replays whatever
  // was captured at the original submit. A field edited after a retryable failure (the form stays
  // editable in that phase) must actually reach the backend, not be silently discarded by a retry
  // that reused the stale prepared request; only truly unchanged values reuse the same
  // PreparedScenarioStart/Idempotency-Key (see prepareScenarioStart()'s own ANY-150 contract).
  function submitCurrentValues() {
    if (client.portalIdentity && !client.portalIdentity.isCurrent()) return;
    // guestId undefined here means either the initial identity fetch never succeeded, or (after a
    // guest_identity_not_found self-heal) the refresh itself failed -- prepareScenarioStart() would
    // still build a request, just with a null guest_id, which the backend has no way to accept.
    // Matches the ordinary Submit button's own `identityUnavailable` guard below, so "Try again"
    // can't bypass it and mint a doomed prepared start/Idempotency-Key that only loops the user on
    // the same failure.
    if (
      !canStartFromValues ||
      boot.kind !== "ready" ||
      startInFlightRef.current ||
      phase.kind === "submitting" ||
      phase.kind === "running" ||
      identityUnavailable ||
      isHandoffLocked() ||
      attachBooting || unchangedLanguageInput
    ) {
      return;
    }
    if (recoveryState.failed) {
      setPhase({ kind: "retryable-error", reason: "storageUnavailable" });
      return;
    }
    const errors = validateFields(values);
    for (const field in errors) {
      liveValidationFieldsRef.current.add(field);
    }
    const hasErrors = Object.keys(errors).length > 0;
    pendingErrorFocusRef.current = hasErrors ? () => true : null;
    setFieldErrors(errors);
    if (hasErrors) return;
    const reuseExisting = reusesStart;
    if (quotaBlocksSubmit()) return;
    if (!reuseExisting && pendingStart) {
      if (uncertainStartsRef.current.has(pendingStart.prepared) || startedSessionsRef.current.has(pendingStart.prepared)) return;
      try { pendingStart.prepared.forgetRecovery(); }
      catch { setPhase({ kind: "retryable-error", reason: "storageUnavailable" }); return; }
    }
    const start = reuseExisting ? pendingStart : {
      prepared: prepareScenarioStart({
        productId,
        scenarioId: boot.scenarioId,
        frontendId: boot.frontendId,
        input: definition.toInput(values),
        ...(paid ? {} : { guestId }),
      }, paidPersistence),
      input: values,
      outputSchema: boot.outputSchema,
    };
    if (paid && draftKey !== null) {
      saveDraftValues(draftKey, values);
      saveProductDraftScenario(productId, scenarioId, draftOwner);
    }
    activeInputRef.current = values;
    // This start already created its session (only its polling failed): follow that session instead
    // of sending the start again, which an edge could answer with a 4xx that releases the key.
    const startedSession = startedSessionsRef.current.get(start.prepared);
    if (startedSession !== undefined) {
      resumedRunRef.current = null;
      attachActiveRef.current = false;
      resumePolling(startedSession);
      return;
    }
    beginStart(start, paid);
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    submitCurrentValues();
  }

  function resumePolling(scenarioSessionId: string) {
    const target = activeSessionRef.current;
    if (target?.scenarioSessionId !== scenarioSessionId) return;
    setPhase({ kind: "running", scenarioSessionId });
    void runPoll(target);
  }

  // The same resolution governs whether Retry is offered and what it does. Recovery
  // can continue without editable values; starting from the form cannot.
  function resolveRetryAction(): (() => void) | undefined {
    if (phase.kind !== "retryable-error") return undefined;
    if (recoveryState.failed || phase.reason === "savedOperationPending") {
      return () => window.location.reload();
    }
    const attached = attachedSessionRef.current;
    if (attachActiveRef.current && attached) {
      return () => resumePolling(attached);
    }
    if (paid && pendingStart && pendingStart.prepared === restoredStartRef.current) {
      // A reload restored the frozen wire request, not editable product form values.
      const prepared = pendingStart.prepared;
      return () => {
        const sessionId = startedSessionsRef.current.get(prepared);
        if (sessionId) {
          resumePolling(sessionId);
        } else {
          beginStart(pendingStart);
        }
      };
    }
    const resumed = resumedRunRef.current;
    if (resumed !== null) {
      return () => resumePolling(resumed);
    }
    return canStartFromValues ? submitCurrentValues : undefined;
  }

  function handleRetry() {
    resolveRetryAction()?.();
  }

  function handleRetryResult() {
    if (phase.kind !== "result-fetch-error") {
      return;
    }
    void fetchResult(phase.target);
  }

  async function acknowledgeResultAction(nextActionId: string, onAcknowledged: () => void): Promise<CheckpointOutcome> {
    const target = checkpointTarget;
    const controller = controllerRef.current;
    const current = () => target !== null && actionableResultRef.current === target &&
      !controller?.signal.aborted && (!client.portalIdentity || client.portalIdentity.isCurrent());
    if (!target?.checkpointId || !current() || nextActionId === COPY_RESULT_NEXT_ACTION_ID ||
      !target.allowedNextActions.includes(nextActionId) ||
      acknowledgementInFlight.current === target) return "ignored";
    acknowledgementInFlight.current = target;
    setAcknowledgingResult(target);
    try {
      const response = await nextAction(client, {
        scenarioSessionId: target.scenarioSessionId,
        checkpointId: target.checkpointId,
        nextActionId,
      }, { signal: controller?.signal });
      if (!current()) return "ignored";
      if (!response.ok && isScenarioCheckpointConflict(response.error)) return "retryable";

      // The POST has no idempotency key. Retire this action even for a retained callback.
      actionableResultRef.current = null;
      setDisplayedResult(previous => previous === target
        ? { ...target, allowedNextActions: target.allowedNextActions.filter(id => id !== nextActionId) }
        : previous);
      if (!response.ok) {
        const { error } = response;
        return error.type === "backend_error" && (error.status === 404 || (error.status === 409 && isScenarioActionConflict(error)))
          ? "unavailable" : "unverified";
      }
      const snapshot = response.value;
      if (snapshot.status !== "completed" || snapshot.scenarioSessionId !== target.scenarioSessionId ||
        snapshot.resultArtifactId !== target.resultArtifactId) return "unverified";
      emitEvent(onEventRef.current, {
        type: "result_action_acknowledged", nextActionId, scenarioSessionId: target.scenarioSessionId,
        guestId: target.attached || target.resumed ? undefined : guestId,
      });
      onAcknowledged();
      return "acknowledged";
    } finally {
      if (acknowledgementInFlight.current === target) {
        acknowledgementInFlight.current = null;
        setAcknowledgingResult(null);
      }
    }
  }

  // The clipboard write always happens; the `copy_result` activation is only recorded when the
  // displayed session permits it and has an active checkpoint to record it against (`currentCheckpointId` is legitimately
  // nullable on a completed session -- there is nothing to validate the next action against).
  // Either way, a failed activation-record must never make an already-copied, already-displayed
  // result look broken (ANY-243): `copied` reflects only the clipboard write, never the
  // activation's own HTTP outcome (see `copyResultAndRecordActivation`'s own contract).
  // Resolves as soon as the clipboard write itself succeeds (via `onCopied`), not once the
  // `copy_result` activation record also completes -- code review finding: awaiting the whole
  // helper before resolving made "Copied" wait on a network round-trip it never used to wait on.
  // The activation record still proceeds to completion in the background either way.
  //
  // Deliberately NOT tied to this mount's AbortSignal (code review finding): once the clipboard
  // write succeeds, the copy has irreversibly happened, so recording it must survive the page
  // going away (a mode switch remount, navigating off) instead of being cancelled -- before it's
  // even sent if the write was still pending, or mid-flight otherwise -- which would silently drop
  // the journey's required `copy_result`. It can't hang past unmount: the client applies its own
  // request timeout, and nothing here touches component state after unmount (`resolve` only
  // settles a promise; a setState on an unmounted ResultView is a no-op).
  function handleCopy(text: string): Promise<boolean> {
    if (!displayedResult) {
      return Promise.resolve(false);
    }
    const { scenarioSessionId, allowedNextActions } = displayedResult;
    const checkpointId = allowedNextActions.includes(COPY_RESULT_NEXT_ACTION_ID) ? displayedResult.checkpointId : null;

    setCopyActivationsInFlight((count) => count + 1);
    return new Promise<boolean>((resolve) => {
      void copyResultAndRecordActivation(
        client,
        {
          text,
          scenarioSessionId,
          checkpointId,
          writeToClipboard: writeTextToClipboard,
          onCopied: () => {
            emitEvent(onEventRef.current, { type: "copy_activated", scenarioSessionId, guestId });
            resolve(true);
          },
        },
      ).then(
        (outcome) => {
          if (!outcome.copied) {
            resolve(false);
          }
        },
        // Code review finding: with no rejection handler here, a throwing `onCopied` (or anything
        // else in that chain) would leave this promise -- and the Copy button -- hanging forever
        // with no feedback. `resolve(false)` is a no-op if `onCopied` already resolved `true`.
        () => resolve(false),
      ).finally(() => setCopyActivationsInFlight((count) => count - 1));
    });
  }

  useEffect(() => {
    const reset = (event: PageTransitionEvent) => {
      if (event.persisted) {
        setHandoffStatus("idle");
      }
    };
    window.addEventListener("pageshow", reset);
    return () => window.removeEventListener("pageshow", reset);
  }, []);
  const handoff = definition.handoff && isProductEnabled(definition.handoff.targetProductId) ? definition.handoff : null;

  // Backend creates the handoff; the consent page (same tab) owns confirmation, the target session
  // and its quota. `location.assign` from a shared navigator keeps the basePath-relative origin.
  async function handleContinueToTarget() {
    // The ref, not the state: two clicks in one tick both see the stale state.
    if (!displayedResult || !handoff || isHandoffLocked()) {
      return;
    }
    setHandoffStatus("creating");
    const controller = controllerRef.current;
    try {
      const created = await createHandoff(
        client,
        {
          handoffDefinitionId: handoff.handoffDefinitionId,
          sourceScenarioSessionId: displayedResult.scenarioSessionId,
          sourceArtifactId: displayedResult.resultArtifactId,
        },
        { signal: controller?.signal },
      );
      // Left the page (the mount's controller aborts on unmount) while the POST was in flight: do not navigate.
      if (controller?.signal.aborted || (client.portalIdentity && !client.portalIdentity.isCurrent())) {
        return;
      }
      if (!created.ok) {
        setHandoffStatus("failed");
        return;
      }
      setHandoffStatus("navigating");
      // The Continue button is disabled now: keep the focus in the card instead of losing it.
      resultHeadingRef.current?.focus();
      // Awaited inside the try: a navigator may return a promise, and its rejection must end in "failed".
      await openHandoffConsent({
        webConsentBaseUrl: webBaseUrlFromProductLocation(window.location),
        handoffToken: created.value.handoffToken,
        paid,
        navigate: createWindowNavigator(window),
      });
    } catch {
      // Never strand the page locked with no message (same rule as HandoffConsent's runAction).
      setHandoffStatus("failed");
    }
  }

  function handleStartAnother() {
    if (client.portalIdentity && !client.portalIdentity.isCurrent()) return;
    if (phase.kind !== "result" || isHandoffLocked() || boot.kind !== "ready" || onStartAnother === null) {
      return;
    }
    actionableResultRef.current = null;
    if (paid) forgetChosenAttachSession(productId);
    setValues(definition.emptyValues);
    // A failed deletion must not resurrect the old draft or run during this visit.
    visitRunRecoveryRef.current = { kind: "selected", sessionId: null };
    onVisitFormChange?.(draftKey === null ? null : {
      values: definition.emptyValues, rejectedInput: null, runRecovery: visitRunRecoveryRef.current,
    });
    setManualDraft(null);
    if (draftKey !== null) clearProductDraft(draftKey);
    setFieldErrors({});
    rejectedInputRef.current = null;
    liveValidationFieldsRef.current.clear();
    setPendingStart(null);
    forgetPaidRecovery();
    activeSessionRef.current = null;
    activeInputRef.current = null;
    attachActiveRef.current = false;
    if (displayedResult?.attached) {
      // Leaving the attached result itself ("New task" after an own run says nothing about an attach).
      callSafely(onAttachEndRef.current);
    }
    setDisplayedResult(null);
    setHandoffStatus("idle");
    setPhase({ kind: "idle" });
    quotaAdmission?.refresh("advisory");
    if (onStartAnother) onStartAnother();
    else requestAnimationFrame(() => formRef.current?.querySelector<HTMLElement>("textarea, input")?.focus());
  }

  function updateField<K extends keyof V>(field: K, value: V[K]) {
    if (client.portalIdentity && !client.portalIdentity.isCurrent()) return;
    if (checkpointTarget && acknowledgementInFlight.current === checkpointTarget) return;
    // Gated on a resolved guestId too, the same way submitCurrentValues() already gates
    // form_submitted: a boot-time createGuestIdentity() failure (not just the guest-identity-
    // not-found self-heal path) otherwise leaves the form fully interactive with guestId
    // undefined, and this event only ever fires once per (client, eventScopeKey) -- firing it here
    // with no guestId/scenarioSessionId would be permanently dropped by the backend's
    // identity-required check with no chance to recover it later. Leaving it unmarked-fired while
    // guestId is undefined lets a still-unresolved identity emit on a later keystroke instead of
    // losing the event outright.
    if (!hasEventFired(client, eventScopeKey, "form_started") && (paid || guestId !== undefined)) {
      markEventFired(client, eventScopeKey, "form_started");
      emitEvent(onEventRef.current, { type: "form_started", guestId });
    }
    restoredDraftRef.current = true;
    setManualDraft(null);
    const next = { ...values, [field]: value };
    setValues(next);
    onVisitFormChange?.({ values: next });
    if (draftKey !== null) {
      saveDraftValues(draftKey, next);
      saveProductDraftScenario(productId, scenarioId, draftOwner);
    }
    // Previously invalid fields stay live after correction, until New task resets the form.
    setFieldErrors(liveFieldErrors(next));
  }

  if (boot.kind === "loading") {
    return (
      <Root className={inProductShell ? undefined : "page-container"}>
        <div className={styles.content}>
          {inProductShell ? null : <div className={styles.utilityRow}><LanguageSwitcher /></div>}
          <p role="status">{th("loading", { product: title })}</p>
        </div>
      </Root>
    );
  }
  const configRetryButton = configRetry ? (
    <Button ref={configRetryButtonRef} variant="secondary" loading={configRetry === "loading"} onClick={retryConfig}>
      {th(boot.kind === "recovery" ? "retryConfig" : "retry")}
    </Button>
  ) : null;
  if (boot.kind === "boot-error") {
    return (
      <Root className={inProductShell ? undefined : "page-container"}>
        <div className={styles.content}>
          {inProductShell ? null : <div className={styles.utilityRow}><LanguageSwitcher /></div>}
          <ErrorState message={th(boot.retryable ? "configUnavailable" : "unavailable", { product: title })}>
            {configRetryButton}
          </ErrorState>
        </div>
      </Root>
    );
  }

  const recoveryOnly = boot.kind === "recovery";
  const editsDisabled = locked || identityUnavailable || recoveryOnly || confirmationPending;
  const formCard = (
    <Card className={styles.formCard}>
      <h2 ref={formHeadingRef} tabIndex={-1} id="product-input-heading" className={styles.workspaceHeading}>{th("workspace.inputTitle")}</h2>
      <form
        ref={formRef}
        aria-label={th("formLabel", { product: title })}
        className={styles.form}
        noValidate
        onKeyDown={event => {
          // Implicit submission from an input clicks Submit without a keydown on the button.
          if (event.target instanceof HTMLInputElement) preventRepeatedEnter(event);
        }}
        onSubmit={handleSubmit}
      >
        {manualDraft !== null && !editsDisabled ? (
          <Button variant="secondary" type="button" onClick={() => {
            if (client.portalIdentity && !client.portalIdentity.isCurrent()) return;
            setValues(manualDraft);
            onVisitFormChange?.({ values: manualDraft });
            setFieldErrors(liveFieldErrors(manualDraft));
            setManualDraft(null);
            if (draftKey !== null) saveProductDraftScenario(productId, scenarioId, draftOwner);
          }}>{th("workspace.restoreDraft")}</Button>
        ) : null}
        <Fields values={values} errors={fieldErrors} disabled={editsDisabled} onChange={updateField} />
        {canStartFromValues ? <DataProcessingNotice /> : null}
        <div className={styles.footer}>
          {canStartFromValues ? <Button
            type="submit"
            aria-describedby={DATA_NOTICE_ID}
            loading={phase.kind === "submitting" || phase.kind === "running"}
            disabled={identityUnavailable || locked || recoveryOnly || unchangedLanguageInput || quotaBlocksSubmit()}
          >
            {phase.kind === "submitting"
              ? th("starting")
              : phase.kind === "running"
                ? th("generating")
                : displayedResult?.input
                  ? tp(`${definition.messageScope}.regenerate`)
                  : tp(`${definition.messageScope}.submit`)}
          </Button> : null}
          <div className={styles.statusRegion}>
            {identityUnavailable ? <p role="alert">{th("identityUnavailable")}</p> : null}
            {!busy && quotaSnapshot.status === "checking" ? <p role="status">{th("quotaChecking")}</p> : null}
            {recoveryOnly ? <>
              <p role="status">{th(boot.configRetry === "loading" ? "loading" : boot.configRetry ? "configUnavailable" : "unavailable", { product: title })}</p>
              {configRetryButton}
            </> : null}
          </div>
        </div>
      </form>
    </Card>
  );

  // Exhausts Phase["kind"]: a new variant must be handled here.
  // An empty read-only form has no current input to compare with the replayed request.
  const oldResult = canStartFromValues && displayedResult !== null &&
    (definition.draftDiffersFromResult?.(values, displayedResult.result) ??
      (displayedResult.input !== null && !shallowEqualValues(normalizeValues(displayedResult.input), normalizeValues(values))));
  let placeholderMessage: string | null = null;
  let placeholderNode: ReactNode = null;
  let progress: ReactNode = null;
  let error: ReactNode = null;
  let showNewTask = false;
  switch (phase.kind) {
    case "idle":
      if (!displayedResult && !quotaExhausted) placeholderMessage = tp(`${definition.messageScope}.placeholder`);
      break;
    case "submitting":
    case "running": {
      const statusText = phase.kind === "submitting" ? th("starting") : tp(`${definition.messageScope}.running`);
      const indicator = runStartedAtMs !== null
        ? <RunProgress phase={phase.kind} startedAtMs={runStartedAtMs} statusText={statusText} className={styles.runProgress} />
        : <p role="status">{statusText}</p>;
      if (displayedResult) {
        progress = <div className={styles.resultProgress}>{indicator}</div>;
      } else {
        placeholderNode = indicator;
      }
      break;
    }
    case "result":
      showNewTask = true;
      break;
    case "result-fetch-error":
      error = <ErrorState message={th("resultFetchFailed")} onRetry={handleRetryResult} embedded />;
      break;
    case "quota-exhausted":
      break;
    case "paid-access-denied": {
      const destination = portalPaidDenialDestination(productId);
      const accountHint = destination
        ? th.rich("errors.paidAccessAccountHint", {
          section: PORTAL_ACCOUNT_PRODUCTS_TITLES[destination.locale],
          portalSection: (chunks) => <span lang={destination.locale}>{chunks}</span>,
        })
        : th("errors.paidAccessAccountHintGeneric");
      error = (
        <ErrorState message={th("errors.paidAccessDenied")} embedded>
          {destination ? <a href={destination.href} referrerPolicy="no-referrer">{th("errors.openPortalProduct")}</a> : null}
          <p>{accountHint}</p>
        </ErrorState>
      );
      break;
    }
    case "retryable-error":
      error = <ErrorState message={th(`errors.${phase.reason}`, { product: title })} onRetry={(identityUnavailable && !attachActiveRef.current) || !resolveRetryAction() ? undefined : handleRetry} embedded />;
      break;
    case "unknown-error":
      // Restoring the rejected values makes the same guidance visible on its field again.
      if (phase.correctionField !== undefined && fieldErrors[phase.correctionField]?.code === "language_source_unresolved") break;
      error = phase.inputError === "language_source_unresolved"
        ? <ErrorState message={th("errors.languageSourceUnresolved")} embedded />
        : <ErrorState message={tp(`${definition.messageScope}.runFailed`)} onRetry={canStartFromValues ? () => setPhase({ kind: "idle" }) : undefined} embedded />;
      break;
    default:
      return assertNever(phase);
  }
  if (quotaExhausted && !busy && (phase.kind === "quota-exhausted" || phase.kind === "retryable-error" || !displayedResult)) error = <ErrorState message={th("quotaExhausted", { product: title })} embedded />;

  return (
    <Root className={inProductShell ? undefined : "page-container"}>
      <div className={`${styles.content} ${styles.workspaceContent}`}>
        <header className={styles.header}>
          {inProductShell ? null : (
            <div className={styles.titleRow}>
              <h1>{title}</h1>
              <LanguageSwitcher />
            </div>
          )}
          {definition.hasDescription ? <p className={styles.description}>{tp("description")}</p> : null}
          {quota ? (
            <p className={styles.quota} aria-live="polite">
              {tp("quotaRemaining", { remaining: quota.remainingCount, limit: quota.limitCount })}
              {quota.reservedCount > 0 ? <> {th("quotaReserved", { available: quota.availableCount, reserved: quota.reservedCount })}</> : null}
            </p>
          ) : null}
        </header>

        <div className={styles.workspaceGrid}>
          <section id="product-inputs" aria-labelledby="product-input-heading">{formCard}</section>
          <section aria-labelledby="product-result-heading">
            <Card className={styles.workspaceResult}>
              <div className={styles.resultHeader}>
                <h2 id="product-result-heading" ref={resultHeadingRef} tabIndex={-1} className={styles.workspaceHeading}>
                  {tp(`${definition.messageScope}.resultTitle`)}
                </h2>
                {displayedResult ? <a className={styles.backToInputs} href="#product-inputs">{th("workspace.backToInputs")}</a> : null}
              </div>
              {oldResult ? <p role="status" className={styles.oldResultNotice}>{th("workspace.previousDetails")}</p> : null}
              {progress}
              {error}
              {handoffLocked ? (
                <div className={styles.handoffOpening}>
                  <p role="status" className={styles.resultProgress}>{th("workspace.handoffOpening")}</p>
                  {handoffStatus === "navigating" ? (
                    // A cancelled navigation (Esc, Stop) fires no event, so the page cannot know; this is the way
                    // out. It stops the pending navigation before unlocking: otherwise a merely slow one could still
                    // commit after the person started a new run here, abandoning that run's result. `window.stop()`
                    // also aborts every other in-flight request of the document, and the one that must survive is a
                    // copy activation POST (see `handleCopy`): so the action waits while one is in flight.
                    <Button
                      variant="secondary"
                      disabled={copyActivationsInFlight > 0}
                      onClick={() => {
                        window.stop?.();
                        setHandoffStatus("idle");
                        // This button (and the busy Continue before it) is gone: keep the focus in the card.
                        requestAnimationFrame(() => resultHeadingRef.current?.focus());
                      }}
                    >
                      {th("workspace.handoffStay")}
                    </Button>
                  ) : null}
                </div>
              ) : null}
              {handoffStatus === "failed" && showNewTask ? (
                <p role="alert" className={styles.oldResultNotice}>{th("workspace.handoffFailed")}</p>
              ) : null}
              {displayedResult ? (
                <Result
                  key={displayedResult.scenarioSessionId}
                  result={displayedResult.result}
                  onCopy={handleCopy}
                  checkpointActions={checkpointTarget ? {
                    allowed: checkpointTarget.allowedNextActions.filter((id) => id !== COPY_RESULT_NEXT_ACTION_ID),
                    pending: confirmationPending,
                    draftChanged: oldResult,
                    acknowledge: acknowledgeResultAction,
                  } : undefined}
                  secondaryAction={showNewTask ? (
                    <>
                      <Button variant="secondary" onClick={handleStartAnother} disabled={handoffLocked || recoveryOnly || onStartAnother === null}>
                        {th("workspace.newTask")}
                      </Button>
                      {handoff ? (
                        <Button onClick={() => void handleContinueToTarget()} loading={handoffStatus === "creating"} disabled={handoffLocked}>
                          {tp(`${definition.messageScope}.continueToTarget`)}
                        </Button>
                      ) : null}
                    </>
                  ) : undefined}
                />
              ) : null}
              {placeholderMessage !== null || placeholderNode !== null ? (
                <div className={`${styles.resultPlaceholder} ${phase.kind === "idle" ? styles.emptyPlaceholder : ""}`}>
                  {placeholderNode ?? <p role="status">{placeholderMessage}</p>}
                </div>
              ) : null}
            </Card>
          </section>
        </div>
      </div>
    </Root>
  );
}

type HandoffUiStatus = "idle" | "creating" | "navigating" | "failed";

// A `Record`, not a comparison: a fifth status fails to typecheck until it is classified here.
const HANDOFF_STATUS_IS_LOCKED: Record<HandoffUiStatus, boolean> = {
  idle: false,
  creating: true,
  navigating: true,
  failed: false,
};

function subscribeWithoutQuota(): () => void { return () => {}; }
function unknownQuotaSnapshot() { return UNKNOWN_QUOTA; }
