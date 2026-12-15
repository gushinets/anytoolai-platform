import type { PortalOwner } from "@anytoolai/ce-kit";

const STORAGE_VERSION = 1;
const MAX_CLOCK_SKEW_MS = 60_000;

export type StoredRun = { scenarioSessionId: string; input: unknown; startedAtMs?: number };
export type StoredDraft = { values?: unknown; run?: StoredRun };

/** Owned by one form for the visit, including mode remounts. Never persisted. */
export type DraftRecovery = {
  readonly retiredIds: Set<string>;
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

const UNAVAILABLE = Symbol("draft unavailable");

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

function read(key: string, recovery?: DraftRecovery): StoredDraft | undefined | typeof UNAVAILABLE {
  let raw: string | null;
  try {
    raw = window.sessionStorage.getItem(key);
  } catch {
    return UNAVAILABLE;
  }
  const draft = parseDraft(raw);
  if (recovery?.pending) {
    // The first reliable read identifies the possible predecessor or proves the key is empty.
    // Narrow the decision to that ID so a later document's run is eligible again.
    const id = draft?.run?.scenarioSessionId;
    if (id && id !== recovery.pending.acceptedId) recovery.retiredIds.add(id);
    delete recovery.pending;
  }
  return draft;
}

function readRecoverable(key: string, recovery?: DraftRecovery): StoredDraft | undefined | typeof UNAVAILABLE {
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

function write(key: string, draft: StoredDraft): boolean {
  try {
    if (draft.values === undefined && draft.run === undefined) {
      window.sessionStorage.removeItem(key);
    } else {
      window.sessionStorage.setItem(key, JSON.stringify({ v: STORAGE_VERSION, ...draft }));
    }
    return true;
  } catch {
    return false;
  }
}

export function saveDraftValues(key: string, values: unknown, recovery?: DraftRecovery): void {
  const current = readRecoverable(key, recovery);
  if (current === UNAVAILABLE) {
    // Only an outstanding whole-draft change authorizes dropping an unknown binding.
    if (recovery?.pending && write(key, { values })) delete recovery.pending;
    return;
  }
  write(key, { values, run: current?.run });
}

/** Reset and acceptance both displace the binding for this key, even if its ID is unknown. */
function replace(key: string, run: StoredRun | null, recovery?: DraftRecovery, editableValues?: unknown): void {
  const current = read(key, recovery);
  if (current !== UNAVAILABLE && current?.run) recovery?.retiredIds.add(current.run.scenarioSessionId);
  if (run) recovery?.retiredIds.delete(run.scenarioSessionId);

  // A new submission supplies both parts of the draft. A replay only owns the run,
  // so it must read the editable fields before it can safely update the binding.
  const needsRead = run !== null && editableValues === undefined;
  const values = needsRead && current !== UNAVAILABLE ? current?.values : editableValues;
  const saved = (!needsRead || current !== UNAVAILABLE) && write(key, run ? { values, run } : {});
  if (!recovery) return;
  if (!saved && current === UNAVAILABLE) recovery.pending = { acceptedId: run?.scenarioSessionId ?? null };
  else delete recovery.pending;
}

export function saveDraftRun(key: string, run: StoredRun, recovery?: DraftRecovery, editableValues?: unknown): void {
  replace(key, run, recovery, editableValues);
}

export function clearProductDraft(key: string, recovery?: DraftRecovery): void {
  replace(key, null, recovery);
}

/** A terminal failure invalidates only this ID, even when the draft is unreadable. */
export function removeDraftRun(key: string, sessionId: string, recovery?: DraftRecovery): void {
  recovery?.retiredIds.add(sessionId);
  const current = read(key, recovery);
  if (current === UNAVAILABLE) return;
  if (current?.run?.scenarioSessionId === sessionId) write(key, { values: current.values });
}
