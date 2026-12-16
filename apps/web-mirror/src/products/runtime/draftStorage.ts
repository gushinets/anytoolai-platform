import { generateIdempotencyKey, type PortalOwner } from "@anytoolai/ce-kit";
import { readTabValue, writeTabValue } from "./recoveryStorage";

const STORAGE_VERSION = 1;
const MAX_CLOCK_SKEW_MS = 60_000;
const UNAVAILABLE = Symbol("draft unavailable");

export type StoredRun = { scenarioSessionId: string; input: unknown; startedAtMs?: number };
export type StoredDraft = { values?: unknown; run?: StoredRun };
type DraftRecord = StoredDraft & { task?: string; fieldsVersion?: string };
type DraftRead = DraftRecord | typeof UNAVAILABLE;
const EMPTY: DraftRecord = Object.freeze({});

type DraftStamp = { task?: string; fieldsVersion?: string; predecessor?: string };
type Basis = { stamp?: DraftStamp; proposed?: DraftStamp; live: boolean };
type Edit = { basis: Basis; values: unknown; version: string };
type Reset = { basis: Basis; task: string; onlyRun?: string };
type BindingTarget = {
  id: string;
  // Removing a session can also retire the predecessor it already displaced in this visit.
  basis?: Basis;
  run?: StoredRun;
  onSaved?: () => void;
  confirm?: () => boolean;
};

type BindingChange = { reset?: Reset; target?: BindingTarget };
type DraftChanges = { edit?: Edit; binding?: BindingChange };
type ResolvedDraft = { current: DraftRead; base: DraftRead; reset?: Reset };

/** Owned by one form for the product visit, including mode remounts. */
export type DraftRecovery = DraftChanges & {
  observed?: Basis;
  submission?: Basis;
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

/** Older choices contain only the ID. Compare the full value to detect a later re-selection. */
export function scenarioFromChoice(choice: string | null | undefined): string | undefined {
  return choice?.split("|", 1)[0];
}

export function readProductDraftScenario(productId: string, owner?: PortalOwner): string | undefined {
  return scenarioFromChoice(readProductDraftScenarioChoice(productId, owner));
}

/** Null is a saved absence. Undefined means the selection could not be read. */
export function readProductDraftScenarioChoice(productId: string, owner?: PortalOwner): string | null | undefined {
  return readTabValue(scenarioKey(productId, owner));
}

export function saveProductDraftScenario(productId: string, scenarioId: string, owner?: PortalOwner): boolean {
  return createModeChoice(productId, owner).select(scenarioId);
}

/** A delayed save can only replace the selection observed before the failed write. */
export function createModeChoice(productId: string, owner?: PortalOwner) {
  const read = () => readProductDraftScenarioChoice(productId, owner);
  let before = read();
  let pending: { id: string; revision: string } | undefined;
  function selection(refresh: boolean) {
    if (refresh || before === undefined) before = read();
    return before;
  }
  function select(id: string) {
    const current = read();
    if (current !== undefined) before = current;
    // Consecutive choices during one outage can leave any of this visit's
    // attempts in the slot. Another visit always uses a different revision.
    const revision = current === undefined && pending ? pending.revision : generateIdempotencyKey();
    const value = id + "|" + revision;
    const saved = writeTabValue(scenarioKey(productId, owner), value) === true;
    if (saved) before = value;
    pending = saved ? undefined : { id, revision };
    return saved;
  }
  function canRetry(current: string | null) {
    return current === before || (pending && current?.endsWith("|" + pending.revision));
  }
  function retry(leaving = false) {
    if (!pending) return;
    const current = read();
    if (current === undefined) {
      if (leaving && before === undefined) pending = undefined;
    } else if (before === undefined || canRetry(current)) select(pending.id);
    else pending = undefined;
  }
  function isSelected(id: string) {
    const current = read();
    if (scenarioFromChoice(current) === id) return true;
    // A missed write can leave the previous mode in storage. A different revision
    // means the person made another choice and the old link may be retired.
    if (current === undefined || (pending?.id === id && canRetry(current))) return undefined;
    return false;
  }
  return { select, retry, isSelected, selection };
}

export function storedRunId(key: string) {
  const current = read(key);
  return current === UNAVAILABLE ? undefined : current.run?.scenarioSessionId ?? null;
}

function nonemptyString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

/** Product values are validated by the caller. */
function parseDraft(raw: string | null): DraftRecord | undefined {
  if (raw === null) return undefined;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || (parsed as { v?: unknown }).v !== STORAGE_VERSION) {
      return undefined;
    }
    const { values, run, task, fieldsVersion } = parsed as { values?: unknown; run?: unknown; task?: unknown; fieldsVersion?: unknown };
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
    return { values, run: validRun, task: nonemptyString(task), fieldsVersion: nonemptyString(fieldsVersion) };
  } catch {
    return undefined;
  }
}

function read(key: string): DraftRead {
  const raw = readTabValue(key);
  if (raw === null) return EMPTY;
  return raw === undefined ? UNAVAILABLE : parseDraft(raw) ?? {};
}

