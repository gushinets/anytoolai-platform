import { useCallback, useRef, useState } from "react";
import { generateIdempotencyKey } from "@anytoolai/ce-kit";
import { ATTACH_SESSION_PARAM } from "../../lib/hostUrls";
import { storedRunId } from "./draftStorage";
import { readTabValue, writeTabValue } from "./recoveryStorage";

const storageKey = (productId: string) => `anytoolai.attach_session.${productId}`;

/** The newest accepted handoff (id and rank) is the fallback. An explicit attachment or a
 * verified draft binding can take recovery priority in this tab. */
type StoredAttach = {
  id?: string;
  rank: number;
  active?: string;
  revision?: string;
  draft?: { key: string; scenarioSessionId: string };
};
type AttachmentTarget = { role: "active" | "fallback"; id: string; revision?: string };

/**
 * An ISO timestamp as a rank in microseconds; anything unparseable ranks lowest. The backend stamps
 * `expires_at` with Python's microsecond-precision clock, so two handoffs can differ only below a
 * millisecond, and `Date.parse` drops everything past milliseconds: the digits it drops (the fraction's 4th to
 * 6th) are added back. (ms * 1000 + 999 stays far below Number.MAX_SAFE_INTEGER for any current date.)
 */
function toRank(timestamp: string): number {
  const ms = Date.parse(timestamp);
  if (Number.isNaN(ms)) {
    return 0;
  }
  const fraction = /\.(\d+)/.exec(timestamp)?.[1] ?? "";
  const microsPastMillisecond = Number(fraction.padEnd(6, "0").slice(3, 6));
  return ms * 1000 + microsPastMillisecond;
}

function readEntry(productId: string): StoredAttach | null | undefined {
  const raw = readTabValue(storageKey(productId));
  if (raw === undefined || raw === null) return raw;
  return parseEntry(productId, raw) ?? null;
}

function parseEntry(productId: string, raw: string): StoredAttach | undefined {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) {
      return undefined;
    }
    const { id, rank, active, revision, draft } = parsed as { id?: unknown; rank?: unknown; active?: unknown; revision?: unknown; draft?: unknown };
    let ownRun: StoredAttach["draft"];
    if (typeof draft === "object" && draft !== null) {
      const value = draft as { key?: unknown; scenarioSessionId?: unknown };
      if (typeof value.key === "string" && value.key.startsWith(`anytoolai.product_draft.${productId}.`) &&
        typeof value.scenarioSessionId === "string" && value.scenarioSessionId.length > 0) {
        ownRun = { key: value.key, scenarioSessionId: value.scenarioSessionId };
      }
    }
    if (typeof id !== "string" && typeof active !== "string" && ownRun === undefined) return undefined;
    return {
      id: typeof id === "string" ? id : undefined,
      rank: typeof rank === "number" ? rank : 0,
      active: typeof active === "string" ? active : undefined,
      revision: typeof revision === "string" ? revision : undefined,
      draft: ownRun,
    };
  } catch {
    return undefined;
  }
}

function writeEntry(productId: string, entry: StoredAttach): boolean | undefined {
  const key = storageKey(productId);
  const serialized = entry.id === undefined && entry.active === undefined && entry.draft === undefined
    ? null : JSON.stringify(entry);
  return writeTabValue(key, serialized);
}

function targetOf(entry?: StoredAttach | null, id = entry?.active ?? entry?.id): AttachmentTarget | undefined {
  if (id === undefined) return undefined;
  if (entry?.active === id) return { role: "active", id, revision: entry.revision };
  if (entry?.id === id) return { role: "fallback", id };
  return undefined;
}

/** Null is a confirmed absence of an attachment to restore. Undefined means the entry was unreadable. */
function selectionOf(entry: StoredAttach | null | undefined): AttachmentTarget | null | undefined {
  if (entry === undefined) return undefined;
  const target = targetOf(entry);
  if (!target) return null;
  if (entry?.draft) {
    const run = storedRunId(entry.draft.key);
    if (run === undefined) return undefined;
    if (run === entry.draft.scenarioSessionId) return null;
  }
  return target;
}

export function readAttachmentSelection(productId: string) {
  return selectionOf(readEntry(productId));
}

export function readAttachSessionId(productId: string): string | undefined {
  return readAttachmentSelection(productId)?.id;
}

