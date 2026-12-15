import type { PortalOwner } from "@anytoolai/ce-kit";

const STORAGE_VERSION = 1;
const MAX_CLOCK_SKEW_MS = 60_000;

export type StoredRun = { scenarioSessionId: string; input: unknown; startedAtMs?: number };
export type StoredDraft = { values?: unknown; run?: StoredRun };
const UNAVAILABLE = Symbol("draft unavailable");
type DraftRead = StoredDraft | undefined | typeof UNAVAILABLE;

function binding(draft: DraftRead) {
  if (draft === UNAVAILABLE) return UNAVAILABLE;
  return { exists: draft !== undefined, sessionId: draft?.run?.scenarioSessionId };
}

/** Owned by one form for the visit, including mode remounts. Never persisted. */
export type DraftRecovery = {
  readonly retiredIds: Set<string>;
  observedValues?: unknown;
  unsaved?: { values: unknown; before: unknown };
  submission?: { predecessor: ReturnType<typeof binding>; leftPage?: boolean };
  // If neither reading nor changing the key succeeded, its old session is unknown.
  // A reset accepts no predecessor. An idempotent replacement can match its own ID.
  pending?: { acceptedId: string | null };
};

function paidDraftScope(owner: PortalOwner): string {
  return `anytoolai.paid_draft.v1.${JSON.stringify([owner.tenantId, owner.region, owner.userId])}`;
}

export function productDraftKey(productId: string, messageScope: string, owner?: PortalOwner): string {
  const scope = owner ? paidDraftScope(owner) : "anytoolai.product_draft";
  return `${scope}.${productId}.${messageScope}`;
}

function scenarioKey(productId: string, owner?: PortalOwner): string {
  return owner ? `${paidDraftScope(owner)}.scenario.${productId}` : `anytoolai.product_draft_scenario.${productId}`;
}

/** The caller validates the saved scenario against its current opt-in definitions. */
export function readProductDraftScenario(productId: string, owner?: PortalOwner): string | undefined {
  try {
    return window.sessionStorage.getItem(scenarioKey(productId, owner)) ?? undefined;
  } catch {
    return undefined;
  }
}

export function saveProductDraftScenario(productId: string, scenarioId: string, owner?: PortalOwner): void {
  try {
    window.sessionStorage.setItem(scenarioKey(productId, owner), scenarioId);
  } catch {
    // Storage unavailable or full: the selected mode does not survive a reload.
  }
}

/** Product values are validated by the caller. */
function parseDraft(raw: string | null): StoredDraft | undefined {
  if (raw === null) return undefined;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || (parsed as { v?: unknown }).v !== STORAGE_VERSION) {
      return undefined;
    }
    const { values, run } = parsed as { values?: unknown; run?: unknown };
    let validRun: StoredRun | undefined;
    if (typeof run === "object" && run !== null && "scenarioSessionId" in run &&
        typeof run.scenarioSessionId === "string" && run.scenarioSessionId.length > 0) {
      validRun = { scenarioSessionId: run.scenarioSessionId, input: "input" in run ? run.input : undefined };
      if ("startedAtMs" in run && typeof run.startedAtMs === "number" &&
          Number.isFinite(run.startedAtMs) && run.startedAtMs > 0 &&
          run.startedAtMs <= Date.now() + MAX_CLOCK_SKEW_MS) {
        validRun.startedAtMs = run.startedAtMs;
      }
    }
    return { ...(values === undefined ? {} : { values }), ...(validRun ? { run: validRun } : {}) };
  } catch {
    return undefined;
  }
}

function read(key: string, recovery?: DraftRecovery): DraftRead {
  let raw: string | null;
  try {
    raw = window.sessionStorage.getItem(key);
  } catch {
    return UNAVAILABLE;
  }
  const draft = parseDraft(raw);
  if (!recovery) return draft;
  recovery.observedValues = draft?.values;
  const edit = recovery.unsaved;
  // Only an outstanding edit can conflict with another document's fields.
  if (edit && edit.before !== UNAVAILABLE && JSON.stringify(edit.before) !== JSON.stringify(draft?.values)) {
    delete recovery.unsaved;
  }
  if (recovery.pending) {
    // The first reliable read identifies the possible predecessor or proves the key is empty.
    // Narrow the decision to that ID so a later document's run is eligible again.
    const id = draft?.run?.scenarioSessionId;
    if (id && id !== recovery.pending.acceptedId) recovery.retiredIds.add(id);
    delete recovery.pending;
  }
  return draft;
}

function readRecoverable(key: string, recovery?: DraftRecovery): DraftRead {
  const draft = read(key, recovery);
  if (draft !== UNAVAILABLE && draft?.run && recovery?.retiredIds.has(draft.run.scenarioSessionId)) {
    return { values: draft.values };
  }
  return draft;
}

