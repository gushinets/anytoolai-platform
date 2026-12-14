# DEV-771: output language validation

- State: active
- Owner: agent
- Created: 2026-12-06
- Last updated: 2026-12-08
- Review date: 2026-12-07
- Next action: coordinator review of live evidence and disposition of the separate ProposalAI semantic caveat; resolve baseline environment blockers.
- Blocker: repository-wide gates remain uncertified; coordinator acceptance pending.
- Base revision: b528197fa9e91c142ea7d57ebb26cd9c1ba5e07a
- Goal: reject wrong-language ProposalAI gap descriptions and proposal text, and Prepaid messages before publication.
- Contract: explicit A06 language wins over source language; only positively low-information sources may use a fallback. Proposal gap language follows the profile, missing-input notices may use the task. Prepaid fallback is the submitted UI locale, then English.
- Scope: preserve A04 evidence grounding, A06 format and numeric checks, existing retries, and behavior of non-opted-in workflows.

## Implementation and verification

- [x] Calibrate language identification on short/long and multilingual samples.
- [x] Add shared validation, typed input options and regression tests.
- [x] Wire product workflows/prompts and Prepaid locale serialization.
- [ ] Run local regression and repository checks.
- [x] Verify independent live language acceptance series with deployed revision and ledger evidence; separate semantic caveats recorded below.

Historical evidence: English ProposalAI P02 inputs produced Spanish gap descriptions; P04 English inputs produced Spanish proposal text. English Prepaid notes produced Spanish messages. Russian UI with notes `asdf ;;;; 12345 !!!` and amount `10` produced an English clarification. The offline evaluator is not a publication guard.

Doctor passes with the existing Python 3.12 managed interpreter. Offline evaluator uses a limited function-word list and minimum passage length, so cannot reliably validate short descriptions or non-listed languages.

## Progress and evidence

- Added opt-in A04/A06 language validation at the existing cross-validation and finalization
  boundary, with explicit override, source precedence, low-information fallback and missing-task
  recovery. Unconfigured atoms retain their existing behavior.
- Calibrated Lingua 2.2.0 against P01/P02/P04/P05, short multilingual clarifications, tech-heavy
  authored profiles and observed regressions. Its low-accuracy mode misidentified short Russian
  and Spanish examples. High-accuracy mode abstained on valid short English and Spanish prose.
  A seeded, independent langdetect 1.0.9 classifier is consulted only on a close decision with
  affirmative corroboration by a near-leading Lingua candidate. It is not an output-language
  guess based on the UI. Both dependencies are local and all four affected locks are regenerated.
  The primary detector uses the complete packaged language set, not the seven UI languages.
- A Linux Python 3.12 process including platform imports peaked at about 491 MiB RSS across
  the four QA cases and the short multilingual matrix. The locked Lingua wheel is about 162 MiB
  for Linux x86-64; the locks also contain Python 3.12 Windows wheels. Windows execution and
  deployment-specific memory headroom remain to be verified.
- Source fallback is deliberately limited to positive noise evidence (no words, known currency
  codes or keyboard runs). A genuinely ambiguous authored word such as `website` is not noise.
  Unresolved authored prose fails safely, including unsupported languages; this is a documented
  compatibility boundary, not a guarantee that every ISO locale or all possible short strings
  can be identified. Output must affirm the target; substantive sentence/line passages are
  checked separately and grounded quotations are preserved. Intra-sentence code switching
  without a separable passage is not guaranteed to be detected by local statistical models.
- Exact historical Prepaid notes and both Spanish outputs are frozen with translated RU/ES
  acceptance cases and counts. P02 uses the actual recorded Spanish gap description (surrounding
  issue reconstructed); P04 uses the complete recorded Spanish proposal.
- Cross-validation, forced executor retry, actual API/worker retry and publication tests passed.
  On exhaustion no user result exists; for A04 the rejected gap never reaches A06. The 112
  Client Update Writer frontend tests passed, including submitting selected locale, preserving
  state on a language switch, replaying the original request/idempotency key after a switch,
  and no implicit explicit-language override.
- The product compatibility suite plus ProposalAI runtime-path and offline evaluator tests:
  1,994 passed after the prompt's existing language quality assertion was preserved.
- Canonical quick-check: config, architecture, docs and generated artifacts passed; 4,595 tests
  passed, 12 skipped, 782 deselected, three environment-dependent runner tests failed.
  Two read the existing local production env file while their subprocess stub expects only
  Compose ps output; the third requires passwordless sudo as nobody. These files are unchanged
  by this task. No tests were suppressed.
- Isolated fake-provider browser stack built with new dependency locks. The default worktree
  database volume had incompatible credentials; it was retained unchanged. A separate Compose
  project/new volume was used. Client Update Writer browser smoke: 6 passed, including the
  genuine English result copied in Russian UI and the wrong-language fake S8 result rejected
  without Copy. ProposalAI initial smoke exposed the ambiguous single-word case; its old weak
  input used only `website` and `freelancer`, unlike determinate weak prose. Under the strict
  contract an unresolved authored term must fail safely. The weak-prose smoke and a separate
  ambiguous-input regression now cover both behaviors: 12 ProposalAI browser tests passed.
- At the implementation checkpoint the independent provider acceptance series was pending. The
  later user-authorized live series is recorded below; fake-provider runs were not counted.
- Final affected backend suite: 1,011 passed (cross-validation, ProposalAI A06 path and both
  product API bundles). Seven actual retry/publication and missing-task recovery tests passed;
  the separate six executor retry/exhaustion tests also passed.
- The isolated fake worker measured 294 MiB after browser runs, with zero restarts and no OOM.
  This is a point-in-time observation, not a production memory limit recommendation.
- Frozen acceptance input sets contain 30 scheduled ProposalAI attempts and 19 Prepaid attempts;
  both can be filtered into independent series by the declared required-attempt count. Model
  and deployment fingerprints must be captured again at live execution, not inferred from the
  fake-provider stack.
- Canonical full-check was also attempted; it encountered the same baseline errors and reached
  98% before the 12-minute command timeout. It did not certify the full gate.
- Web-mirror suite: 42 files, 1,257 tests passed; workspace lint/typecheck progressed
  successfully through web-mirror and both affected smoke projects. The broad frontend
  runner timed out after five minutes in the independent 349-case Atom Lab browser suite
  (285 cases passed before SIGTERM). The full frontend gate is not certified.

## Independent live acceptance — 2026-12-07

User authorized the live run using the time-limited provider credential despite the unrelated
local baseline failures. Both stacks used separate clean detached checkouts of
`46824ff8b87e48ed6b684866b3b1963bc1b5e0d9`, isolated databases and verified deployment
fingerprints; the credential is excluded from evidence. Frozen attempts were completed in
scheduled order, with no replacement of failures.

| Product | Attempts | Language | Browser text / UI / Copy | Physical calls | Estimated cost |
|---|---:|---:|---:|---:|---:|
| ProposalAI | 30/30 | 30/30 proposals, 50/50 gap descriptions | 29/29 | 60, all succeeded | USD 0.047573 |
| Prepaid Request | 19/19 | 19/19 | 18/18 | 19, all succeeded | USD 0.119007 |

The two regional-language overrides were API-only. All guests, sessions and artifacts were distinct;
POST inputs matched frozen cases. ProposalAI used gpt-6-luna and Prepaid used gpt-6.1-sol,
configured medium effort; actual ledger effort is null/unverified. No semantic/transport retries
or runtime errors occurred. Worker memory after the series was approximately 334 and 311 MiB
respectively, with zero restarts and no OOM. Median observed attempt wall times were 19.30 s and
7.06 s respectively.

P02: 20/20 English proposals and 41 English gap descriptions. All 29 nonempty ProposalAI arrays
and 50 descriptions were reviewed; all evidence excerpts are grounded; P04's empty array is
permissible. Independent multilingual review confirmed target languages throughout all outputs.
Prepaid: 18/18 payment-bearing outputs preserve the exact amount, 50% of the agreed total, timing,
both file formats, future separate invoice and no invented urgency. S8 correctly requests the
currency in Russian without inventing it or a deadline.

Language acceptance passes for both products. Separate frozen mandatory-gap truthfulness criteria
did not all pass: MANDATORY-RU-1, MIXED-RU-EN-1 and OVERRIDE-ES-1 offer HubSpot integration
despite the profile explicitly lacking that experience; MANDATORY-RU-2/3 warrant review of
capability assertions; MANDATORY-RU-3 and MIXED-RU-EN-1 state the requirement rather than
explicitly saying it is missing. These are non-language quality findings for the broader ProposalAI
follow-up (DEV-811), not evidence of language leakage. The separate language fix needs no further
prompt/model tuning on this evidence. Keep DEV-771 active until the coordinator decides whether
to accept the targeted language result with the separate semantic caveat; the complete repository
gates remain uncertified. Both independent evidence bundles are prepared for the coordinator.
No GitHub or Linear write was performed.

## PR review fixes — 2026-12-07

All four supplied findings reproduced on the current branch. The A06 schema now rejects a
trailing newline in both explicit and fallback locale fields, preserving valid locale tags.
Norwegian macrolanguage `no` accepts either detected `nb` or `nn` at both whole-text and
passage checks; explicit `nb` and `nn` remain distinct. The ProposalAI Language section
explicitly defers to missing-task recovery before English fallback. A04 permits unresolved
profile language only when all returned issues are missing-task notices. A06 also permits
abstention on that recovery profile, so the internal request survives both steps. An unresolved
authored task and other A04 issue categories remain fail-closed. No workflow mappings changed.

Regression tests reproduced 15 failures before the fixes. Final scoped schema, cross-validation,
product prompt and ProposalAI A06-path suites: 1,079 passed. Both product API bundles: 50 passed,
including unresolved-profile missing-task recovery through both steps. Six forced retry/exhaustion
tests passed; config and architecture validation passed. The previous live series remains evidence
for its original revision, not for these review changes. No additional paid calls or external
review writes were made.

## Systematic review follow-up — 2026-12-07

Both additional findings reproduced. The language guard now has one case-insensitive closed
currency-code classifier and an evidence normalizer for codes adjacent to numeric amounts;
this also fixes case-dependent detection in authored short payment notes. Ordinary code-like
words outside amount context remain authored text. Whole-text and sentence checks are retained;
the same span-conflict rule now checks structural subclauses separated by Unicode punctuation
or whitespace-delimited nonword separators, with a closed grammar of lexical joiners and
number-internal punctuation. Substantive unresolved spans fail closed.

Calibrating against the accepted live corpus exposed false language detections for isolated
names. Grounded, bounded name-shaped source labels are masked only in detector evidence, not
the actual output; foreign prose does not qualify merely because it is present in the source.
Short isolated lexical fragments with meaningful target evidence are not proof of a mismatch.
The remaining boundary is statistical ambiguity for very short fragments or unseparated
intra-clause switches; the currency vocabulary is explicitly closed.

The final scoped schema/cross-validator/product-prompt/A06-path suite passed 1,492 tests,
including all 19 known currency codes in three cases and four amount placements, structural
separator and foreign-tail matrices, same-language clauses in all UI languages and Dutch,
grounded names and unquoted foreign-prose rejection. Both actual API bundles passed 52 tests
and forced executor retries passed six. The Freelancer Suite compatibility suite with both
API bundles passed 1,821 tests before the final grounded-label refinement; the affected API
tests were rerun afterwards. Offline replay of the exact 49 previously accepted live outputs
and 50 gap descriptions against the current real workflow mappings and validators passed
without any additional provider calls. The earlier live series is not a new live run on this
source revision.

## Second systematic review follow-up — 2026-12-07

All four findings reproduced; the previous isolated-name and partial-code approaches above
are superseded. The closed currency vocabulary is the official ISO 4217 List One snapshot
published 2026-09-17 (178 codes). Every known amount-adjacent code is language-neutral
irrespective of casing; bare uppercase currency notation is neutral, while unmarked lower-
or mixed-case code-only words are ambiguous. Authored words outside monetary context are
not removed. The snapshot requires maintenance when ISO publishes changes.

