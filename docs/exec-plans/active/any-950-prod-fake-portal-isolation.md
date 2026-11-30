# Execution Plan: ANY-950 Exclude live Portal access from the prod-fake-up stand

## Status

- State: active
- Owner: agent
- Created: 2026-11-30
- Last updated: 2026-11-30
- Review date: 2026-12-14
- Next action: confirm the required CI checks on the checkout-path fix after push.
- Blocker: none

## Goal

`python scripts/agent/runner.py prod-fake-up` never gives its credential-free stack live Portal
access, whether the operator configured Portal in `infra/compose/.env.prod`, in the parent shell,
or in an implicitly loaded `infra/compose/.env`.

## Problem

- `prod_fake_up()` starts from `_resolved_env_file(PROD_ENV_FILE)`, which merges the operator's
  shell with `.env.prod`.
- Before this change it replaced only PostgreSQL, product selection, worker memory, web base path
  and `OPENAI_API_KEY`. Every `ANYTOOLAI_PORTAL_*` value reached Compose unchanged:
  - the inbound current and previous tokens and the usage-read flag for `platform-api`;
  - the outbound access token and Portal URL for `platform-api` and `platform-worker`;
  - the access-invalidation and exhaustion-delivery flags;
  - the authorize URL baked into the web image.
- Blanking is not a fix. A bare Compose key with an empty value reaches the container as `""`,
  and platform-api settings reject an empty service token at startup.
- With no `--env-file`, Compose also implicitly loaded `infra/compose/.env` and resolved those
  keys from it.

## Scope

### In scope

- `scripts/agent/runner.py`:
  - `prod_fake_up()` removes `ANYTOOLAI_PORTAL_SERVICE_TOKEN`,
    `ANYTOOLAI_PORTAL_SERVICE_TOKEN_PREVIOUS`, `ANYTOOLAI_PORTAL_ACCESS_SERVICE_TOKEN` and
    `ANYTOOLAI_PORTAL_BASE_URL`.
  - It forces the three Portal integration flags to `false` and clears
    `NEXT_PUBLIC_PORTAL_AUTHORIZE_URL`.
  - Every prod-fake Compose call passes `--env-file infra/compose/prod-fake.env`.
- `infra/compose/prod-fake.env`: a committed file containing only comments.
- Regression tests:
  - DB-free unit tests in `tests/test_runner.py`.
  - Compose-resolved tests in `tests/compose/test_prod_fake_portal_isolation.py`.
- `compose-smoke-prod` runs all of `tests/compose`.
- `infra/deployment/README.md` documents the isolation.

### Out of scope

- `prod-up`, the live overlay, the dev stack, Compose service definitions and application
  settings. Live production keeps receiving its Portal configuration.
- `ANYTOOLAI_PORTAL_CONSUMER_ID`, which is a non-secret identifier.

## Relevant docs

- `docs/integrations/payment-portal.md`
- `infra/deployment/README.md`

## Contracts touched

- API: none
- DB: none
- Config: prod-fake Compose environment only
- Events: none
- Frontend: the fake web image is built with an empty Portal authorize URL

## Implementation steps

- [x] Pin the empty `prod-fake.env` in `_prod_fake_compose_command`.
- [x] Remove the Portal secrets and URL and force the flags off in `prod_fake_up()`, after port
      overrides are read.
- [x] Unit tests: `.env.prod` values, present-but-empty values, and the pinned env file.
- [x] Compose-resolved tests, using `docker compose config` on the exact `up` command. Sources:
      `.env.prod`, parent environment, empty parent values, and an implicit Compose `.env`, with
      operator test ports 18750 and 13750.
- [x] CI and README updates.
- [x] Check for the complete synthetic token and URL values in the Compose model and runner
      environment so a checkout named `any950` works.

## Validation

- [x] New and extended tests fail against `origin/main`'s `runner.py` and pass with the fix.
- [x] `uv run --no-sync --no-build python -m pytest tests/compose`
- [x] `python scripts/agent/runner.py quick-check`
- [x] `python scripts/agent/runner.py validate-docs`
- [x] `python scripts/agent/runner.py generate-docs --check`
- [x] [Custom-port `compose-smoke-prod`](https://github.com/gushinets/anytoolai-platform/actions/runs/46416505248/job/141840449064) passed at `0fda7c3c`, including the `kernel_demo` smoke on operator ports 18750 and 13750.
- [x] [CI `full-check`](https://github.com/gushinets/anytoolai-platform/actions/runs/46416505248/job/141840849325) passed at `0fda7c3c`.
- [x] Review round 2 on Compose v5.3.1: all four cases failed before the fix and passed after it
      in a temporary checkout named `any950`. The full Compose suite passed all 12 tests.
- [x] Review round 2: all 25 focused `prod_fake` runner tests passed. Docs validation and
      generated docs verification passed.
- [ ] Review round 2 local `full-check` stopped at `quick-check` after 4,483 tests passed and 12
      skipped. The existing `test_activation_marker_is_readable_by_non_root_api_user` failed
      because this host requires interactive `sudo` authentication. The final standalone runner
      suite reproduced that failure, with 295 passed and 12 skipped.

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-11-30 | Remove secret keys instead of blanking them | An empty bare key reaches the container and fails settings validation. |
| 2026-11-30 | Use a committed, comments-only env file instead of `os.devnull` | It makes Compose skip `infra/compose/.env` on both Linux and Windows. |
| 2026-11-30 | Set the `compose-smoke-prod` test ports at job level (review round 1, P2) | Acceptance criterion 3 requires the real boot, readiness, `kernel_demo` smoke and teardown to share non-default operator ports, not only the rendered Compose config. |
| 2026-11-30 | In Compose output, treat an unset key as missing or `null` | `docker compose config` renders an unresolved bare key as `null`, and the container then gets no such variable. Any string, including `""`, would leak. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-11-30 | Implemented and verified locally | Push and run CI |
| 2026-11-30 | Review round 1: `compose-smoke-prod` now boots and smokes on ports 18750/13750 | Confirm the CI run is green |
| 2026-11-30 | Review round 2: checked full synthetic tokens and URLs in both tests and verified all four cases in a checkout named `any950` | Confirm CI at the new revision |

## Open questions

None.

## Follow-up debt

None.
