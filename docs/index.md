# AnytoolAI Repository Knowledge Map

This directory is the system of record for agents. Keep it current. If a decision is not here, future Codex runs cannot reliably use it.

## Core orientation

- `../AGENTS.md` — short map for agents.
- `../ARCHITECTURE.md` — top-level system map.
- `product-specs/mvp-scope-source-of-truth.md` — controlling repository source for current MVP-A/MVP-B scope.
- `core-beliefs.md` — golden principles.
- `glossary.md` — common terms.

## Integrations

- [Payment Portal](integrations/payment-portal.md) — ownership, current/target contracts, peer evidence and change workflow.
- [Kernel Capability Manifest v1](contracts/kernel-capability-manifest/v1/README.md) — generated producer schema, canonical fixtures, byte checksums and independent semantic checks.
- [Common product backend API target](https://github.com/gushinets/payments-portal/blob/main/docs/contracts/product-backend-api/README.md) — Portal-owned Step 9 specification, bounded migration inventory and Step 12 working auth/access checkpoint.
- [ANY-766 paid integration target contracts](contracts/portal-kernel-paid/README.md) — reviewed
  retained historical snapshot V2/identity V1 and implemented V3/identity V2, invalidation,
  usage/exhaustion and cabinet schemas/fixtures;
  independent offline checks, implemented delegation/coherent paid admission and
  snapshot/invalidation transport, V1 usage/exhaustion and recoverable paid browser launch;
  Steps 16/17 supply focused paired local acceptance and build/install preparation;
  the full matrix, remote/live acceptance and sales gates remain deferred.

## Architecture

- `architecture/platform-boundaries.md`
- `architecture/package-layering.md`
- `architecture/action-runner.md`
- `architecture/action-model.md`
- `architecture/workflow-model.md`
- `architecture/job-lifecycle.md`
- `architecture/scenario-session-model.md`
- `architecture/event-taxonomy.md`
- `architecture/handoff-model.md`
- `architecture/config-model.md`
- `architecture/provider-gateway.md`
- `architecture/structured-output.md`
- `architecture/llm-runtime.md`
- `architecture/runtime-storage.md`
- `architecture/quota-model.md`
- `architecture/frontend-boundaries.md`

## Architecture decisions

- `adr/0001-monorepo.md`
- `adr/0002-config-first-registry.md`
- `adr/0003-short-agents-md.md`
- `adr/0004-generic-structured-llm-executor.md`
- `adr/0005-separate-product-chrome-extensions.md`
- `adr/0006-event-log-as-core.md`
- `adr/0007-llm-runtime-pydanticai-litellm-sdk.md`
- `adr/0008-web-first-multi-product-host.md`

## Product specs

- `product-specs/mvp-a-platform-kernel.md`
- `product-specs/mvp-a2-client-surfaces.md`
- `product-specs/mvp-b-freelancer-validation-bundle.md`
- `product-specs/mvp-scope-source-of-truth.md`
- `product-specs/kernel-demo.md`
- `product-specs/freelancer-suite-v0.md`
- `product-specs/atom-ready-product-inventory.md`
- `superpowers/specs/2026-09-03-web-first-product-framework-design.md`
- `superpowers/specs/2026-09-09-atom-lab-design.md` — internal atom experimentation, presets, and run history; agreed requirements, not implemented.
- `exec-plans/active/atom-lab-v1.md` — Atom Lab v1 implementation sequence, Linear tickets, dependencies, and acceptance checks.

## Agent operations

- `agent/harness-engineering-map.md`
- `agent/coding-conventions.md`
- `agent/codex-operating-model.md`
- `agent/prompting-guidelines.md`
- `agent/review-checklist.md`
- `agent/task-sizing.md`
- `agent/failure-recovery.md`
- `agent/repo-navigation.md`
- `agent/worktree-runtime.md`
- `agent/diagnostics.md`

## Deployment

- [Deployment configuration and commands](../infra/deployment/README.md)
- [VPS release runbook](../infra/deployment/vps-release-runbook.md)

## Executable plans

- `exec-plans/template.md`
- `exec-plans/active/`
- [ANY-766 active implementation plan](exec-plans/active/ANY-766-implementation-plan.md) — synchronized copy of the authoritative Portal plan; completed steps, local review corrections and remaining PR handoff; broader acceptance matrix deferred.
- `exec-plans/completed/`
- `exec-plans/completed/proposal-ai-vps-135-safe-cutover.md` — ProposalAI public URL, shared HAProxy access, and cutover gates that protect existing VPS services.

## Task handoffs

- `tasks/a11-job-lifecycle-and-worker-integration.md`
- `tasks/any-118-a11-postgresql-worker-claim-smoke.md`
- `tasks/a11-preclaim-cancellation-scenario-identity.md`
- `tasks/a11-scenario-identity-metadata-deduplication.md`
- `handoffs/a11-job-lifecycle-worker-review-remediation.md`
- [ANY-507 execution metering](handoffs/ANY-507-execution-metering.md) — implemented internal
  contract for ANY-766, readback fixtures and cutover/rollback procedure.

## Experiments

- [Freelancer Suite model selection before the pilot](experiments/freelancer-model-selection-2026-11-26.md) — Luna and Sol by product step, paired RU/EN results, cost per ready answer, and when to retest.
- [Kernel Demo prompt selection results](experiments/kernel-demo-prompt-results-2026-10-13.md) — adopted variants, multilingual comparison results, and limits of the evidence.

## Generated docs

- `generated/db-schema.md`
- `generated/openapi.md`
- `generated/openapi.json`
- `generated/capability-manifest-v1.schema.json`
- `generated/config-registry.md`
- `generated/action-registry.md`
- `generated/event-catalog.md`

## Maintenance

- [Verify Vite development tooling](references/vite-verification.md)
- `quality-score.md`
- `tech-debt-tracker.md`