/** Only explicit selection competes with a guest run. Background handoffs can update the fallback. */
export function readActiveAttachSession(productId: string): string | null | undefined {
  return activeOf(readEntry(productId));
}

function activeOf(entry: StoredAttach | null | undefined) {
  return entry === undefined ? undefined : entry?.revision ?? entry?.active ?? null;
}

function withoutAttachment(current: StoredAttach, id?: string): StoredAttach {
  const next = { ...current };
  if (current.active === id) {
    delete next.active;
    delete next.revision;
  }
  if (current.id === id) {
    delete next.id;
    next.rank = 0;
  }
  return next;
}

export function preferSavedOwnRun(
  productId: string, key: string, scenarioSessionId: string, activeChoice: string | null | undefined,
  replaced?: AttachmentTarget,
): boolean | undefined {
  const saved = storedRunId(key);
  const current = readEntry(productId);
  if (saved === undefined || current === undefined) return undefined;
  if (saved !== scenarioSessionId) return false;
  if (!current?.active && current?.draft?.key === key && current.draft.scenarioSessionId === scenarioSessionId) return true;
  // Reads may stay blocked through submission. Only the exact revision written by
  // this visit can stand in for the missing observation, even for the same ID.
  const active = activeOf(current);
  if (active !== activeChoice && active !== replaced?.revision) return false;
  const next = withoutAttachment(current ?? { rank: 0 }, current?.active ?? replaced?.id);
  next.draft = { key, scenarioSessionId };
  return writeEntry(productId, next) === true ? true : undefined;
}

/**
 * Remembers a session an accepted handoff queued for `productId` when its Accept settled AFTER the person left
 * the consent page, so the product restores it on its next visit. Ordering-aware: the rank is the handoff's own
 * `expiresAt` (it grows with the handoff's creation time), and the remembered newest session is replaced only
 * by a NEWER one, so an older Accept whose response arrives late cannot overwrite the newer accepted session
 * the person is already on. A session the person explicitly opened (`chooseAttachSession`) stays what a visit
 * restores either way; a newer one only becomes the fallback behind it.
 */
export function rememberAttachSession(productId: string, scenarioSessionId: string, timestamp: string): void {
  const rank = toRank(timestamp);
  const current = readEntry(productId);
  if (current !== undefined && (current?.id === undefined || rank > current.rank)) {
    writeEntry(productId, { ...current, id: scenarioSessionId, rank });
  }
}

/**
 * The person opens this accepted handoff's session now (the Accept they just clicked, or "Open result" on a
 * spent token): it is what the tab restores from here on, whatever its order, until it ends
 * (`useAttachSession`'s `onAttachEnd`). It also becomes the newest when it is newer than the remembered one;
 * either way a newer Accept that settles late only becomes the fallback behind it, never the restored one.
 */
export function chooseAttachSession(productId: string, scenarioSessionId: string, timestamp: string): boolean {
  const current = readEntry(productId);
  return current !== undefined && writeActive(productId, scenarioSessionId, toRank(timestamp), current) === true;
}

function writeActive(productId: string, scenarioSessionId: string, rank: number, current: StoredAttach | null, revision = generateIdempotencyKey()) {
  const newest = current?.id === undefined || rank > current.rank ? { id: scenarioSessionId, rank } : { id: current.id, rank: current.rank };
  return writeEntry(productId, { ...newest, active: scenarioSessionId, revision });
}

/** Remove only this reference. A later selection or background handoff survives. */
function forgetAttachment(productId: string, target: AttachmentTarget): void {
  const current = readEntry(productId);
  if (current === undefined) throw new Error("attachment_storage_unavailable");
  const actual = targetOf(current, target.id);
  if (!current || actual?.role !== target.role || actual.revision !== target.revision) return;
  if (writeEntry(productId, withoutAttachment(current, target.id)) !== true) throw new Error("attachment_storage_unavailable");
}

