import type { PortalOwner } from "@anytoolai/ce-kit";

const STORAGE_VERSION = 1;
const MAX_CLOCK_SKEW_MS = 60_000;

export type StoredRun = { scenarioSessionId: string; input: unknown; startedAtMs?: number };
export type StoredDraft = { values?: unknown; run?: StoredRun };
const UNAVAILABLE = Symbol("draft unavailable");
type DraftRead = StoredDraft | undefined | typeof UNAVAILABLE;
type DraftEdit = { values: unknown; before: DraftRead; leftPage?: boolean };

/** Owned by one form for the visit, including mode remounts. Never persisted. */
export type DraftRecovery = {
  readonly retiredIds: Set<string>;
  // Used for comparison only if both the edit and the subsequent page exit miss their reads.
  observed?: StoredDraft;
  unsaved?: DraftEdit;
  submission?: DraftEdit;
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
  if (recovery) recovery.observed = draft;
  if (recovery?.pending) {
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
      if (recovery) delete recovery.observed;
    } else {
      window.sessionStorage.setItem(key, JSON.stringify({ v: STORAGE_VERSION, ...draft }));
      if (recovery) recovery.observed = draft;
    }
    return true;
  } catch {
    return false;
  }
}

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
    recovery.unsaved = { values, before: current };
  }
}

/** Only explicit submissions own fields. Retries keep the original comparison point. */
export function beginDraftSubmission(key: string, values: unknown, recovery: DraftRecovery): void {
  recovery.submission = { values, before: read(key, recovery) };
}

// A change to the binding alone does not conflict with an edit.
function fieldsChanged(edit: DraftEdit, current: StoredDraft | undefined): boolean {
  if (edit.before === UNAVAILABLE) return !!edit.leftPage && current !== undefined;
  return JSON.stringify(edit.before?.values) !== JSON.stringify(current?.values);
}

/** Reconcile only unfinished work, including modes whose forms are no longer mounted. */
export function reconcileDraft(key: string, recovery: DraftRecovery): void {
  const { unsaved, submission } = recovery;
  if (submission) submission.leftPage = true;
  if (!unsaved && !recovery.pending && submission?.before !== UNAVAILABLE) return;
  const current = readRecoverable(key, recovery);
  if (submission?.before === UNAVAILABLE) submission.before = current;
  if (!unsaved) return;
  if (current === UNAVAILABLE) {
    if (unsaved.before === UNAVAILABLE && recovery.observed) unsaved.before = recovery.observed;
    unsaved.leftPage = true;
    return;
  }
  if (fieldsChanged(unsaved, current) || write(key, { values: unsaved.values, run: current?.run }, recovery)) {
    delete recovery.unsaved;
  } else {
    unsaved.before = current;
  }
}

function superseded(submission: DraftEdit, current: DraftRead, acceptedId: string): boolean {
  // After navigation a blind write could destroy another document's fields or run.
  if (current === UNAVAILABLE) return !!submission.leftPage;
  const { before } = submission;
  if (before === UNAVAILABLE) return !!submission.leftPage && !!current?.run;
  if (before && !current) return true;
  const id = current?.run?.scenarioSessionId;
  return !!id && id !== before?.run?.scenarioSessionId && id !== acceptedId;
}

/** A late response owns its original input and time. A later edit owns the fields. */
export function saveDraftRun(key: string, run: StoredRun, recovery?: DraftRecovery): void {
  const current = read(key, recovery);
  const submission = recovery?.submission;
  if (recovery) delete recovery.submission;
  if (submission && superseded(submission, current, run.scenarioSessionId)) return;
  if (current !== UNAVAILABLE && current?.run) recovery?.retiredIds.add(current.run.scenarioSessionId);
  recovery?.retiredIds.delete(run.scenarioSessionId);
  const values = current !== UNAVAILABLE && (!submission || fieldsChanged(submission, current))
    ? current?.values : submission?.values;
  const saved = (current !== UNAVAILABLE || !!submission) && write(key, { values, run }, recovery);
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
