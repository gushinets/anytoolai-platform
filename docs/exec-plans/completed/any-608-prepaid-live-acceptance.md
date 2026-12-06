# Execution Plan: ANY-608 — Prepaid Request live acceptance

## Status

- State: completed
- Owner: agent
- Created: 2026-12-03
- Last updated: 2026-12-04
- Review date: 2026-12-09
- Next action: Owner/coordinator issue acceptance remains separate; parent verification recorded in ANY-589.
- Blocker: none for documented live acceptance

## Goal and scope

Verify [ANY-608](https://linear.app/paveldik/issue/ANY-608) through the real web form with the configured live provider. No product behavior changes are authorized by this acceptance run. Use the [frozen invoice input contract](any-607-prepaid-separate-invoice.md#frozen-acceptance-inputs) and original issue inputs. Evidence: [full per-attempt evidence](any-608-prepaid-live-acceptance.evidence.json).

## Implementation steps

- [x] Freeze 32 slots: 18 invoice positives, 6 controls, 6 remaining original repeats, S5 and S6-explicit.
- [x] Verify deployment/profile, actual worker prompt, provider policy and model.
- [x] Submit each slot through the existing browser collector; preserve per-attempt technical evidence.
- [x] Score each required semantic criterion independently against the full message.
- [x] Reconcile counts and sessions; validate documentation and report pending or failed criteria.

## Decisions and progress

- Use unchanged configured model, no override. S5 and S6-explicit each have one Russian run; the six original A01/RU and A02/EN repeats overlap with the invoice matrix.
- Source revision `439e643ed1b4ea763474f823e1c246658586b7cc`; source prompt SHA-256 `89a2414f9c1c7a57f9def5666ed21aa223bdf9541bd2411bb8fc5ce02674caf6`.
- Managed Python 3.12 doctor passed. No pre-existing running Docker containers found. Local dev-live startup initiated.
- Acceptance pending until verified outputs exist. No provider errors or missing results can count as passes.

- The repository `dev-live-up` command rebuilt the API and worker images and verified the canonical source fingerprint and both effective deployment profiles. The only modified tracked file at build time was AGENTS.md (unrelated user change). The local web host started with the verified API URL and Client Update Writer as its enabled product.
- Verified local profile fingerprint `e61a6ce6fe74b3b1f2a81d7b935d419638f4009bb2c59b87b77fd3a97e45dac4`, policy `sol_text_generation_v1`, router group `anytoolai.sol_text`, model `openai/gpt-6.1-sol`, reasoning effort `medium`. Actual worker prompt hash equals the source hash. Evidence records both running image IDs. These are local deployment facts, not production deployment evidence.
- Validated all 32 frozen slots with the product JSON Schema and checked unique slot IDs and rubric membership. The first collector command was rejected before execution by sandbox auto-review because the external submission and private browser trace include client names and payment details. No submission was made during that initial blocked attempt. The owner subsequently confirmed all inputs are synthetic and explicitly authorized all 32 OpenAI submissions and private traces. Collection resumed without modifying model settings.

- On 2026-12-03 the first live submission succeeded, followed by all remaining slots using the same browser collector and unmodified profile. Browser form submission timestamps span 16:31:15–16:36:03 UTC. Exactly 32 distinct starts, 32 distinct attempt IDs, 32 matching successful result sessions, and 32 trace SHA-256 values were verified. The recorded start POST body and browser Accept-Language match the frozen fields and requested locale for every slot. Each visible message matches the canonical result text including any call to action.
- The per-session ledger has 32 successful physical calls to OpenAI `gpt-6.1-sol`, router group `anytoolai.sol_text`, medium reasoning; no failed attempts, replacements or overrides. Total estimated provider cost from the ledger: USD 0.3271167. Re-checked both container image IDs, both profile fingerprints, actual worker prompt hash and router model/effort after the series; all unchanged.
- The executing agent independently read each complete rendered message in its output language, including the closing line, and documented 172 individual criteria decisions with supporting passages or explicit whole-message absence checks in the JSON. Automated technical checks did not substitute for semantic judgment. Raw browser traces and screenshots remain private in ignored local scratch storage; no raw request headers, cookies, API keys, or provider request payload metadata are included in the tracked evidence.

### Evidence timestamps

- `attempt_record_started_at_utc` timestamps initialization of the attempt record by the collection wrapper, not receipt of the result. The first attempt (A01-invoice-ru-1) imported an already captured browser result, so its record timestamp follows submission. For the other 31 attempts the wrapper initialized the record before launching the browser collector.
- `submitted_at` is recorded by the browser collector immediately before the submit click; `ui_latency_ms` is its elapsed time from that point to observation of the result or alert. The precise wall-clock time of result collection was not recorded.
- `semantic_assessment.reviewed_at_utc` records the time the semantic assessment was written, not the time the message was generated.

## Acceptance status

| Group | RU | EN | ES | Total |
| --- | ---: | ---: | ---: | ---: |
| A01 invoice | 3/3 | 3/3 | 3/3 | 9/9 |
| A02 invoice | 3/3 | 3/3 | 3/3 | 9/9 |
| A02 no delivery control | 1/1 | 1/1 | 1/1 | 3/3 |
| A02 separate unspecified control | 1/1 | 1/1 | 1/1 | 3/3 |
| A03 original | 3/3 | — | — | 3/3 |
| A05 original | 3/3 | — | — | 3/3 |
| S5 | 1/1 | — | — | 1/1 |
| S6-explicit | 1/1 | — | — | 1/1 |
| **Total distinct slots** | **16/16** | **8/8** | **8/8** | **32/32** |

Invoice/control rubric: **24/24**. Original rubric: **12/12** (includes
the three A01/RU and three A02/EN already in the invoice matrix).
Additional cases: **2/2**. All 32 slots and 172 scored criteria passed;
zero failed or pending slots.

### Key semantic evidence

- A01/RU: all three greet Elena, request 15,000 RUB before starting,
  preserve the 50% share and the balance after both final PDF and PPTX.
- A02/EN: all three greet Jordan and address him directly, preserve the
  net EUR 960 deposit by the supplied deadline, net EUR 1,440 after
  approval, both exclusions, and both start prerequisites. VAT wording
  is factual, not a copied editorial instruction or calculation.
- A01/A02 positives: all 18 preserve future delivery of payment details
  in a separate invoice without invented identifiers or prior dispatch.
  The six controls distinguish absent delivery information from
  unspecified separate delivery.
- A03: all three open with «Никита», ask to clarify the currency of
  500 without a payment demand, and leave website ownership unspecified.
  Two express the discussion via his agreement to an advance and
  clarification of site-support conditions; the third explicitly says
  «Мы предварительно обсуждаем с вами поддержку сайта».
- A05: all three use an unnamed greeting and preserve the contract
  total, exact share, exact deposit and balance, acceptance milestone,
  VAT-not-charged wording, copywriting exclusion, time-zone-qualified
  deadline and joint payment/photo timing condition.
- S5: «50% от согласованного бюджета 90 000 рублей, то есть 45 000 рублей»,
  four days, team-time reservation and balance after mockup delivery.
- S6-explicit: «Предлагаю согласовать предоплату до начала работы: 20 000
  рублей со сроком внесения до пятницы». The closing sentence asks to
  confirm the proposed terms, not to make an unagreed payment.

### Decision and remaining limits

**Acceptance PASS for the verified local live deployment.** No product
defect requiring a fix was reproduced. No changes to prompts, Python or
frontend runtime, workflows, or model settings are needed for this
iteration. The S6 question of explicitly authorized direct demands
remains a separate product decision; this series tests the current
confirmation-first rule. Non-blocking observations are recorded per run
(an imprecise Cedar Studio scope phrasing and two less explicit descriptions
of the site-support discussion); no extra prompt tuning is proposed. This is a
single live sample matrix, not proof of every future stochastic generation or
a public production deployment verification.

Documentation validation and final evidence reconciliation are the local
handoff gates. External issue status/attachment and GitHub push require
the owner's authorized handoff.

## Completion — 2026-12-04

The [parent verification](any-589-prepaid-request-acceptance.md) independently reconciled
the 32 successful sessions and all formal acceptance criteria. This execution plan is
archived as completed; the Linear issue remains Ready for Acceptance pending the owner.
