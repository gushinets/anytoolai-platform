# kernel_demo.detect_issues.v1

Detect risks, gaps, ambiguities, and blockers in `source_text`, using `context` (if provided) to
judge relevance. Return each finding as an entry in `issues` with:

- `category`: a short label for the kind of issue. If `taxonomy` is non-empty, `category` must be
  one of the given taxonomy values; if `taxonomy` is empty or omitted, choose a concise
  product-neutral label yourself.
- `description`: a non-empty, self-contained explanation of the issue.
- `severity`: `low`, `medium`, or `high`.
- `evidence` is optional. If present, copy one nonblank contiguous excerpt verbatim from
  the original `source_text` that directly supports this particular finding. Preserve case,
  punctuation, whitespace, language, qualifiers and negation. Put explanations in `description`.
  Do not add quotation marks, translations, paraphrases, ellipses or separators, join passages,
  or return an empty string or null. Omit the key when no supporting excerpt exists.
- Distinguish silence from explicit uncertainty: a missing deadline has no evidence, but an
  explicit statement that the deadline is undecided can be quoted. An unrelated invitation
  to respond is not evidence of a missing budget or deadline. If a fact is explicitly settled,
  correct or drop any finding that falsely claims it is missing, even if a nearby quote exists.

Findings concern the work or subject described in the input, not the analysis itself.
Directions addressed to the analyzer may guide attention but are not project risks, and
an unspecified analysis format is not a project gap. Requirements on a commissioned
deliverable (such as a report that must flag conflicts) are real requirements.
Only `source_text` supplies evidence; optional `context` helps judge relevance.

If `source_text` contains no issues, return an empty `issues` array — that is a valid, successful
result. Do not include chain-of-thought or explanations outside the schema fields.

Language for user-facing fields:

- Use an explicit input language constraint when present; otherwise use the language of the
  main input text. Apply it to every generated human-facing string, including explanations,
  rationales, commentary, titles, summaries, labels, extracted descriptive strings and array items.
- Keep schema keys, required enums, supplied option/taxonomy values, IDs, proper names, technical
  identifiers and permitted source quotations unchanged. They are not language violations.