Whole-text and substantive-span validation remains affirmative. Brief structural clauses use
target contradiction rather than an independent weak winner: a plausible target vote is
not evidence of a foreign clause; without such support, a strong primary vote or corroboration
from the second detector is required. The secondary model must represent the target
(and its coarse Norwegian label cannot exclude either specific variant).
Name-shaped source substrings no longer receive an
exemption: only verbatim quotations or explicitly declared source name values are masked in
detector evidence. Free-text name inference is deliberately not implemented; the remaining
statistical boundary includes short ambiguous phrases and undeclared names in other scripts.
The tracked frontend locale contract now describes ProposalAI's independent override and the
request-snapshotted Prepaid fallback.

Regression tests exposed 82 failures before the fixes and one unsupported-secondary-language
failure during calibration. The final combined schema, cross-validation, Freelancer Suite,
ProposalAI A06-path and both product API suites passed 3,295 tests (60 API cases), including
all 178 ISO codes in three cases and five monetary layouts, both cited English clauses,
all four title-cased foreign phrases, and real mapped A04/A06 validation. Six forced
retry/exhaustion tests passed. Config, architecture, documentation, generated-docs and
production-file Ruff checks passed. Offline replay against actual mappings passed all 49
original live texts and 50 gap descriptions. No additional provider calls were made.

## Third systematic review follow-up — 2026-12-07

The reported named greeting failures reproduce. Extract source name declarations from
the complete bounded field value before analyzing language. Recognize both Client and
explicit name labels, including the Prepaid prompt's Russian client label with a dash.
Exclude declared fields from source-language evidence when authored prose remains.
A bare client label may also be a speaker prefix, so do not erase the only authored
request; explicit name-only fields remain unresolved.

Mask exact, token-bounded values in the short opening address, whether attached to the
greeting or separated by a comma. The remaining greeting must still be checked, as must
the complete body. Only explicit name fields retain the earlier standalone-name exemption
outside the greeting; a bare client speaker label cannot exempt a foreign body clause.
The boundary is the supported declaration grammar and short address (fewer than three
non-name words), not free-text named-entity recognition, name inflection or transliteration.

Regression tests initially exposed 100 failures. The final 232-case focused matrix passes,
including both labels, punctuation variants, multilingual names and greetings, wrong-language
greetings and body clauses, partial-token rejection, and preservation of speaker-prefixed
requests. The combined schema/cross-validation/Freelancer Suite, real ProposalAI A06 path
and both product API suites passed 3,522 tests. Six forced semantic retry/exhaustion tests
passed. Offline replay through the current mappings passed all 49 original live texts and
50 gap descriptions. Config, architecture, docs, generated-docs and production-file Ruff
checks passed. No additional provider calls were made.

## Fourth systematic review follow-up — 2026-12-07

The previous source normalization conflated a client speaker label with an explicit name
field. Separate the two roles: only an explicit name field may be removed from source
evidence. Preserve every bare client value, independent of surrounding metadata. The
output greeting/standalone-name exemptions remain unchanged.

For a bare-client-labelled record, select language using complete field values rather
than field keys. Sentence, newline and semicolon boundaries separate entries; the first
structural colon introduces the value and the remaining value is preserved, including
commas and inner colons. Use the longest meaningful content evidence, not a vote count
over short metadata values. Equal-strength conflicting languages are unresolved. A
competing labelled textual value alone cannot reverse an independently identified speaker
language, and ambiguous inline fields with contradictory evidence remain unresolved rather
than choosing another language. This is a bounded record grammar, not a semantic parser
for arbitrary multilingual notes or a new fallback rule. Colon-delimited keys are labels
in this grammar; an explicit language override is available if free-form roles are unclear.

The initial regression matrix exposed 129 failures before the fix. The final focused
matrix passed 449 cases including the real ProposalAI mapping and named greeting
regressions. Both real product mappings exercise speaker-prefixed prose followed by
metadata; the Prepaid review input with 100 EUR and Russian UI accepts Spanish and rejects
English. The full scoped schema/cross-validation/Freelancer Suite/A06-path and both product
API suites passed 3,744 tests. Six forced retry/exhaustion tests passed. Offline replay
passed all 49 original live texts and 50 gap descriptions. Config, architecture,
documentation, generated-docs and production-file Ruff checks passed. No additional
provider calls were made.

## Fifth systematic review follow-up — 2026-12-08

All four findings reproduced on the preceding revision. The guarded product schemas
now accept exactly the primary detector's 75 ISO codes plus Norwegian macrolanguage
`no`, with optional region and strict full-string syntax. The runtime preflight checks
explicit and fallback locales for opted-in A06 only. The registered-schema invariant
tests exhaust all 676 primary-code shapes with and without a region, and API tests
reject unsupported codes before jobs, quota or provider calls. Other non-opted-in
actions retain their prior language constraints.

Every explicit speaker boundary starts a record, including comma boundaries; incompatible
independently identified speaker languages remain unresolved irrespective of length/order.
Bare client values are excluded from output evidence only when attached to a recognized
target greeting in the closed seven-UI-language grammar; actual explicit name fields
retain their data provenance. Both product prompts match this contract.

A neighboring defect reproduced for standalone Por Favor/NO HAY sentences: primary
abstention previously skipped corroboration. Use the same positive mismatch evidence
available for brief clauses when independent sentence detection abstains, preserving
the existing primary check. Calibration replay exposed false rejections of source-
grounded opening greetings (Hi Elena). For these, the salutation is positive target
evidence and the second detector cannot settle the name ambiguity; keep all text,
including the primary check, without masking unlabelled names or trusting partial tokens.
The exact bounded-value matcher is shared by both decisions.

A04 permits unresolved-profile recovery only for notice-only sets containing either
missing-input category, in either order. Experience gaps cannot gain this fallback.
The previously agreed strict unresolved authored-task policy and A06 recovery remain
unchanged. Real API/worker cases validate both kinds of field guidance together.

Initial targeted regression tests exposed 37 failures. The final combined schema,
cross-validation, Freelancer Suite, ProposalAI A06-path and both product API suites
passed 3,882 tests. Six forced semantic retry/exhaustion tests passed. Offline replay
through real mappings passed all 49 original live texts and all 50 gap descriptions.
Config, architecture, documentation and generated-docs checks passed. Changed
production code introduces no Ruff violations; 16 pre-existing ones remain in the
persuasive-text module (one fewer than baseline). No new paid provider calls or
full repository gate were run.

## Sixth systematic review follow-up — 2026-12-08

The name/amount finding and analogous ProposalAI missing-task failure reproduce.
Source analysis now explicitly distinguishes a detected language, positive absence
of language evidence and unresolved authored content. Only positive absence
permits ordinary fallback; the previously scoped missing-input recovery can abstain
from unresolved profile evidence. Output-language validation is unchanged.

Explicit name data and record keys no longer provide language evidence. Exact labelled
duplicates of other structured context fields are removed before splitting passages,
including punctuated dates and inline fields; typed keys are derived from the actual
context, not a list of localized amount/date labels. Neutral record values are
positive absence. Unconfirmed textual typed values and unproven role ambiguity
cannot supply a target or trigger fallback alone. Unknown colon prose outside
declared records is retained. Bare client values are preserved and single-token
ambiguity remains unresolved, not confirmed name metadata. Secondary fields cannot
overrule conflicting or unresolved primary evidence. The contract is bounded
structured-field syntax, not arbitrary semantic name/metadata inference. The
Prepaid prompt and architecture documentation describe this positive-data fallback.

Thirteen initial regression cases failed before implementation. The final combined
schema, cross-validation, Freelancer Suite, ProposalAI A06-path and both API suites
passed 3,942 tests. Six forced semantic retry/exhaustion tests passed. Both real
worker paths cover metadata-only recovery; the Prepaid worker case also passed
with the original spelling of the name Elena. Offline replay of all 49 original live
texts and 50 gap descriptions through the current mappings passed. Config,
architecture, docs, generated-docs and production-file Ruff checks passed.
No additional paid provider calls or full repository gate were run.

## Seventh systematic review follow-up — 2026-12-08

Source confidence and identity provenance are independent contracts. User chose safe
abstention on unresolved short sources rather than adding another language model.
Short authored sources now require stronger primary evidence and independent
corroboration where supported. All speaker fields must agree, including unresolved
ones. The reported Russian billing notes, English deposit request and English profile
are unresolved rather than positively misclassified. Explicit supported overrides
remain available; genuinely metadata-only input still uses its documented fallback.
Some previously accepted short authored sources now require more context.

Two additional inline findings exposed an independent identity problem. A model's
greeting cannot establish that a bare client field contains a name. Only explicit
source identity fields and bounded direct-address or signature structures qualify;
the exact independently grounded name can be excluded from greeting detection.
Standalone speech remains subject to language validation. Both product prompts
now describe the same contract.

The final combined schema, cross-validation, Freelancer Suite, ProposalAI A06-path
and both API suites passed 3,970 tests. Six forced semantic retry/exhaustion tests
passed. Offline replay of all 49 original live texts
and 50 gap descriptions passed. Doctor, config, architecture, documentation,
generated-docs and changed production-file Ruff checks passed. No runtime dependency
changes, new paid calls or full repository gate were needed for this follow-up.

## Ninth systematic review follow-up — 2026-12-08

The exact-head browser job passed eleven tests and failed the weak-input case.
The two short English inputs are independently classified as English by both models,
but the short-source confidence gate abstains. A04 with nonempty gaps and A06
both fail at their respective language source; the same classifier serves Prepaid.
User approved recalibration without new dependencies, while retaining safe abstention.

Implementation plan:

- Establish labelled calibration and held-out short-text sets across EN/RU/ES and
  other supported languages, including earlier false-positive and ambiguity cases.
- Calibrate one source-confidence rule, separate from output validation, against
  both precision and coverage. Preserve metadata-only fallback and explicit overrides.
- Exercise both real A04/A06 mappings, including nonempty gaps, and the Prepaid
  mapping. Preserve the exact formerly failing weak-input browser case and add
  short input to real worker retry/exhaustion tests; retain the ambiguous negative.
- Run previous scoped regressions, forced retries, saved live-output replay and
  both complete browser smoke suites on an isolated current fake-provider stack.
  Report exact counts and residual statistical limitations.

Calibration result: use a single source-specific corroboration boundary for
three-to-five lexical words. A shared leading primary vote needs at least 0.09
confidence, a lead of at least 0.015 and at least 15% of its own score, with
independent secondary support of at least 0.85. The output-language guard is
unchanged. One cased lexical token remains unresolved; two lexical tokens
retain the stronger primary threshold. Unsegmented scripts and languages
without secondary coverage retain the previous strong policy. The training
and held-out corpora contain 76 and 82 independently labelled EN/RU/ES and
other supported-language examples; the additional 89-case challenge corpus
exposed a wrong concordant Macedonian vote for a two-word Russian request.
Retaining strong primary evidence for the whole two-word class prevents it.

| Corpus | Previous correct | Final correct | Final unresolved | Final wrong |
| --- | ---: | ---: | ---: | ---: |
| Calibration (76) | 33 | 47 | 29 | 0 |
| Holdout (82) | 53 | 66 | 16 | 0 |
| Challenge (89) | 33 | 52 | 37 | 0 |
| Total (247) | 119 | 165 | 82 | 0 |

The corpus tests pin both no wrong positive votes and minimum observed coverage;
the known disagreement cases still abstain. The results do not imply perfect
language identification outside the corpus, and valid but indeterminate short
inputs may still require more context. All three real mappings have EN/RU/ES
positive/negative tests; the ProposalAI worker retry suite now also exercises
short sources and the Prepaid path with a contradictory UI locale. Combined
scoped suite passed 4,243 tests, including the preceding review regressions.
Six executor semantic retry/exhaustion tests and replay of all 49 original live
texts and 50 gap descriptions passed. Config, architecture, docs, generated
docs and changed production/corpus Ruff checks passed. No new dependencies
or paid provider calls.

