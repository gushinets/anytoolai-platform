import { generateIdempotencyKey, type PortalOwner } from "@anytoolai/ce-kit";

const STORAGE_VERSION = 1;
const MAX_CLOCK_SKEW_MS = 60_000;

export type StoredRun = { scenarioSessionId: string; input: unknown; startedAtMs?: number };
export type StoredDraft = { values?: unknown; run?: StoredRun };
const UNAVAILABLE = Symbol("draft unavailable");
type DraftRead = StoredDraft | undefined | typeof UNAVAILABLE;

function readRaw(key: string): string | null | typeof UNAVAILABLE {
  // A transient exception proves neither a reset nor a match. Retry only the read.
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      return window.sessionStorage.getItem(key);
    } catch { /* No evidence yet. */ }
  }
  return UNAVAILABLE;
}

// A task can have no session both before and after a reset. Keep its identity separate
// from the editable v1 record so even a failed draft removal can invalidate cached work.
const taskKey = (key: string) => `${key}.task`;

function newTask(key: string): string | typeof UNAVAILABLE {
  try {
    const id = generateIdempotencyKey();
    window.sessionStorage.setItem(taskKey(key), id);
    return id;
  } catch {
    return UNAVAILABLE;
  }
}

type CachedWork = { taskAtExit?: string | typeof UNAVAILABLE };

function stillCurrent(key: string, work: CachedWork): boolean {
  return work.taskAtExit === undefined || (work.taskAtExit !== UNAVAILABLE && work.taskAtExit === readRaw(taskKey(key)));
}

function sessionId(draft: DraftRead) {
  return draft === UNAVAILABLE ? UNAVAILABLE : draft?.run?.scenarioSessionId;
}

/** Owned by one form for the visit, including mode remounts. Never persisted. */
export type DraftRecovery = {
  readonly retiredIds: Set<string>;
  retiredTask?: string | typeof UNAVAILABLE;
  observedValues?: unknown;
  unsaved?: CachedWork & { values: unknown; before: unknown };
  submission?: CachedWork & { predecessor: ReturnType<typeof sessionId> };
  // If neither reading nor changing the key succeeded, its old session is unknown.
  // A reset accepts no predecessor. An idempotent replacement can match its own ID.
  pending?: { acceptedId: string | null };
};

/** Return the task still awaiting removal. A retry must leave any newer task intact. */
function retireTask(key: string, previous?: string | typeof UNAVAILABLE): string | typeof UNAVAILABLE | undefined {
  const marker = taskKey(key);
  const current = readRaw(marker);
  if (current === null) return;
  if (typeof previous === "string" && current !== previous) return current === UNAVAILABLE ? previous : undefined;
  try {
    window.sessionStorage.removeItem(marker);
  } catch {
    if (newTask(key) === UNAVAILABLE) return current;
  }
}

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
  const raw = readRaw(scenarioKey(productId, owner));
  return typeof raw === "string" ? raw : undefined;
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
  const raw = readRaw(key);
  if (raw === UNAVAILABLE) return UNAVAILABLE;
  const draft = parseDraft(raw);
  if (!recovery) return draft;
  recovery.observedValues = draft?.values;
  const edit = recovery.unsaved;
  // Only an outstanding edit can conflict with another document's fields.
  if (edit && (!stillCurrent(key, edit) ||
      (edit.before !== UNAVAILABLE && JSON.stringify(edit.before) !== JSON.stringify(draft?.values)))) {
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
    if (recovery?.retiredTask) recovery.retiredTask = retireTask(key, recovery.retiredTask);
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
  recovery.submission = { predecessor: sessionId(flushEdit(key, recovery)) };
}

/** Reconcile unfinished work across modes before another document can change the key. */
export function reconcileDraft(key: string, recovery: DraftRecovery): void {
  const { submission } = recovery;
  if (recovery.retiredTask) {
    const remaining = retireTask(key, recovery.retiredTask);
    // An unknown task cannot be safely retired after another document has taken over.
    recovery.retiredTask = remaining === UNAVAILABLE ? undefined : remaining;
  }
  const firstExitWithUnknownRun = submission?.predecessor === UNAVAILABLE && submission.taskAtExit === undefined;
  if (recovery.unsaved || recovery.pending || firstExitWithUnknownRun) {
    const current = flushEdit(key, recovery);
    if (firstExitWithUnknownRun) submission.predecessor = sessionId(current);
    if (recovery.unsaved?.before === UNAVAILABLE) recovery.unsaved.before = recovery.observedValues;
  }
  for (const work of [submission, recovery.unsaved]) {
    if (work) work.taskAtExit ??= readRaw(taskKey(key)) ?? newTask(key);
  }
  delete recovery.observedValues;
}

export function saveDraftRun(key: string, run: StoredRun, recovery?: DraftRecovery): void {
  const current = readRecoverable(key, recovery);
  const submission = recovery?.submission;
  if (recovery) delete recovery.submission;
  const id = sessionId(current);
  if (submission && !stillCurrent(key, submission)) return;
  if (submission && id !== run.scenarioSessionId) {
    const before = submission.predecessor;
    if (id === UNAVAILABLE || before === UNAVAILABLE) {
      if (submission.taskAtExit !== undefined) return;
    } else if (before !== id) return;
  }
  if (id && id !== UNAVAILABLE) recovery?.retiredIds.add(id);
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
  const saved = write(key, {});
  const retiredTask = retireTask(key);
  if (!recovery) return;
  recovery.retiredTask = retiredTask;
  if (saved) delete recovery.observedValues;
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
