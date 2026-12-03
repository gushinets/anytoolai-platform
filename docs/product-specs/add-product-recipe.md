# Add-Product Recipe

How to add an MVP-B product without touching `platform-core`, `platform-actions`, or
`apps/platform-api` route code. This is the practical handoff criterion from `A22c` (`ANY-25`):
a real product ships through configs, prompts, and schemas. A dedicated Chrome Extension is
optional backlog, not required by the bundle contract (`ANY-32`) — `apps/web-mirror`'s shared web
mirror is the default client surface.

See `docs/architecture/platform-boundaries.md` for the allowed/forbidden vocabulary this recipe
must stay inside, and `tests/architecture/` for the tests that enforce it.

## Steps

1. **Bundle package.** Add a package under `packages/backend/product-platforms/<suite>/` that
   depends only on `anytoolai_platform_sdk`. Subclass `ProductBundle`
   (`packages/backend/platform-sdk/src/anytoolai_platform_sdk/bundle.py`) with a `bundle_id` and a
   `config_roots() -> list[Path]` that resolves each product directory relative to your bundle's
   own installed package via the inherited `self._package_dir()` helper — never a bare relative
   string, and never dependent on the caller's current working directory. See
   `packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/bundle.py`
   for the class shape (it imports nothing from `platform-core`, `platform-actions`, or
   `platform-api`); as of `ANY-230`/Send-Ready it returns six product roots
   (`ANY-227`/ProposalAI, `ANY-413`/Client Update Writer, `ANY-232`/Brief Decoder,
   `ANY-228`/Acceptance Builder, `ANY-231`/Task Finder and `ANY-230`/Send-Ready),
   and each further product issue adds its own entry to the list.
