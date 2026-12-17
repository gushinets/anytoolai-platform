import { isRecord } from "../api/parsing";
import { parsePortalOwner, samePortalOwner, type PortalOwner, type TabStorage } from "../identity/portalSession";
import type { ScenarioStartRequest } from "./types";

type RecoveryBase = { version: 1; owner: PortalOwner; productId: string; scenarioId: string };
export type PaidStartRecovery = RecoveryBase & (
  | { kind: "pending"; idempotencyKey: string; request: ScenarioStartRequest }
  | { kind: "accepted"; scenarioSessionId: string }
);
export type PaidStartPersistence = { storage: TabStorage; owner: PortalOwner; isCurrent: () => boolean };
const recoveryKey = (productId: string) => `anytoolai.paid_start.v1.${productId}`;
const identifier = (value: unknown): value is string => typeof value === "string" && /^[A-Za-z0-9_.-]{1,128}$/.test(value);

export function parsePaidStartRecovery(value: unknown): PaidStartRecovery | null {
  if (!isRecord(value) || value.version !== 1 || !identifier(value.productId) || !identifier(value.scenarioId)) return null;
  const owner = parsePortalOwner(value.owner);
  if (!owner) return null;
  const base: RecoveryBase = { version: 1, owner, productId: value.productId, scenarioId: value.scenarioId };
  if (value.kind === "accepted" && identifier(value.scenarioSessionId)) return { ...base, kind: "accepted", scenarioSessionId: value.scenarioSessionId };
  if (value.kind !== "pending" || !identifier(value.idempotencyKey) || !isRecord(value.request)) return null;
  const request = value.request;
  if (request.productId !== base.productId || request.scenarioId !== base.scenarioId || !identifier(request.frontendId) ||
    !Object.hasOwn(request, "input") || request.guestId !== undefined || request.userId !== undefined ||
    (request.sourceFrontendInstanceId !== undefined && !identifier(request.sourceFrontendInstanceId))) return null;
  return { ...base, kind: "pending", idempotencyKey: value.idempotencyKey, request: {
    productId: base.productId, scenarioId: base.scenarioId, frontendId: request.frontendId, input: request.input,
    ...(request.sourceFrontendInstanceId === undefined ? {} : { sourceFrontendInstanceId: request.sourceFrontendInstanceId }),
  } };
}

function decodeRecovery(raw: string | null, productId?: string): PaidStartRecovery | null {
  if (!raw) return null;
  const recovery = parsePaidStartRecovery(JSON.parse(raw));
  if (!recovery || (productId !== undefined && recovery.productId !== productId)) throw new Error("paid_recovery_invalid");
  return recovery;
}

export function readPaidStartRecovery(persistence: PaidStartPersistence, productId: string): PaidStartRecovery | null {
  const recovery = decodeRecovery(persistence.storage.getItem(recoveryKey(productId)), productId);
  if (recovery && !samePortalOwner(recovery.owner, persistence.owner)) {
    if (persistence.isCurrent()) clearPaidStartRecovery(persistence.storage, productId);
    return null;
  }
  return recovery;
}

/** A delayed dismissal must never purge another owner's recovery or a replacement operation. */
export function forgetPaidStart(
  persistence: PaidStartPersistence,
  target: { productId: string; scenarioId: string; scenarioSessionId?: string; idempotencyKey?: string },
): boolean {
  if (!persistence.isCurrent()) return false;
  const key = recoveryKey(target.productId);
  const raw = persistence.storage.getItem(key);
  const saved = decodeRecovery(raw, target.productId);
  // An earlier removal can succeed while its verification read is unavailable.
  if (!saved) return true;
  if (!samePortalOwner(saved.owner, persistence.owner) || saved.scenarioId !== target.scenarioId) return false;
  if (saved.kind === "pending" ? saved.idempotencyKey !== target.idempotencyKey : saved.scenarioSessionId !== target.scenarioSessionId) return false;
  persistence.storage.removeItem(key);
  const remaining = persistence.storage.getItem(key);
  if (remaining === raw) throw new Error("paid_storage_unavailable");
  return remaining === null;
}

