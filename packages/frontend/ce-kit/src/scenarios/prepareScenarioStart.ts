import { requestAndParse } from "../api/client";
import type { PlatformApiClient, PlatformApiRequestOptions, PlatformApiResult } from "../api/client";
import { generateIdempotencyKey } from "./idempotencyKey";
import { parseScenarioStartResponse } from "./parseScenarioSessionSnapshot";
import type { ScenarioSessionSnapshot, ScenarioStartRequest } from "./types";
import {
  forgetPaidStart, PaidStartRecoveryConflict, PaidStartUnverified, persistPaidStartRecovery,
  type PaidStartPersistence, type PaidStartRecovery,
} from "./paidStartRecovery";
import { samePortalOwner } from "../identity/portalSession";

/** Independent of the client's own timeout; cancels this attempt only. */
export type PreparedScenarioStartExecuteOptions = Pick<
  PlatformApiRequestOptions,
  "signal" | "timeoutMs"
> & {
  /** Called synchronously after pending recovery is verified in storage, before this attempt sends. */
  onRecoveryPersisted?: () => void;
  /** The pending write may be visible to another document, even though this attempt cannot send. */
  onRecoveryUnverified?: () => void;
  /** Called when this response commits the pending-to-accepted transition. */
  onRecoveryAccepted?: () => void;
};

/**
 * An opaque, retryable handle for one logical scenario-start submission (ANY-150).
 *
 * `prepareScenarioStart()` generates one `Idempotency-Key` up front; every `execute()` call on
 * the same handle -- including explicit retries of an ambiguous failure -- reuses that key, so
 * the backend can collapse duplicate submits into the original session/job instead of consuming
 * quota twice. Calling code never sees or manages the key or its header directly. To submit a
 * genuinely new request, call `prepareScenarioStart()` again to get a new key.
 */
export type PreparedScenarioStart = {
  /** Forget only this operation after a definitive outcome; unresolved sends must retain recovery. */
  readonly forgetRecovery: () => void;
  /** Confirm the accepted recovery in storage. Throws if storage is unavailable. */
  readonly confirmRecovery: () => boolean;
  execute(
    client: PlatformApiClient,
    options?: PreparedScenarioStartExecuteOptions,
  ): Promise<PlatformApiResult<ScenarioSessionSnapshot>>;
};

export function prepareScenarioStart(request: ScenarioStartRequest, persistence?: PaidStartPersistence): PreparedScenarioStart {
  return prepareWithKey(request, undefined, persistence);
}

/** A product may supply one compatible legacy input; both variants retain the original key. */
export function restorePaidScenarioStart(
  recovery: PaidStartRecovery & { kind: "pending" }, persistence: PaidStartPersistence,
  compatibleInput?: Record<string, unknown>,
): PreparedScenarioStart {
  return prepareWithKey(recovery.request, recovery.idempotencyKey, persistence, compatibleInput);
}

