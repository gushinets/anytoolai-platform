import { generateIdempotencyKey, type PortalOwner } from "@anytoolai/ce-kit";

const STORAGE_VERSION = 1;
const MAX_CLOCK_SKEW_MS = 60_000;

export type StoredRun = { scenarioSessionId: string; input: unknown; startedAtMs?: number };
export type StoredDraft = { values?: unknown; run?: StoredRun };
const UNAVAILABLE = Symbol("draft unavailable");
type DraftRecord = StoredDraft & { task?: string };
type DraftRead = DraftRecord | undefined | typeof UNAVAILABLE;

function readRaw(key: string): string | null | typeof UNAVAILABLE {
  // A transient exception proves neither a reset nor a match. Retry only the read.
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      return window.sessionStorage.getItem(key);
    } catch { /* No evidence yet. */ }
  }
  return UNAVAILABLE;
}

// The marker identifies the current task independently of the draft. A successful
// binding stores its owner's ID with the run. Field edits preserve that ownership.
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

function currentTask(key: string) {
  return readRaw(taskKey(key)) ?? newTask(key);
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
  pendingMarkerRemoval?: string | typeof UNAVAILABLE;
  observedValues?: unknown;
  unsaved?: CachedWork & { values: unknown; before: unknown };
  submission?: CachedWork & { predecessor: ReturnType<typeof sessionId> };
  // A failed whole-task change can target an unknown session only until page exit.
  // Across documents it requires an exact match to the previous task.
  retirement?: { acceptedId?: string } & (
    | { scope: "document"; task?: string }
    | { scope: "task"; task: string }
  );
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
function parseDraft(raw: string | null): DraftRecord | undefined {
  if (raw === null) return undefined;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || (parsed as { v?: unknown }).v !== STORAGE_VERSION) {
      return undefined;
    }
    const { values, run, task } = parsed as { values?: unknown; run?: unknown; task?: unknown };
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
    return {
      ...(values === undefined ? {} : { values }),
      ...(validRun ? { run: validRun } : {}),
      ...(validRun && typeof task === "string" ? { task } : {}),
    };
  } catch {
    return undefined;
  }
}

function read(key: string): DraftRead {
  const raw = readRaw(key);
  return raw === UNAVAILABLE ? raw : parseDraft(raw);
}

function snapshot(key: string, recovery?: DraftRecovery): DraftRead {
  const draft = read(key);
  if (draft === UNAVAILABLE || !recovery) return draft;
  recovery.observedValues = draft?.values;
  const retirement = recovery.retirement;
  if (retirement) {
    const id = draft?.run?.scenarioSessionId;
    const owns = retirement.scope === "document" || draft?.task === retirement.task;
    if (owns && id && id !== retirement.acceptedId) recovery.retiredIds.add(id);
    delete recovery.retirement;
  }
  const edit = recovery.unsaved;
  if (edit && (!stillCurrent(key, edit) ||
      (edit.before !== UNAVAILABLE && JSON.stringify(edit.before) !== JSON.stringify(draft?.values)))) {
    delete recovery.unsaved;
  }
  return draft?.run && recovery.retiredIds.has(draft.run.scenarioSessionId) ? { values: draft.values } : draft;
}

export function readProductDraft(key: string, recovery?: DraftRecovery): StoredDraft | undefined {
  const draft = snapshot(key, recovery);
  if (draft === UNAVAILABLE || !draft) return undefined;
  const { task: _task, ...stored } = draft;
  return stored;
}

function write(key: string, draft: DraftRecord, recovery?: DraftRecovery): boolean {
  try {
    if (draft.values === undefined && draft.run === undefined) window.sessionStorage.removeItem(key);
    else window.sessionStorage.setItem(key, JSON.stringify({ v: STORAGE_VERSION, ...draft }));
  } catch {
    return false;
  }
  if (recovery) {
    if (recovery.pendingMarkerRemoval) recovery.pendingMarkerRemoval = retireTask(key, recovery.pendingMarkerRemoval);
    recovery.observedValues = draft.values;
    delete recovery.retirement;
    delete recovery.unsaved;
  }
  return true;
}

export function saveDraftValues(key: string, values: unknown, recovery?: DraftRecovery): void {
  const current = snapshot(key, recovery);
  if (current !== UNAVAILABLE || recovery?.retirement?.scope === "document") {
    const draft = current === UNAVAILABLE ? {} : current;
    if (write(key, { ...draft, values }, recovery)) return;
  }
  if (recovery) recovery.unsaved = { values, before: current === UNAVAILABLE ? UNAVAILABLE : current?.values };
}

