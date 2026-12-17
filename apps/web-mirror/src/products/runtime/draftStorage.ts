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

type Revision = { task?: string; fieldsVersion?: string; run?: string };
// An explicit action after Back can precede the first readable draft. Only
// actions from that return may adopt the next observation, and only until exit.
type DraftAction = { afterExit?: symbol };
type Target = DraftAction & {
  id: string;
  run?: StoredRun;
  onSaved?: () => void;
  confirm?: () => boolean;
  retireOnly?: boolean;
};

export type DraftRecovery = {
  previous?: Revision;
  attempted?: Revision;
  unreadExit?: symbol;
  reset?: { task: string; onlyRun?: string };
  edit?: DraftAction & { version: string; values: unknown };
  submission?: DraftAction;
  target?: Target;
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
  // The next user action may use a newer observation after Back. An outstanding
  // write must still compare against the choice it originally tried to replace.
  let observed = read();
  let pending: { id: string; revision: string; before: typeof observed } | undefined;
  function selection(refresh: boolean) {
    if (refresh || observed === undefined) observed = read();
    return observed;
  }
  function select(id: string) {
    const current = read();
    if (current !== undefined) observed = current;
    // Consecutive choices during one outage can leave any of this visit's
    // attempts in the slot. Another visit always uses a different revision.
    const revision = current === undefined && pending ? pending.revision : generateIdempotencyKey();
    const value = id + "|" + revision;
    const saved = writeTabValue(scenarioKey(productId, owner), value) === true;
    pending = saved ? undefined : { id, revision, before: observed };
    if (saved) observed = value;
    return saved;
  }
  function canRetry(current: string | null) {
    return current === pending?.before || (pending && current?.endsWith("|" + pending.revision));
  }
  function retry(leaving = false) {
    if (!pending) return;
    const current = read();
    if (current === undefined) {
      if (leaving && pending.before === undefined) pending = undefined;
    } else if (pending.before === undefined || canRetry(current)) select(pending.id);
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

function revision(d: DraftRecord): Revision {
  return { task: d.task, fieldsVersion: d.fieldsVersion, run: d.run?.scenarioSessionId };
}

// Filter all pending changes against the same physical observation before
// advancing the observation. Each change depends only on the part it owns.
function align(recovery: DraftRecovery, current: DraftRecord) {
  const now = revision(current);
  // After pagehide a task ID is required to distinguish a later document.
  const agrees = (...keys: (keyof Revision)[]) =>
    (!recovery.previous && !recovery.unreadExit) || [recovery.previous, recovery.attempted].some(v =>
      v && (!recovery.unreadExit || v.task !== undefined) && v.task === now.task && keys.every(k => v[k] === now[k]));
  const reset = recovery.reset;
  // Only a task reset owns subsequent actions. Discarding an unrelated
  // link has no say in their validity, just as when the first read succeeds.
  let resetApplies: boolean | undefined;
  if (reset) {
    if (reset.onlyRun) {
      if (reset.onlyRun === now.run) resetApplies = true;
    } else {
      resetApplies = agrees("fieldsVersion", "run") || (!recovery.unreadExit && current === EMPTY) ||
        (current.task === reset.task && !current.run && current.values === undefined);
    }
    if (!resetApplies) recovery.reset = undefined;
  }
  function applies(action: DraftAction, part: "fieldsVersion" | "run") {
    if (recovery.unreadExit && action.afterExit === recovery.unreadExit) return true;
    return resetApplies ?? agrees(part);
  }
  if (recovery.edit && !applies(recovery.edit, "fieldsVersion")) recovery.edit = undefined;
  if (recovery.submission && !applies(recovery.submission, "run")) recovery.submission = undefined;
  if (recovery.target && recovery.target.id !== now.run && !applies(recovery.target, "run")) recovery.target = undefined;

  recovery.previous = now;
  recovery.attempted = undefined;
  recovery.unreadExit = undefined;
}

function project(recovery: DraftRecovery, current: DraftRecord, confirmed = false) {
  const next: DraftRecord = recovery.reset ? { task: recovery.reset.task } : { ...current };
  if (recovery.edit) {
    next.values = recovery.edit.values;
    next.fieldsVersion = recovery.edit.version;
  }
  const target = recovery.target;
  if (target?.retireOnly && target.id !== next.run?.scenarioSessionId) return next;
  if (target && (!target.confirm || confirmed) && target.run?.scenarioSessionId !== next.run?.scenarioSessionId) {
    next.run = target.run;
  }
  return next;
}

export function observeDraft(key: string, recovery: DraftRecovery): StoredDraft | undefined {
  const current = read(key);
  if (current === UNAVAILABLE) return;
  align(recovery, current);
  const { values, run } = project(recovery, current);
  if (values !== undefined || run) return { ...(values === undefined ? {} : { values }), ...(run ? { run } : {}) };
}

export function readProductDraft(key: string, recovery?: DraftRecovery) {
  return observeDraft(key, { ...recovery });
}

function sync(key: string, recovery: DraftRecovery, change?: (current: DraftRead) => void, defer = false) {
  const current = read(key);
  if (current !== UNAVAILABLE) align(recovery, current);
  change?.(current);
  // Paid ownership must still hold when the draft write actually succeeds.
  let confirmed = false;
  if (recovery.target?.confirm && !defer) {
    try {
      if (!recovery.target.confirm()) recovery.target = undefined;
      else confirmed = true;
    } catch { /* wait for paid proof */ }
  }
  // Only an unconditional reset in this document can clear an unreadable slot.
  if (current === UNAVAILABLE && (
    !recovery.reset || recovery.reset.onlyRun || recovery.unreadExit || recovery.edit || recovery.submission || recovery.target
  )) return;
  const base = current === UNAVAILABLE ? {} : current;
  const next = project(recovery, base, confirmed);
  const needsTask = !next.task && (recovery.edit || recovery.target?.run || recovery.submission);
  if (needsTask) next.task = generateIdempotencyKey();
  const remove = recovery.reset && !recovery.edit && !recovery.submission && !next.run;
  if (remove && writeTabValue(key, null)) {
    recovery.previous = revision(EMPTY);
  } else if (recovery.reset || recovery.edit || needsTask || next.run !== base.run) {
    if (current !== UNAVAILABLE) recovery.attempted = revision(next);
    try {
      if (!writeTabValue(key, JSON.stringify({ v: STORAGE_VERSION, ...next }))) return;
    } catch { return; }
    recovery.previous = revision(next);
  }
  recovery.unreadExit = undefined;
  recovery.attempted = recovery.reset = recovery.edit = undefined;
  if (!recovery.target?.confirm || confirmed) {
    const done = recovery.target?.onSaved;
    recovery.target = undefined;
    done?.();
  }
}

export function saveDraftValues(key: string, values: unknown, recovery: DraftRecovery = {}) {
  sync(key, recovery, () => {
    recovery.edit = { values, version: generateIdempotencyKey(), afterExit: recovery.unreadExit };
  });
}

export function beginDraftSubmission(key: string, recovery: DraftRecovery) {
  sync(key, recovery, () => { recovery.submission = { afterExit: recovery.unreadExit }; });
}

export function retryDraftChanges(key: string, recovery: DraftRecovery) {
  sync(key, recovery);
}

export function reconcileDraft(key: string, recovery: DraftRecovery) {
  sync(key, recovery);
  recovery.unreadExit = Symbol("draft exit");
}

export function saveDraftRun(
  key: string, run: StoredRun, recovery?: DraftRecovery, onSaved?: () => void, paid?: { confirm: () => boolean; verified: boolean },
) {
  const state = recovery ?? {};
  sync(key, state, () => {
    if (!recovery || state.submission) {
      state.target = { ...state.submission, id: run.scenarioSessionId, run, onSaved, confirm: paid?.confirm };
    }
    state.submission = undefined;
  }, paid && !paid.verified);
}

export function clearProductDraft(key: string, recovery: DraftRecovery = {}, onlyRun?: string) {
  sync(key, recovery, current => {
    if (onlyRun && current !== UNAVAILABLE && current.run?.scenarioSessionId !== onlyRun) return;
    // A previous reset may have written its empty record without verifying it.
    // Reuse its identity until a read or a document boundary settles ownership.
    const task = current === UNAVAILABLE && !recovery.unreadExit ? recovery.reset?.task : undefined;
    if (recovery.unreadExit) recovery.previous = recovery.attempted = undefined;
    recovery.unreadExit = undefined;
    recovery.submission = undefined;
    recovery.edit = recovery.target = undefined;
    recovery.reset = { task: task ?? generateIdempotencyKey(), onlyRun };
  });
}

export function removeDraftRun(key: string, id: string, recovery: DraftRecovery = {}) {
  sync(key, recovery, () => {
    const target = recovery.target;
    if (!target) recovery.target = { id, retireOnly: true };
    else if (target.id === id && target.run) {
      // The failed replacement still owns the predecessor it displaced.
      // Keep its submission scope, dropping the binding and success callbacks.
      recovery.target = { id, afterExit: target.afterExit };
    }
  });
}