/** Keep the original guarded removal while the outcome still belongs to this visit. */
export function createSessionDismissals(productId: string, linkedId?: string) {
  const pending = new Set<() => void>();
  let prior = readEntry(productId);
  let unverifiedRevision: string | undefined;
  const initial = linkedId ? null : selectionOf(prior);
  let live = true;
  let onReturn: StoredAttach | null | undefined;

  // Unknown ownership can be established during this visit, never from a later
  // document's first readable record, even if it reopened the same session.
  function observe() {
    // A failed read-back leaves two possible outcomes. Keep the last known
    // selection until we can prove that this visit's write landed.
    if (unverifiedRevision) {
      const current = readEntry(productId);
      if (current === undefined) return undefined;
      if (current?.revision === unverifiedRevision) prior = current;
      unverifiedRevision = undefined;
    }
    if (prior === undefined && live) prior = readEntry(productId);
    return prior;
  }
  function dismiss(remove: () => void) {
    try {
      remove();
      pending.delete(remove);
    } catch {
      pending.add(remove);
    }
  }
  function removeAttachment(id?: string, entry?: StoredAttach | null) {
    dismiss(() => {
      if (entry === undefined) entry = observe();
      if (entry === undefined && (live || unverifiedRevision)) throw new Error("attachment_storage_unavailable");
      if (!entry || (id === undefined && !entry.active)) return;
      const target = targetOf(entry, id);
      if (!target) return;
      forgetAttachment(productId, target);
      if (prior === entry) prior = withoutAttachment(entry, target.id);
    });
  }
  function flush() {
    for (const remove of pending) dismiss(remove);
  }
  return {
    dismiss, flush,
    initialId: initial?.id,
    selection(refresh: boolean) {
      if (refresh) prior = readEntry(productId);
      else if (initial !== undefined) return initial;
      return selectionOf(observe());
    },
    leave() { live = false; },
    resume() { onReturn = readEntry(productId); },
    // Capture this at submission. A later pageshow must not rebase a request
    // already in flight. A readable absence also supersedes the return snapshot.
    prepareGuestStart() {
      const current = readEntry(productId);
      return activeOf(current === undefined ? onReturn : current);
    },
    // A cached page keeps its original authority over a displayed link. A new
    // own start can supersede the choice observed at return, never a later one.
    // Null means we still cannot establish that choice. Retry before posting.
    preparePaidStart(displayedId?: string) {
      if (live || (displayedId && displayedId === (linkedId ?? initial?.id))) return () => removeAttachment();
      const entry = onReturn === undefined ? readEntry(productId) : onReturn;
      if (entry === undefined) return null;
      return entry?.active ? () => removeAttachment(undefined, entry) : undefined;
    },
    confirmLink(id: string, rememberMode?: () => void) {
      const basis = observe();
      if (id !== linkedId || basis === undefined) return false;
      const current = readEntry(productId);
      if (current === undefined || activeOf(current) !== activeOf(basis)) return false;
      rememberMode?.();
      const revision = generateIdempotencyKey();
      const verified = writeActive(productId, id, 0, current, revision);
      if (verified === undefined) unverifiedRevision = revision;
      if (verified) prior = { active: id, revision, rank: 0 };
      return verified === true;
    },
    attachment(id: string) {
      if (!linkedId || linkedId === id) removeAttachment(id);
    },
    leaveChoice() {
      if (linkedId === undefined) removeAttachment();
      else if (prior?.active === linkedId) removeAttachment(linkedId);
    },
    replace(
      key: string, id: string, expected: string | null | undefined,
      isSelected: () => boolean | undefined, finish: () => void,
    ) {
      dismiss(() => {
        const entry = observe();
        if (unverifiedRevision) throw new Error("attachment_storage_unavailable");
        const replaced = linkedId ? targetOf(entry, linkedId) : initial ?? undefined;
        const choice = expected === undefined ? activeOf(entry) : expected;
        const selected = isSelected() && preferSavedOwnRun(productId, key, id, choice, replaced);
        if (selected === undefined) throw new Error("attachment_storage_unavailable");
        prior = null;
        // A newer choice also supersedes this page's URL. Never delete its attachment.
        finish();
      });
    },
  };
}

/** What a product page needs to show an already-queued session, threaded route -> shell -> product ->
 * `ProductRunPage`. The route's `useAttachSession` is the one owner of the state behind it. */