function flushEdit(key: string, recovery: DraftRecovery): DraftRead {
  const current = snapshot(key, recovery);
  if (current === UNAVAILABLE || !recovery.unsaved) return current;
  const draft = { ...current, values: recovery.unsaved.values };
  return write(key, draft, recovery) ? draft : current;
}

export function beginDraftSubmission(key: string, recovery: DraftRecovery): void {
  recovery.submission = { predecessor: sessionId(flushEdit(key, recovery)) };
}

/** Finish document-local decisions before another document can write this draft. */
export function reconcileDraft(key: string, recovery: DraftRecovery): void {
  const { submission } = recovery;
  if (recovery.pendingMarkerRemoval) {
    retireTask(key, recovery.pendingMarkerRemoval);
    delete recovery.pendingMarkerRemoval;
  }
  const firstExitWithUnknownRun = submission?.predecessor === UNAVAILABLE && submission.taskAtExit === undefined;
  if (recovery.unsaved || recovery.retirement || firstExitWithUnknownRun) {
    const current = flushEdit(key, recovery);
    if (firstExitWithUnknownRun) submission.predecessor = sessionId(current);
    if (recovery.unsaved?.before === UNAVAILABLE) recovery.unsaved.before = recovery.observedValues;
  }
  const retirement = recovery.retirement;
  if (retirement?.scope === "document") {
    // A cached page can never claim an unidentified run. A task is safe to
    // retire only once future bindings can no longer acquire the same marker.
    const active = readRaw(taskKey(key));
    recovery.retirement = retirement.task && active !== UNAVAILABLE && active !== retirement.task
      ? { scope: "task", task: retirement.task, acceptedId: retirement.acceptedId }
      : undefined;
  }
  delete recovery.observedValues;
  if (submission) submission.taskAtExit ??= currentTask(key);
  if (recovery.unsaved) recovery.unsaved.taskAtExit ??= currentTask(key);
}

function canBind(key: string, submission: DraftRecovery["submission"], current: DraftRead, id: string) {
  if (!submission) return true;
  if (!stillCurrent(key, submission)) return false;
  const before = submission.predecessor;
  const now = sessionId(current);
  if (now === id) return true;
  if (now === UNAVAILABLE || before === UNAVAILABLE) return submission.taskAtExit === undefined;
  return before === now;
}

/** Reset and replacement both supersede the displayed and persisted bindings.
 * A replay of the same accepted session keeps its own binding. */
function replaceBinding(key: string, current: DraftRead, next: StoredDraft, recovery?: DraftRecovery, displayedId?: string | null) {
  const acceptedId = next.run?.scenarioSessionId;
  if (recovery) {
    if (displayedId) recovery.retiredIds.add(displayedId);
    if (current !== UNAVAILABLE && current?.run) recovery.retiredIds.add(current.run.scenarioSessionId);
    if (acceptedId) recovery.retiredIds.delete(acceptedId);
  }
  const task = next.run ? currentTask(key) : readRaw(taskKey(key));
  const saved = write(key, typeof task === "string" && next.run ? { ...next, task } : next, recovery);
  if (saved && next.run) return;
  if (!saved && current === UNAVAILABLE && recovery) {
    recovery.retirement = { scope: "document", task: typeof task === "string" ? task : undefined, acceptedId };
  }
  if (!next.run || current === UNAVAILABLE) {
    const remaining = retireTask(key);
    if (recovery) recovery.pendingMarkerRemoval = remaining;
  }
}

export function saveDraftRun(key: string, run: StoredRun, recovery?: DraftRecovery, previousId?: string | null): void {
  const current = snapshot(key, recovery);
  const submission = recovery?.submission;
  if (recovery) delete recovery.submission;
  if (!canBind(key, submission, current, run.scenarioSessionId)) return;
  const stored = current === UNAVAILABLE ? recovery?.observedValues : current?.values;
  const values = recovery?.unsaved ? recovery.unsaved.values : stored;
  if (current === UNAVAILABLE && (!submission || values === undefined)) return;
  replaceBinding(key, current, { values, run }, recovery, previousId);
}

export function clearProductDraft(key: string, recovery?: DraftRecovery, displayedId?: string): void {
  const current = read(key);
  if (recovery) {
    delete recovery.submission;
    delete recovery.unsaved;
    if (current !== UNAVAILABLE) recovery.observedValues = current?.values;
    delete recovery.retirement;
  }
  replaceBinding(key, current, {}, recovery, displayedId);
}

/** A terminal failure invalidates only this ID, even when the draft is unreadable. */
export function removeDraftRun(key: string, sessionId: string, recovery?: DraftRecovery): void {
  recovery?.retiredIds.add(sessionId);
  const current = read(key);
  if (current !== UNAVAILABLE && current?.run?.scenarioSessionId === sessionId) write(key, { values: current.values });
}
