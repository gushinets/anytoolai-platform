# DEV-771: output language validation

- State: active
- Owner: agent
- Created: 2026-12-06
- Last updated: 2026-12-06
- Review date: 2026-12-07
- Next action: resolve baseline environment blockers and verify clean live deployment; then run independent acceptance series.
- Blocker: baseline environment runner failures, clean committed source revision and independent live acceptance remain.
- Base revision: b528197fa9e91c142ea7d57ebb26cd9c1ba5e07a
- Goal: reject wrong-language ProposalAI gap descriptions and proposal text, and Prepaid messages before publication.
- Contract: explicit A06 language wins over source language; only positively low-information sources may use a fallback. Proposal gap language follows the profile, missing-input notices may use the task. Prepaid fallback is the submitted UI locale, then English.
- Scope: preserve A04 evidence grounding, A06 format and numeric checks, existing retries, and behavior of non-opted-in workflows.

## Implementation and verification

- [x] Calibrate language identification on short/long and multilingual samples.
- [x] Add shared validation, typed input options and regression tests.
- [x] Wire product workflows/prompts and Prepaid locale serialization.
- [ ] Run local regression and repository checks.
- [ ] Verify independent live acceptance series with deployed revision and ledger evidence.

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
- The independent provider acceptance series has not been executed. The local baseline is not
  green and the live collector requires a clean committed source revision. Do not count any
  fake-provider runs as live acceptance or mark the issue Done.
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
