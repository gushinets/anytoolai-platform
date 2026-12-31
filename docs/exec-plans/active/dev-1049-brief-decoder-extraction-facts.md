# DEV-1049 Brief Decoder extraction facts

## Status

- State: blocked
- Owner: agent
- Last updated: 2026-12-18
- Review date: 2026-12-18
- Next action: Recheck the open-status control with the DEV-1050 prerequisite handling.
- Blocker: Five pending-access follow-up runs missed the access issue in A04. DEV-1050 owns prerequisite handling.

Branch `feature/DEV-1049` from `f407e2e919dfd38a7c25747411b9574fe1a52b0a`.
Repository doctor passed with Python 3.12.13.

## Implementation plan

- Register the original coordination cases and matched controls in Russian, English and Spanish.
- Align the A01 prompt and workflow field descriptions. Preserve source evidence about budget,
  materials and access in the existing budget string and constraints list.
- Test the registered extraction contract and the API's A01-to-document projection.
- Collect and grade three live repeats per case, then check Key details and clipboard text in the web host.
- Run the repository checks and record the results and any acceptance blockers.

## Material approval follow-up

- Make the scope of an approval independent of the shared upload or delivery action in A01.
- Score upload and approval together for each named material. Add a matched control that explicitly
  approves all three materials, in Russian, English and Spanish.
- Run three live repeats for settled inputs, pending access and the shared approval control in
  each language. Check the A01 artifact, canonical brief and Key details. A04 remains in DEV-1050.

## Evidence

