# DEV-1101 — Fix DOM dependency vulnerabilities in Kernel CI

## Status

- State: completed
- Owner: agent
- Created: 2026-12-30
- Last updated: 2026-12-30
- [Linear issue](https://linear.app/paveldik/issue/DEV-1101)

## Scope

Remove the [three High findings](https://github.com/gushinets/anytoolai-platform/actions/runs/52448276947/job/162247793073)
already present on main. Preserve the [Trivy policy](../../../AGENTS.md),
[frontend boundaries](../../architecture/frontend-boundaries.md), API, storage,
events and Portal contracts.

## Decisions

- Upgrade jsdom to 27.4.0 in web-mirror and shared-ui. Both resolve parse5
  8.1.1, which fixes CVE-2026-133245.
- Keep WXT at 0.21.4 and resolve linkedom 0.18.15 within its declared range.
  This moves css-select to 7. The other path still requests htmlparser2 10,
  which requires domutils 3. Override only that edge to htmlparser2 11.
  Both paths now use domutils 4.1.2, fixing CVE-2026-145164 and CVE-2026-145165.
- With jsdom 27 the accessible name joined the privacy link and its hidden
  new-tab hint without a space. Add a space between the spans to preserve
  the names asserted by the existing English and Russian tests.

## Validation

- Trivy 0.72.0 with the 2026-12-30 database, development dependencies enabled
  and High/Critical severity reproduced three findings on the baseline pnpm
  lockfile. The updated source snapshot had zero across seven scanned files.
- Compared lockfiles and verified all 108 production dependency snapshots
  and resolutions stayed unchanged. Parsed the side panel with WXT's linkedom,
  matched its title, root and module script, and verified both domutils paths.
- The full `frontend-check` passed on Node 24 and pnpm 10.34.1. It covered
  frozen installation, lint, types, 2,626 web-mirror tests including both
  link names, 59 shared-ui tests, 455 ce-kit tests, 349 browser tests,
  generated API types and the Next.js and Chrome MV3 builds.
- Local configuration, architecture, documentation and generated files passed.
  The host prevents the existing activation-marker test from switching to
  `nobody` with sudo. Require the unmodified baseline, Trivy and full-check
  in GitHub Actions before merge.

## Follow-up

Remove the version-specific override when linkedom accepts htmlparser2 11 or
later and both paths still resolve domutils 4.1.0 or later.