function prepareWithKey(request: ScenarioStartRequest, restoredKey: string | undefined, persistence?: PaidStartPersistence, compatibleInput?: Record<string, unknown>): PreparedScenarioStart {
  const idempotencyKey = restoredKey ?? generateIdempotencyKey();
  let expectedPendingKey = restoredKey;
  const frozenRequest = structuredClone(request);
  const pendingRecovery = persistence && {
    version: 1, kind: "pending", owner: { ...persistence.owner }, productId: frozenRequest.productId,
    scenarioId: frozenRequest.scenarioId, idempotencyKey, request: frozenRequest,
  } as const;
  let acceptedSessionId: string | undefined;
  // Snapshotted once, here, rather than read from `request` inside `execute()`: a retry must
  // resend exactly the same payload as the original submission even if the caller mutates (or
  // reuses a form-bound) `request` object between two `execute()` calls on this handle --
  // Compatibility recovery is the sole exception: its explicit second variant is frozen too.
  const path = `/v1/products/${encodeURIComponent(request.productId)}/scenarios/${encodeURIComponent(request.scenarioId)}/start`;
  const body = {
    frontend_id: request.frontendId,
    input: structuredClone(request.input),
    guest_id: request.guestId ?? null,
    user_id: request.userId ?? null,
    source_frontend_instance_id: request.sourceFrontendInstanceId ?? null,
  };
  const compatibleBody = compatibleInput ? { ...body, input: structuredClone(compatibleInput) } : undefined;

  function confirm() {
    if (!persistence || !pendingRecovery || !acceptedSessionId) return false;
    try {
      const committed = persistPaidStartRecovery(persistence, { version: 1, kind: "accepted", owner: pendingRecovery.owner,
        productId: frozenRequest.productId, scenarioId: frozenRequest.scenarioId, scenarioSessionId: acceptedSessionId }, pendingRecovery);
      return committed ? "committed" : "confirmed";
    } catch (error) {
      if (error instanceof PaidStartRecoveryConflict) return false;
      throw error;
    }
  }

  return {
    confirmRecovery: () => Boolean(confirm()),
    forgetRecovery() {
      if (persistence && forgetPaidStart(persistence, {
        productId: frozenRequest.productId, scenarioId: frozenRequest.scenarioId, idempotencyKey, scenarioSessionId: acceptedSessionId,
      })) {
        expectedPendingKey = undefined;
      }
    },
    async execute(client, options) {
      if (client.portalIdentity && (!persistence || !samePortalOwner(client.portalIdentity.owner, persistence.owner))) {
        return { ok: false, error: { type: "local_error", code: "paid_storage_unavailable" } };
      }
      if (persistence && pendingRecovery) {
        if (!persistence.isCurrent()) return { ok: false, error: { type: "aborted" } };
        try {
          persistPaidStartRecovery(persistence, pendingRecovery, expectedPendingKey);
          expectedPendingKey = idempotencyKey;
        } catch (error) {
          if (error instanceof PaidStartUnverified) {
            expectedPendingKey = idempotencyKey;
            options?.onRecoveryUnverified?.();
          }
          return { ok: false, error: { type: "local_error", code: error instanceof PaidStartRecoveryConflict ? "paid_recovery_pending" : "paid_storage_unavailable" } };
        }
        options?.onRecoveryPersisted?.();
      }
      async function send(requestBody: typeof body): Promise<PlatformApiResult<ScenarioSessionSnapshot>> {
        if ((persistence && !persistence.isCurrent()) || options?.signal?.aborted) {
          return { ok: false, error: { type: "aborted" } };
        }
        return requestAndParse(client, {
          method: "POST", path, body: requestBody,
          headers: { "Idempotency-Key": idempotencyKey },
          signal: options?.signal, timeoutMs: options?.timeoutMs,
        }, parseScenarioStartResponse, "Scenario start response was invalid.");
      }
      let result = await send(body);
      if (compatibleBody && !result.ok && result.error.type === "backend_error" && (
        (result.error.status === 422 && result.error.code === "scenario_input_invalid") ||
        (result.error.status === 409 && result.error.code === "idempotency_key_conflict")
      )) {
        // Both variants retain one key: reservation uniqueness prevents a second execution.
        result = await send(compatibleBody);
        if (!result.ok && result.error.type === "backend_error" && result.error.status === 409 && result.error.code === "idempotency_key_conflict") {
          result = await send(body); // An in-flight legacy request may have won admission.
        }
      }
      if (persistence && !persistence.isCurrent()) return { ok: false, error: { type: "aborted" } };
      if (persistence && pendingRecovery && result.ok) {
        acceptedSessionId = result.value.scenarioSessionId;
        let committed: boolean;
        try {
          committed = confirm() === "committed";
        } catch {
          // Acceptance already happened. Retain the current descriptor if storage failed or
          // a newer operation owns it; this response still opens its accepted result.
          return result;
        }
        if (committed) options?.onRecoveryAccepted?.();
      }
      return result;
    },
  };
}