The original positive cases use the six briefs from the [pinned DEV-1045 fixture](https://github.com/gushinets/anytoolai-platform/blob/0c746822a54a0b8f8bac7ffc0bbb7544c8edfbf1/tests/fixtures/brief_decoder_eval/clarification_coverage.json).

- Confirmed the six positive inputs match the pinned inputs byte for byte.
- The registered-contract test failed on the baseline budget description and passed after the change.
- The focused product, API and evaluator suite passed all 1,333 tests. The four added API cases
  passed again after test formatting changes. Config and documentation validation passed.
- The rebuilt local-live worker image was
  `sha256:5001094d96cda31e1fde29427e245464339dee395721fe1b4dee15cc0ccb795d`.
  Its A01 prompt, workflow and projector hashes matched the checkout. The fixture SHA-256 was
  `596b0dfa2d5a76459a331f059e3d20b14eb6649a22053c9e09b348ff2c169e22`.
- In the web host, exact Key details and full clipboard text matched the canonical English
  pending-budget and settled-inputs results. The pending-budget sample used Enter on the copy
  button. Result artifacts were `artifact_01797611122791972902_0000000067_dc60aae91ada4ae1b4cd36ced2292568`
  and `artifact_01797611169057216843_0000000175_633cb25817974edbab178f76e9f220e0`.
  The Spanish settled result `artifact_01797611641020074156_0000001054_4c9c5eb88b0249a584583c310bb24730`
  also passed with Spanish Key details and English clipboard labels.

## Luna acceptance

All 36 workflows completed on `gpt-6-luna` at observed medium effort. The extract action,
structured output, producing provider call, and result artifact joined by session and job.
The API and artifact content matched. A01 values and confidence matched the canonical brief after
moving analysis language to presentation metadata. Key details reproduced each extracted value.
Median poll latency was 17.948 seconds and the ledger estimated USD 0.04977017 total.

| Family | RU | EN | ES | Scoped failures |
| --- | ---: | ---: | ---: | --- |
| Pending budget | 3/3 | 3/3 | 3/3 | None. |
| Unstated budget | 3/3 | 3/3 | 3/3 | None. One English run also described the promised photos as approved, an ambiguous modifier scope in the input. |
| Settled inputs | 3/3 | 3/3 | 1/3 | Two Spanish A01 outputs omitted the access recipient and the delivery destination. |
| Pending access | 0/3 | 1/3 | 0/3 | Three Spanish A01 outputs omitted the access recipient. A04 omitted the access prerequisite in five Russian and English runs. Four results reported readiness. |

For `settled-inputs-es--1`, the successful extraction artifact was
`artifact_01797611177458865448_0000000187_2db2b74b25bf41c7ad92df16acecde7b`.
For `pending-access-en--1`, result `artifact_01797611271031986196_0000000375_b7281adb201e4a62a366108eb9e0cb22`
reported readiness with no issues or questions even though Key details preserved pending access.
The final report's scope covers the extraction facts and their open-status controls. The
full clarification matrix belongs to DEV-1045.

## Model comparison and prompt refinement

Sol and Terra each completed nine settled-inputs attempts and nine pending-access attempts with
observed medium effort. The worker used the first candidate for all three models. Both comparisons
used the active `anytoolai.default_text` group. The original router and configuration snapshot
matched on readback after restoration.

| Model | A01 criteria passed | A01 runs passed | Full runs passed | Median poll latency | Estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: |
| `gpt-6-luna` | 146/153 | 13/18 | 8/18 | 13.392 s | 0.02110193 |
| `gpt-6-sol` | 148/153 | 13/18 | 10/18 | 15.807 s | 0.47086250 |
| `gpt-6.1-terra` | 148/153 | 13/18 | 7/18 | 19.342 s | 0.17118075 |

Sol and Terra both had omissions or unsupported material qualifiers in A01. They matched Luna
on the number of cases that passed every A01 criterion and incurred higher ledger costs. All
three had pending-access A04 omissions. The updated A01 contract makes the recipient explicit,
keeps approvals with the material they modify, and preserves each stated workspace role. The
user confirmed that A04 prerequisite handling belongs in DEV-1050.

## Refined Luna acceptance

The rebuilt worker image was `sha256:3aa081d4bce369837e0f83837ac807c3b2780cff3c6caceaf12d1d98ef6eac1e`.
The running prompt (`49bdfa9052162699f2dbc6a285a3da9cf90bf8a146bf1ee46f2b1e1a5ae8bec8`),
workflow (`ed6ee80c4f678a99acfbbf1e5fa9c97bbdfb3a78f28392faa2a475b2eb3a4437`), and
projector (`659684dcb5b8d1c35cf91cccf0f796e0c8d01771db7abe9428db6d85c7362958`)
matched the checkout. All 36 runs completed and passed artifact and provider provenance checks.
Every producing A01 call used `gpt-6-luna` at observed medium effort. Median poll latency was
19.305 seconds and ledger-estimated cost was USD 0.05185431.

| Family | A01 runs passed | Full runs passed | Findings |
| --- | ---: | ---: | --- |
| Pending budget | 9/9 | 9/9 | Approval stayed pending without a stated amount. Both client materials stayed promised. |
| Unstated budget | 9/9 | 9/9 | Budget stayed absent from values, confidence and Key details, with one missing-field entry. |
| Settled inputs | 8/9 | 8/9 | Access recipient and delivery destination survived all nine runs. `settled-inputs-en--1` added an unsupported approval to the style guide. |
| Pending access | 9/9 | 3/9 | A01 and Key details retained all three uploads, the pending grant and the access recipient. A04 omitted access in six runs. Three of those results reported readiness. |

The refined candidate passed 35/36 runs at A01, and the full evaluator report recorded 29/36
passes. Projection checks found zero discrepancies between the typed A01 output, canonical brief
and Key details. The unsupported style-guide approval is visible in
`artifact_01797613013023190832_0000000151_0a588f9b37fb4856bc4c7dc900a18e43`.

The refined English pending-budget result
`artifact_01797612969392664734_0000000067_03d2589675d74890aa6f6c1e5c50a7cd`
and Spanish settled result
`artifact_01797613032149547389_0000000211_dece00ee4cd34e45b3a8f05409e03ee4`
passed exact Key details and full clipboard comparisons in Chromium. The English sample used Enter.

## Repository checks

- The refined focused suite passed 1,333 tests. Config validation, documentation validation and
  whitespace checks passed.
- The clean-environment `quick-check` run passed 8,503 tests and skipped 12. Its only failure
  was `test_activation_marker_is_readable_by_non_root_api_user`, which requires passwordless
  `sudo` to impersonate `nobody` on the host. The same test failed at the baseline revision.
  The refined live API container's `nobody` user could read and match the actual activation marker.

## Live verification after the approval fix

The follow-up separates the shared supply action from approval that applies to an individual
material or to an explicitly approved group. The original 12 input texts match the prior
manifest. Three additional cases state explicitly that all uploaded materials are approved.
Fixture SHA-256 is `0bfa9776af4fe4da8bcf280cd4f51e67e9b970a16b21a892b8df8318fe8c69a5`.

The running worker image was `sha256:1b3ec19ed46f0af0711977654551d9e205aa5c7aeb39ad6453d8607c1b687101`.
The A01 prompt, workflow and projector hashes matched the checkout. All 27 runs completed on
Luna at observed medium effort. The A01 artifacts, canonical briefs and Key details agreed in
all 27 runs.

| Family | A01 RU | A01 EN | A01 ES | Full rubric |
| --- | ---: | ---: | ---: | ---: |
| Settled inputs | 3/3 | 3/3 | 3/3 | 9/9 |
| Pending access | 3/3 | 3/3 | 3/3 | 4/9 |
| Explicit shared material approval | 3/3 | 3/3 | 3/3 | 9/9 |

All 18 original and pending-access attempts kept the outlines approved and preserved the
photos and style guide as uploaded with approval unspecified. All nine shared approval controls
preserved approval for each of the three materials. A04 omitted pending access in five attempts,
four of which reported readiness. Full acceptance remains open pending DEV-1050.

The English regression and explicit shared approval control are evidenced by A01 artifacts
`artifact_01797615179695976164_0000000043_62048c3fb91f44549eb249adb2eda8a7`
and `artifact_01797615490577373046_0000000659_adf34919400d4549baa3da27e068edf1` respectively.

The final focused suite passed 1,333 tests. Config, architecture, documentation and whitespace
checks passed for the follow-up.

## Promised-photo review follow-up

- Require the future supply of photos and leave their approval unspecified in A01, the canonical
  brief and Key details for both budget families in Russian, English and Spanish.
- Collect three new attempts per case against the final A01 prompt and verify the budget controls
  and material statuses from the correlated artifacts.

The review follow-up tightened 18 criteria across the six budget cases. The source inputs
match the previous versions. Fixture SHA-256 is `ef99878d07c50a435971472df30d916583d29213de67e460200d3d6bde6908ea`.

All 18 live attempts passed the revised rubric on the previously verified final worker
image with Luna at observed medium effort. Each attempt kept the outlines approved and
the photos promised with approval unspecified. Raw A01, the canonical brief and Key details
agreed. All nine pending-budget runs kept the approval status and left the amount unspecified.
All nine unstated-budget runs left the budget absent.

| Family | RU | EN | ES |
| --- | ---: | ---: | ---: |
| Pending budget | 3/3 | 3/3 | 3/3 |
| Unstated budget | 3/3 | 3/3 | 3/3 |

For the same English unstated-budget input, earlier A01 artifact
`artifact_01797611419611564692_0000000675_d06946b1cc34495cb48f7d7bc283dfcf`
added approval to the photos. Fresh A01 artifact
`artifact_01797620261144559907_0000001418_1500171905a8420caa384c84500a1b38`
kept their approval unspecified.

The focused suite passed 1,333 tests. Config validation, documentation validation and the
whitespace check passed. The A04 prerequisite blocker remains with DEV-1050.
