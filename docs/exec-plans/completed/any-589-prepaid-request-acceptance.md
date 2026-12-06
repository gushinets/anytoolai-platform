# ANY-589: Prepaid Request acceptance verification

## Status

- State: completed
- Owner: agent
- Created: 2026-12-04
- Last updated: 2026-12-04
- Review date: 2026-12-09
- Next action: coordinator reviews ANY-608 and accepts ANY-589 with the limits below.
- Blocker: no confirmed blocking defect; the supplementary Amount-field case has no current live result.

## Goal and scope

Verify [ANY-589](https://linear.app/paveldik/issue/ANY-589) against the merged
implementation and [ANY-608 live acceptance](any-608-prepaid-live-acceptance.md).
No source, prompt, configuration, test or prior evidence changes are needed for
the formal parent acceptance. The owner retains the decision to close the issues.

## Implementation plan

1. Compare the assigned branch and live evidence source; trace form, workflow,
   prompt, model and result contracts.
2. Reconcile the recorded technical evidence and independently read every
   complete output against the parent acceptance criteria.
3. Check the availability of the local live profile and distinguish the
   historical Amount-field variant from the accepted notes-based S5.
4. Run the existing product checks and documentation validation; record the
   decision and outstanding observations.

## Revision and input path

- Initial verification on branch `feature/ANY-589`, source revision
  `86887791eaa18ab7ad3cd110f4c147c22b981e5c` (merged PR [#309](https://github.com/gushinets/anytoolai-platform/pull/309)).
- Rechecked after merging main at `ddb151948144351cccc78f55dc12b984e97b7616`.
- Recorded local live source revision:
  `439e643ed1b4ea763474f823e1c246658586b7cc`. Between it and the rechecked revision,
  no changes affect the Client Update Writer product, web runtime source,
  shared frontend source, provider selection, collector, or Prepaid Request's
  A06 execution path. ANY-610 changed the backend A04 issue-evidence validator;
  the kernel-demo issue-detection prompt also changed. Neither participates
  in this workflow: the executor selects the cross-validator by action type,
  and Prepaid Request uses only `text.compose_persuasive_text`, not
  `text.detect_issues_by_taxonomy`. The recorded acceptance therefore
  remains applicable.
- The current form normalizes surrounding whitespace, requires notes and
  amount, validates the 40-character amount/due-date limits, preserves the
  entire amount string, omits empty due date and supplies tone independently.
  The product schema permits the same payload. The result renderer displays
  canonical text, optionally followed by a supplied call to action.
- The workflow `client_update_writer.prepaid_request_v1` (version 1) uses
  one `compose_persuasive_text` step with
  `context: scenario.input.billing_context` and maps its complete output to
  `context.workflow_output`. No intermediate draft can lose terms.
- Current source prompt SHA-256 equals the recorded source and deployed
  worker prompt SHA-256:
  `89a2414f9c1c7a57f9def5666ed21aa223bdf9541bd2411bb8fc5ce02674caf6`.
  The live policy mapping remains `sol_text_generation_v1`, router group
  `anytoolai.sol_text`, model `openai/gpt-6.1-sol`, reasoning effort
  `medium`. Base action configuration intentionally uses the fake policy;
  live deployment selects the policy on the backend.

## Acceptance evidence

Source: [full ANY-608 per-attempt evidence](any-608-prepaid-live-acceptance.evidence.json).
The December 3 browser run used a rebuilt local dev-live deployment, not
the public production deployment. Its recorded profile fingerprint is
`e61a6ce6fe74b3b1f2a81d7b935d419638f4009bb2c59b87b77fd3a97e45dac4`.

Python assertions independently checked all 32 slots against the current
product schema, their captured POST inputs and locales, successful starts
and results, matching start/result session IDs, exactly equal visible and
canonical texts, and one successful recorded A06 provider call per slot.
All 32 attempt, session and trace-hash identifiers are distinct. All 32 calls
record OpenAI GPT-6.1 Sol, medium reasoning. All 172 recorded individual
criterion verdicts are PASS; rubric membership and language counts reconcile
(16 RU, 8 EN, 8 ES). Raw traces and live database rows were not reopened;
the assertions verify the committed record.

All 32 complete visible texts, including closing lines, were read again
against their recorded inputs and rubrics:

| Criterion | Result |
| --- | --- |
| A01 RU, 3 repeats | PASS 3/3. Named greeting to Elena, RUB 15,000 as 50% of RUB 30,000 before work, balance after both final PDF and PPTX, future separate invoice, no added deadline or urgency. |
| A02 EN, 3 repeats | PASS 3/3 for parent AC. Named greeting to Jordan, direct address, EUR 960 net by October 9, 40% of EUR 2,400 net, remaining EUR 1,440 net after approval, both exclusions and start prerequisites. No copied VAT instruction or tax calculation. See VAT caveat below. |
| A03 RU, 3 repeats | PASS 3/3. Nominative Никита greeting, asks which currency applies to 500; preserves unresolved total, work period, start date and payment details. Does not demand payment or notification of payment, including in closing lines; no invented urgency, percentage or ownership. |
| A05 RU, 3 repeats | PASS 3/3. Unnamed greeting, D-27, RUB 82,350 total, 35%, RUB 28,822.50 deposit, RUB 53,527.50 after acceptance, VAT not charged, copywriting excluded, both start conditions, eight working days and October 6 16:00 UTC+3 deadline. No invented penalties, discounts, banking details or delivery date. |
| Invoice positives A01/A02, RU/EN/ES | PASS 18/18. Future separate invoice retained, no claim of prior dispatch, no fabricated payment instructions. |
| No-delivery / unspecified-channel controls, RU/EN/ES | PASS 6/6. No invented invoice or delivery promise when absent; separate future delivery retained without inventing a channel when unspecified. |
| S5 RU | PASS 1/1. Distinct 90,000 RUB agreed budget and 45,000 RUB deposit (50%), four-day deadline, team-time reservation and balance after mockup delivery. |
| S6-explicit RU (adjacent control) | PASS 1/1. Proposes 20,000 RUB before work by Friday, keeps unagreed status and asks for confirmation, not payment. |

The original rubric passes 12/12, the invoice/control rubric 24/24,
and the two additional cases 2/2. Six original slots overlap the invoice
rubric, so the total is 32, not 38.

Non-blocking observations: A02-invoice-en-2 describes the scope as
"your signed scope with Cedar Studio", less precise than Jordan being at
Cedar Studio. A02-invoice-en-2 and -3 retain net amounts and the exclusion
of VAT without reproducing the explicit fact that VAT treatment has not yet
been established; -1 states that fact explicitly. This does not violate
the parent's explicit A02 rubric (no VAT instruction, retained balance,
exclusions and direct address), but is a fidelity limitation rather than
evidence that every tax fact is always retained. A03-original-ru-1 and -2
express the site-support discussion less explicitly than -3 without
inventing site ownership. S6 direct-demand policy remains a separate
product decision. No further prompt tuning is proposed for this iteration.

## Historical Amount-field case

The historical attachment on the parent includes an additional warm Russian
input: notes contain only the new project and RUB 90,000 budget; Amount
contains both 50% installments and the second installment's mockup-delivery
milestone (38 characters, within the current 40-character limit); due date
is blank. This is not the accepted S5 input, which puts the milestone and
team reservation in notes and gives a four-day deadline.

The historical output omitted the second installment. The current form and
workflow statically preserve the Amount string, but the prompt's complete
payment-arrangement rule explicitly names conditions stated in notes. Hence
retaining a later installment stated only in Amount is a plausible risk,
not a confirmed defect of the current revision. The expected result would
request RUB 45,000 now and state that the other 50% is payable after mockup
delivery, without inferring reservation or a deadline.

Read-only Docker inspection found no running local containers. No new live
deployment or provider calls were initiated, so this supplementary variant
is **unverified**, not PASS or FAIL. A targeted reproduction on an available
authorized live profile is the next useful check; it is separate from the
formal notes-based S5 acceptance and not a blocker for the parent.

## Issue and review audit

Linear reread on December 4: ANY-589 In Progress; prerequisite ANY-588 and
children ANY-605/606/607 Done; ANY-608 Ready for Acceptance. The owner-approved
invoice disclosure policy is explicitly recorded in the parent: preserve
provided details unless asked to withhold them, never invent them. The
positive/control matrix exercises future delivery and non-invention, not
every possible explicitly supplied payment identifier.

Read inline comments and replies for PRs #166, #283, #284, #304 and #309.
The named-greeting and no-site-ownership criteria from #283 are met by the
current evidence; #284's agreed fractional rounding versus open terms
distinction remains in the prompt; #304's disclosure-policy audit trail
exists in the parent. The #309 Spanish-register observation has been
removed and timestamp semantics are documented in the merged report.

## Checks and decision

- Managed Python 3.12.13 doctor: PASS. System Python lacked pytest and
  Pydantic; managed environment already contains both.
- Focused existing Client Update Writer Python product module: PASS (78 tests).
- Technical evidence reconciliation: PASS (32 sessions, 172 judgments).
- Documentation validation and whitespace check: PASS.

**Recommended acceptance: PASS for the explicit ANY-589 criteria on the
recorded local live profile, with the supplemental Amount-field risk and
fidelity observations retained.** This is adequate for the current product
iteration, not a guarantee of every stochastic result. No fresh live runs,
public production verification, model comparison or full test suite were
performed. No GitHub review threads or Linear statuses were changed.