function stampOf(record: DraftRecord): DraftStamp {
  return { task: record.task, fieldsVersion: record.fieldsVersion, predecessor: record.run?.scenarioSessionId };
}

function basisFor(current: DraftRead, observed?: Basis): Basis {
  return current === UNAVAILABLE ? { ...observed, live: true } : { live: true, stamp: stampOf(current) };
}

// A new user action can use the current document's observations when reading fails.
function actionBasis(current: DraftRead, recovery: DraftRecovery): Basis {
  const observed = recovery.observed;
  return basisFor(current, observed?.live ? observed : undefined);
}

// A write followed by an unreadable slot can leave either revision in storage.
// Check each as a unit so fields from different tasks can never prove ownership.
function matches(basis: Basis, now: DraftStamp, ...parts: ("predecessor" | "fieldsVersion")[]) {
  const agrees = (stamp: DraftStamp) => (basis.live || stamp.task !== undefined) &&
    stamp.task === now.task && parts.every(part => stamp[part] === now[part]);
  return (basis.stamp ? agrees(basis.stamp) : basis.live) || (basis.proposed !== undefined && agrees(basis.proposed));
}

function knownBasis(basis: Basis, now: DraftStamp): Basis {
  return { live: basis.live, stamp: now };
}

function matchingReset(reset: Reset | undefined, current: DraftRead): Reset | undefined {
  if (!reset || current === UNAVAILABLE) return reset;
  const now = stampOf(current);
  if (reset.onlyRun && now.predecessor !== reset.onlyRun) return undefined;
  // Removal can land even if verification and fallback both fail. Keep the
  // proposed run intact in case the original write landed and removal did not.
  if (reset.basis.live && current === EMPTY) return reset;
  return matches(reset.basis, now, "predecessor", "fieldsVersion")
    ? { task: reset.task, basis: knownBasis(reset.basis, now) } : undefined;
}

function resolveDraft(current: DraftRead, pendingReset?: Reset): ResolvedDraft {
  const reset = matchingReset(pendingReset, current);
  if (current === UNAVAILABLE && reset?.onlyRun) return { current, base: current, reset };
  return { current, base: reset ? { task: reset.task } : current, reset };
}

function readDraft(key: string, recovery?: DraftRecovery): ResolvedDraft {
  const current = read(key);
  const reset = recovery?.binding?.reset;
  const observed = recovery?.observed;
  const resetDisproved = current === UNAVAILABLE && observed?.live && observed.stamp?.task !== reset?.task;
  return resolveDraft(current, resetDisproved ? undefined : reset);
}

/** Apply the same changes when projecting the form and when preparing a storage write. */
function applyChanges(draft: ResolvedDraft, changes: DraftChanges, confirmed = false) {
  const { reset } = draft;
  const base = draft.base === UNAVAILABLE ? {} : draft.base;
  const now = stampOf(base);
  let { edit } = changes;
  const target = changes.binding?.target;
  const targetBasis = target?.basis;
  const keepTarget = target && (target.id === now.predecessor
    ? !target.run || (targetBasis && matches(targetBasis, now))
    : targetBasis && matches(targetBasis, now, "predecessor"));
  if (edit && !matches(edit.basis, now, "fieldsVersion")) edit = undefined;

  const next = { ...base };
  if (edit) {
    edit = { ...edit, basis: knownBasis(edit.basis, now) };
    next.values = edit.values;
    next.fieldsVersion = edit.version;
  }
  if (keepTarget && (!target.confirm || confirmed) && next.run?.scenarioSessionId !== target.run?.scenarioSessionId) next.run = target.run;
  return {
    base, next, edit, reset,
    target: keepTarget && targetBasis ? { ...target, basis: knownBasis(targetBasis, now) } : keepTarget ? target : undefined,
  };
}

function storedDraft(record: DraftRecord): StoredDraft | undefined {
  const { values, run } = record;
  if (values === undefined && run === undefined) return undefined;
  return { ...(values === undefined ? {} : { values }), ...(run ? { run } : {}) };
}

export function readProductDraft(key: string, recovery?: DraftRecovery): StoredDraft | undefined {
  const draft = readDraft(key, recovery);
  return draft.current === UNAVAILABLE ? undefined : storedDraft(applyChanges(draft, recovery ?? {}).next);
}

/** Record proof of a load without migrating its contents. */
export function observeDraft(key: string, recovery: DraftRecovery): StoredDraft | undefined {
  const draft = readDraft(key, recovery);
  if (draft.current === UNAVAILABLE) return undefined;
  recovery.observed = basisFor(draft.base);
  return storedDraft(applyChanges(draft, recovery).next);
}

function persist(key: string, record: DraftRecord, removeFirst: boolean): DraftRead {
  if (removeFirst && writeTabValue(key, null)) return {};
  // Keep the new task identity in the same slot if deletion is blocked.
  try {
    return writeTabValue(key, JSON.stringify({ v: STORAGE_VERSION, ...record })) ? record : UNAVAILABLE;
  } catch {
    return UNAVAILABLE;
  }
}

