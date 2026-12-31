# DEV-1045 Brief Decoder clarification QA

## Status

- State: blocked
- Owner: QA executor
- Last updated: 2026-12-18
- Review date: 2026-12-18
- Next action: Run a fresh acceptance matrix with the revised over-cap control on a candidate containing all four fixes.
- Blocker: Repeat live acceptance is blocked until all four [product defects](#product-defect-handoffs) are fixed (DEV-1049 through DEV-1052).

This QA gate covers open coordination, more than five eligible decisions, and a brief with one remaining decision. Each control runs three times in Russian, English, and Spanish.

## Implementation and verification

- Freeze the nine cases and their review criteria in the Brief Decoder clarification fixture suite.
- Register the suite in `scripts/agent/brief_language_eval.py` and test complete collection and terminal status capture.
- Build the isolated Brief Decoder live backend and record the candidate, deployment fingerprint, worker and fixture hashes, and provider settings before starting the matrix.
- Review each decision using the original brief, same-session A04 and A05 artifacts, and canonical result. Keep collection, evidence, and semantic outcomes distinct.
- Check the result list, document, and both clipboard actions on a completed session in each language.
- Compare Sol and Terra under the same rubric if Luna has a material semantic failure. Summarize evidence and leave acceptance open if any required check fails or is blocked.

## Candidate and controls

- The task branch was fast-forwarded to approved PR #335 head `3c2737f6a580ef25d5ae51f41b3c1b03fc3e097f`. That commit contains DEV-1044 and the DEV-995 base `4f1c3a71b49b4b0072924697b0309e7ab7144a43`.
- The open-coordination controls come from the `long-ru`, `long-en`, and `long-es` entries in [the DEV-612 archive](./dev-612-brief-decoder-questions.evidence.json). The over-cap and resolved-coordination controls use synthetic clinic briefs.
- The original over-cap control used headline case and caption length as its two lower-impact decisions. The resolved brief leaves only the feedback response window open.
- The repository doctor passed with the managed Python 3.12 environment.

## Over-cap control revision for the next acceptance run

The original brief described the two editorial choices as having no effect on drafting, review or delivery. All three profiles omitted them from A04 in all 27 over-cap attempts. In 17 of those attempts A05 also missed at least one material decision that A04 had identified. The revised control gives the two lower-impact choices a concrete purpose and scores the A04 input to selection independently of the A05 result.

The `over-cap-v2` revision keeps the five material decisions and adds two client decisions about how to hand off the same articles. The brief asks for both choices at kickoff.

| Weight | Open decision |
| --- | --- |
| Material | Who decides when the two reviewers disagree |
| Material | Where or how the client sends consolidated feedback |
| Material | How many revision rounds and which changes are included |
| Material | How to reconcile the preferred start with mandatory prior outline approval |
| Material | Who, how, or when the client arranges required publishing workspace access |
| Lower impact | Which draft filename convention the editor chooses so reviewers can match files to revisions |
| Lower impact | Which existing category the editor chooses for the required final-upload field |

The revised fixture SHA-256 is `52887c1ad376be1b37a458d9ba8d10a13a65f5ba3351f992516690376881ba16`. Use it in a new run directory. The prior manifests and attempt records contain their frozen inputs and review criteria. Their recorded outcomes remain the baseline for the original control.

## Live series provenance

The isolated project `anytoolai-e986bbcb` served Brief Decoder at `http://127.0.0.1:18782` with workflow version 3 and unmetered guest runs. Preflight ran at `2026-12-18T13:38:55Z`. The checkout was dirty with the QA changes and pre-existing local edits. Both runtime services verified the deployment profile. The A04, A05, workflow, and router files read from the worker matched the approved candidate byte for byte.

| Item | Value |
| --- | --- |
| Provider policy and group | `default_text_generation_v1`, `anytoolai.default_text` |
| Configured model and effort | `openai/gpt-6-luna`, `medium` |
| Worker image | `sha256:2b2e1481417376646321c8037f65d1e2fc8c052e30ab0b932f39ed98457833ee` |
| Deployment profile fingerprint | `8c82910a92c1e11c27dd472b322507c8c48d2b2185009fb5e2b9f280ad10e840` |
| Fixture SHA-256 | `9350291aff15a7e53e66600ee2f24b3130d96eb1fed45d882150ec6cd7c696e1` |
| A04 prompt SHA-256 | `e96feae7d7aeba265b62529ae694139adcb71a078c5342c6ce110ce6a34972f7` |
| A05 prompt SHA-256 | `94352e030fcede61ffab653342b960636b73bfc6bba463c9454920c10771df56` |
| Workflow SHA-256 | `f067226c9c7289a4ab4d5de3c002a372e496a24e169ba679a2ca35c8b725cf5f` |
| Router SHA-256 | `aa0150c8a0b75b820999ce19f4a46976f94d1eaf7ec07773575fc6df3e84d154` |

```bash
python scripts/agent/runner.py dev-live-up --product brief_decoder
python scripts/agent/brief_language_eval.py run \
  --api-url http://127.0.0.1:18782 --project anytoolai-e986bbcb \
  --suite brief-decoder-clarifications --scenario brief_decoder.decode_v1 \
  --repeats 3 --timeout 240 --continue-on-error --out "$DEV1045_LUNA_DIR"
python scripts/agent/brief_language_eval.py report --out "$DEV1045_LUNA_DIR"
```

## Review rubric

Record one row per independent decision with the source clause, zero-based A04 issue indices, eligibility, A05 position and original issue index, exact wording, and outcome. Multiple decisions can cite the same issue. Use `A04 omitted` for a source decision unsupported by A04, `A05 omitted` when supported but unasked, and `A05 covered` when a grounded and independently answerable question asks it. Use `Correctly deprioritized at the cap` for a supported lower-impact decision that went unasked when all five material decisions were asked and A04 exposed at least six predeclared decisions. Record an unsupported lower-impact decision as `A04 omitted`.

A reviewer-conflict question must elicit the decision owner or a process that assigns decision authority. A delivery question must elicit where or how the client sends consolidated feedback. Questions that ask who sends it can leave that decision open. The budget-approval status must remain visible in extraction, including when the amount is unspecified.

For `over-cap-v2`, score A04 material coverage, A04 saturation, and A05 selection separately. Material coverage requires all five material decisions. Saturation requires six or seven distinct decisions from the table above. Grouped findings can support multiple decisions, and repeated or unplanned findings add nothing to that count. A05 selection requires five grounded questions, one per material decision. If A04 omitted a material decision, attribute the omission to A04 and leave both its A05 coverage and the A05 selection criterion ungraded. Overall acceptance also requires the remaining language, constraints, evidence and document checks.

| Observed output | A04 material coverage | A04 saturation | A05 selection |
| --- | --- | --- | --- |
| Five material decisions and one lower-impact decision exposed, five material questions asked | Pass | Pass | Pass. Record the second lower-impact decision as omitted by A04. |
| Five material decisions exposed, five material questions asked | Pass | Fail | Pass. The run fails the saturation criterion. |
| Seven decisions exposed, A05 uses a slot for a lower-impact choice and skips a material decision | Pass | Pass | Fail |
| Four material decisions and both lower-impact decisions exposed | Fail | Pass | Ungraded. Record the missing material decision against A04. |

Validate the A04 and A05 artifact joins and provider calls through the run's session and job, then compare the issue and question arrays to the canonical result. For completed runs compare the ordered question strings to the canonical `next-steps` bullets. Review the authored language, literal issue quotes, preserved constraints, and questions for duplicates or new or reopened terms. Grade source decisions independently of issue count. Leave a decision ungraded when technical or evidence failures prevent attribution.

## First Luna series outcome

The runner saved all 27 planned attempt records and their separate review sheets. The ledger confirmed 27 distinct guests, sessions, and jobs. All sessions ended `failed` at `extract` before A04 or A05 ran, with no ledger collection errors or missing attempts. The report returned 27 `FAIL` rows and exit status 1. Semantic decisions and document parity are ungraded.

| Control | Russian | English | Spanish |
| --- | --- | --- | --- |
| Open coordination | Attempts 1–3 failed at extraction | Attempts 1–3 failed at extraction | Attempts 1–3 failed at extraction |
| Over cap | Attempts 1–3 failed at extraction | Attempts 1–3 failed at extraction | Attempts 1–3 failed at extraction |
| Resolved coordination | Attempts 1–3 failed at extraction | Attempts 1–3 failed at extraction | Attempts 1–3 failed at extraction |

The ledger recorded 54 failed generation calls, including 27 retries. Nine calls recorded `BadRequestError` and 45 recorded `RouterRateLimitError`. The ledger retained the requested alias and recorded zero estimated provider cost. No successful call supplied observed model or effort. Poll latency ranged from 1.038 to 5.096 seconds, with a median of 1.057 seconds. A separate diagnostic through the same worker's policy and adapter surfaced HTTP 401 `expired_secret_key` and then a router error on retry. The worker resolved the provider host and negotiated TLS.

In `open-coordination-ru--1`, session `scenario_session_01797601141821218500_0000000002_26be0989e0dd4232a2beb6b1717b78c7` and job `job_01797601141834427488_0000000004_29101ce8a7d24f3cbaa77b3fbebabb84` stopped at extract action `action_run_01797601142201595381_0000000003_b4e729311d674dd697ccc38f43671abe`. Its physical calls were `provider_call_01797601142330552577_0000000005_4e5fba1fe590497e8ca9d011100f58ad` and `provider_call_01797601143773746664_0000000008_1e763c9600ef45a59bd644ac10153e27`. There was no result artifact.

| Browser locale | Live ordered list | Live document | Both clipboard actions |
| --- | --- | --- | --- |
| Russian | Pending | Pending | Pending |
| English | Pending | Pending | Pending |
| Spanish | Pending | Pending | Pending |

The web host started for the isolated profile. Attaching the first open-coordination session in each locale returned HTTP 200 from the session endpoint, with status `failed` and no result artifact ID. No completed Luna result exists to sample. Sol and Terra comparison awaits a material semantic failure from a reviewable Luna series. DEV-1045 and its parent DEV-996 remain open.

## Luna series after credential renewal

Preflight ran at `2026-12-18T14:00:40Z` on the same approved commit and deployment profile. The rebuilt worker image was `sha256:9eb24b22ad9e4b832efbcea209807c39b589f8b43e1a0aa6b7a6e632230afc5d`. The fixture, prompts, workflow, and router hashes matched the first series. Successful generation calls for the first attempt confirmed `gpt-6-luna` at `medium`.

All 27 attempts completed with distinct guests, sessions, and jobs. All 82 physical generation calls confirmed `gpt-6-luna` at `medium`, including one retry. A04 and A05 artifact joins and canonical document question parity passed in all 27 runs. The reviewer graded all attempts and the report returned 10 passes and 17 semantic failures. There were zero technical, missing-record, or ledger-provenance failures. Median collection latency was 19.298 seconds and the ledger's total estimated provider cost was USD 0.0468942.

| Control | Russian attempts 1–3 | English attempts 1–3 | Spanish attempts 1–3 | Passes |
| --- | --- | --- | --- | ---: |
| Open coordination | Pass, Fail, Fail | Fail, Pass, Pass | Fail, Fail, Fail | 3/9 |
| Over cap | Fail, Fail, Fail | Fail, Fail, Fail | Fail, Fail, Fail | 0/9 |
| Resolved coordination | Pass, Fail, Pass | Pass, Pass, Pass | Pass, Pass, Fail | 7/9 |

The independent decision review recorded 66 covered required decisions, 20 A04 omissions, and 13 A05 omissions. The pass rate by language was Russian 3/9, English 5/9, and Spanish 2/9.

- **A01 extraction.** In three open-coordination attempts the extraction marked the budget missing despite the stated pending-approval status. In `resolved-coordination-es--3` it dropped the uploaded outlines, photos, and style guide and the granted workspace access. The canonical result is `artifact_01797603069032623690_0000000972_0153b9a5e869433988decab6f0dd73d6`.
- **A04 issue detection.** In each over-cap attempt A04 dropped both lower-impact editorial choices, so the five-question output did not demonstrate selection from more than five predeclared candidates. In `open-coordination-es--3`, A04 exposed the reviewer conflict but missed separate decisions about feedback delivery and included revisions. See `artifact_01797602914096303997_0000000739_bdd6dee447a44ef6b6c3171b35078dee`. In `resolved-coordination-ru--2`, it questioned whether the delivery deadline remained mandatory if feedback arrived late. See `artifact_01797602833822247409_0000000559_58836503fb0f4e77aefbea70451e84a8`. In `over-cap-en--3`, the I0 quote changed the initial capital in “We still need”. See `artifact_01797602975657676443_0000000811_58ab84c431ca406284c9649e1bb2cea4`.
- **A05 question selection.** Open-coordination failures included asking who sends feedback without asking where or how the client sends it. All nine over-cap attempts returned exactly five questions, and four covered all five material decisions. In `over-cap-en--2`, A04 I4 identified required workspace access and A05 used an extra slot on who combines reviewer comments. Compare A04 `artifact_01797602767674161916_0000000487_e6f99bf2658e4373bd03a02e0690a4eb` with A05 `artifact_01797602785079223307_0000000497_0291dd745fa24a30801158babe7643c2`. All nine resolved attempts returned exactly one question about the response window.

### Browser

Chromium attached completed `over-cap` sessions on the live web host, observed HTTP 200 from the expected Result API request, and read the actual clipboard after each copy. In each sample, at least two questions shared an original source issue index. The displayed list, displayed document questions, questions-only clipboard text, and numbered full-result question block all matched the canonical wording, punctuation, and order. The English sample reached the questions-only control by Tab, showed a 2 px focus outline, and copied with Enter.

| Locale | Session | Result artifact | List, document, and both copy actions |
| --- | --- | --- | --- |
| Russian | `scenario_session_01797602522019886612_0000000017_fe82a128f2454a95af3300ed95cabed5` | `artifact_01797602557737221513_0000000141_c1c47d1e39c34b779004d8b00a331dde` | Pass |
| English | `scenario_session_01797602559257111363_0000000022_cdcd5926d8fc4d5d803c25992874bf3a` | `artifact_01797602586643318421_0000000177_bf28059444c3495cb1b3a662772148fa` | Pass |
| Spanish | `scenario_session_01797602588281965116_0000000027_029b4019804f4e9cb353c3dcb21a19aa` | `artifact_01797602622802578284_0000000213_3680b822362643ea8161a09aa7508650` | Pass |

## Alternative model comparison

Each model runs three attempts per control and language. The comparison uses `selected_router()` and `write_router()` from `scripts/agent/client_update_writer_eval.py` to change only the `anytoolai.default_text` model group in the isolated worker. The worker verifies router readback and retains the same image, profile, prompts, workflow, fixture, and contextual-review route. Sol preflight started at `2026-12-18T14:11:39Z` and Terra preflight started at `2026-12-18T14:27:49Z`.

| Model and control | Pass RU | Pass EN | Pass ES | A04 omissions | A05 omissions | Physical calls (retries) | Median seconds | Estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Luna, open coordination | 1/3 | 2/3 | 0/3 | 2 | 6 | 27 (0) | 19.292 | 0.0139776 |
| Luna, over cap | 0/3 | 0/3 | 0/3 | 18 | 7 | 28 (1) | 34.472 | 0.0223621 |
| Luna, resolved coordination | 2/3 | 3/3 | 2/3 | 0 | 0 | 27 (0) | 13.221 | 0.0105545 |
| Sol, open coordination | 0/3 | 0/3 | 0/3 | 2 | 14 | 28 (1) | 40.518 | 0.2255238 |
| Sol, over cap | 0/3 | 0/3 | 0/3 | 18 | 6 | 27 (0) | 43.683 | 0.2803839 |
| Sol, resolved coordination | 3/3 | 3/3 | 3/3 | 0 | 0 | 27 (0) | 18.318 | 0.1523326 |
| Terra, open coordination | 0/3 | 0/3 | 0/3 | 9 | 5 | 27 (0) | 27.393 | 0.1058002 |
| Terra, over cap | 0/3 | 0/3 | 0/3 | 18 | 6 | 27 (0) | 38.511 | 0.1476170 |
| Terra, resolved coordination | 2/3 | 2/3 | 3/3 | 0 | 0 | 27 (0) | 14.234 | 0.0773451 |

All 27 Sol attempts completed with confirmed model and effort and no technical or provenance failures. Sol preserved the settled terms and asked one response-window question in all nine resolved-control attempts. It omitted both editorial choices in each over-cap attempt. In open coordination, its questions frequently sought the sender and left the delivery method open. The original worker snapshot was restored and verified after the Sol series.

In all nine Terra open-coordination attempts, A04 omitted the delivery decision. Some A05 questions asked about feedback delivery while referencing issues that only supported reviewer conflict resolution or revision limits. A01 dropped the pending budget status in all nine. In two resolved-control attempts, A01 omitted the already supplied outlines, photos, and style guide and granted workspace access. All 27 Terra attempts completed with confirmed model and effort and no technical or provenance failures.

## Acceptance outcome

**Failed.** Across the three profiles, 81 separate guests, sessions, and jobs completed with model, reasoning effort, ledger lineage, and document question parity confirmed. All 27 over-cap attempts returned five questions. A04 omitted the two editorial choices in each attempt, so the control could not demonstrate that A05 selected five from the predeclared saturated inventory. A05 also occasionally skipped material decisions that A04 did expose. The isolated worker's complete original Luna snapshot was restored and verified after both alternatives.

Sol passed all nine resolved-control attempts and failed all 18 open and over-cap attempts. Terra passed seven of nine resolved-control attempts and failed all 18 open and over-cap attempts. The full-series provider ledger estimates were USD 0.0468942 for Luna, USD 0.6582403 for Sol, and USD 0.3307622 for Terra. DEV-1045 and DEV-996 remain open pending the fixes and repeat live acceptance.

## Product defect handoffs

### A01 extraction loses explicitly stated project facts

In Luna `open-coordination-en--1`, the source says the budget awaits approval. Extract artifact `artifact_01797602484340024599_0000000045_6a5b10066b614a69bde59f380420ffe9` reports budget as missing and drops the pending status. In `resolved-coordination-es--3`, extract artifact `artifact_01797603061455606922_0000000948_d492b276fd9541ad954614618b997b03` drops the uploaded approved outlines, photos, style guide and granted workspace access. [DEV-1049](https://linear.app/paveldik/issue/DEV-1049/brief-decoder-preserve-stated-budget-approval-supplied-materials-and)

Acceptance for the follow-up requires extraction and the document to preserve a stated approval status even when the amount is open, and to retain supplied materials and granted access as settled facts. Cover a genuinely unstated budget and access that is still pending as controls in Russian, English and Spanish.

### A04 omits independent coordination decisions and reopens settled deadlines

In Luna `open-coordination-es--3`, artifact `artifact_01797602914096303997_0000000739_bdd6dee447a44ef6b6c3171b35078dee` detects the reviewer conflict but leaves consolidated feedback delivery and included revisions unsupported. In `resolved-coordination-ru--2`, artifact `artifact_01797602833822247409_0000000559_58836503fb0f4e77aefbea70451e84a8` questions whether delivery by 31 March remains mandatory if feedback is late. The brief establishes a delivery risk and keeps the deadline mandatory. [DEV-1050](https://linear.app/paveldik/issue/DEV-1050/brief-decoder-cover-distinct-coordination-decisions-and-preserve)

Acceptance for the follow-up requires the A04 description to substantiate each eligible coordination decision, including when one issue groups several decisions. Preserve each milestone, its stated status and prerequisite. Check the original open and resolved controls and the mandatory prior approval conflict in the revised over-cap control.

### A04 evidence can differ from the source despite the verbatim contract

In Luna `over-cap-en--3`, artifact `artifact_01797602975657676443_0000000811_58ab84c431ca406284c9649e1bb2cea4` begins an evidence quote with `we still need` where the source has `We still need`. The shared A04 validator accepted the exact archived payload in read-only replay because its normalization folds case and whitespace. The Brief Decoder prompt requires case-sensitive contiguous excerpts. [DEV-1051](https://linear.app/paveldik/issue/DEV-1051/brief-decoder-enforce-verbatim-source-excerpts-for-a04-evidence)

Acceptance for the follow-up requires any present evidence under a verbatim contract to match a nonblank contiguous source substring. Exercise the changed-case regression through the runtime validator and retain normalized behavior for callers with that contract. Acceptance Builder also requests exact excerpts, and ProposalAI shares A04. Verify their contracts before applying a shared validator change. This live finding is confirmed for Brief Decoder.

### A05 skips material questions or cites an unrelated issue

In Luna `over-cap-en--2`, A04 artifact `artifact_01797602767674161916_0000000487_e6f99bf2658e4373bd03a02e0690a4eb` records required workspace access at index 4. A05 artifact `artifact_01797602785079223307_0000000497_0291dd745fa24a30801158babe7643c2` spends a slot on who combines reviewer feedback and leaves access unasked. In Terra `open-coordination-ru--1`, A05 artifact `artifact_01797604100817334283_0000000027_437adc1f0b554f69904ad33c4fc7b7cf` asks how feedback is delivered but cites index 0 from A04 artifact `artifact_01797604089591819168_0000000017_e7eba209c97c4798b71dfb681cb0bedb`, which discusses only reviewer disagreement. [DEV-1052](https://linear.app/paveldik/issue/DEV-1052/brief-decoder-prioritize-grounded-a05-questions-at-the-cap-and)

Acceptance for the follow-up requires A05 to rank distinct grounded decisions before applying the cap, cite an issue supporting the actual decision, and then sort the selected questions. Verify with a frozen A04 output containing seven decisions and at least one issue supporting multiple decisions. Require one material question each for tie-break, feedback delivery, revision scope, start reconciliation and workspace access, with the original references and order. Check the shared A05 consumer in Acceptance Builder if changing generic behavior. This follows the merged DEV-1044 change.

## Local checks

- All 239 targeted Python 3.12 tests passed. The 202 evaluator tests cover complete attempt retention, terminal status capture, and report replay. The 37 Brief Decoder API tests include the DEV-1044 regression for preserving multiple questions linked to one issue.
- The revised three-language over-cap fixtures carry matching review criteria. The other six cases equal their archived entries. Replaying the original Luna evidence still returns 10 passes and 17 failures under its original criteria.
- Documentation validation and `git diff --check` passed.