export class PaidStartRecoveryConflict extends Error {}
export class PaidStartUnverified extends Error {}

function samePendingRequest(a: ScenarioStartRequest, b: ScenarioStartRequest): boolean {
  return a.productId === b.productId && a.scenarioId === b.scenarioId && a.frontendId === b.frontendId &&
    a.sourceFrontendInstanceId === b.sourceFrontendInstanceId && JSON.stringify(a.input) === JSON.stringify(b.input);
}

type Pending = PaidStartRecovery & { kind: "pending" };

/** Returns false when this session was already confirmed. Prepared starts also verify the frozen request. */
export function persistPaidStartRecovery(
  persistence: PaidStartPersistence, recovery: PaidStartRecovery, expected?: string | Pending,
): boolean {
  const { storage, owner } = persistence;
  if (!persistence.isCurrent() || !samePortalOwner(owner, recovery.owner)) throw new PaidStartRecoveryConflict("paid_identity_changed");
  const key = recoveryKey(recovery.productId);
  const previous = storage.getItem(key);
  const current = decodeRecovery(previous);
  if (current && (current.productId !== recovery.productId || !samePortalOwner(current.owner, owner))) throw new PaidStartRecoveryConflict("paid_identity_changed");
  if (current?.kind === "accepted" && recovery.kind === "accepted" && current.scenarioId === recovery.scenarioId &&
      current.scenarioSessionId === recovery.scenarioSessionId) return false;
  const pending = typeof expected === "object" ? expected : recovery.kind === "pending" ? recovery : undefined;
  const expectedKey = typeof expected === "object" ? expected.idempotencyKey : expected;
  const pendingKey = current?.kind === "pending" ? current.idempotencyKey : undefined;
  if ((expectedKey !== undefined && expectedKey !== pendingKey) ||
      (pendingKey !== undefined && pendingKey !== (pending?.idempotencyKey ?? expectedKey)) ||
      (current?.kind === "pending" && pending && !samePendingRequest(current.request, pending.request))) {
    throw new PaidStartRecoveryConflict("paid_recovery_pending");
  }
  const raw = JSON.stringify(recovery);
  try {
    storage.setItem(key, raw);
  } catch (error) {
    if (recovery.kind === "pending") {
      // A reported failure alone cannot prove that the pending request was never exposed.
      let unchanged = false;
      try { unchanged = storage.getItem(key) === previous; } catch { /* The write is unverified. */ }
      if (!unchanged) throw new PaidStartUnverified("paid_storage_unavailable");
    }
    throw error;
  }
  let stored: string | null;
  try {
    stored = storage.getItem(key);
  } catch {
    // An unverified pending request may already be replayable. Never send it here.
    if (recovery.kind === "pending") throw new PaidStartUnverified("paid_storage_unavailable");
    stored = storage.getItem(key);
  }
  if (stored === previous && stored !== raw) throw new Error("paid_storage_unavailable");
  if (stored !== raw || !persistence.isCurrent()) throw new PaidStartUnverified("paid_storage_unavailable");
  return true;
}

/** Selecting a historical result must not replace an unresolved start's only replay handle. */
export function rememberPaidResult(persistence: PaidStartPersistence, recovery: PaidStartRecovery & { kind: "accepted" }): void {
  if (!persistence.isCurrent() || !samePortalOwner(persistence.owner, recovery.owner)) throw new Error("paid_identity_changed");
  if (readPaidStartRecovery(persistence, recovery.productId)?.kind === "pending") return;
  persistPaidStartRecovery(persistence, recovery);
}

export function clearPaidStartRecovery(tabStorage: TabStorage, productId: string): void {
  tabStorage.removeItem(recoveryKey(productId));
}
