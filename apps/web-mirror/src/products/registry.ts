import type { ComponentType } from "react";
import type { PlatformApiClient } from "@anytoolai/ce-kit";
import type { ProductMessagesByLocale } from "../i18n";
import { TaskFinderProduct, taskFinderDefinition } from "./taskFinder/TaskFinderProduct";
import { TASK_FINDER_MESSAGES } from "./taskFinder/messages";
import { AcceptanceBuilderProduct, draftDefinition, checkDefinition } from "./acceptanceBuilder/AcceptanceBuilderProduct";
import { ACCEPTANCE_BUILDER_MESSAGES } from "./acceptanceBuilder/messages";
import { BriefDecoderProduct, briefDecoderDefinition } from "./briefDecoder/BriefDecoderProduct";
import { BRIEF_DECODER_MESSAGES } from "./briefDecoder/messages";
import { ClientUpdateWriterProduct, updateDefinition, replyDraftDefinition, prepaidRequestDefinition } from "./clientUpdateWriter/ClientUpdateWriterProduct";
import { CLIENT_UPDATE_WRITER_MESSAGES } from "./clientUpdateWriter/messages";
import { ProposalAIProduct, proposalAiDefinition } from "./proposalAi/ProposalAIProduct";
import { PROPOSAL_AI_MESSAGES } from "./proposalAi/messages";
import { SendReadyProduct, diagnoseDefinition, rewriteDefinition } from "./sendReady/SendReadyProduct";
import { SEND_READY_MESSAGES } from "./sendReady/messages";
import { enabledProductIds, isProductEnabled } from "./runtime/enabledProducts";
import type { AttachProps } from "./runtime/attachSession";
import type { ProductRunEvent } from "./runtime/productDefinition";

export type RegisteredProduct = {
  productId: string;
  scenarioIds: readonly string[];
  enabled: boolean;
  /** The shell renders each locale's title and supplies the language selector and locale state. */
  messages: ProductMessagesByLocale & Record<keyof ProductMessagesByLocale, { title: string }>;
  Component: ComponentType<{
    client: PlatformApiClient;
    onEvent?: (event: ProductRunEvent) => void;
    /** See `ProductRunPageProps.visitId`'s own docstring -- a fresh id per real landing on this
     * product, used to scope the shared runtime's once-per-visit event dedupe (code review
     * finding: a bare productId-keyed dedupe undercounted a genuine revisit to the same product). */
    visitId?: string;
  } & AttachProps>;
};

/** Static product registry for `/products/{productId}`. This is the composition layer
 * (`docs/architecture/frontend-boundaries.md`): the one place allowed to import both the shared
 * runtime and individual products. The shared runtime itself never imports a product. */
const enabledIds = enabledProductIds();

const PRODUCT_DEFINITIONS: readonly Omit<RegisteredProduct, "enabled">[] = [
  { productId: "proposal_ai", scenarioIds: [proposalAiDefinition.scenarioId], messages: PROPOSAL_AI_MESSAGES, Component: ProposalAIProduct },
  {
    productId: "client_update_writer",
    scenarioIds: [updateDefinition.scenarioId, replyDraftDefinition.scenarioId, prepaidRequestDefinition.scenarioId],
    messages: CLIENT_UPDATE_WRITER_MESSAGES,
    Component: ClientUpdateWriterProduct,
  },
  { productId: "brief_decoder", scenarioIds: [briefDecoderDefinition.scenarioId], messages: BRIEF_DECODER_MESSAGES, Component: BriefDecoderProduct },
  { productId: "acceptance_builder", scenarioIds: [draftDefinition.scenarioId, checkDefinition.scenarioId], messages: ACCEPTANCE_BUILDER_MESSAGES, Component: AcceptanceBuilderProduct },
  { productId: "send_ready", scenarioIds: [diagnoseDefinition.scenarioId, rewriteDefinition.scenarioId], messages: SEND_READY_MESSAGES, Component: SendReadyProduct },
  { productId: "task_finder", scenarioIds: [taskFinderDefinition.scenarioId], messages: TASK_FINDER_MESSAGES, Component: TaskFinderProduct },
];

for (const productId of enabledIds ?? []) {
  // kernel_demo is the backend-only product used by the credential-free production smoke.
  if (
    productId !== "kernel_demo" &&
    !PRODUCT_DEFINITIONS.some((product) => product.productId === productId)
  ) {
    throw new Error(`Web product is not registered: ${productId}`);
  }
}

const PRODUCTS: readonly RegisteredProduct[] = PRODUCT_DEFINITIONS.map((product) => ({
  ...product,
  // Live, like the handoff button's own check: one predicate (`isProductEnabled`), no import-time snapshot.
  get enabled() {
    return isProductEnabled(product.productId);
  },
}));

export function getRegisteredProduct(productId: string): RegisteredProduct | null {
  const product = PRODUCTS.find((candidate) => candidate.productId === productId);
  return product && product.enabled ? product : null;
}

/** Every registered product, enabled or not -- lets tests (translation completeness) cover a newly
 * registered product without naming it. */
export function listRegisteredProducts(): readonly RegisteredProduct[] {
  return PRODUCTS;
}
