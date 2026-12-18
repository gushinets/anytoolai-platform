# DEV-1040 Vite verification implementation plan

> For agentic workers, use superpowers:executing-plans and track each step below.

## Status

- State: active
- Owner: agent
- Created: 2026-12-18
- Last updated: 2026-12-18
- Review date: 2026-12-25
- Next action: attach results for the final commit to the draft PR.
- Blocker: none
- Linear: https://linear.app/paveldik/issue/DEV-1040

## Goal

Make the dependency and exposure checks repeatable. Keep results tied to the tested SHA
in the PR. No runtime, lockfile, scanner policy or ProposalAI changes are needed.

## Acceptance at 4f1c3a71

- [x] Confirm #324 (10bcab3c) raised the extension range from ^8.1.6 to ^8.1.7.
  The workspace resolves Vite 8.1.7 and Rolldown 1.1.8.
- [x] Check the Trivy and full-check jobs in the ticket's
  [merge run](https://github.com/gushinets/anytoolai-platform/actions/runs/50057164984)
  and [main run](https://github.com/gushinets/anytoolai-platform/actions/runs/50287058338).
  Both pairs succeeded. Historical dev server reachability remains unknown.
- [ ] Add the [verification procedure](../../references/vite-verification.md) and index entry.
- [ ] Follow the procedure on the committed branch. Record the frozen install,
  extension build, three Vitest suites, frontend and full checks, fresh Trivy gate
  and any limitations in the PR.
- [ ] Compare both independent reviews against the same head and merge base.
  After any fixes, repeat affected checks and review. Leave the draft unmerged.