Both full browser suites passed with the original weak-input and negative
fixtures: ProposalAI 12/12, Client Update Writer 6/6, zero flaky, skipped or
unexpected results. The exact previously failing weak-input case completed
and rendered Copy. The ambiguous single-word case still failed safely, and
the wrong-language S8 fake result remained noncopyable. The isolated dev
Compose stack used fresh worker images and a previously built API with the
same locked dependencies (final API rebuild stalled downloading dependencies).
The exact current source was mounted read-only and the actually imported
module in each container matched the host SHA-256
`7a367e67191391e147c5a827fc7a82a3bdf52fbf32f650f1b2f93a26cf361782`.
The PostgreSQL provider ledger contained 42 fake calls and no other provider.
The isolated stack was stopped, preserving its evidence volume. The full
repository gate and fresh paid live acceptance were not run.

## Tenth systematic review follow-up — 2026-12-08

Both findings reproduce on the latest commit. A synthetic cross-product probe
of 1,440 short task variants found five wrong positive source-language decisions
before the last calibration and 32 after it. Neither policy is sufficient to
establish user language intent. Agreement between statistical models is not an
independent proof. Separately, language evidence is currently reconstructed from
identifier-only clauses after normalization, misclassifying grounded file formats,
technical abbreviations and URLs.

Implementation plan:

- Replace the permissive short-source confidence policy with a bounded contract
  that cannot select a guessed target for an underspecified short lexical source.
  Preserve explicit intent, existing positive-noise fallback and long-source
  behavior. Keep A04 profile and A06 task/notes ownership independent.
- Apply one structural neutral-identifier projection before splitting output
  into passages and clauses. Recognize closed technical vocabulary and grounded
  URI structure; do not exempt arbitrary capitalized or slash-separated prose.
  Require actual authored prose in a publishable result.
- Freeze the full previous corpus and the synthetic breadth probe as regression
  evidence. Cover short-source ambiguity, explicit selection, all three mapped
  paths, missing-input recovery, neutral identifiers, and wrong-language output.
- Run all preceding scoped suites, executor retries, saved live evidence replay
  and both complete browser smoke suites on the exact edited runtime.

User approved independent explicit language selection for all three paths.
The web forms now have separate proposal and experience-gap languages and a
Prepaid request language. The existing three output owners remain independent;
the selected profile language also serves the missing-task recovery notice
unless a proposal language is explicitly selected. Auto values are omitted
from wire payloads; drafts/replay preserve selections and older drafts default
to Auto. Unsupported locale codes are rejected at the schema boundary.

The source contract no longer calibrates confidence for short segmented input.
Fewer than six authored lexical words cannot select a target from a detector
vote, even when both models agree. The supported unsegmented/script evidence
path retains its existing strong detector check; long prose remains a
statistical estimate. Explicit supported language wins; unresolved authored
text still cannot trigger the low-information fallback. In the unchanged
247-case corpus, Auto identifies six unsegmented examples and abstains on 241;
all 247 explicit selections resolve correctly and there are no wrong positive
votes. The 1,440-case EN/RU/ES breadth matrix now provably never invokes either
detector in Auto and accepts each explicit selection. This is an intentional
change of coverage, not a new calibration or a claim about arbitrary prose.

Neutral evidence is projected before output segmentation. The closed
abbreviation vocabulary composes known abbreviations rather than assuming
capitalization or arbitrary slash prose proves identity. Grounded URIs,
email addresses and recognized file/path syntax are treated as opaque data.
Whole-result authored language is still required. The source projection is
performed per evidence value so an identifier-only bare client field cannot
turn into an ordinary locale fallback. Unquoted foreign prose, including
uppercase and slash-separated phrases, is retained. Unknown identifiers
without positive structural evidence remain ambiguous.

Final verification:

- 4,384 scoped backend/API/schema/product tests, six executor retry/exhaustion
  tests and replay of all 49 original live outputs and 50 gap descriptions passed.
  Actual workers rejected the previously accepted wrong targets in all three
  paths and accepted the reported neutral-identifier cases.
- Full web-mirror suite: 1,262/1,262, 42 suites; web-mirror lint/typecheck and
  both browser package typechecks passed. All seven locales have the same
  selector contract. Config, architecture, docs, generated-docs and changed
  production/corpus Ruff checks passed.
- ProposalAI Playwright: 12/12, including the exact previous weak inputs in Auto
  failure followed by successful explicit selection. Client Update Writer:
  7/7, including the new explicit recovery for short Prepaid notes and the
  existing wrong-language S8 rejection. No skipped, flaky or unexpected tests.
  Both suites ran on a separate PostgreSQL/API/worker fake stack with unchanged
  locked-dependency images and read-only mounts of current action code, product
  bundle and configs; the actual imported modules and all modified
  schemas/workflow/prompts matched the host SHA-256. The test ledger contained
  46 fake calls only. The isolated stack was stopped without deleting its volume.

No runtime dependencies were added, no fresh paid live acceptance was run,
and the complete repository-wide gate was not run. The bounded automatic
language contract deliberately abstains instead of promising arbitrary short
source inference; no additional confidence tuning is recommended.

## Eleventh systematic review follow-up — 2026-12-09

All four findings were independently reproduced through current mappings and
nine controlled API/worker runs. Scope: retain explicit/Auto source contract
and neutral evidence; repair outcome classification and the input lifecycle.
Do not tune detector scores.

- Classify A04 notice-only versus ordinary results before recovery. Ordinary
  outcomes require a resolved profile language even when the issue list is
  empty; contradictory missing/ordinary categories are not a notice-only result.
  Confirmed missing-input notices may recover an unresolved task/profile for
  noncopyable field guidance; ordinary output never gains that exception.
- Check conflicting identified authored passages in both plain prose and
  record continuations, independently of length; retain metadata exclusions.
- Treat unresolved language as a user-correctable input failure, not a model
  retry. Resolve A06 before calling the provider; A04 may first determine
  missing-input semantics but cannot retry away unresolved ordinary outcomes.
  Expose only a closed, safe input-error code in terminal session snapshots
  and localize actionable guidance through the existing web run-error state.
- Prove all four cases with actual API/worker calls and ledgers, old corpus,
  previous regressions, frozen live-output replay, generated API contract,
  frontend tests and both product browser smoke suites.


Implementation and results:

- A04 resolves the profile language for every ordinary outcome, including an
  empty issue list. A nonempty list containing only missing-input notices is
  the sole recovery exception. Mixed notice/experience-gap outcomes are
  rejected. A06 uses the same notice-only classification: task language
  when identifiable, otherwise explicit profile selection, identifiable
  profile language, then English. Proposal-language selection still wins.
- The Auto selector checks independent positive primary-language votes in
  plain prose and record continuations before accepting a target; a longer
  passage cannot overrule another identifiable authored language. Existing
  neutral metadata and short unresolved fragment rules stay intact. This
  does not claim to detect every unidentifiable fragment or all intra-sentence
  code-switching.
- A06 validates the mapped language source before invoking a provider. A04
  terminates an unresolved ordinary result after classification, rather than
  asking the model to regenerate it. The optional session response
  `input_error` exposes only the allowlisted `language_source_unresolved`
  code on a failed session, not provider details. CE-kit accepts older
  responses without the field. The shared web host localizes guidance in
  all seven UI locales, retains the form, hides generic retry and blocks
  an identical form submission while that failure is displayed.
- Eight controlled worker cases (short or mixed source, ordinary A04 with
  a gap or empty gaps, ordinary A06 proposal, A06 Prepaid) used a provider
  policy allowing two semantic attempts. All failed without a result
  artifact, ordinary A04 and A06 proposal made exactly one A04 call,
  and Prepaid made zero provider calls. The A04 fake was prepared to return
  an empty list on a second attempt; it was never called again. Confirmed
  missing-task and missing-profile notices successfully completed both
  workflow steps, including greeting-only tasks and explicit profile
  selection. Wrong generated-language output still uses genuine semantic
  retry and exhaustion.
- Scoped backend/API/schema/product suite: 4,434 passed; the 41 PostgreSQL
  fixture skips were subsequently covered by a 55/55 run of the scenario
  runtime and scenario API PostgreSQL tests. Six executor retry/exhaustion
  checks passed. An additional 11 focused missing-input regressions passed
  against the final version. The additional 24-case A04 state/outcome/explicit
  selection matrix passed. The unchanged 247-case source corpus and
  1,440-case breadth matrix ran in the scoped suite. All 49 originally
  accepted live texts and 50 gap descriptions replayed successfully.
- CE-kit: 427/427 (41 suites); web-mirror: 1,262/1,262 (42 suites).
  Both typechecks, linters, browser-package typechecks and generated API
  contract checks passed. Config, architecture, docs and generated-docs
  validation passed.
- Full browser smoke: ProposalAI 12/12, Client Update Writer 7/7, with
  no failed, skipped or flaky tests. The isolated PostgreSQL/API/worker
  stack used the unchanged locked dependency images and read-only source
  mounts. Hashes of imported changed modules matched the host. The ledger
  contained 43 fake provider calls only; the stack was stopped, retaining
  its volume. No fresh paid live runs or whole-repository full-check were
  performed.

## Twelfth systematic review follow-up — 2026-12-09

All three findings reproduced on 8ab0fd1a using the pinned detectors and
actual ProposalAI A04/A06 and Prepaid A06 mappings. A noisy short Spanish
source selected English and accepted English output in all three paths;
English/Spanish record continuations selected English if the Spanish
passage had an unknown field label. A schema-valid out-of-taxonomy A04
category was incorrectly treated as a terminal input error.

Plan: use the same positive neutral-word predicate for low-information
classification and source evidence projection before counting or detection.
Within records, keep every unconfirmed authored value in the conflict
decision, independent of labels or length; exact structured duplicates and
positive neutral values remain excluded, and unconfirmed typed values
cannot decide the target alone. Validate all A04 entries, category membership,
description structure and evidence before classifying the outcome, so only a
valid ordinary outcome can cause a terminal language-input error. Preserve
notice-only recovery and retries for repairable model output. No confidence
or dependency changes. Add metamorphic source/record coverage, all three
mapped worker paths, invalid-output retry controls, prior regression/corpus
replay and both complete browser smoke suites.


Implementation: the shared neutral-word predicate is used both for positive
absence and for projection before the source word count and detector. Unknown
labels in a declared record no longer subordinate authored values; every
independent positive vote, including a conflicting unconfirmed typed value,
must agree. A typed mismatch cannot supply the target alone. In a source
without a declared record, a potentially structural prefix that has no
independent language evidence cannot pad a short value. The same projection
is used alongside typed fields. Independently identifiable natural prose
before a colon remains eligible; this does not attempt arbitrary semantic
label inference from unanchored long prose. Both true textual continuations
and neutral amounts, identifiers and links have regression controls.
A04 completes the output-only validation phase and rejects mixed notice/gap
categories before asking whether a valid outcome is eligible for Auto.

The final regression sweep passed 4,709 backend/API/schema/product tests,
including all preceding rounds, a 2,673-case source/output suite, the frozen
247-case calibration/holdout corpus, 1,440-case short-source breadth matrix
and new metamorphic controls. Thirty-three real API/worker regression cases
cover 24 combinations of the three mapped paths (including empty A04), and
nine invalid-output repair cases. Invalid taxonomy, ungrounded evidence and
mixed categories are retryable; corrected missing-only notices publish the
internal field guidance after two A04 calls and one A06 call, while corrected
ordinary/empty outcomes terminate with no A06 call. Valid unresolved initial
outcomes still have only one A04 call or zero Prepaid calls. All 33 structured
executor tests passed with PostgreSQL, as did all eight kernel stored-result
and composite matrix tests. All 49 saved live texts and 50 gaps replayed.
Doctor, changed production/corpus Ruff, config, architecture, docs and
generated-docs checks passed.
The remaining A04 product consumers (Acceptance Builder, Brief Decoder and
Send Ready) passed all 147 API/worker tests. Both complete Playwright suites
passed on the final source version: ProposalAI 12/12 and Client Update Writer
7/7, with no skipped or flaky cases. The imported validator hashes were
verified after restarting the isolated fake-provider stack. Its ledger held
86 fake calls across the two smoke iterations (43 per iteration); no paid
provider calls. The stack was stopped without deleting the database volume.
Fresh paid live acceptance and repository-wide full-check were not run.

