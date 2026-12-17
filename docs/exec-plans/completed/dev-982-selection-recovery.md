# DEV-982 – Recover a confirmed run and its selection

## Status

- State: completed
- Owner: agent
- Created: 2026-12-16
- Last updated: 2026-12-16
- Review date: 2026-12-16
- Next action: none
- Blocker: none

## Goal

After storage recovers, restore the accepted session, its submitted input and the latest
fields. A later selection, another owner's operation or a reset must survive stale work.

## Implementation steps

- [x] Replace the guest attachment in one guarded write and retry a missed mode selection.
- [x] Confirm paid acceptance locally against the original request or accepted session.
- [x] Exercise the four draft forms, link reselection, history, mode changes and paid retries.
- [x] Verify the production build, browser journeys, frontend tests and documentation.

## Recovery decisions

- A link or mode selection needs a revision because returning to the same ID can
  be an explicit new choice. Older records with just a scenario ID still load.
- A guest replacement retries the attachment write after the draft is saved.
  A newer result or mode ends the old URL's priority. The stored selection stays
  with the newer visit, including when it selected the same result again.
- A paid session can be accepted while the tab still holds the frozen request.
  Confirm the existing session or finish the pending transition locally. Leave
  another operation alone. Settle the operation before reconciling drafts on
  page exit because a hard navigation may never unmount the component.
- Storage recovery is bounded by the lifetime of the visit. If all writes keep
  failing through reload, the next document can only see the last saved record.

## Verification

The four forms are ProposalAI and the Update, Reply Draft and Prepaid Request
modes of Client Update Writer. Check field values, original input, start time,
selected mode, URL and the exact recovery requests. Include a later user choice
while the response is pending, a reset, terminal failure and an exit without a
further edit. Cover paid recovery with simulated responses and no real charges.

The repository frontend check passed, including 1,960 web tests and 453 CE-kit
tests. The production build used cached font assets. In Chrome, 78 recovery
checks and eight Back–regenerate–reload checks passed on the same production
build. The history cases require a persisted pageshow event. A fresh document
does not count as a restored page. The API and Portal were simulated.