2. **Config roots.** Under the bundle's `products/<product_name>/` config root, add the
   product's `product.yaml`, `frontends.yaml`, `action_configs.yaml`, `workflows.yaml`,
   `scenarios.yaml`, `prompts.yaml`, `schemas.yaml`, and any product-scoped
   `quotas.yaml`/`handoffs.yaml`/`analytics.yaml` — the same YAML/Markdown-defines-behavior model
   platform-core already uses for its own atoms and workflows. `apps/platform-api/bootstrap.py`
   passes every composed bundle's `config_roots()` straight through to platform-core's
   product-neutral `ConfigLoader` (its `extra_product_roots` parameter), which validates your
   product against the same duplicate-id and cross-reference checks as `configs/kernel`'s own
   products — see `apps/platform-api/tests/test_bundle_composition.py` for the loader's
   required-evidence suite (happy path, missing-root, duplicate-id in both orderings, invalid
   cross-reference) against a minimal test-only fixture bundle.
   Every `product.yaml` must explicitly declare `commercial_admission_enabled` and
   `usage_metrics`. Start with `commercial_admission_enabled: false`; use `usage_metrics: []`
   when no technical metrics are declared. Each metric declares exactly
   a globally unique nonblank `metric_key`, a nonblank `unit`, and a boolean `enabled`; ownership
   comes from the containing product. Disabled keys still participate in duplicate detection.
   See [technical capability declarations](../architecture/config-model.md#technical-capability-declarations).
   Guest quotas and runtime deployment enablement do not approve commercial admission or
   charging vocabulary; deployment profiles preserve these separate declarations.
3. **Prompts.** Add prompt files under the bundle (e.g. `shared/prompts/`), referenced from action
   configs by `prompt_ref`. Prompts never live in `platform-core`, `platform-actions`, or in any
   extension.
4. **Schemas.** Add strict input/output JSON schemas for the product's structured LLM actions
   alongside the prompts. `platform-actions`' `StructuredLlmActionExecutor` validates against
   these; it does not know product schema content ahead of time.
5. **Provider policy.** Reuse an existing `provider_policy_ref` from
   `configs/kernel/provider_policies.yaml`, or add a new named policy there if the product needs
   different model/temperature/retry settings. Provider policy refs and LiteLLM-format model
   strings live only in `configs/kernel/provider_policies.yaml` and
   `configs/kernel/litellm_router.yaml` — never hardcoded in bundle or action code
   (`tests/architecture/test_litellm_model_strings_stay_in_provider_config.py`).
6. **Register the bundle.** Wire the new bundle into the production default bundle list used by
   every runtime composition boundary that needs your product's config: `apps/platform-api/bootstrap.py`'s
   `build_runtime`, `apps/platform-worker/composition.py`'s `build_worker`, and
   `scripts/agent/validate_configs.py`. These are the only modules allowed to import a
   product-platforms package (see `tests/architecture/test_freelancer_suite_import_boundary.py`);
   keep their default bundle lists identical, or the API and worker can disagree on which product
   configs exist. This does not add product-specific routes: every platform-api endpoint stays
   parameterized on `{product_id}` (`tests/architecture/test_no_product_specific_endpoints.py`).
   That test's forbidden-term list is a static backstop of known/candidate Freelancer product
   names, not a general proof and not tied to what is actually implemented. Add your new product's
   name to `FORBIDDEN_PRODUCT_PATH_TERMS` in that test file too, so a future accidental hardcode of
   *this* product's path also fails the gate.
7. **Deterministic fixtures.** Every structured LLM action needs a happy-path fixture and a
   weak-input fixture, both checked in and schema-valid, so tests are deterministic and don't call
   a real provider.
   - **Naming and location.** Add `<product>.<action_config_id>_v1.json` (happy path) and
     `<product>.<action_config_id>_v1.weak_input.json` (weak input) to the single shared
     `tests/fixtures/provider/fake_provider_outputs/` directory (see its `README.md` for the file
     shape) — not a product-local directory. `FakeProviderAdapter` resolves fixtures by
     `fixture_key`/`action_config_id` from this one hardcoded, kernel-level directory; every
     runtime composition boundary (including `build_worker()`'s bare default, what a real running
     `apps/platform-worker` uses) can only ever resolve fixtures from here. Making it resolve a
     product-local directory instead would require either a provider-adapter import from outside
     the provider boundary (blocked by
     `test_no_direct_provider_adapter_imports_outside_provider_boundary`) or a Platform Core
     change — both go against this recipe's own "what never changes" list.
   - **Reaching the weak-input fixture end to end.** The real runtime path (`ActionRunner` →
     provider gateway → `FakeProviderAdapter`) never sets `ResolvedProviderRequest.fixture_key`;
     it always falls back to `action_config_id`, so an unmodified run can only ever select the
     happy-path fixture for a given `action_config_id`. To prove the weak-input fixture is
     genuinely reachable (not just schema-valid in isolation), use the shared
     `tests/support/fake_provider_recording.RecordingProviderAdapter`
     (`RecordingProviderAdapter(FIXTURE_ROOT, variants={action_config_id: ".weak_input"})`): it
     redirects the chosen action configs to a fixture-key variant before delegating to the real
     adapter and records every resolved request. See
     `apps/platform-api/tests/test_brief_decoder_bundle.py` for the worked example. Only write a
     product-local `FakeProviderAdapter` subclass (like `_FixedFixtureProviderAdapter` in
     `apps/platform-api/tests/test_proposal_ai_bundle.py`) if the shared helper genuinely does not
     cover the scenario.
8. **Chrome Extension (optional).** The bundle contract does not require a dedicated CE
   (`ANY-32`); the shared web mirror (`apps/web-mirror`) is the default client surface for a new
   product's web pages and result renderers. If the product still needs a standalone CE, build it
   on shared `packages/frontend/ce-kit` (transport, storage, identity, quota, start, polling,
   result, handoff helpers) with no prompts, no provider/model selection, and no workflow logic —
   it only calls the platform API and renders results.
9. **Verify the boundary, not just the feature.** Run `python scripts/agent/runner.py
   validate-architecture` and `pytest tests/architecture` before calling the product done. A green
   architecture gate is part of the product's definition of done, not a one-time audit.

For a web product whose result is several parts rather than one text, or whose activation is not
"any rendered result", `apps/web-mirror/src/products/briefDecoder/` (ANY-248) is the worked example:
a typed composite `R`, a product-owned renderer with a pure `composeCopyText`, and
`emitsResultViewed` for a narrower `web.result_viewed`. Its `tests/e2e/brief-decoder-smoke` package
is the browser proof, including runtime-correlation assertions against `platform.jobs`,
`action_runs`, `provider_calls` and `event_log`. `tests/e2e/acceptance-builder-smoke` (ANY-244) adds
the cross-product proof: a real Brief Decoder run, consent, Accept, the same-tab redirect and the
queued target run, checked against `product_handoffs`, `scenario_sessions` and `event_log`.

Every web product gets the one-screen "inputs + result" layout from `ProductRunPage` with no
opt-in: give it an embedded `Result` that renders `secondaryAction`, the `<scope>.resultTitle|
placeholder|regenerate` messages, and a first field that is a `textarea` or `input`
(`docs/architecture/frontend-boundaries.md`).

## Live release contract

Actions using `default_fake_provider_v1` are eligible for the standard generated live profile:
the deployment generator replaces that policy with `default_text_generation_v1` for each enabled
product. It rejects a product whose actions do not use the standard fake policy; a future product
that needs different policies per action must add an explicit reviewed mapping instead of
weakening that strict transform.

Switching a product to a calendar quota period has a client-first rollout order, see
`docs/architecture/quota-model.md` (Periods and windows).

Keep the canonical quota count, period, and dimension in the product's `quotas.yaml` and
`product.yaml`. Deployment selects only canonical or unmetered through
`ANYTOOLAI_UNMETERED_PRODUCT_IDS`. A product without a canonical quota remains unmetered even
when canonical mode is selected. For release, add the product id to
`ANYTOOLAI_ENABLED_PRODUCT_IDS` so API admits it and the web image bakes the same allowlist into
its registry. The product needs no separate proxy or Compose configuration.

## What never changes

- `packages/backend/platform-core` and `packages/backend/platform-actions` source.
- Workflow runner, action runner, provider gateway, scenario/event/quota/handoff kernel modules.
- `apps/platform-api` route shapes (only bundle registration changes).

If a product needs a kernel change to ship, that is a kernel bug or a new generic atom — file it
against MVP-A, do not special-case the product into platform-core.

## Structured results without a document

Task Finder (`apps/web-mirror/src/products/taskFinder`) is the worked example for a structured
result with no generated document. Keep extraction, canonical criterion ordering, labels and
copy composition product-owned; reuse `ProductRunPage`, `TextAreaField` and `ResultView hideText`.
Provide all seven locale dictionaries and a home-directory card. The shared runtime owns retries,
quota, errors, clipboard activation and the New task reset.

New product browser suites reuse `tests/e2e/smoke-support` for database event checks and test
configuration, `_run_product_smoke` for the Python command, and the reusable
`.github/workflows/product-smoke.yml` workflow. Preserve product-specific correlation assertions
inside each suite. Declare its workspace dependency and regenerate the lockfile with pnpm.
`task-finder-smoke` covers the real happy path, fixture-substituted weak result, mobile layout,
validation, terminal errors and authoritative quota exhaustion. It is an optional CI check.