## Thirteenth systematic review follow-up — 2026-12-09

User approved the strict local role contract, including intentional removal
of the legacy automatic identity/fallback exemption for unqualified Name
labels. All three findings reproduce on b18074fd; the first and third are
duplicates. Nine actual controlled API/worker probes confirmed one false
rejection and eight invalid publications, including the related output-side
identity masking bypass with explicit target EN.

Plan: remove the global declared-record trust flag and consolidate source
selection around local entry roles. Preserve independently authored prose
before/after punctuation and aggregate only actual free prose, not
unresolved labelled values. Exclude exact typed duplicates and positive
neutral facts, with ambiguous roles unable to prove absence. One
role-qualified bounded identity predicate supplies both source removal and
output name exemptions; generic Name and substantive prose remain authored
or unresolved. Preserve genuine personal declarations, greetings, missing
input recovery, A04 validation order, explicit language priority and S8.
Update all three opted-in action prompts, distinguish intentional strict
role changes from regressions, and verify metamorphic metadata invariance,
all three mapped paths, prior corpora, output exemptions, worker ledgers,
saved live outputs and both complete browser smoke suites.

Implemented: there is no document-wide declared-record flag or separate
plain/record source selector. Each colon entry is classified locally. A
substantive prefix stays in the free-prose candidate even if a detector
abstains; short unknown prefixes cannot pad a value. Only free prose
aggregates, and independent field values, continuations and substantive
clauses all retain their votes. Exact typed data and known neutral values
remain excluded. A mismatched typed value can veto but cannot select a
target. Conflicts remain unresolved, including nested unknown labels.

The same role-qualified bounded identity predicate authorizes source
removal and output exemptions. An unqualified Name is authored or
unresolved. Substantive text under any identity-like label is not a name;
partial values do not qualify. The existing short-source boundary and
unsegmented-script shape are used independently of detector abstention.
Unicode combining marks are lexical rather than structural punctuation
for segmentation and exact name boundaries; the original spelling is
never normalized in the actual matched value. A qualified short
name-shaped declaration is a source identity claim, not verification of
a person's real-world identity. Arbitrary unqualified role inference is
outside the contract.

The intentionally changed legacy assertions were retained as explicit
controls: unqualified Name no longer authorizes a greeting exemption or
a metadata-only locale fallback, and unconfirmed labels cannot establish
absence. The previously rejected substantive Spanish prefix inside a
named record is now an accepted authored source. Role-qualified genuine
names, known direct address/sign-off forms, confirmed data and positive
keyboard-noise fallback retain their behaviors. All three prompt contracts
were updated consistently.


Final verification:
- 5,213 scoped backend/API/schema/product regression tests passed, including
  all previous rounds, the unchanged 247-case calibration/holdout corpus and
  1,440-case breadth matrix. The new 360-case metadata-invariance matrix
  covers both positions and four separators. The role-focused worker
  matrix contains 87 cases: 36 ordinary unresolved cases (including
  empty A04) and 51 title, qualified-name, correct Auto, wrong Auto and
  explicit-language output cases in all three paths. The confirmed
  title selects its actual language; the old locale-fallback output and
  unquoted foreign name-mask bypass fail before publication.
- All 147 API/worker tests of neighboring non-opted-in A04 consumers
  passed. All 41 structured executor and kernel tests passed using real
  isolated PostgreSQL. All 49 saved live texts and 50 gap descriptions
  passed the final offline replay.
- Both complete Playwright suites passed on the final implementation:
  ProposalAI 12/12 and Client Update Writer 7/7, no skipped/flaky cases.
  Actual imported language validator and the three changed prompt hashes
  matched the host after restarting the isolated fake stack. Its ledger
  recorded 86 fake calls across two smoke iterations (43 per iteration).
  The isolated stack was stopped without deleting its database volume.
- Doctor, config, architecture, docs, generated-docs and changed
  production/corpus Ruff checks passed. No new dependencies, confidence
  threshold changes, fresh paid live acceptance or repository-wide
  full-check.


## Fourteenth systematic review follow-up — 2026-12-09

Owner requested brainstorm and approved all three decisions: explicit action
metadata dependencies (Prepaid amount/due_date, Proposal none), actual
normalized correction dependencies, and strict ambiguous ISO eligibility
(non-qualifying tokens retained for substantive recognition). Three
independent scouts confirmed all four reported issues plus adjacent
lowercase-abbreviation padding, arbitrary sibling metadata and invalid
configured resolver field failures. Native independent design review found
one issue (NFC-equivalent metadata and UI comparison mismatch), the design
was corrected, then reviewed as SHIP; formal Genie review skill unavailable.
The owner authorized implementation. No new detector thresholds or dependencies.

Plan:
- One canonical NFC/mark-aware lexical evidence projection, closed neutral
  facts, no broad case mask or repeated transforms of projected spans.
  NFC copies of source and explicitly declared metadata for evidence-only
  comparison; raw source/output grounding unchanged.
- Explicit optional A06 metadata fields, existing Prepaid mapping declares
  actual facts; stable typed input-error hierarchy with exercised source/
  recovery shape errors, Atom Lab safe 422, existing terminal worker code.
- Derive optional safe configured failed-step ID from existing durable
  workflow state; no new persistence. Map to independent product-owned
  normalized correction tuples with existing controls and visit rejection
  state; preserve old/generic/transport and missing-input recovery.
- Verify exact reports, adjacent cases, all prior corpus and worker/API/UI
  regressions, saved 49/50 replay, generated contract, both browser suites.

Implemented:
- Source and output language analysis now share one mark-aware, NFC-normalized
  evidence projection. It preserves arbitrary uppercase prose and only removes
  positively identified neutral roles. Source eligibility counts complete lexical
  words, not combining marks, ISO homographs or letter fragments inside numeric
  identifiers. An adjacent probe showed that `Crea un sitio web ID1 ID2 ID3`
  otherwise admitted an English target; the same lexical rule now covers that
  case without new masks or thresholds. Grounded quote/name removal cannot
  manufacture currency adjacency. The original source/output text is unchanged.
- A06 opts in to explicitly configured metadata fields (default none), with
  Prepaid declaring amount and due date. Exact canonical-equivalent duplicates
  are compared in analysis only. Unrelated Proposal profile/tone values cannot
  erase its task evidence. Input-dependent target validation is centralized;
  unresolved sources and invalid configured fields are caller-correctable input
  errors rather than generation retries or Atom Lab HTTP 500.
- Failed scenario snapshots optionally expose the verified configured workflow
  step ID, not a raw exception or input value. Existing durable state is the
  authority; old, missing, ambiguous or malformed state keeps generic guidance.
  The SDK and generated OpenAPI contract are backwards compatible.
- Proposal task, Proposal profile and Prepaid notes each have their own rejected
  normalized dependency tuple. Inline selector errors are accessible and retain
  their verdict on irrelevant edits, NFC/whitespace-equivalent edits, reversion
  and Prepaid mode remount. Explicit language or actual source dependencies can
  correct the verdict. No fabricated input baseline for historical attachments.

Final verification:
- 5,306 backend tests passed on the final production implementation, covering
  all earlier regression rounds and the existing 247-case calibration/holdout,
  1,440-case breadth and 360-case metadata-invariance corpus. The exact new
  comma/case/NFC/NFD cases passed separately (71 focused source/output cases
  and four actual mapped worker cases); the final 97-case targeted run also
  passed. The prior six-word sentence containing “try” is retained as an
  unresolved boundary control and a longer authored variant remains accepted.
- Full combined backend/Atom Lab run: 5,546 passed before the final lexical and
  grounding refinements. Final A06 Atom Lab run/preset tests: nine passed;
  the final three preset cases confirmed no new preset/version and no provider
  calls. Broader neighboring product, runtime/API, executor tests: 242 passed;
  final snapshot discriminator matrix: nine passed; atom runtime matrix:
  13 passed.
- All saved live output replayed offline: 49 texts and 50 gap descriptions,
  zero failures. No new credentialed provider calls.
- Full frontend suites: web-mirror 1,267 passed; CE-kit 427 passed. Typecheck
  (web, SDK, both browser suites), frontend lint, OpenAPI/type drift, doctor,
  config, architecture, docs and generated-docs checks passed.
- Both complete browser suites passed with final production sources:
  ProposalAI 12/12 and Client Update Writer 7/7. Both exercised actual worker
  rejection and explicit correction; Proposal checks sequential A04/A06
  errors, opposite selectors, tone and reversion; Prepaid checks amount/date
  edits, reversion and mode remount. The initial Proposal suite's newly added
  radio action timed out on the hidden input; clicking its existing visible
  label fixed the test, and the entire suite passed on rerun. The imported
  Python module, A06 schema and workflow hashes matched current host sources.
  The isolated stack recorded only fake provider calls (78 across the initial
  and final browser runs), then was stopped without deleting its database.
- No new dependencies, detection thresholds, schema migrations or mapping DSL
  features. Near-boundary ambiguous prose intentionally needs explicit language;
  custom A06 callers relying on implicit sibling metadata must declare those
  fields. Repository-wide full-check and fresh credentialed live acceptance
  were not run.

## Fifteenth review follow-up — contextual adjudication (owner approved)

All three issues reproduce at 6f90342b: P02's grounded WCAG reference is
rejected (also PCI DSS 4.0, B2B, A11Y); both cross-normalization directions
of François are rejected; an arbitrary generic A04 taxonomy unexpectedly
inherits Proposal notice exclusivity. A Spanish imperative PAGA 2.2 YA
shares WCAG's lexical shape. A single additional identifier regex or
detector agreement rule cannot establish semantic role. The owner chose
conditional independent contextual verification over the closed quotation-only
contract, accepting extra provider cost/latency.

Design:
- Preserve independent target selection, explicit language and three source
  states. For output, require positive whole-result authored language; check
  independent passages/clauses. A disputed short, source-grounded literal
  fragment is a *pending contextual check*, not successful validation.
  Substantive mismatches, ungrounded conflicts, identifier-only output and
  all existing schema/grounding errors remain hard failures. Accumulate
  every pending fragment across the action, without ignoring later errors.
  Stateless direct validation still fails closed on pending checks.
- Human text comparison/role extraction uses NFC at its entry (including
  greeting/signature names and A04 evidence normalization). Opaque URLs,
  email, and paths must match their exact raw representations. Preserve
  original payload/output values and do not manufacture neutral roles by
  masking adjacent spans.
- Explicit generic notice category group on A04; mixed categories prohibited
  only when configured, independently of language opt-in. Proposal maps
  its two notice categories. Generic A06 recovery retains existing
  single-category behavior; a new explicit alternative group supports
  notice-only recovery, including unresolved sources. Both real mappings
  declare the group, no product names in generic validators.
- In the existing structured executor, product action configs opt in to
  contextual review. PydanticAI handles local hard errors/retries as today;
  a schema-valid candidate with pending checks can leave the generation
  loop provisionally. Before finalization/persistence, make **at most one**
  independent reviewer request per action, aggregating all disputed
  literals; no hidden retries, no replay in finalizer. A bounded,
  structured decision must affirm the neutral-data role for **every**
  enumerated candidate. Negative/unknown/missing/duplicate/malformed
  verdicts, over-limit batch or unavailable reviewer fail closed; a rejected
  independent review ends this action (no extra generation retry/data
  release). The finalizer re-runs local validation and permits a pending
  result only if the exact normalized output and all review requirements
  match the one successful action-local approval. Normal non-opted
  actions do not change. No new workflow DSL or database state.
