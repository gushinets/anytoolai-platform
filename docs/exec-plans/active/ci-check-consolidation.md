# Consolidate pull request checks

## Status

- State: active
- Owner: agent
- Created: 2026-12-18
- Last updated: 2026-12-18
- Review date: 2026-12-18
- Next action: Verify the five required checks on the platform PR.
- Blocker: None

## Goal

Run each Linux baseline, documentation and frontend check once. Keep the
existing required status names, triggers, Windows baseline, Trivy dependency
gate, PostgreSQL coverage, Compose checks and product smoke scenarios.

## Changes and verification

1. Keep Linux doctor in full-check. Its quick-check already validates docs
   and generated files. Its frontend-check runs the complete pnpm suite
   with Chromium installed. Exercise those entry points in the runner tests.
2. Cancel superseded first attempts on the same PR within each workflow.
   Isolate retries, including nested Trivy scans, so they cannot displace
   checks on the latest commit. Preserve non-PR concurrency policies.
3. Test for duplicate Linux checks and ensure Trivy failures still fail full-check.
4. Check the workflow definitions and runner tests, validate documentation,
   then compare the required PR check names against the main ruleset.

No repository visibility, branch rules, runtime contracts or runner providers change.
