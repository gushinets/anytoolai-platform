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

function decodeRecovery(raw: string | null, productId: string): PaidStartRecovery | null {
  if (!raw) return null;
  const recovery = parsePaidStartRecovery(JSON.parse(raw));
  if (!recovery || recovery.productId !== productId) throw new Error("paid_recovery_invalid");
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

export function persistPaidStartRecovery(persistence: PaidStartPersistence, recovery: PaidStartRecovery, expectedPendingKey?: string): void {
  if (!persistence.isCurrent() || !samePortalOwner(persistence.owner, recovery.owner)) throw new Error("paid_identity_changed");
  const key = recoveryKey(recovery.productId);
  const previous = persistence.storage.getItem(key);
  const current = decodeRecovery(previous, recovery.productId);
  if (current && !samePortalOwner(current.owner, persistence.owner)) throw new Error("paid_identity_changed");
  const pendingKey = current?.kind === "pending" ? current.idempotencyKey : undefined;
  if ((expectedPendingKey !== undefined && pendingKey !== expectedPendingKey) ||
    (pendingKey !== undefined && pendingKey !== (recovery.kind === "pending" ? recovery.idempotencyKey : expectedPendingKey))) {
    throw new PaidStartRecoveryConflict("paid_recovery_pending");
  }
  if (current?.kind === "pending" && recovery.kind === "pending" &&
    (current.scenarioId !== recovery.scenarioId || current.request.frontendId !== recovery.request.frontendId ||
      current.request.sourceFrontendInstanceId !== recovery.request.sourceFrontendInstanceId ||
      JSON.stringify(current.request.input) !== JSON.stringify(recovery.request.input))) {
    throw new PaidStartRecoveryConflict("paid_recovery_pending");
  }
  const raw = JSON.stringify(recovery);
  try {
    persistence.storage.setItem(key, raw);
  } catch (error) {
    if (recovery.kind === "pending") {
      // A reported failure alone cannot prove that the pending request was never exposed.
      let unchanged = false;
      try { unchanged = persistence.storage.getItem(key) === previous; } catch { /* The write is unverified. */ }
      if (!unchanged) throw new PaidStartUnverified("paid_storage_unavailable");
    }
    throw error;
  }
  let stored: string | null;
  try {
    stored = persistence.storage.getItem(key);
  } catch {
    // An unverified pending request may already be replayable. Never send it here.
    if (recovery.kind === "pending") throw new PaidStartUnverified("paid_storage_unavailable");
    stored = persistence.storage.getItem(key);
  }
  if (stored !== raw && stored === previous) throw new Error("paid_storage_unavailable");
  if (stored !== raw || !persistence.isCurrent()) throw new PaidStartUnverified("paid_storage_unavailable");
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
