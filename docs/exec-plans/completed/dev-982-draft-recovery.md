# DEV-982 – Keep retired runs out of saved drafts

## Status

- State: completed
- Owner: agent
- Created: 2026-12-14
- Last updated: 2026-12-14
- Review date: 2026-12-14
- Next action: none
- Blocker: none

## Goal

After New task or definitive retirement, the next successful value save must prevent
the retired result or error from returning on reload. Preserve valid accepted runs
with their original input and start time.

## Scope and contracts

ProposalAI and all three Client Update Writer modes share the browser draft runtime.
Keep the v1 envelope, separate paid request recovery, owner and scenario isolation,
handoff priority, UI and backend contracts unchanged. See
[frontend boundaries](../../architecture/frontend-boundaries.md).

## Implementation steps

- [x] Reproduce failed cleanup followed by a successful edit and fresh visit.
- [x] Share the visit's eligibility rule between guest resume and draft saves, including paid submit.
- [x] Verify valid recovery, replacement, attachment and owner isolation. Document storage limitations.

## Validation

- [x] Run focused storage, product, paid recovery and attachment tests.
- [x] Run frontend-check, validate-docs and git diff --check.
- [x] Verify healthy and transient-failure guest reloads in a production build.

### Guest browser evidence

Tested the DEV-982 changes on base `5b22593ec337c1315a529ce53f4d0bb095774016`
with `draftStorage.ts` at Git blob `2965f125` and `ProductRunPage.tsx` at `5e8523ee`.
Chrome 156.0.8078.73 ran against a production Next.js 15.5.28 build with Node 24.22.1,
pnpm 10.34.1, the local API and worker, PostgreSQL 18.4 and the deterministic provider.

| Guest form | Healthy cleanup | Failed removal | Failed removal with a mode round trip and a sibling draft |
|---|---|---|---|
| ProposalAI | Pass | Pass | Single mode |
| Update | Pass | Pass | Pass |
| Reply Draft | Pass | Pass | Pass |
| Prepaid Request | Pass | Pass | Pass |

Each case used a fresh guest context. The injected failure affected only the active
draft's removal during New task. Its old run remained until the first edit. In all
11 cases the saved v1 record then held only editable values. A full same-tab reload
restored the selected mode, replacement text, empty untouched fields and default
controls. No old result, error or previous-details notice appeared. The network log
showed zero retired session or artifact reads and zero automatic starts. A deliberate
replacement produced distinct session and artifact IDs and resumed alone after another reload.

The short ProposalAI profile failed automatic language detection on the first attempt.
The local language validator also left both short Prepaid Request notes unresolved.
For generation only, the checks selected English for experience gaps and request language.
Both selectors returned to Auto on reset and stayed there through the clean reload.
A navigation timeout before the final Prepaid Request case was retried with a longer
page-load timeout. All three Prepaid Request cases passed on that run. Paid coverage
used component tests with deferred API responses.

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-14 | Select the validated stored run during the value write. | A separate cleanup may fail. The visit already knows which run is eligible. |

## Progress log

| Date | Progress | Next |
|---|---|---|
| 2026-12-14 | Confirmed four opt-ins and two value-save sites at 5b22593e. Repo doctor passed with Python 3.12.13. System Python lacks pytest and pydantic. | Reproduce the stale binding. |
| 2026-12-14 | Confirmed all four reset regressions with passing healthy controls. Reproduced stale bindings for five terminal outcomes, two resume failures, a rejected proposal, a matching attachment and both paid save paths. | Share the selector. |
| 2026-12-14 | Applied the selector to guest resume, edits and paid submit. Preserved original run input and time, and documented the limit when storage remains unavailable. | Verify browser reloads and the full frontend. |
| 2026-12-14 | All 450 focused tests and 11 production browser cases passed. The frontend check requires local Chromium access and the default API URL for its Next.js configuration test. | Run the complete check with those settings. |
| 2026-12-14 | Full frontend-check passed, including 349 Atom Lab browser tests, 1,478 web host tests, generated API type checks and production builds. Documentation and whitespace checks passed. | None. |
