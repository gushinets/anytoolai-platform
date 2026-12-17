import type { ComponentType, ReactNode } from "react";
import type { WebClientEventType } from "@anytoolai/ce-kit";
import type { FieldError } from "./fieldValidation";

/** Shared by every exhaustive `switch` over a discriminated union in this runtime (`Phase["kind"]`
 * in `ProductRunPage.tsx`, `ProductRunEvent["type"]` in `productRunEventTracking.ts`) --
 * `docs/agent/coding-conventions.md`'s "Exhaustiveness" rule: a `default: return assertNever(x)`
 * arm makes a new union member fail typecheck instead of silently falling through. */
export function assertNever(value: never): never {
  throw new Error(`Unhandled variant: ${JSON.stringify(value)}`);
}

/**
 * Funnel events the shared runtime emits (product viewed -> form started -> form submitted ->
 * scenario completed/result viewed -> copy activation). Never carries prompt text, result text,
 * or clipboard contents -- only ids/status, matching ANY-453's "keep ... user text out of event
 * payloads" requirement. Real dispatch is ANY-17's; this is the injectable callback contract.
 *
 * Events normally carry the `guestId` `ProductRunPage` itself already resolved (its own `guestId`
 * state, from the single boot-time `client.createGuestIdentity()` call), rather than leaving a
 * consumer to re-resolve it independently: two independent resolutions can diverge whenever
 * `createWindowLocalStorageAdapter()` is unavailable (e.g. some private-browsing modes) and each
 * caller falls back to its own, separate in-memory storage instance -- there is then no shared
 * cache for a second resolution to land on, so it mints a second, different guest id instead of
 * reusing the first. This is why `product_viewed` fires from inside the boot-resolution effect's
 * own callback (once `Promise.all([getRuntimeConfig, createGuestIdentity])` settles) rather than
 * from a separate mount-time effect: it can then carry the exact same resolved (or, on failure,
 * `undefined`) guest id as every other event, with no second identity resolution anywhere in this
 * module. Attached/resumed completions omit `guestId` so the backend derives the original owner
 * from `scenarioSessionId`. Otherwise, `undefined` means identity resolution failed at boot time;
 * that event -- like `product_viewed`/`form_started`/`form_submitted` whenever neither `guestId`
 * nor a `scenarioSessionId` is available -- may be dropped by the backend's identity-required
 * check, matching `trackClientEvent`'s own documented "client analytics may legitimately
 * undercount" contract.
 */
export type ProductRunEvent =
  | { type: "product_viewed"; guestId: string | undefined }
  | { type: "form_started"; guestId: string | undefined }
  | { type: "form_submitted"; guestId: string | undefined }
  // Emitted once per session, after the result has committed (not when it is fetched).
  // `resultViewed` is false only when the product's `emitsResultViewed` says this completed result
  // does not count as a "viewed" activation; the run itself still completed.
  | { type: "scenario_completed"; scenarioSessionId: string; guestId: string | undefined; resultViewed: boolean }
  // The product decides whether a verified action also represents a web event.
  | { type: "result_action_acknowledged"; scenarioSessionId: string; guestId: string | undefined;
      nextActionId: string; webEventType?: WebClientEventType }
  | { type: "copy_activated"; scenarioSessionId: string; guestId: string | undefined };

export type ProductFieldsProps<V> = {
  values: V;
  errors: Partial<Record<keyof V, FieldError>>;
  /** Disable inputs while the page is locked, identity is unavailable or a checkpoint is pending. */
  disabled: boolean;
  onChange: <K extends keyof V>(field: K, value: V[K]) => void;
};

/** A backend-owned handoff from this product's result to another product (`handoffs.yaml`). */
export type ProductHandoff = {
  handoffDefinitionId: string;
  /** The button is shown only while this product is enabled in this deployment. */
  targetProductId: string;
};

export type CheckpointOutcome = "acknowledged" | "retryable" | "unavailable" | "unverified" | "ignored";

export type ProductResultProps<R> = {
  result: R;
  /**
   * Writes `text` to the clipboard and, when the displayed artifact permits it, records the `copy_result`
   * next action -- write, then record, exactly once per call (ce-kit's
   * `copyResultAndRecordActivation`). Resolves `true` iff the clipboard write itself succeeded; a
   * failed activation-record never flips this back to `false` (the text is already copied).
   */
  onCopy: (text: string) => Promise<boolean>;
  /** The runtime's result actions ("New task", the handoff button). The renderer must place them next to its own copy action. */
  secondaryAction?: ReactNode;
  /** Current completed artifact's permitted non-copy acknowledgements; never gates copying displayed text. */
  checkpointActions?: {
    allowed: readonly string[];
    pending: boolean;
    draftChanged: boolean;
    acknowledge: (nextActionId: string, onAcknowledged: () => void) => Promise<CheckpointOutcome>;
  };
};