export type AttachProps = {
  dismissals?: ReturnType<typeof createSessionDismissals>;
  /** This visit explicitly selected a session, rather than restoring an older remembered handoff. */
  attachFromUrl?: boolean;
  /** Explicit scenario of a result deep link; the product selects its own matching mode. */
  attachScenarioId?: string;
  /**
   * The queued session to show (an accepted handoff's target); undefined for an ordinary visit. The page
   * polls it and renders its result with no start request and no quota charge (the accept already charged
   * it); there is no local input, so the form stays empty and no "previous details" notice shows. A definite
   * 404, a failed/expired session, or a result of another scenario or schema version ends in the run-failed
   * state (and ends the attach); an ambiguous failure keeps it locked and "Try again" polls the same session.
   */
  attachSessionId?: string;
  /** The server verified this session and its product scenario; persist before consuming its URL. */
  onAttachResolved?: (sessionId: string, rememberMode?: () => void) => void;
  /** The page started polling the session (it is now on its way to the screen). */
  onAttachBegin?: (sessionId?: string) => void;
  /** The person moved on: "New task", a persisted own start, a replacement result, a mode switch,
   * or terminal failure. Safe to call at any time; it only acts after the attach began. */
  onAttachEnd?: (sessionId?: string) => void;
  /** Explicitly discard an unavailable attachment before runtime boot; never starts or cancels a run. */
  onAttachDiscard?: (sessionId?: string) => void;
};

/**
 * The route-level owner of an attached session. The id comes from `?session=` once, is removed from the
 * address bar after verification and persistence, and is kept in this tab's `sessionStorage`
 * so a reload still shows the result the accept already charged for. Normal `onAttachEnd` acts
 * only once `onAttachBegin` said the page really started showing it, and only if the
 * stored id is still the one it attached: a failed boot, or
 * the person typing in another mode, forgets nothing, so a reload still retries the paid-for session.
 * Explicit discard of an unavailable attachment also works before boot, without losing other sessions.
 */
export function useAttachSession(productId: string, fromUrl: string | undefined): AttachProps {
  const [dismissals] = useState(() => createSessionDismissals(productId, fromUrl || undefined));
  const [attachSessionId, setAttachSessionId] = useState(() => fromUrl || dismissals.initialId);
  const [attachFromUrl] = useState(() => Boolean(fromUrl));
  // The id this route attached, once the page started showing it. `onAttachEnd` forgets only that one: a late
  // Accept may have stored another session for the product meanwhile (`rememberAttachSession`).
  const begunIdRef = useRef<string | undefined>(undefined);
  const consumeUrl = useCallback((sessionId: string) => {
    const url = new URL(window.location.href);
    if (url.searchParams.get(ATTACH_SESSION_PARAM) !== sessionId) return;
    url.searchParams.delete(ATTACH_SESSION_PARAM);
    url.searchParams.delete("scenario");
    // `null` state: Next then copies its own history internals into it and syncs `useSearchParams`;
    // passing `history.state` (which carries Next's `__NA` marker) would make it skip that sync.
    window.history.replaceState(null, "", url);
  }, []);
  const onAttachResolved = useCallback((sessionId: string, rememberMode?: () => void) => {
    // Keep the URL as the reload handle when storage refuses the confirmed choice.
    if (dismissals.confirmLink(sessionId, rememberMode)) consumeUrl(sessionId);
  }, [dismissals, consumeUrl]);
  const onAttachBegin = useCallback((sessionId = attachSessionId) => {
    begunIdRef.current = sessionId;
  }, [attachSessionId]);
  const onAttachEnd = useCallback((sessionId?: string) => {
    const begunId = begunIdRef.current;
    const endedId = sessionId ?? begunId;
    if (endedId === undefined) return;
    if (begunId === endedId) {
      begunIdRef.current = undefined;
      dismissals.attachment(endedId);
    }
    consumeUrl(endedId);
  }, [dismissals, consumeUrl]);
  const onAttachDiscard = useCallback((sessionId = attachSessionId) => {
    if (sessionId === undefined) return;
    dismissals.attachment(sessionId);
    consumeUrl(sessionId);
    if (begunIdRef.current === sessionId) begunIdRef.current = undefined;
    setAttachSessionId((current) => current === sessionId ? undefined : current);
  }, [dismissals, attachSessionId, consumeUrl]);
  return { dismissals, attachSessionId, attachFromUrl, onAttachResolved, onAttachBegin, onAttachEnd, onAttachDiscard };
}
