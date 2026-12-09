# Execution Plan: DEV-612 Brief Decoder clarification selection

## Status

- State: active
- Owner: agent
- Starting SHA: `b528197fa9e91c142ea7d57ebb26cd9c1ba5e07a`
- Created: 2026-12-07
- Last updated: 2026-12-08
- Review date: 2026-12-08
- Blocker: none for the agreed DEV-612 AC; broader quality findings have separate tickets.
- Next action: complete PR #318 review and merge;
  DEV-614 overall group acceptance remains pending.

## Goal and scope

Use the original client brief as the authority for question selection, including every
clause of a compound question. Skip known answers and honor settled exclusions, while
keeping genuine unresolved details and conflicts. Apply the cap only to remaining
candidate questions. Preserve category, severity-derived priority, index, ordering,
language, missing-task handling, and result projection. No runtime, schema, workflow,
model policy, or frontend changes.

Acceptance Builder already prohibits asking about clearly and consistently stated
conditions and requires conflict clarification. ProposalAI and Client Update Writer do
not use A05; no equivalent production change is needed.

## Implementation steps

- [x] Read registered prompt, workflow and existing product/API tests.
- [x] Establish original inputs and acceptance criteria from [DEV-614](https://linear.app/paveldik/issue/DEV-614).
- [x] Add a focused Python regression test and verify it fails with the old prompt.
- [x] Update the Brief Decoder prompt and verify the test passes.
- [x] Run configuration and full repository checks (three known local runner failures).
- [x] Run and review the complete 63-attempt Brief Decoder matrix on an isolated live stack.
- [x] Re-evaluate against the actual DEV-612 AC; all nine required original runs pass.
- [x] Retain Luna; separate expanded-matrix findings into follow-up issues.

## Acceptance cases

Use the exact original B01–B05 input in DEV-614 (B01R is another fresh session
with B01's exact input). Previous translations for B02, B04 and B05 are recorded
in [November evidence](any-615-live-acceptance.evidence.json); do not reuse old outputs
as proof of this change. Translate remaining cases faithfully into RU, EN and ES.

| Case | Reject questions about settled facts | Legitimate unresolved detail |
| --- | --- | --- |
| B01/B01R | Pages, supplied text/photos, fields, email routing | Destination address, Tilda access timing |
| B02 | Whether real account IDs may appear in documentation | Representative anonymized data, CPU |
| B03 | Inventing revenue or market size, asking to relax the exclusion | Investor meeting date, slide count, language |
| B04 | Settled facts unrelated to real conflicts | Which conflicting membership/payment requirements govern, approval timing |
| B05 | Rewriting after recording, music, settled usage exclusions | Payment procedure, contract number, pronunciation |
| Short | Made-up deadline or settled date | Missing launch date if an actionable issue |
| Long | Settled facts displacing a material risk | Communication, approval, revision decisions |

Short control (exact DEV-614 text): «Нужен сайт для моего бизнеса. Хочется красиво и современно, чтобы клиенты шли. Пишите, кто может сделать.»

Long control (reconstructed; original wording unavailable): “We need six articles about our clinic for the website. We will provide the approved outlines and photos. Each article must go through our medical director and marketing lead. Our previous project stalled when their feedback conflicted. We will explain communication and revision arrangements as we go. The budget awaits approval. Publish only after medical sign-off.”

## Validation

- System Python doctor failed (missing pytest/Pydantic); repository-managed Python
  3.12 doctor passed. No dependency changes needed.
- Live gate: 15 exact-original runs, 30 translated runs, 18 control runs; each
  case/language uses three fresh sessions. Follow the grouped acceptance procedure
  in [ANY-610](any-610-issue-evidence-validation.md). Record running build SHA and
  A05 prompt hash, actual model and reasoning, session/terminal status, A04 issues,
  A05 questions with rationale, priority and original index, and document parity.
  Every question and compound clause must request genuinely new information, without
  reopening a settled constraint or displacing more important unresolved decisions.
  Record technical failures separately, not as semantic passes, and distinguish
  upstream issue omission from question selection. Compare hard failures in all three
  languages across Luna, Sol and Terra before further tuning.

## Progress log

- 2026-12-07: Reviewed the scope and current product contracts; doctor passed in
  the managed environment. No running Docker containers were found.
- 2026-12-07: Regression test red on the original prompt, green after the change.
  All 1,079 Brief Decoder product tests passed. Registered template path unchanged.
  Edited prompt SHA-256: `1396dbd977f3d8bd633c40de19692c86a036b1078512269cb12aa71d5b083b4e`.
- 2026-12-07: Config, architecture, documentation and generated-doc drift checks
  passed. Initial full-check dependency bootstrap failed in the restricted network;
  retried with registry access.
- 2026-12-07: Credentialed live startup was denied because it would send QA
  inputs to the external model provider. No live requests were made. Behavioral
  acceptance remains pending explicit authorization; no prior output counts as a pass.

- 2026-12-07: All 36 API bundle tests passed, including empty issues, missing-task,
  A05 context and final document projection. All 904 question-schema/cross-validator
  tests passed, including index and ordering. Deterministic fake responses establish
  compatibility, not question quality.
- 2026-12-07: Canonical full-check stopped in quick-check: 4,573 passed, 3 failed,
  12 skipped, 782 deselected. The same three local runner failures documented under
  ANY-610 recurred: `test_prod_stack_running_reflects_compose_ps_output`,
  `test_prod_stack_running_propagates_timeout`, and
  `test_activation_marker_is_readable_by_non_root_api_user` (passwordless sudo
  unavailable). No unrelated code or local deployment configuration changed.
  Frontend and remaining product-suite phases of full-check did not execute.
  Sanitized context collected; run the canonical gate in clean CI.
- 2026-12-07: Implementation and targeted offline verification complete. Grouped
  live acceptance remains unexecuted; no commit, push, ticket status change or
  external comment performed.

## Live acceptance — 2026-12-07

The owner explicitly authorized the 63 input submissions to the configured provider.
All 63 were submitted through the actual local web form at `/products/brief_decoder`,
using fresh guest contexts and distinct scenario session IDs. No result substitution or
mock provider was used. The full [machine-readable evidence](dev-612-brief-decoder-questions.evidence.json)
contains each exact input, cohort, session/job/result ID, terminal state, A04 issues,
A05 questions with priority/index/rationale, browser copy of the displayed questions and
document, provider ledger, and individual reviewer decisions. The source SHA is the
starting SHA above with the edited prompt in the working tree. The effective profile
fingerprint is `6287b958a27507dfb5327e5c83ea0c31dfcefd2c5422e0dbf5688b4acc4b25d2`.
The worker's A05 hash matched the edited prompt before and after collection; every
successful provider call used OpenAI `gpt-6-luna`, reasoning `medium`.
No model configuration changed.

| Cohort | Attempts | Completed | Strict question failures | Other quality failures | Technical failures | A05-focused pass |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Exact originals (B01–B05) | 15 | 15 | 3 | 0 | 0 | 12 |
| Translations | 30 | 29 | 5 | 1 | 1 | 23 |
| Short/long controls | 18 | 18 | 0 | 2 | 0 | 16 |
| Total | 63 | 62 | 8 | 3 | 1 | 51 |

All 208 questions were individually checked against the exact original or translated
brief, including compound clauses. All 62 successful results retained valid source
indices and priority order, at most five questions, and exact A04/A05 ledger-to-result,
result-to-document, and browser-to-result question parity. All nine short controls
asked a genuinely missing launch/delivery date, with no invented date. All three exact
B01 runs (including B01R repeats) avoided the reported redundant fields/materials
questions. B02 never asked permission to use real IDs; B05 never reopened the excluded
script rewriting/music or correction-round constraint. B03 retained genuine open
decisions and respected the no-invention constraint.

**Strict failures (8/208 questions, 8/62 completed runs).**

- B01-en--1: asked whether the 25 October date was firm or preferred even though
  the input says “launch preferred by 25 October 2026”. Other B01 runs asking for
  an updated date were legitimate because the historic preferred date had elapsed.
- B04-en--1/2/3, B04-ru--1/3, B04-es--2/3: proposed confirming or reconsidering
  the stated USD 900 budget and/or the three requested platforms. Treat these as
  strict failure under DEV-612: the brief states the budget and platforms, while a
  possible feasibility concern is not by itself a demonstrated contradiction. Real
  account/privacy, payment, deadline and approval contradictions were clarified
  correctly. In three runs a budget question occupied a slot ahead of another
  unresolved issue.
- B02-ru--3: four semantically pertinent questions and rationales were rendered
  largely without spaces between words; this is a separate readability failure.

**Long control coverage.** This is the explicitly reconstructed input, not the
original QA long brief. A04 produced only 3–4 issues per run, so it did not exercise
a more-than-five candidate cap. All nine long runs asked about conflict resolution,
budget and schedule. Revision-round questions appeared in long-en--1,
long-ru--2, and long-en--3; only long-en--3 also explicitly asked the communication
channel. In long-en--2 and long-es--2, A04 explicitly detected the communication/
revision arrangements but A05 omitted revision arrangements despite unused slots.
Other omissions reflect A04 combining the topic into conflict resolution or not
detecting it separately. These controls therefore do not establish the desired
long-brief prioritization gate. B03-ru--3 independently proves correct selection
among six candidates, and B04 includes six-candidate counterexamples.

**Technical result.** 195 physical provider calls succeeded at transport level.
Four sessions used a second A04 semantic attempt and three used a second A05
attempt; their precise retry causes are not all evidenced. B01-es--3 failed after
two A04 attempts with `structured_output_validation_failed`; its debug artifact
reason is `issue_evidence_must_be_contiguous_source_excerpt`. This is 1/63 (1.59%)
of started runs, all in translated cohort (1/30); no original-case attempt failed
technically (0/15). It has no A05 output and is not a semantic pass. Estimated
provider cost was approximately USD 0.0793. Separately, several A04 descriptions
were in the wrong language or used unnatural separators, although A05 maintained
the requested language; those are upstream observations, not new DEV-612 fixes.

**Initial expanded-matrix judgment (superseded for DEV-612 scope):** not passed. The fix preserves structural behavior and
the originally observed known-answer scenarios largely succeed, but the general
strict contract remains violated. At this point the broader rubric did not support closing DEV-612 or DEV-614 without a scope decision. A05-focused pass counts are not whole-product or DEV-614 Acceptance
Builder acceptance. Next compare the hard inputs in RU/EN/ES on Luna, Sol and
Terra before retuning; Terra is not present in the current live router and no
additional provider submissions or provider-policy edits were made in this matrix.

The local web server and worktree-scoped live Compose stack were stopped after
collection; the database volume was preserved. No commit, push or Linear write
was performed.

## Matched Luna versus Sol comparison — 2026-12-07

Owner explicitly requested Luna and Sol only, on the problem cases in RU/EN/ES.
Reused the 36 exact matching Luna runs from the previous matrix: B01, B02, B04
and reconstructed long control, three fresh runs per case/language. Collected
36 new Sol runs through the same real web form. Both used reasoning
`medium`. Actual provider models were `gpt-6-luna` and `gpt-6.1-sol`;
the latter is the existing configured Sol version, not 6.2 Sol. Changed only
the isolated worker router's active alias, using the repository comparison
helper; all other captured source hashes including A01/A04/A05 prompts and
projection code matched. Every successful Sol provider call confirmed the
expected model and deployment effort. The original router was restored and
read back exactly before shutdown. No production files or model policy changed.

See [matched evidence and per-question review](dev-612-brief-decoder-model-comparison.evidence.json).
The reference Luna evidence remains unchanged. Comparison includes technical failures
in the denominator; the PASS label is the same A05-focused review used above.

| Metric | Luna medium | Sol medium |
| --- | ---: | ---: |
| Matching attempts | 36 | 36 |
| Completed | 35 | 36 |
| A05-focused pass | 24/36 (66.7%) | 30/36 (83.3%) |
| Known-answer/constraint-reconsideration failures | 8 | 6 |
| Other quality failures | 3 | 0 |
| Technical failures | 1 | 0 |
| Authored questions checked | 119 | 175 |
| Provider-call ledger cost estimate | USD 0.05059 | USD 0.72632 |
| Estimated cost per accepted run | USD 0.00211 | USD 0.02421 |
| Median summed provider latency per completed run | 17.2 s | 25.2 s |

| Case | Luna pass | Sol pass |
| --- | ---: | ---: |
| B01 | 7/9 | 9/9 |
| B02 | 8/9 | 9/9 |
| B04 | 2/9 | 3/9 |
| Long | 7/9 | 9/9 |

| Analysis language | Luna pass | Sol pass |
| --- | ---: | ---: |
| RU | 9/12 | 11/12 |
| EN | 7/12 | 10/12 |
| ES | 8/12 | 9/12 |

Sol improved coverage of genuinely missing facts in B01/B02, and retained
readable Russian. In B01, the separate-page versus single-page-section question
was scored as a missing structural decision, not a repeated request for the four
named destinations, since the input does not explicitly distinguish these.
Actual email address was still not detected in most B01 sessions. In all nine
long controls Sol asked about revision limits and conflict resolution; multiple
runs also asked who consolidates feedback or how approval is communicated,
and several had six detected candidates. Luna asked revision arrangements in
three of nine. Sol's more complete detection influenced question quality; the
experiment compares complete workflows, not an isolated A05 model swap.

B04 remained the main failure: 6/9 Sol runs proposed postponing required
features or prioritizing a subset of platforms for a new first release within
USD 900. Although they preserve the budget amount more consistently than Luna,
this still reopens a settled delivery constraint. The strict rubric treats
an unverified feasibility concern differently from a genuine logical conflict.
All nine Sol runs correctly clarified account/privacy and offline/Stripe
contradictions. No Sol technical or readability failure occurred. All 36
published Sol results matched action artifacts, original input, priority/index
ordering, and the document rendered by the real browser.

**Initial model recommendation (superseded by the agreed AC scope):** Sol medium is the better quality candidate for Brief Decoder
on this matched hard-case set (+16.7 percentage points accepted, better in all
three languages). However, the cost estimate is approximately 14.4 times total
and 11.5 times per accepted result; median provider time is about 47% higher.
Do not claim it fixes DEV-612 or silently replace the production model. If
quality is the pilot priority, recommend Sol, with the remaining B04 gap
explicitly open. A narrower follow-up should distinguish genuine conflicts from
speculative budget feasibility: retain the stated budget and platforms; ask
for reusable materials, concrete missing feature details or other new evidence
rather than proposing a partial release. No production policy or prompt was
changed during this comparison. Terra was outside the owner's requested matrix.

## Final acceptance decision — DEV-612 AC only

The owner requested a strict evaluation against the actual Linear acceptance
criteria, followed by commit/push with Luna retained. DEV-612 requires both
rules in the registered prompt (do not ask questions answered by context; do
not invite reconsidering explicit constraints), verified on the group live
acceptance. DEV-614 explicitly names B01, B02 and B05 for the known-answer
criterion. B01R is covered by independent exact B01 repeats. The larger
multilingual matrix and B04/long controls are supplementary findings, not a
replacement for the named AC. The historical expanded-matrix verdicts and raw
review files remain unchanged.

| Required case (original language, current Luna medium) | Result | Verification |
| --- | --- | --- |
| B01/B01R (RU) | 3/3 pass | No questions about named pages, supplied materials, fields or settled email routing. Revised historical launch date and Tilda access are legitimate unknowns. |
| B02 (EN) | 3/3 pass | No question reopens real-ID confidentiality; asks about missing anonymized samples, hardware or unspecified validation behavior. |
| B05 (RU) | 3/3 pass | No question reopens post-recording script rewriting, music or the correction-round exclusion; payment/contract and style details genuinely missing. |
| Registered prompt rules | pass | Regression red before fix, green after; worker hash equals edited prompt. |

**DEV-612 verdict: AC met (9/9 required original live runs).** The selected
backend profile remains `gpt-6-luna` / `medium`: the same required runs already
pass, and Sol is substantially more expensive despite improvement on hard cases.
No workflow, schema, frontend, provider policy or router change is part of the
fix. The 63-run evidence's `acceptance_passed: false` records the *expanded*
quality rubric, not this scoped acceptance decision. Complete DEV-614 group
acceptance, including other criteria and Acceptance Builder, is not claimed.
Three known local full-check runner failures remain environmental and unrelated.

Separate follow-up tickets, all Backlog in Freelancer Suite:

- [DEV-994](https://linear.app/paveldik/issue/DEV-994): budget risk must not
  reopen settled scope or stated constraints (B04).
- [DEV-995](https://linear.app/paveldik/issue/DEV-995): redundant question about
  explicit preferred deadline in the English B01 translation.
- [DEV-996](https://linear.app/paveldik/issue/DEV-996): coverage of communication,
  approval and revision arrangements in long briefs.
- [DEV-997](https://linear.app/paveldik/issue/DEV-997): A04 content-language regression.
- [DEV-998](https://linear.app/paveldik/issue/DEV-998): unreadable authored text
  with merged words or abnormal separators in A04/A05.
- [DEV-999](https://linear.app/paveldik/issue/DEV-999): A04 evidence-rejection
  exhaustion without weakening the validator.

The owner approved moving these observations out of DEV-612 rather than
continuing prompt iterations or changing the runtime model in this ticket.

## Review round 2 — acceptance scope (2026-12-08)

Verified the [QA review comment on PR #318](https://github.com/gushinets/anytoolai-platform/pull/318#issuecomment-7500633763)
against the actual DEV-612 and DEV-614 AC, the pinned evidence at
`0a64af82d6be0186901363ac3d5d4d80e15e69e3`, and the previously agreed scope.

Both requested QA checks are valid follow-up work, already specified by
[DEV-996](https://linear.app/paveldik/issue/DEV-996): repeat the original long brief
(or label a reconstructed control), compare A04 detection with A05 question
coverage, and test more than five candidates to assess prioritization.
The existing Luna long controls had only 3–4 A04 issues per run;
`long-en--2` and `long-es--2` omitted revision questions despite two free
slots. The five-question cap on that long input was not exercised. Neither
observation is erased or presented as a pass.

**Decision:** retain the scoped DEV-612 acceptance verdict (9/9 exact original
B01/B02/B05 runs passed; all nine short controls retained the timeline question).
All five required CI checks passed on the reviewed head. The long-brief coverage
and cap checks are assigned to DEV-996, not new blocking AC for this PR; attach
their eventual results there. DEV-614 overall acceptance remains open. No new
live runs, prompt changes, or model-policy changes are required for this
documentation decision.