/**
 * What a product owns, and nothing more (ANY-453: "Product modules own only their definition,
 * fields, renderer, and meaning"). `V` is the product's form values; `R` its canonical result.
 * Fields are a product-owned React component, deliberately not a declarative field schema.
 *
 * Every product gets the same one-screen workspace from `ProductRunPage`: the form card beside a
 * result card, stacked below 860px. The product supplies an embedded `Result` (no `Card` of its
 * own) that renders `secondaryAction`, and a form whose first `textarea`/`input` is its first
 * field ("New task" focuses it).
 *
 * Completed result actions can be acknowledged against their backend checkpoint.
 * Mid-workflow waiting_for_user remains outside this runtime.
 */
export type ProductDefinition<V extends Record<string, unknown>, R> = {
  productId: string;
  /**
   * The product's own known scenario id (its `scenarios.yaml`, e.g. `proposal_ai.generate_v1`).
   * `ProductRunPage` resolves this by id out of runtime config's `scenarios` array, never by
   * position -- that array already carries more than one scenario for some products (e.g.
   * `kernel_demo`'s own runtime-config response lists six), so picking `scenarios[0]` would
   * silently run whichever scenario the backend happens to list first instead of the one this
   * product actually means to run.
   */
  scenarioId: string;
  /** The output contract this bundled renderer supports when current runtime config is
   * unavailable. It permits existing paid recovery, never a new scenario start. */
  outputSchema: { schemaRef: string; schemaVersion: number };
  /**
   * Where this definition's run copy lives in the product's own message namespace: the runtime
   * reads `<messageScope>.submit|running|runFailed|resultTitle|placeholder|regenerate` (the result
   * noun differs per product, and per mode for a multi-mode product), and the namespace-wide
   * `title`/`quotaRemaining({remaining, limit})` (plus `description` when `hasDescription` is set).
   * Workspace copy shared by every product (`workspace.inputTitle|previousDetails|backToInputs|
   * newTask`) lives in the host messages. Localized presentation comes from the i18n layer
   * (`apps/web-mirror/src/i18n`), never from the definition, so it holds behavior only.
   */
  messageScope: string;
  /** Whether `ProductRunPage` renders a product description under the title, resolved from the
   * product's own `description` message key. Optional -- most products have none. */
  hasDescription?: boolean;
  emptyValues: V;
  /** Client-side, for immediate feedback only -- the backend's schema stays authoritative. */
  validate: (values: V) => Partial<Record<keyof V, FieldError>>;
  /** False for a read-only form whose required inputs cannot be supplied. Does not gate
   * recovery of an existing operation or ordinary validation of editable fields. */
  canStartFromValues?: (values: V) => boolean;
  /** Form values -> the scenario-start `input` payload (the product's own input schema shape). */
  toInput: (values: V) => Record<string, unknown>;
  /** Frozen wire input -> submitted form values for recovery, independently of a newer draft.
   * Return null for unsupported input; never reconstruct submitted values from the current form. */
  parseInputValues?: (input: unknown) => V | null;
  /** One compatible wire variant for a recognized legacy pending request, preserving its meaning.
   * Recovery negotiates both variants under the original key; never migrate unknown contracts. */
  recoverLegacyInput?: (input: unknown) => Record<string, unknown> | null;
  /** Canonical per-field values for matching server rejections; must share toInput's normalization.
   * Form keys are preserved, while displayed and stored draft values remain raw. */
  normalizeValues?: (values: V) => V;
  /** Known workflow failure steps and the form values that determine their source language. */
  languageCorrection?: Readonly<Record<string, { field: Extract<keyof V, string>; dependsOn: readonly Extract<keyof V, string>[] }>>;
  /** Frontend-safe canonical output -> the product's result; null means unusable. */
  extractResult: (
    output: Record<string, unknown>,
    presentation?: Record<string, unknown>,
  ) => R | null;
  /** A parsed result may request corrected input instead of a result view or copy activation. */
  resultFieldErrors?: (result: R) => Partial<Record<keyof V, FieldError>>;
  /** The input echoed by a canonical result. Used as the rejected submission's baseline
   * after the runtime correlates the artifact with the active session. */
  submittedInputFromResult?: (result: R) => V | null;
  /** Compare the editable draft with the canonical result even when a link supplied no local input. */
  draftDiffersFromResult?: (values: V, result: R) => boolean;
  /**
   * Whether a completed run's result counts as "viewed" (`web.result_viewed`). Optional, default
   * true. A product whose viewed-activation is narrower than "a result rendered" (Brief Decoder: a
   * non-empty clarifying-question list) returns false; the run still completes and renders, the
   * `scenario_completed` event still fires with `resultViewed: false`, and only the client-events
   * tracker skips `web.result_viewed`. A throwing hook counts as false.
   */
  emitsResultViewed?: (result: R) => boolean;
  /**
   * Optional next step to another product. The runtime renders the button (label from
   * `<messageScope>.continueToTarget`) beside "New task"; a click creates the backend handoff and
   * opens its consent page in the same tab. The consent, target session and quota stay
   * backend-owned.
   */
  handoff?: ProductHandoff;
  /** Opt in to tab-local draft/run recovery; invalid stored values fall back to emptyValues. */
  draft?: { parseValues: (raw: unknown) => V | null };
  Fields: ComponentType<ProductFieldsProps<V>>;
  Result: ComponentType<ProductResultProps<R>>;
};