function flush(key: string, recovery: DraftRecovery, draft: ResolvedDraft, action?: "reset" | "defer"): void {
  const { current } = draft;
  const binding = recovery.binding;
  let confirmed = false;
  if (binding?.target?.confirm && action !== "defer") {
    try {
      confirmed = binding.target.confirm();
      if (!confirmed) delete binding.target;
    } catch { /* Save the fields separately until paid storage is readable. */ }
  }
  if (current === UNAVAILABLE && action !== "reset") return;
  const { base, next, edit, reset, target } = applyChanges(draft, recovery, confirmed);
  const submission = recovery.submission;
  const now = stampOf(base);
  const matchingSubmission = submission && matches(submission, now, "predecessor");

  recovery.edit = edit;
  recovery.binding = reset || target ? { reset, target } : undefined;

  const needsTask = !next.task && (edit || target?.run || matchingSubmission);
  if (needsTask) next.task = generateIdempotencyKey();
  const removeFirst = Boolean(reset && !edit && !next.run && !matchingSubmission);
  const changed = reset || edit || next.run !== base.run || needsTask;
  const saved = changed ? persist(key, next, removeFirst) : current;
  if (saved === UNAVAILABLE) {
    const proposed = stampOf(next);
    if (!reset) recovery.observed = { live: true, stamp: now, proposed };
    if (matchingSubmission) recovery.submission = { live: submission.live, stamp: now, proposed };
    if (target?.basis) target.basis.proposed = proposed;
    return;
  }
  recovery.observed = basisFor(saved);
  if (matchingSubmission) recovery.submission = knownBasis(submission, stampOf(saved));
  recovery.edit = undefined;
  recovery.binding = target?.confirm && !confirmed ? { target: { ...target, basis: basisFor(saved) } } : undefined;
  target?.onSaved?.();
}

export function saveDraftValues(key: string, values: unknown, recovery: DraftRecovery = {}): void {
  const draft = readDraft(key, recovery);
  // An older reset cannot constrain a fresh edit until we can verify its task.
  const base = draft.current === UNAVAILABLE && !draft.reset?.basis.live ? UNAVAILABLE : draft.base;
  recovery.edit = {
    basis: actionBasis(base, recovery),
    values,
    version: generateIdempotencyKey(),
  };
  flush(key, recovery, draft);
}

export function beginDraftSubmission(key: string, recovery: DraftRecovery): void {
  const draft = readDraft(key, recovery);
  recovery.submission = basisFor(draft.base, recovery.observed);
  flush(key, recovery, draft);
}

/** Retry the same submission's changes with the original storage basis. */
export function retryDraftChanges(key: string, recovery: DraftRecovery): void {
  flush(key, recovery, readDraft(key, recovery));
}

/** Try every remaining change before any other document can take ownership of the slot. */
export function reconcileDraft(key: string, recovery: DraftRecovery): void {
  retryDraftChanges(key, recovery);
  const { observed, edit, binding, submission } = recovery;
  for (const basis of [observed, edit?.basis, binding?.reset?.basis, binding?.target?.basis, submission]) {
    if (basis) basis.live = false;
  }
}

export function saveDraftRun(
  key: string, run: StoredRun, recovery?: DraftRecovery, onSaved?: () => void, paid?: { confirm: () => boolean; verified: boolean },
): void {
  const active = recovery ?? {};
  const draft = readDraft(key, active);
  const basis = recovery ? recovery.submission : basisFor(draft.base);
  delete active.submission;
  if (basis) active.binding = { ...active.binding, target: { id: run.scenarioSessionId, run, basis, onSaved, confirm: paid?.confirm } };
  flush(key, active, draft, paid && !paid.verified ? "defer" : undefined);
}

export function clearProductDraft(key: string, recovery: DraftRecovery = {}, onlyRun?: string): void {
  const current = read(key);
  if (onlyRun && current !== UNAVAILABLE && current.run?.scenarioSessionId !== onlyRun) return;
  const priorReset = recovery.binding?.reset;
  const observed = recovery.observed;
  const observedPriorReset = observed?.live && observed.stamp?.task === priorReset?.task;
  // Consecutive resets of an unreadable draft still target the same physical record.
  const basis = current === UNAVAILABLE && priorReset && (priorReset.basis.live || observedPriorReset)
    ? { ...priorReset.basis, live: true } : actionBasis(current, recovery);
  const reset = { basis, task: generateIdempotencyKey(), onlyRun };
  // The explicit reset owns the slot now, even when we cannot read it.
  recovery.observed = undefined;
  recovery.submission = undefined;
  recovery.edit = undefined;
  recovery.binding = { reset };
  // A link without a known scenario can target only its matching draft.
  if (!onlyRun || current !== UNAVAILABLE) flush(key, recovery, resolveDraft(current, reset), "reset");
}

/** A terminal failure affects only the matching accepted session. */
export function removeDraftRun(key: string, id: string, recovery: DraftRecovery = {}): void {
  const draft = readDraft(key, recovery);
  const pending = recovery.binding?.target;
  if (!pending || pending.id === id) {
    recovery.binding = { ...recovery.binding, target: { id, basis: pending?.basis } };
  }
  flush(key, recovery, draft);
}