export function readProductDraft(key: string, recovery?: DraftRecovery): StoredDraft | undefined {
  const draft = readRecoverable(key, recovery);
  return draft === UNAVAILABLE ? undefined : draft;
}

function write(key: string, draft: StoredDraft, recovery?: DraftRecovery): boolean {
  try {
    if (draft.values === undefined && draft.run === undefined) {
      window.sessionStorage.removeItem(key);
    } else {
      window.sessionStorage.setItem(key, JSON.stringify({ v: STORAGE_VERSION, ...draft }));
    }
    if (recovery) recovery.observedValues = draft.values;
    return true;
  } catch {
    return false;
  }
}

/** Only a field change creates work for a later retry. */
export function saveDraftValues(key: string, values: unknown, recovery?: DraftRecovery): void {
  const current = readRecoverable(key, recovery);
  // Only an outstanding whole-draft change authorizes dropping an unknown binding.
  const saved = current === UNAVAILABLE
    ? recovery?.pending && write(key, { values }, recovery)
    : write(key, { values, run: current?.run }, recovery);
  if (!recovery) return;
  if (saved) {
    delete recovery.pending;
    delete recovery.unsaved;
  } else {
    recovery.unsaved = { values, before: current === UNAVAILABLE ? UNAVAILABLE : current?.values };
  }
}

function flushEdit(key: string, recovery: DraftRecovery): DraftRead {
  const current = readRecoverable(key, recovery);
  if (current === UNAVAILABLE || !recovery.unsaved) return current;
  const draft = { values: recovery.unsaved.values, run: current?.run };
  if (!write(key, draft, recovery)) return current;
  delete recovery.unsaved;
  return draft;
}

/** A start can replace only the binding it saw. It never supplies editable fields. */
export function beginDraftSubmission(key: string, recovery: DraftRecovery): void {
  recovery.submission = { predecessor: binding(flushEdit(key, recovery)) };
}

/** Reconcile unfinished work across modes before another document can change the key. */
export function reconcileDraft(key: string, recovery: DraftRecovery): void {
  const { submission } = recovery;
  const firstExitWithUnknownRun = submission?.predecessor === UNAVAILABLE && !submission.leftPage;
  if (recovery.unsaved || recovery.pending || firstExitWithUnknownRun) {
    const current = flushEdit(key, recovery);
    if (firstExitWithUnknownRun) submission.predecessor = binding(current);
    if (recovery.unsaved?.before === UNAVAILABLE) recovery.unsaved.before = recovery.observedValues;
  }
  if (submission) submission.leftPage = true;
  delete recovery.observedValues;
}

export function saveDraftRun(key: string, run: StoredRun, recovery?: DraftRecovery): void {
  const current = readRecoverable(key, recovery);
  const submission = recovery?.submission;
  if (recovery) delete recovery.submission;
  const id = current === UNAVAILABLE ? undefined : current?.run?.scenarioSessionId;
  if (submission && id !== run.scenarioSessionId) {
    const before = submission.predecessor;
    if (current === UNAVAILABLE || before === UNAVAILABLE) {
      if (submission.leftPage) return;
    } else if (before.sessionId !== id || (before.exists && !current)) {
      // Creating the first draft is an edit. Losing a draft or its binding is a reset.
      return;
    }
  }
  if (id) recovery?.retiredIds.add(id);
  recovery?.retiredIds.delete(run.scenarioSessionId);
  const stored = current === UNAVAILABLE ? recovery?.observedValues : current?.values;
  const values = recovery?.unsaved ? recovery.unsaved.values : stored;
  const canWrite = current !== UNAVAILABLE || (submission && values !== undefined);
  const saved = canWrite && write(key, { values, run }, recovery);
  if (!recovery) return;
  if (saved) delete recovery.unsaved;
  if (!saved && current === UNAVAILABLE) recovery.pending = { acceptedId: run.scenarioSessionId };
  else delete recovery.pending;
}

export function clearProductDraft(key: string, recovery?: DraftRecovery): void {
  const current = read(key, recovery);
  const saved = write(key, {}, recovery);
  if (!recovery) return;
  delete recovery.submission;
  delete recovery.unsaved;
  if (current !== UNAVAILABLE && current?.run) recovery.retiredIds.add(current.run.scenarioSessionId);
  if (!saved && current === UNAVAILABLE) recovery.pending = { acceptedId: null };
  else delete recovery.pending;
}

/** A terminal failure invalidates only this ID, even when the draft is unreadable. */
export function removeDraftRun(key: string, sessionId: string, recovery?: DraftRecovery): void {
  recovery?.retiredIds.add(sessionId);
  const current = read(key, recovery);
  if (current === UNAVAILABLE) return;
  if (current?.run?.scenarioSessionId === sessionId) write(key, { values: current.values }, recovery);
}
