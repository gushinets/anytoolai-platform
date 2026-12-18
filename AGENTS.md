# AGENTS.md

You are working in the AnytoolAI monorepo.

This repo is optimized for Codex and other coding agents. Treat the repository as the source of truth. If context is not in the repo, it does not exist for future agents.

## Start here

Read these first:

1. `ARCHITECTURE.md`
2. `docs/index.md`
3. `docs/product-specs/mvp-scope-source-of-truth.md`
4. `docs/core-beliefs.md`
5. `docs/architecture/platform-boundaries.md`
6. `docs/architecture/package-layering.md`
7. `docs/architecture/llm-runtime.md`
8. `docs/product-specs/mvp-a-platform-kernel.md`
9. `docs/product-specs/mvp-a2-client-surfaces.md`
10. `docs/agent/harness-engineering-map.md`

## Neighboring project

Read the [Payment Portal integration map](docs/integrations/payment-portal.md)
for identity, scope, product/metric identity, paid-access or cross-app journey
changes. It separates current implementation from target contracts and records
peer sources, verification limits and the cross-repository change workflow.

## Current MVP

MVP-A1: Atom Runtime Proof.
MVP-A2: Client Surfaces.
MVP-B: Freelancer Validation Bundle v0.

MVP-A is delivered in two milestones. MVP-A1 proves the platform execution kernel and all 11
generic atoms without depending on web or Chrome UI. MVP-A2 delivers shared client contracts, the
multi-product web host, handoff consent, paywall/onboarding, and kernel-demo client surfaces. MVP-B
validates the kernel with five web-first product bundles; product Chrome Extensions are optional.

The controlling source for current MVP-A/MVP-B scope is
`docs/product-specs/mvp-scope-source-of-truth.md`. Keep repo-local docs and scaffold aligned with
that file; earlier external concept documents are historical context.

## LLM runtime decision

MVP-A uses both PydanticAI and LiteLLM:

- PydanticAI is only for structured LLM action execution and validation retries inside `StructuredLlmActionExecutor`.
- LiteLLM is used as an in-process SDK behind Provider Gateway for provider/model access.
- LiteLLM Proxy is not part of MVP-A, but remains the scale path.
- Transport retries belong to AnytoolAI ProviderGateway around LiteLLM SDK calls.
- Validation retries belong to PydanticAI.
- LiteLLM SDK hidden retries stay disabled in MVP-A; each physical ProviderGateway attempt must create a provider-call ledger row.

Deep rules live in `docs/architecture/llm-runtime.md`.

## Non-negotiable architecture boundaries

- `packages/backend/platform-core` must not import `product-platforms`.
- `packages/backend/platform-actions` must not import `product-platforms`.
- `apps/platform-api`, `apps/platform-worker`, and `scripts/agent/validate_configs.py` are the only
  modules allowed to import a product-platforms package; they must compose the identical default
  bundle set (`ANY-32`) so every runtime and validation entry point sees the same product
  definitions.
- Extensions must not contain system prompts.
- Frontend must not choose provider/model.
- Provider calls must go through `packages/backend/platform-core/src/anytoolai_platform_core/providers/gateway.py` and provider adapters.
- `litellm` imports are allowed only in the Provider Gateway/provider adapter layer.
- `pydantic_ai` imports are allowed only in `platform-actions` structured LLM executor code.
- Direct `openai`, `anthropic`, `google.genai`, `@google/genai`, `cohere`, and `mistralai` imports outside approved provider boundaries are forbidden.
- Every scenario start must create `scenario_session_id`.
- Events must include required dimensions where applicable.
- Definitions live in YAML/Markdown; runtime state lives in PostgreSQL.
- Handoff is backend-owned and user-confirmed.
- `kernel_demo` is the only platform smoke product: backend/CLI proof belongs to MVP-A1 and its
  reference Chrome Extension belongs to MVP-A2.
- Platform Core owns frontend-safe result/artifact APIs and backend runtime state.
- Client Surfaces owns shared client contracts, the multi-product web host, and shared browser journeys.
- Freelancer product meaning belongs to MVP-B config, prompts, schemas, web definitions/pages,
  renderers, handoff maps, events, and optional CE wrappers.

## Before coding

For any non-trivial work:

1. Create or update an execution plan in `docs/exec-plans/active/`.
2. Run `python scripts/agent/runner.py doctor`.
3. Read the relevant architecture docs.
4. Keep changes small and reviewable.

Feature PRs own the tests and documentation for the behavior they introduce. Do not use placeholders,
silent skips, permanent expected failures, or ignored failures as evidence that unfinished MVP-A/MVP-B
behavior works.

`python scripts/agent/runner.py <command>` is the canonical Windows/Linux command interface.
`make <target>` recipes are optional thin aliases.

Python package management uses `uv`, not `pip`.

- Use `uv add <package>` for runtime dependencies.
- Use `uv add --dev <package>` for dev dependencies.
- Use `python scripts/agent/runner.py <command>` for repository checks.
- Do not hand-edit `uv.lock`.

Linux alias when Python 3 is exposed as `python3`: `python3 scripts/agent/runner.py <command>`

## Validation commands

Fast check:

```bash
python scripts/agent/runner.py quick-check
```

Baseline quick-check includes config validation, architecture validation, and a DB-free backend pytest subset.
It does not provision a test DB and does not include frontend checks.
The Python entrypoint self-manages `.quick-check-venv` instead of installing into a system interpreter.
It must re-exec into that environment even if the caller already has another virtualenv active.
It strips caller-provided `PYTHONPATH`, so no manual `PYTHONPATH` setup is required.
GitHub Actions runs this same command on Linux CI and Windows PowerShell, and the backend workflow is required on pull requests and pushes to `main`.

The required GitHub status checks for `main` are:

- `full-check`
- `postgresql-quota-concurrency`
- `atoms-proof`
- `baseline (windows-latest)`
- `compose-smoke-prod`

Linux `full-check` runs `doctor`, the baseline (including documentation validation and
generated-file checks) and frontend checks. Windows runs `doctor` and the baseline separately.
`compose-smoke-dev` complements the deeper `atoms-proof` check. `live-canary` remains an
optional credentialed scheduled check.

CI makes `full-check` fail when the reusable Trivy dependency scan fails. Its blocking threshold
is High/Critical, including dev dependencies; lower-severity and Dockerfile findings remain in
SARIF. Do not suppress findings to pass CI. Dependabot PRs need a real matching Linear issue and
the same title/body metadata as human PRs; do not bypass that check or invent an issue ID.

Full check:

```bash
python scripts/agent/runner.py full-check
```

Use full check or dedicated smoke commands for broader validation outside the baseline gate.
`full-check` runs the baseline, locked frontend checks (typecheck, unit tests, generated
OpenAPI-contract drift check, build), and implemented product-suite tests. Smoke checks become
required only after a feature issue supplies a real vertical slice.

`atoms-proof` and `live-canary` also self-manage `.quick-check-venv`: they launch their subprocess
with its python, not the caller's own interpreter, and fail fast with a setup instruction (run
`quick-check` once first) if that managed environment does not exist yet.

PostgreSQL production-semantics check:

```bash
python scripts/agent/runner.py postgresql-check
```

`postgresql-check` fails before collecting tests unless
`ANYTOOLAI_POSTGRES_TEST_DATABASE_URL` is set. This prevents fixture-level skips from creating a
false-green PostgreSQL gate.

Set `ANYTOOLAI_POSTGRES_TEST_DATABASE_URL` to a PostgreSQL maintenance database URL. This command
selects every `postgresql`-marked test across platform core/actions, platform API, and platform
worker roots. The required backend PostgreSQL CI job runs the same command.

Config validation:

```bash
python scripts/agent/runner.py validate-configs
```

Architecture validation:

```bash
python scripts/agent/runner.py validate-architecture
```

Documentation and generated-artifact validation:

```bash
python scripts/agent/runner.py validate-docs
python scripts/agent/runner.py generate-docs --check
```

Frontend checks:

```bash
python scripts/agent/runner.py frontend-check
```

## If stuck

Do not guess. Update the execution plan with the blocker, run
`python scripts/agent/runner.py collect-context` (optionally with `--failure-file`), and ask for
the missing contract or decision.

## Agent style

Prefer boring, explicit, searchable code. Avoid clever abstractions until a second product or workflow proves the need.

Coding conventions for new and changed code: `docs/agent/coding-conventions.md`.
