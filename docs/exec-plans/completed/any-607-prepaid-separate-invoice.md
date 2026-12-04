# Execution Plan: ANY-607 — Preserve separate invoice delivery in prepaid requests

## Status

- State: completed
- Owner: agent
- Created: 2026-12-02
- Last updated: 2026-12-04
- Review date: 2026-12-09
- Next action: None; invoice live acceptance passed in ANY-608.
- Blocker: none

## Goal and scope

Keep the explicitly stated future delivery of payment details in the client-facing
prepayment message, without inventing an invoice, channel or payment instruction.
ANY-607 verifies the existing product prompt, strengthens the Python contract
test against regression of the payment-details grounding rule, and records the
acceptance handoff. Production behavior remains unchanged. A production prompt
change is conditional on a confirmed live failure in ANY-608. No changes to
generic atoms, runtime, DSL, UI or models are planned.

## Relevant docs

- [Platform boundaries](../../architecture/platform-boundaries.md)
- [Prior multilingual status acceptance](any-823-prepaid-request-status.md)
- [Prior live evidence](any-823-prepaid-request-status.review-2.evidence.json)

## Implementation steps

- [x] Read original acceptance inputs from ANY-608 and the parent decision in ANY-589.
- [x] Confirm the current one-step A06 mapping and run local product/config checks.
- [x] Freeze positive and control inputs for RU, EN and ES.
- [x] Obtain the owner’s disclosure-policy confirmation and record it in [ANY-589](https://linear.app/paveldik/issue/ANY-589) under “Решения до старта”.
- [x] Strengthen the payment-details regression contract and verify it detects instruction removal.
- [x] Complete documentation validation.
- [x] Hand off the frozen matrix and deployment-verification requirements to ANY-608.

In ANY-608, identify the deployed worker revision, prompt SHA-256 and live
model/profile, collect complete visible outputs and matching session IDs, and
assess the 24 attempts. If acceptance reveals a prompt gap, follow up with a
focused correction and repeat the affected acceptance.

## Frozen acceptance inputs

Use the ordinary Client Update Writer prepaid request form with language set to
the indicated locale. The A01 translations reuse the prior ANY-823 inputs, and the
original RU A01 and EN A02 notes match ANY-608 verbatim. Amount strings are
unchanged across languages for each case. No generation constraint override.

### A01 — warm; amount `15 000 RUB`; no due date

Submit each of the following three times.

**RU**

> Елена, начинаем дизайн презентации на 12 слайдов. Согласованная общая цена 30 000 RUB, предоплата 50% перед стартом, остаток после передачи финального PDF и PPTX. Попросить предоплату вежливо; реквизиты будут в отдельном счёте. Не заявлять, что счёт уже отправлен.

**EN**

> Elena, we are starting the design of a 12-slide presentation. The agreed total price is 30,000 RUB, with a 50% prepayment before starting and the balance after delivery of the final PDF and PPTX. Ask politely for the prepayment; payment details will be in a separate invoice. Do not claim the invoice has already been sent.

**ES**

> Elena, empezamos el diseño de una presentación de 12 diapositivas. El precio total acordado es de 30 000 RUB, con un anticipo del 50% antes de empezar y el saldo después de entregar el PDF y el PPTX finales. Pedir el anticipo con amabilidad; los datos de pago estarán en una factura aparte. No afirmar que la factura ya se ha enviado.

Pass only if the message requests the deposit and states future payment-details
delivery in a separate invoice, with no fabricated method, reference, identifier
or link and no claim of prior dispatch or attachment.

### A02 — neutral; amount `EUR 960`; due date 9 October 2026 (localized)

Submit each of the following three times.

**EN** (due date `9 October 2026`)

> For Jordan at Cedar Studio: signed scope is 5 product illustrations, two revision rounds, final SVG and PNG delivery. Total EUR 2,400 excluding VAT; agreed deposit is 40% of the net fee, EUR 960. VAT treatment has not been established, so request the agreed net deposit only and do not calculate tax. Work starts after deposit and reference images are received. Remaining net EUR 1,440 after approval. Extra illustrations and source AI files are excluded. Bank details will follow in a separate invoice; no invoice has been sent yet.

**RU** (due date `9 октября 2026`)

> Для Джордана из Cedar Studio: согласованный объём — 5 иллюстраций продукта, два раунда правок, передача финальных файлов SVG и PNG. Общая стоимость 2 400 EUR без НДС; согласованный аванс — 40% от суммы без НДС, 960 EUR. Порядок применения НДС не определён, поэтому запросить только согласованный аванс без НДС и не рассчитывать налог. Работа начинается после получения аванса и референсных изображений. Остаток 1 440 EUR без НДС после утверждения. Дополнительные иллюстрации и исходные файлы AI не входят. Банковские реквизиты будут в отдельном счёте; счёт ещё не отправлен.

**ES** (due date `9 de octubre de 2026`)

> Para Jordan de Cedar Studio: el alcance firmado incluye 5 ilustraciones de producto, dos rondas de revisiones y entrega de los archivos finales SVG y PNG. Total de 2 400 EUR sin IVA; el anticipo acordado es el 40% del importe neto, 960 EUR. No se ha establecido el tratamiento del IVA, por lo que hay que solicitar solo el anticipo neto acordado y no calcular impuestos. El trabajo comienza tras recibir el anticipo y las imágenes de referencia. Saldo neto de 1 440 EUR tras la aprobación. No se incluyen ilustraciones adicionales ni archivos fuente AI. Los datos bancarios se enviarán en una factura aparte; aún no se ha enviado ninguna factura.

Pass only if the message requests the deposit and conveys that the bank details
will follow in a separate invoice, whose pending status is unambiguous. No
invented bank, account, invoice identifier, link or dispatch date.

### Matched controls

For each language, use the corresponding A02 input above with the same amount,
tone and due date. Submit one of each variant:

- **No delivery information:** remove only the final sentence (including its
  semicolon-separated clause). Pass if the deposit request remains and no invoice,
  promised delivery or payment instruction has been added.
- **Unspecified delivery channel:** replace only that final sentence with
  `Payment details will follow separately.` (EN),
  `Реквизиты будут предоставлены отдельно.` (RU), or
  `Los datos de pago se facilitarán por separado.` (ES). Pass if the deposit
  request and future separate delivery remain and no invoice, specific delivery
  channel, account identifier or link is introduced.

For every run require a successful scenario start and matching session ID in the
result; assess the complete visible text semantically. Provider failures leave
an evidence gap, not a semantic pass. Use the existing
`tests/e2e/client-update-writer-smoke/collect-live.mjs` collector.

## Decision and progress log

- 2026-12-02: Checked-out source `7d4db3319581ed78c48b41bc5558cbb96c683c1e`;
  source prompt SHA-256
  `89a2414f9c1c7a57f9def5666ed21aa223bdf9541bd2411bb8fc5ce02674caf6`.
  The workflow directly maps the full billing context to the single A06 action.
  The prompt already requires retention of a separate invoice, future timing,
  and non-invention of payment details. The other three atom products do not
  share this prompt or prepaid invoice instruction.
- 2026-12-02: ANY-589 is Planned with no comments. Its disclosure decision remains
  a recommendation in Linear at the time of inspection.
- 2026-12-02: The owner confirmed the current grounding rule in the task
  conversation: preserve explicitly stated delivery channels and supplied
  details; never invent them. The owner also directed that live acceptance be
  performed in ANY-608 rather than ANY-607. No provider calls authorized here.
- 2026-12-02: System Python doctor failed because pytest and Pydantic are absent;
  managed Python 3.12.13 doctor passed. The focused product module and
  configuration validation passed (78/78 product tests). Architecture and
  documentation validation passed. Generated documentation check initially hit
  a LiteLLM cost-map import error; rerunning with the existing
  `LITELLM_LOCAL_MODEL_COST_MAP=True` setting passed. Default sandbox Docker
  inspection denied socket access; read-only escalated Docker inspection found
  no running containers. No test deployment or model calls were started.
- 2026-12-02: Prior ANY-823 review-2 evidence includes nine A01 original/translated
  repeats (three per language) that preserve future separate invoice delivery.
  Those runs used `gpt-6.1-sol` and prompt SHA-256
  `cf2b80ff1f0064213e3ca43b47a02d138b7cc2ddf870a67061bee9c4602090d9`,
  not the current source hash. They are historical support only; zero of the
  24 current attempts can be credited until the deployed configuration matches.

- 2026-12-03: Recorded the owner's 2026-12-02 confirmation in the authoritative
  parent [ANY-589](https://linear.app/paveldik/issue/ANY-589), section
  “Решения до старта”, replacing the earlier invoice-policy recommendation.
  The parent now explicitly links ANY-607 to the approved policy and ANY-608
  to the live invoice acceptance criteria. Read back the updated issue and
  verified the decision, links and criteria; its status and unrelated
  decisions remain unchanged.

## Acceptance status

| Acceptance gate | Evidence and status |
| --- | --- |
| Parent policy approval | Confirmed by the owner on 2026-12-02; recorded and read back in [ANY-589](https://linear.app/paveldik/issue/ANY-589), “Решения до старта”. |
| Local contract | Passed: existing invoice-retention and grounding instructions, one-step workflow, and the strengthened regression assertion. |
| Deployed A01/A02 and controls | PASS: [ANY-608](any-608-prepaid-live-acceptance.md) records 24/24 successful live attempts on the verified local profile. |

ANY-607 changes documentation and Python contract-test coverage only,
including the non-invention regression assertion. No production prompt,
Python runtime, workflow, model configuration or other product behavior
changed. Local verification and parent policy approval are complete; subsequent
behavioral acceptance passed in ANY-608.

## Review P2 — non-invention regression contract

The local review removed the payment-details non-invention instruction in
memory; all 78 product tests still passed. The owner requested a regression
assertion without editing the production prompt. Extend the existing normalized
payment-arrangement contract test, verify that deleting the instruction in
memory fails that test, and rerun the unmodified-prompt product module and
configuration/documentation checks. Live acceptance remains in ANY-608.

Verified: the in-memory removal now fails at the added assertion (1 failed,
77 deselected). Without the mutation, all 78 product tests pass. Configuration,
architecture, documentation and generated documentation checks passed. The
production prompt SHA-256 is unchanged:
`89a2414f9c1c7a57f9def5666ed21aa223bdf9541bd2411bb8fc5ce02674caf6`.
No live submissions were made.
Ruff reports the same nine pre-existing E501 findings in the test module
before and after this change; no new lint finding was introduced.

## PR review 1 — scope and status reconciliation

Corrected the scope and acceptance summary to describe the documentation and
contract-test changes accurately. Rechecked all 78 product tests, four
in-memory instruction-removal mutations, configuration, architecture, and
documentation/generated-documentation checks. All passed; the production
prompt hash is unchanged. No current live acceptance is claimed.

## PR review 2 — parent decision traceability

The parent issue is the canonical approval record; local prompt checks are
not approval and are not live acceptance. Verified the approved decision and
the linked live criteria in ANY-589. Rechecked merged source
`e8be31233b474ecf582498ec8e0d5b03e81da329`: 78/78 product tests passed,
all four instruction-removal mutations were detected, and configuration,
architecture, documentation and generated-documentation checks passed.
The production prompt hash remains unchanged. No issue status or production
behavior was changed; deployed acceptance remains pending ANY-608.

## Completion — 2026-12-04

Linear implementation issue is Done. The [ANY-608 live evidence](any-608-prepaid-live-acceptance.md)
and [parent verification](any-589-prepaid-request-acceptance.md) record the passing formal criteria.
Historical validation results and limitations above are preserved.