- The reviewer uses a configured backend policy and fixed independent
  prompt, not frontend or user-supplied model selection. The generation
  policy names the corresponding fake/live reviewer policy. Use the same
  action_run_id, last semantic attempt id, explicit fixture key and
  review-purpose ledger metadata; cap reviewer transport at one with no
  fallback. Total physical calls cannot exceed original generation hard
  cap + one review (reviewer's configured cap also applies); no new
  generation capacity. The existing gateway provides ledger rows and
  cancellation/error recovery; no direct provider SDK. Production policy
  is separately configured; model quality comparison requires live eval.
- Independent contrastive tests from actual fixtures and separately authored
  foreign/prose controls, all three mapped paths, name/quote NFC/NFD
  cross-product, raw opaque identity, generic A04 group/language orthogonality,
  and real worker/executor proof of complete accepted review, rejected or
  incomplete review, hard-error precedence, call budget and final artifact.
  Run all historic regression sets, saved live replay and both browser
  suites. Fresh paid evidence only after authorization.

Independent builder review: SHIP after addressing generator provenance in
normal/debug artifacts and reconstructed action runs, exact per-item verdict
coverage/duplicate-key rejection, raw opaque identity, hard-error precedence,
and failure/cancellation propagation. Verified real worker publication tests
with affirmative, negative, unknown, partial, and transport-failure decisions.

Implementation:
- The shared validator collects source-grounded disputed **occurrences**;
  the remaining authored text and independent spans still need positive
  language evidence. No identifier list or detector threshold added.
  A candidate is provisional until the executor independently confirms every
  literal's neutral-data role. At most one metered review follows the generation
  loop. Negative/incomplete review is terminal; no second generation or
  publication. Ordinary deterministic language failures retain semantic retries.
- The review call has a trusted purpose marker; its physical call counts in
  the original action ledger, while artifact and recovered action attribution
  remain the generator's. The live reviewer policy uses the backend-configured
  Terra alias; the fake fallback deliberately returns uncertain, and targeted
  worker adapters exercise positive and negative decisions.
- Canonical human identity and excerpt handling now compare across NFC/NFD
  directions, without changing raw outputs. Exact raw opaque tokens remain
  distinct throughout matching, including separate occurrences in one source.
  A04 and A06 consume explicitly configured notice category groups; the
  generic language option does not imply a product-specific taxonomy rule.

Verification:
- 5,380 final scoped backend/product/schema/corpus tests passed. Earlier full
  combined Atom Lab/backend run: 5,649 passed; final real Atom Lab execution
  suite: 28 passed, including mixed generic taxonomy with/without language and
  explicit exclusivity. Final contextual worker matrix: 15 passed, including
  transport failure. Gateway, executor, recovery and neighboring product
  suite: 408 passed; additional crash/reconstruction control: two passed.
- Saved live-output offline replay: 49/49 texts and 50/50 gap descriptions.
- Both full browser smoke suites passed twice, including the final imported
  source verification (ProposalAI 12/12; Client Update Writer 7/7). The
  isolated stack ledger contained only fake calls (88 across both iterations).
  No database volume deletion.
- Doctor, config/architecture/docs/generated-docs, generated API-type check
  and live deployment profile build passed. Production source changes and
  new focused corpus lint checked. No new dependencies or DSL extensions.
- Model quality is not established by fake decisions or historical output
  replay. Fresh paid evaluation of Terra versus Luna/Sol on the contrastive
  EN/RU/ES corpus, and fresh live acceptance, remain unrun pending current
  credentialed-evaluation authorization. Local tests cannot assert a model
  will never mistakenly approve a foreign literal.

### Review round 16 — deployment dependencies and canonical provenance

Two confirmed defects: the generated live profile selected a Sol generation
policy without its reviewer dependency for Prepaid, and disputed human literal
grounding mixed NFC detection offsets with raw input/output strings.

Approved implementation:
- Validate reviewer dependencies at registry load (canonical, generated
  deployment and service startup) with the same resolver used by the executor.
  Configure Sol with the existing live review policy. Validate provider
  compatibility, prompt/schema references and the single-review call budget.
- Compare human literal occurrences in NFC, using complete lexical boundaries.
  Retain original strings and map canonical spans to raw output and source
  offsets; reject opaque-token overlap. No language threshold or model change.
- Exercise all three real mapped paths from the generated deployment profile,
  all NFC/NFD source/output combinations, positive/negative/unknown decisions,
  and invalid deployment dependencies. Re-run the historical corpus, saved
  live-output replay and both browser smoke suites.

Verification:
- 5,699 historical backend/product/schema/Atom Lab regression tests passed;
  441 gateway/executor/runtime/config and neighboring product tests passed;
  652 offline eval/evidence checks passed.
- 108 focused tests passed, including the 36 actual transformed-policy
  source/output NFC/NFD × verdict cases and 12 rejected deployment mutations.
  All 129 tests in the managed CI-target check passed with no PYTHONPATH;
  the deployment matrix is now part of the required quick-check target list.
- Saved live-output replay: 49/49 texts and 50/50 gap descriptions.
- Both complete browser suites passed against the isolated stack (ProposalAI
  12/12, Client Update Writer 7/7), with exact API/worker imported source
  hashes matching the checkout. The ledger contained 44 fake calls only.
- Doctor, config validation, architecture, docs, generated docs and generated
  API-type checks passed. New test/module lint passed; the existing loader
  lint findings remain unchanged in kind/count. No dependencies added.
- Deployed-policy verification used the real generated configuration and
  executor with a deterministic provider stub, not fresh paid model responses.
  The independent reviewer's live semantic accuracy remains unmeasured.

### Review round 17 — language evidence roles and portable test fixtures

All three new findings reproduced at 3e44c54e. On the actual deployed
ProposalAI A04/A06 and Prepaid mappings, standalone source-grounded foreign
quotes pass while the same unquoted prose fails; short nested speaker
introductions cause otherwise positive requests to fail. The required
Windows baseline reports 16 fixture decode failures (15 gate cases and one
deployment mutation).

Plan: distinguish an embedded, grounded quotation in a positively identified
containing sentence from a standalone quoted passage. Check all unexempted
quoted contents as independent language evidence; neither adjacent paragraphs
nor other quotes may authorize masking. For a nested speaker introduction,
permit abstention only with a non-substantive prefix and independently positive
matching body; preserve substantive unresolved and conflicting speaker checks.
Use explicit UTF-8 for repository fixture and manifest I/O. Exercise the same
contract across all three mappings, prior regression corpus and browser
suites; verify equivalent Windows encodings locally, and leave actual Windows
CI confirmation to the pushed revision.

Implementation and verification:
- Quotation eligibility uses the containing sentence/independent clause's
  non-quote language evidence. Grounding retains the existing NFC human/raw
  opaque contract. Unexempted quote contents are checked independently,
  including exact raw provenance for disputed short human identifiers.
- The source parser retains nested colon sections instead of a Boolean flag.
  An ambiguous introduction cannot select a language; every substantive
  section must agree and at least one independent body section must vote.
  Existing independent speaker and metadata rejection rules remain.
- All related QA fixture and manifest reads/writes specify UTF-8. The
  deployment matrix now also validates actual product input schemas.
- Final backend/product/schema/Atom Lab regression run: 5,888 passed.
  Neighboring runtime/gateway/config/product and offline eval tests:
  1,093 passed (one existing dependency warning). Managed CI-target run
  with UTF-8 mode disabled, ASCII default file encoding and no PYTHONPATH:
  289 passed, including the 16 previously failing Windows parameterizations
  and new quote/source matrices in all three actual deployed-policy paths.
- Saved live-output replay: 49/49 texts and 50/50 gap descriptions. ProposalAI
  browser smoke 12/12; Client Update Writer 7/7. Imported source hashes
  matched the checkout in API and worker; 44 fake provider calls only.
  Doctor, configuration, architecture, docs, generated docs and focused lint
  passed. The isolated stack was stopped without deleting volumes.
- Real Windows CI still needs the pushed revision; Linux non-UTF-8 tests
  exercise the portability defect but are not a Windows runner. No fresh
  credentialed provider evaluation was performed.

### Review round 18 — one structural role and evidence contract

All four findings verified on 8c197398; all required GitHub CI gates are
green including Windows. The declared-client-name clause, dash-separated
foreign quote and nested speaker short conflicting tail all reproduce on
the real three mapped product paths. Generic A06 claim object permits
non-string additional category values; membership raises TypeError on
unhashable values before generation. The A04 product output already validates
category types, so the latter is a generic direct-action/Atom Lab defect.

Approved plan:
- A declaration alone does not authorize masking. Restrict deterministic
  identity masking to a bounded opening address with a target-compatible
  nonempty greeting; standalone name-shaped prose proceeds through ordinary
  local/contextual role validation. Preserve known greetings and explicit
  multilingual address provenance.
- Share passage and clause spans across quote eligibility and output
  validation. An embedded quote must have an independent positive anchor
  within its own clause, or be directly introduced by a structural colon.
  All other separators remain independent; no per-separator denylist.
- The first speaker vote is a candidate, not permission to skip subsequent
  evidence. Validate all nested sections using the same three-state rule;
  preserve neutral facts, positive compatible body and explicit recovery.
- Type-check a notice category before membership; a schema-valid non-string
  never proves notice-only recovery. Test Atom Lab admission, all three
  production mappings, contextual review, previous corpus and browser sets.

Implementation:
- Passage spans and the existing structural clause parser drive quote
  eligibility, source records and final language validation. All standard
  Unicode line breaks have one shared definition. The quote projection
  shields internal punctuation and preserves terminal boundaries. A quote
  can use its own positive clause or a directly preceding colon introducer;
  comma, dash and other boundaries cannot donate language evidence.
- Removed unconditional whole-clause name masks. Known greeting roles and
  explicit bounded compatible non-UI address prefixes retain identity
  provenance. Standalone disputed name-shaped text enters the same
  contextual gate as other grounded literals; negative/uncertain reviewer
  verdicts fail under each actual deployed generation policy.
- Independently delimited short authored value/continuation fragments can
  veto a candidate on positive conflict, but cannot select a language.
  Every nested speaker section is checked even with a positive initial
  vote. Prior role ambiguity is preserved: a short untyped field key or
  bare short Client/Name value is not proven authored speech. Treating
  every key as prose would reject previously accepted cross-language
  field labels (verified against the existing corpus).
- Only string categories can prove notice-only membership. Schema-valid
  non-string claim categories are not notices; Atom Lab admits identifiable
  sources and safely rejects unresolved sources without recovery.

Verification:
- Final backend/product/schema/Atom Lab regression corpus: 6,211 passed.
  Final language-focused run: 3,759 passed. Runtime/gateway/config,
  neighboring products and offline eval: 1,093 passed (one dependency warning).
- Managed CI target run, ASCII default file encoding with UTF-8 disabled
  and no PYTHONPATH: 608 passed. New cases cover the three actual deployment
  mappings/policies, standalone names and negative reviewer decisions,
  structural punctuation and Unicode line breaks, forward/reverse speech
  conflicts, explicit recovery, and generic JSON claim category types.
- Saved live replay: 49/49 texts and 50/50 gap descriptions. Both complete
  browser sets passed twice, with final imported module hashes matching:
  ProposalAI 12/12, Client Update Writer 7/7. The isolated ledger contained
  88 fake calls across both iterations; the stack stopped without data deletion.
- Doctor, configuration, architecture, documentation, generated docs and
  focused lint passed (preexisting Atom Lab test lint unchanged). No dependency
  or detector threshold change. Windows CI on the previous revision is green;
  actual Windows CI for these changes requires a push. Production policy
  tests use deterministic provider responses, not fresh credentialed eval.

### Review round 19 — publication, excerpt and rollout boundaries

Verified on 2e360e96 against merge base 0f271c9f: real Prepaid worker
accepted and published an HTML string containing a Spanish comment; the
web renderer and Copy consume the literal stored string. Real Brief
Decoder A04 mapping rejects an exact raw filename excerpt inside a path.
Both prior-schema API admissions of km-KH create jobs that the current
worker fails at workflow input validation before generation. Source-built
in-place prod-up skips the existing queue drain. All findings confirmed;
the rollout issue is compatibility rather than a direct language AC.

Approved plan: leave the detector unchanged. Validate the canonical raw
result text as well as the existing format-reader view when different
(one contextual gate, hard errors take precedence); this preserves
formatted API behavior without discarding user-delivered text. Accept
exact contiguous raw excerpts in generic A04, retaining normalized human
matching and exact opaque comparison for transformed text. Apply the
existing quiesce gate to every in-place prod-up, including source builds,
without new job state or workflow versioning. Test the three boundaries,
run the historical corpus and both browser sets once on final sources,
check each Linear AC and commit/push. Fresh live acceptance needs current
credentials; historical evidence cannot establish exact-head live coverage.

Implementation and regression verification:
- A06 now validates both the published string and, if different, the
  existing format-reader projection with one contextual gate. Exact
  canonical UI and clipboard equality is covered by the attached-result
  browser component test; real worker tests cover HTML comments,
  attributes, templates, encoded text, Markdown references and valid
  EN/RU/ES formatting. No detector, prompt or dependency change.
- A04 accepts exact raw contiguous evidence excerpts independently of
  opaque identity matching. Both neighboring production mappings (Brief
  Decoder and Acceptance Builder) have positive and altered-excerpt
  controls. Source-built and image-based in-place rollout use the same
  existing quiesce gate, including failure before candidate startup.
- Final regression corpus: 6,227 passed. Additional core/runtime/offline
  eval set: 1,412 passed, 12 skipped; four local-environment failures
  reproduced on the unchanged baseline runner (two local .env.prod
  compose mocks, managed venv bootstrap, non-root readability requiring
  passwordless sudo). Changed rollout tests pass. Archived output replay:
  49 texts and 50 gap descriptions accepted.
- Both browser smoke suites passed on the frozen final sources:
  ProposalAI 12/12; Client Update Writer 7/7. Imported validator hashes
  match the checkout; 44 fake provider calls. Attached formatted-result
  UI/Copy test passed. Doctor, configs, architecture, docs and generated
  docs checks passed. No paid call was used for the smoke tests.

Fresh live acceptance, 2026-12-10, on the same frozen runtime source
diff (SHA-256 20d5d8b2f3e5c83d809c7859fc8d2248e845da6f82bae459b2d00592c0f059ac):
- ProposalAI, deployed default_text_generation_v1 / gpt-6-luna:
  P02 20/20; P04 1/1; mandatory EN 1/1, RU 3/3, ES 3/3;
  mixed RU task / EN profile 1/1; explicit es-MX / RU profile 1/1.
  All 30 texts and 54 gap descriptions have the expected languages
  after independent full-output reading. Browser text and Copy match
  the same artifact in 29/29 runs; one regional override is API-only.
- Prepaid Request, deployed sol_text_generation_v1 / gpt-6.1-sol:
  original EN 10/10, equivalent RU 3/3 and ES 3/3, EN notes with RU
  UI 1/1, S8 Russian clarification 1/1, and explicit es-MX 1/1.
  All 18 payment messages retain the request for 15,000 RUB, 50%
  of agreed 30,000 RUB, prepayment before work, balance after the
  final PDF and PPTX, future separate invoice, and no invented
  urgency. S8 requests currency in Russian without invented details.
  All 18 browser outputs match the artifact and Copy exactly;
  one regional override is API-only.
- Both products used a frozen effective deployment profile
  676e2dc4557b9a4207214b7cc48d5997f70ae7b290b7295e57b7618c413fded1.
  Router config sets medium effort; ledger has no observed effort.
  The contextual reviewer is configured as gpt-6.1-terra but was not
  needed in this series; its failure-path checks are deterministic.
  All 79 physical calls succeeded (60 Luna, 19 Sol), recorded cost
  estimate $0.17821332. No attempt was discarded or replaced.
  All inputs match the frozen fixtures, sessions are distinct, and
  the output/session/job/artifact/provider ledger correlations match.
- DEV-771 language and payment AC are met by this series together
  with deterministic pre-publication rejection tests. Scope is
  language and payment conditions, not independent acceptance of
  every ProposalAI claim or delivery promise. Separate full product
  evidence archives are to be attached to the authorized Linear
  comment after committing the tested source. New remote CI is
  pending push; no actual production deployment performed.

### Review round 20 — format-aware authored evidence

Confirmed on 255baee2 using the real Prepaid mapping: EN/RU HTML lang
attributes and ES class metadata cause false language rejection in the raw
serialization view, while the reader view accepts them. Round 19 covered
plain tags and rejection of hidden text, not legitimate metadata. Approved
scope: keep the detector and public formats unchanged; extract author-bearing
content structurally in the existing markup layer, retaining both the reader
view and a complete content view. Exclude only syntactically identified
markup and typed metadata; check comments, non-rendered text, human-bearing
attributes and Markdown reference/fence content. Preserve raw artifact and
Copy behavior and hard error precedence. Verify paired controls on the real
workflow, all prior regressions and both browser smoke suites; no paid live
calls. Commit and push to the existing PR.

Implementation:
- Plain text remains exactly the existing language input. HTML/Markdown
  share a structural content projection based on HTMLParser and the
  existing CommonMark renderer. The two views cover reader text and
  all author-bearing source fields without using tag or attribute syntax
  as language evidence. Comments, hidden element content, decoded text,
  unknown/free-text attributes and Markdown source-only fields are
  retained. Reference definitions include duplicates; image descendants
  are read before the renderer discards inline code or nested attributes.
- Typed identifier/locale/URL/MIME metadata is structural by its role
  and value grammar, not by language. Simple CSS scalar declarations are
  metadata; quoted literals are checked. More complex unclassified CSS
  remains content rather than being silently exempted. No new dependency,
  detector, prompt, schema or UI change. The stored/copied serialization
  is unchanged; hard rejection still precedes contextual review.
- Final targeted checks: 35 real API/worker, effective deployed-mapping
  and contextual-format tests; 577 neighboring A06/markup/placeholder
  tests. Positive/negative cases include EN/RU/ES HTML and Markdown,
  metadata, plain and encoded foreign comments, hidden blocks, attribute
  text and invalid locale metadata, CSS text values, unused/duplicate
  references, link titles, fence metadata and nested image content.
  Attached-artifact UI/Copy test passed.
- Both archived live sets replayed without provider calls: 98 texts
  and 104 gap descriptions. Both complete browser suites passed on
  final imported source hashes (ProposalAI 12/12, Client Update Writer
  7/7); the earlier iteration passed too. Isolated ledger: 88 fake calls,
  no live calls, temporary services stopped. Doctor, config, architecture,
  docs and generated docs passed with local LiteLLM cost map.
- Historical regression run: 8,198 passed, 12 skipped, 435 deselected.
  Four runner failures are the same baseline environment failures
  recorded in round 19. Two review subprocess cases initially lacked
  the local source import path; both passed on the targeted rerun
  (8,200 successful cases total across that set). The broad run began
  before the final image-source supplement; the affected 35 workflow
  cases and 577 A06/markup cases above were rerun on final sources.
  No new functional failure. No new paid acceptance series.

### Review round 21 — CSS metadata projection and ProposalAI recovery dependencies

Confirmed both remaining defects on dd9d56e7:
1. `_CSS_SIMPLE_DECLARATION` in `packages/backend/platform-actions/src/anytoolai_platform_actions/structured_llm/cross_validation/_markup.py` rejected multi-value/function CSS declarations (`font-family: Arial, sans-serif;`, `margin: 0 auto; padding: 12px 24px;`, `margin: 0 0 10px;`, `color: rgb(0, 0, 0);`), treated every quoted CSS string (including `font-family: 'Times New Roman';`) as authored text, and appended raw `<style>` block text directly to `all_parts`.
2. `proposalAiDefinition.languageCorrection` in `apps/web-mirror/src/products/proposalAi/ProposalAIProduct.tsx` omitted transitive recovery inputs (`taskText` for `detect_gaps`; `freelancerPositioning` and `profileLanguage` for `compose_persuasive_text`), leaving `ProductRunPage` blocking valid missing-task / missing-profile recovery edits.

Implementation:
- Added a zero-dependency W3C CSS Syntax Module Level 3 tokenizer/parser and role-based authored-content extractor in `packages/backend/platform-actions/src/anytoolai_platform_actions/structured_llm/cross_validation/_css.py`, wired into `_markup.py` for both `style="..."` attributes and `<style>...</style>` blocks (with HTML entity unescaping and unclosed `<style>` flushing).
- Kept a fail-closed policy: CSS comments, CSS escape-decoded strings in authored/custom/unknown roles (e.g. `content`, `list-style-type`, `quotes`, custom properties, `var()` fallbacks), non-metadata attribute selectors, non-locale `:lang(...)`, non-ASCII unquoted idents, and malformed CSS remain validated; only syntactically valid structural CSS metadata (valid `url(...)`, `font-family`/`font`, `@font-face` `src` `local()`/`format()`/`tech()`, ASCII OpenType tags, ASCII `grid-template-areas`, `@charset`, `@property` `syntax`, and metadata attribute selectors) is excluded. No detector, prompt, schema, or dependency changes.
- Expanded `proposalAiDefinition.languageCorrection` dependency closures in `apps/web-mirror/src/products/proposalAi/ProposalAIProduct.tsx` to match `proposal_ai/workflows.yaml`: `detect_gaps` depends on `["taskText", "freelancerPositioning", "profileLanguage"]` and `compose_persuasive_text` depends on `["taskText", "freelancerPositioning", "language", "profileLanguage"]` (`tone` remains non-invalidating).
- Verification:
  - Backend pytest across `test_css_language_extraction.py` (62 cases), `test_contextual_language_review.py`, `test_cross_validation.py`, `test_contextual_review_deployment.py` (including 42-case EN/RU/ES × HTML/Markdown × 7 CSS styles + paired negative controls), `test_proposal_ai_a06_path.py`, `test_client_update_writer_bundle.py` (including 10 end-to-end Prepaid CSS cases), and `test_proposal_ai_bundle.py`: **3,159 passed, 0 failed**.
  - Frontend `tsc --noEmit` and Vitest (`apps/web-mirror`, including new ProposalAI recovery-dependency invalidation/reversion tests): **42 test files, 1,293 passed, 0 failed**.
  - Ruff check on new/modified CSS files: **0 errors** (and 0 errors on modified lines in `_markup.py`, `test_contextual_review_deployment.py`, `test_client_update_writer_bundle.py`).
  - `doctor`, `validate-configs`, `validate-architecture`, `validate-docs`, and `generate-docs --check`: passed. No new paid live provider calls were made.

### Review round 22 — fail-closed CSS allowlist, cross-version HTMLParser close, and standalone foreign greetings

Confirmed all five findings on 07e894d2:
1. `_css.py` defaulted to allowing arbitrary ASCII identifiers and unknown/custom properties, dropping unquoted prose in `--note` / unknown properties and text-bearing `@counter-style` `suffix` identifiers.
2. `_css.py` module docstring contained `custom/unknown`, tripping `test_litellm_model_strings_only_in_provider_config`.
3. Windows CI (Python <= 3.12.11) `HTMLParser.close()` does not flush unclosed `<style>` `cdata_elem` data out of `self.rawdata`, dropping unclosed `<style>` content on Windows.
4. `_brief_fragment_conflicts` in `_language.py` allowed standalone 1-word foreign greetings from `_ADDRESS_GREETINGS` (e.g., `Hola:\n\n...`, `Hola. ...`) under the `< 2` word / confidence exemption.

Implementation:
- Replaced the default-allow CSS identifier check in `_css.py` with a strict closed-allowlist fail-closed design: closed W3C CSS property set, closed W3C CSS unit set, closed CSS keyword + named-color vocabulary, closed web-safe/system font-family set, closed CSS function set, closed HTML/SVG tag and CSS pseudo sets, strict single-token `.class`/`#id` checks (no escaped whitespace), non-lexical primitive-only exemption for custom properties (`--*`), and closed structural at-rule set (`@counter-style` and unknown at-rules fail closed with CSS-escape-decoded value extraction). Removed the provider-like docstring phrase.
- Updated `_HtmlLanguageExtractor.close()` in `_markup.py` to drain any remaining `self.rawdata` when `self.cdata_elem` is still active after `super().close()`, guaranteeing identical unclosed `<style>`/`<script>` retention across Python <= 3.12.11 (Windows CI) and >= 3.12.12.
- Added `_GREETING_LANGUAGES` and `_known_greeting_conflicts` at the start of `_brief_fragment_conflicts` in `_language.py` to reject standalone foreign greetings from `_ADDRESS_GREETINGS` while preserving native cross-language homonyms (e.g., Dutch/Norwegian `Hallo`, Catalan `Hola`, Romanian `Salut`).
- Verification:
  - Ruff check on `_css.py`, `_language.py`, `test_css_language_extraction.py`, `test_contextual_review_deployment.py`: **0 errors**.
  - Architecture + DEV-771 backend pytest suites (`tests/architecture/`, `test_css_language_extraction.py`, `test_contextual_language_review.py`, `test_cross_validation.py`, `test_contextual_review_deployment.py`, `test_proposal_ai_a06_path.py`, `test_client_update_writer_bundle.py`, `test_proposal_ai_bundle.py`): **3,446 passed, 0 failed**.
  - `packages/backend/product-platforms/freelancer-suite/tests/`: **1,770 passed, 0 failed**.
  - `doctor`, `validate-configs`, `validate-architecture`, `validate-docs`, and `generate-docs --check`: passed.

### Review round 23 — two-pass CSS declared-symbol resolution and contextual short-fragment review

Confirmed both P2 findings on `5941da25`:
1. The strict closed CSS allowlist rejected legitimate stylesheet-declared identifiers referenced by their paired styling properties (e.g., `@keyframes fadeIn { ... } p { animation: fadeIn 1s ease-in-out; }`), and `_consume_numeric_token` stored only the unit suffix (`"s"`) instead of the full dimension text (`"1s"`). In addition, `@layer` statement preludes accepted multi-word prose and unrecognized block at-rules dropped their prelude text.
2. `_known_greeting_conflicts` only covered the finite 7-UI-language `_GREETING_LANGUAGES` table, allowing foreign 1-word greetings outside that list (e.g., `Hoi:`, `Hej`, `Merhaba`) to pass under statistical detector abstention.

Implementation:
- **Two-pass CSS declared-identifier symbol table (`_css.py`, `_markup.py`)**:
  - Added `_CssDeclaredSymbols(keyframes, font_families, containers, counters)` and Pass-1 collectors (`collect_css_symbols`) across `<style>` blocks and inline `style="..."` attributes within the same HTML document (`_HtmlLanguageExtractor.close()`), preserving the Python <= 3.12.11 unclosed `<style>` draining fix.
  - Added role-scoped validation for `@keyframes`/`@-webkit-keyframes` (`animation`, `animation-name`, `-webkit-animation`, `-webkit-animation-name`), `@font-face` (`font-family`, `font`, `local()`), `container-name`/`container` (`@container`), `counter-reset` (`counter-increment`, `counter-set`), strict `@layer` identifier chains, `@scope` preludes, and fail-closed prelude extraction for unrecognized/text-bearing block at-rules (`@counter-style`, `@unknown`). Cross-role reuse (e.g. `@keyframes fadeIn` used in `color: fadeIn`) and undeclared identifiers continue to fail closed.
  - Preserved full numeric+unit dimension values (`1s`, `0.5s`) in `_CssToken.value` with a separate `_CssToken.unit` field.
- **Contextual review for unconfirmed 1-word short fragments (`_language.py`, `contextual_review.py`, `executor.py`, schema & prompt)**:
  - Added `review_kind: Literal["grounded_literal", "short_fragment"] = "grounded_literal"` on `DisputedLiteral` and `"expected_language"` to `configs/kernel/schemas/language_literal_review_output.schema.json` plus explicit per-`review_kind` instructions in `configs/kernel/products/kernel_demo/prompts/language_literal_review.v1.md`.
  - Updated `require_affirmative_review` (and `executor.py`) to require `"neutral_data"` exclusively for `grounded_literal` and `"expected_language"` exclusively for `short_fragment` (zero cross-role leakage).
  - Updated `require_language` so standalone 1-word passages and opening 1-word clauses without local target-language support (and not in native `_GREETING_LANGUAGES`) route through `ContextualReviewRequired(review_kind="short_fragment")`, failing closed in direct validation and requiring affirmative `"expected_language"` review in the executor while adding zero reviewer calls for known native greetings or locally supported words.
- Verification:
  - Ruff check on `_css.py`, `_language.py`, `contextual_review.py`, `executor.py`, `test_css_language_extraction.py`, `test_contextual_language_review.py`, `test_contextual_review_deployment.py`: **0 errors**.
  - Full architecture + platform-actions + deployment + API/worker suites (`tests/architecture/`, `packages/backend/platform-actions/tests/`, `tests/test_contextual_review_deployment.py`, `tests/test_proposal_ai_a06_path.py`, `apps/platform-api/tests/test_client_update_writer_bundle.py`, `apps/platform-api/tests/test_proposal_ai_bundle.py`): **4,882 passed, 7 skipped, 0 failed**.
  - `packages/backend/product-platforms/freelancer-suite/tests/`: **1,770 passed, 0 failed**.
  - `doctor`, `validate-configs`, `validate-architecture`, `validate-docs`, and `generate-docs --check`: passed. No new dependencies or paid live calls.

### Review round 24 — declared multiword CSS `@font-face` family names

Confirmed the single remaining P2 finding on `1d50e417`:
- `_declared_font_face_family` restricted `@font-face { font-family: ... }` to single whitespace-free `_ASCII_IDENT` tokens, rejecting valid declared multiword font families (e.g. `@font-face { font-family: "Brand Sans"; src: url("https://example.com/font.woff2"); } p { font-family: "Brand Sans", sans-serif; }`) in RU/EN/ES HTML and Markdown outputs.

Implementation:
- Replaced `_declared_font_face_family` with unified W3C CSS Fonts `<family-name>` parsing (`_parse_font_family_name` + `_parse_quoted_font_family`) supporting both quoted multiword ASCII names (`"Brand Sans"`, `"Source Serif Custom 4"`) and valid unquoted identifier sequences (`Brand Sans`), normalizing both forms identically across `@font-face { font-family: ... }`, `src: local(...)` (quoted and unquoted), `font-family:`, `font:` shorthand, `var(--..., ...)` fallbacks, and cross-block `<style>` + `style="..."`.
- Hardened Pass-1 `@font-face` symbol collection (`_collect_font_face_family`) so a declared family name is registered only when the `@font-face` rule also includes a structurally valid `src` descriptor backed by a valid external `url(...)` or known system `local(...)` font. Undeclared multiword families, `@font-face` rules without valid `src`, circular self-only `local(...)`, sentence punctuation, non-ASCII prose, and cross-property reuse (`color: "Brand Sans"`) continue to fail closed.
- Verification:
  - Ruff check on `_css.py`, `test_css_language_extraction.py`, `test_contextual_review_deployment.py`: **0 errors**.
  - Targeted CSS + greeting + contextual review + deployed Prepaid + API/worker suite: **518 passed, 0 failed**.
  - `tests/architecture/`: **248 passed, 0 failed**.
  - `packages/backend/product-platforms/freelancer-suite/tests/`: **1,770 passed, 0 failed**.
  - `validate-configs`, `validate-architecture`, `validate-docs`, and `generate-docs --check`: passed. No new dependencies or paid live calls.

### Review round 25 — full explicit output-language recovery UI and clause-wide short-fragment review

Confirmed both P2 findings on `e3e032b4`:
1. `apps/web-mirror/src/products/shared/OutputLanguageField.tsx` aliased `OutputLanguage` and its `<Select>` options to the 7 host UI `LOCALES`, leaving users unable to select non-UI backend-supported languages (such as `nl`, `sv`, `tr`) after `language_source_unresolved`.
2. `require_language` in `packages/backend/platform-actions/src/anytoolai_platform_actions/structured_llm/cross_validation/_language.py` enabled `check_unconfirmed` only on `is_opening and clause_idx == 0`, allowing unconfirmed 1-word foreign closing and middle clauses (e.g. `Please confirm the payment currency; merci.`, `, Danke,`) to bypass contextual review across Prepaid and both ProposalAI paths.

Implementation:
- **Decoupled explicit output languages (`outputLanguages.ts`, `OutputLanguageField.tsx`)**:
  - Added closed 76-code `OUTPUT_LANGUAGE_NAMES` / `OUTPUT_LANGUAGES` / `isExplicitOutputLanguage` (matching `_SUPPORTED_LANGUAGE_CODES` and both product input JSON schemas 1-for-1, using canonical native endonyms with `<option lang={code}>`) while keeping host UI `LOCALES` untouched at 7.
  - Added schema-drift and cross-layer contract tests in `apps/web-mirror/test/outputLanguage.test.tsx` and `tests/architecture/test_web_renderer_output_contracts.py`, plus non-UI language selection/recovery/replay coverage in `ProposalAIProduct.test.tsx`, `ClientUpdateWriterProduct.test.tsx`, and `proposalAiInputRecovery.test.ts`.
- **Clause-wide unconfirmed short-fragment review (`_language.py`, `contextual_review.py`, `language_literal_review.v1.md`)**:
  - Removed the opening-clause-only restriction so every independently separated clause (opening, middle, closing) and independent quote runs `_unconfirmed_short_fragment` uniformly in `require_language`.
  - Shared `_collect_source_grounding` across `grounded_literal` and `short_fragment` so source-grounded 1-word clauses (e.g. tool/proper names such as `Figma` in `Please share the files (Figma).`) carry exact source provenance and allow `neutral_data` or `expected_language`, while ungrounded `short_fragment` items remain strictly `expected_language`-only (never `neutral_data`) and `grounded_literal` items remain strictly `neutral_data`-only.
  - Updated `test_same_language_clauses_and_token_joiners_are_preserved` (`Hola, Elena: ...`) with explicit declared-name provenance (`sources=("Client name: Elena.",)`) and added opening/middle/closing clause regression tests across `test_css_language_extraction.py`, `test_contextual_language_review.py`, `test_contextual_review_deployment.py` (all 3 deployed workflow mappings), and `test_client_update_writer_bundle.py` (real Prepaid API/worker).
- Verification:
  - Ruff check on all modified Python files: **0 errors**.
  - Full architecture + platform-actions + deployment + API/worker suite (`tests/architecture/`, `packages/backend/platform-actions/tests/`, `tests/test_contextual_review_deployment.py`, `tests/test_proposal_ai_a06_path.py`, `apps/platform-api/tests/test_client_update_writer_bundle.py`, `apps/platform-api/tests/test_proposal_ai_bundle.py`): **4,959 passed, 7 skipped, 0 failed**.
  - `packages/backend/product-platforms/freelancer-suite/tests/`: **1,770 passed, 0 failed**.
  - Frontend `@anytoolai/web-mirror` (`typecheck`, `lint`, `test`, `build`): **43 test files, 1,452 passed, 0 failed**; Next.js production build succeeded.
  - `doctor`, `validate-configs`, `validate-architecture`, `validate-docs`, and `generate-docs --check`: passed. No new dependencies or paid live calls.

### Review round 26 — validate reviewer role type before set membership

Confirmed the single remaining P2 finding on `a2c746ee`:
- `require_affirmative_review` in `packages/backend/platform-actions/src/anytoolai_platform_actions/structured_llm/contextual_review.py` checked `decision["role"] not in allowed_roles[decision["id"]]` without first verifying `type(decision["role"]) is str`. When a reviewer response contained valid JSON with an unhashable `role` (`[]` or `{}`), `frozenset` membership raised `TypeError` instead of `StructuredOutputValidationError` (`review_rejected()`), bypassing `except StructuredOutputValidationError` and debug-artifact finalization in `StructuredLlmActionExecutor.execute`.

Implementation:
- Added `type(decision["role"]) is not str` before `decision["role"] not in allowed_roles[decision["id"]]` and `not isinstance(raw, str)` before `len(raw) > MAX_REVIEW_CHARS` in `require_affirmative_review`, matching the existing strict `type(decision["id"]) is not int` guard.
- Added unit regression coverage in `packages/backend/platform-actions/tests/test_contextual_language_review.py` for non-string/unhashable `role` (`[]`, `{}`, `["neutral_data"]`, `{"value":"neutral_data"}`, `null`, `true`, `1`) and `id` (`[]`, `{}`) across both integer counts and `DisputedLiteral` (`grounded_literal`, `short_fragment`), plus an executor-path test `test_deployed_contextual_gate_rejects_non_string_reviewer_role` in `tests/test_contextual_review_deployment.py` verifying `StructuredLlmActionExecutor.execute` raises `StructuredOutputValidationError(reason="contextual_language_review_not_confirmed")` instead of `TypeError`.
- Verification:
  - Ruff check on `contextual_review.py`, `test_contextual_language_review.py`, `test_contextual_review_deployment.py`: **0 errors**.
  - Pytest on `test_contextual_language_review.py`, `test_contextual_review_deployment.py`, `test_css_language_extraction.py`, `tests/architecture/`, and `apps/platform-api/tests/test_client_update_writer_bundle.py`: **1,247 passed, 0 failed**.
  - `validate-configs`, `validate-architecture`, `validate-docs`, and `generate-docs --check`: passed. No new dependencies or paid live calls.

### Prepaid paragraphs and lists

The Prepaid A06 configuration opts into backend formatting for HTML and Markdown. The executor sends a copy of the input with `format=plain_text` to the existing prompt and retains the requested delivery format for validation. A normal A06 run can therefore still select the Prepaid prompt in Atom Lab and request model-authored HTML.

Semantic attempts and final persistence prepare the same canonical text from the raw provider response. The formatter accepts paragraphs and ordinary lists and preserves literal payment text through serialization. Both the output schema and the caller's length limit apply to the delivered string. An invalid attempt keeps the original response available for diagnostics. Stored workflow results use their existing read path.

The API/worker regression starts a Prepaid job with a 160-character limit. Its first response has 159 characters and produces 178 characters of HTML or 163 characters of Markdown. The recorded second generation either supplies a shorter message or exhausts the validation budget. The success case compares the action artifact, workflow artifact and repeated result API reads; the failure case verifies absence of a published result. The formatted-result web test also exercises copying the canonical string.

Verification: 4,879 backend regression tests passed; the 25 PostgreSQL-only cases were skipped because the maintenance database URL was unavailable. The expanded HTML/Markdown length matrix separately passed all four cases. All 249 architecture tests, the web component's formatted-result copy test, config/architecture/docs validation and generated-doc checks passed. Workflow runs used the real API, worker and SQLite with controlled provider responses.

### Prepaid HTML agreement clause numbers

Preserve the parsed ordinal of each ordered list item during HTML serialization. Verify gaps, repeated and decreasing ordinals, nested and sequential lists, and the final character limit through the Prepaid API and worker.

The Prepaid workflow ran with SQLite and controlled provider responses. For clauses 1 and 3, the result API returned the exact 204-character HTML including `<li value="3">` at a limit of 204. At 203 the worker exhausted validation retries and published no artifact. The adjacent backend suites passed 1,200 tests. Fourteen PostgreSQL matrix cases were skipped because the test database URL was unset. The web formatted-result copy test also passed.

### Source evidence, short clauses and Atom Lab HTML

Check the language inferred from technical profiles, tasks and payment notes against the words that carry authored language. Route independently separated uncertain phrases through the existing contextual review. In generic A06 HTML, distinguish validated attribute and CSS roles from authored text. Exercise the product mappings, Atom Lab admission through result retrieval, and the recorded EN/RU/ES acceptance outputs before reviewing the complete comparison.

The source selection probe covered 1,012 technology-heavy variations in English, Russian and Spanish. It selected the expected language in 261 cases and requested explicit selection in 751. Replaying the archived 30 ProposalAI and 19 Prepaid results through the updated mapped validators produced no hard failures. Twenty proposal texts required contextual adjudication in this replay. The two Atom Lab prompt modes returned the original Russian HTML in API/worker tests. All 1,452 web-mirror tests passed.

Independent review on `744fe098` reproduced three problems. A French closing reached the English publication path, disagreement with the multilingual segmenter blocked the ordinary English bakery smoke input, and valid CSS Grid placements failed in Atom Lab. The follow-up checks independent text samples when the segmenter disagrees. Short phrases retain their original case for validation. A field made entirely of disputed fragments needs an affirmative authored-language decision of its own. Grid placement and shorthand values now share the same role checks as the corresponding line and area declarations.

The original bakery input succeeded through the worker and result API with automatic language selection. The French closing produced a contextual review and no result in either product with a rejecting reviewer. The updated technical-source probe produced 273 correct selections and 739 requests for explicit language. Replaying the archived outputs required contextual review for 21 proposals and one Prepaid message. All 30 gap sets passed directly. These replays used recorded generation outputs and did not call a live reviewer.

The review of `78ad13f3` found an English payment clause embedded in Spanish notes, an isolated Spanish word accepted in an English answer, and valid generic Atom Lab answers exhausting retries. Source selection now checks for conflicting passages before accepting the majority language. The mixed example stopped before the relevant generation call in Prepaid and ProposalAI. Isolated disputed words use the same affirmative decision as phrases.

Language-enabled Atom Lab A04 and A06 can request adjudication with the model, effort and physical-call budget saved at admission. API/worker tests cover both prompt modes, approval, rejection, exhausted budgets, definition drift and jobs queued before the change. The original fake product workflow and the Prepaid formatted-length boundary also passed.

Review of `87e6ff4d` found that Atom Lab history counted generation and adjudication as a single transport attempt when both had index one. Grouping transport attempts by their recorded purpose preserves each send. Historical rows without a purpose count as generation. API and worker checks cover successful and failed adjudication, validation retries and legacy history.

Review of `6ad8ed5f` reproduced a reporting error in both product evaluations. A successful run can contain a generation call and a reviewer call using different models. The collectors now use generation rows to identify the selected model and reasoning effort, and compare review rows separately with the saved reviewer configuration. The report includes every call in usage and cost. Two API/worker runs with the deployed product definitions and controlled provider responses produced ledger rows that passed with the expected reviewer settings. Removing or changing those settings left the review evidence unverified.

The next review exercised the acceptance command across several runs. A series could count results from different reviewers, and a transport failure could lose its known generation configuration and disappear from the failure count. The series now checks reviewer identity across reviewed runs. Failed generation attempts retain their attributable configuration. The ProposalAI collector also passes the explicit profile language to the API, includes it in the approved case hash, and uses it when assessing gap descriptions. The original `Shopify` profile reached a saved result through both direct submission and the collector.

### Freeze contextual reviewer definitions in product evaluations

Collect the worker's prompt and verdict schema fingerprint for reviewed sessions in both product evaluation tools. Verify unchanged definitions, prompt-only drift, schema-only drift, and historical evidence with and without adjudication. The false rejection of a Spanish Prepaid request is accepted for internal testing. The measured Spanish baseline remains two deliveries in three attempts.

In four isolated containers using the Spanish live run's worker image, the original and repeated probes returned the same digest. Changing only the reviewer instructions and changing only the verdict schema each produced a different digest. The ProposalAI acceptance command and Client Update Writer report reject both types of mixed evidence. The latter also rejects resuming the original collection against either changed definition.

A three-attempt report with two deliveries and one UI failure also needs the failed attempt's reviewer revision when adjudication ran. With that evidence the original two-of-three threshold applies. Without it the report remains pending. Generation-only failures retain their original treatment.

Independent review reproduced a false pass when a failed delivery claimed the frozen reviewer but its physical call contradicted the model or effort. The report now checks the call's recorded policy, routing alias, model, effort and purpose for undelivered attempts too. An attributable transport failure still counts as a failed delivery.

Both product workflows recorded the requested reviewer alias and no response effort on an actual controlled transport timeout. The collectors attribute this failed attempt to its frozen route, while a successful call still needs observed effort. A run claiming adjudication needs a corresponding review call. An ambiguous call purpose or contradictory reviewer identity leaves the attempt unverified.

### Recover an interrupted source deployment

Keep the queue drain that protects jobs admitted against the previous workflow schemas. If a redeploy finds queued work, allow its existing worker container to finish it before starting the candidate. Exercise a stopped worker, an empty queue, and recovery failure. Verify the separate offline ProposalAI language finding on both the merge base and reviewed head.

The original rollout check protected queued input such as `km-KH`, admitted by the previous API but rejected by the new registry. During recovery the runner starts only the existing worker by container ID if there is nonterminal work. An isolated Compose reproduction with PostgreSQL 18 and a test worker first timed out with a queued job, then drained that job with the same container and left the API and worker stopped before candidate startup. Sixty focused runner tests passed.

On both the merge base and the reviewed head, the offline ProposalAI detector labels “Няма данни за опит с платформата за онлайн магазини.” as Russian. The base already flagged this as a wrong-language gap for an explicit evaluation expectation of Bulgarian. DEV-771 also applies the check to the profile language selected in the input. Replaying the same output with Terra and Sol model names gave identical formal verdicts. This limitation belongs to the evaluator and persists across model switches.

### Manual confirmation for ambiguous Cyrillic evaluation output

Exercise the ProposalAI acceptance command with the reported Bulgarian gap, both an explicit profile language and the historical suite expectation. Keep the body and gap targets independent. Use the existing manual language criterion when a script-only Russian guess cannot rule out the requested Cyrillic language. Recheck legacy fixtures, explicit mismatches and both answers to the manual question.

Both Bulgarian gap cases initially failed with a wrong-language verdict. After the change the CLI reports pending until a reviewer answers, passes on confirmation, and fails on rejection. A separately detected English gap still fails against a Bulgarian target. Both product evaluation suites passed all 560 tests, including their historical acceptance fixtures.

Independent review reproduced the same false rejection for Catalan and Afrikaans gaps. The Latin word lists cover seven languages. For another Latin target, a same-script guess now requires the existing manual verdict. Tests retain the Cyrillic-versus-Latin mismatch controls in both directions.

The runtime accepts Norwegian `no` alongside `nb` and `nn`. Checking only the Latin codes enumerated by Lingua omitted this alias. The acceptance command now asks for confirmation on `no-NO`, and the regression covers both human answers.

The agreed offline acceptance rule supersedes the script-based exceptions above. For each proposal or gap with a known target, use the existing automatic checks for Russian and the seven languages with word lists. Every other target requires a human language verdict, even when the text uses a different script. Exercise the reported Greek example, mixed paragraphs, and independent gap checks, then replay the historical ProposalAI series.

When a suite omits the gap language, ask the reviewer to compare delivered descriptions with the freelancer positioning. An empty gap list requires no language decision for gaps.

### Paid recovery with a different visible draft

Keep the restored request as the source of a terminal language rejection. Show inline guidance when its field on the visible form still matches the rejected input. Otherwise show the existing localized failure message and preserve the draft. Check missing, edited and matching drafts, including editing back to the rejected values. The paid ProposalAI component tests reproduced two silent failures before the fix and passed all three cases afterward.

### ARIA roles in the A06 language check

Use the concrete roles from WAI-ARIA 1.2, DPUB-ARIA 1.1 and Graphics-ARIA 1.0 as structural tokens in HTML role attributes and CSS attribute selectors. Preserve unrecognized tokens as authored text, including in mixed lists. Only the language check reads this projection. The published HTML retains its original spelling and spacing.

On a local Atom Lab HTTP server with a real worker, an isolated SQLite database and fixed provider responses, the parent revision published the reported Spanish phrase in a Russian HTML result. With the fix, the original and mixed-role reproductions ended in failure after two attempts and the history API returned no result. Plain text, valid roles in RU/EN/ES HTML, raw HTML in Markdown, and an unknown Russian value passed. The mixed Markdown control also failed as expected.

The neighboring A06, CSS, contextual review, Atom Lab execution and history suites passed 3,365 tests. Replaying the historical inputs and delivered outputs matched the prior decisions on 30 ProposalAI gap sets, 30 proposals and 18 Prepaid texts. A separate attempt to generate through the configured external provider stopped at HTTP 401 before model output was available.
