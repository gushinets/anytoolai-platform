import { describe, expect, it } from "vitest";
import diagnoseInput from "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/send_ready/schemas/diagnose_input.schema.json";
import diagnoseOutput from "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/send_ready/schemas/diagnose_output.schema.json";
import rewriteInput from "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/send_ready/schemas/rewrite_input.schema.json";
import rewriteOutput from "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/send_ready/schemas/rewrite_output.schema.json";
import detect from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.detect_v1.json";
import score from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.score_v1.json";
import weakDetect from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.detect_v1.weak_input.json";
import weakScore from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.score_v1.weak_input.json";
import rewrite from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.rewrite_v1.json";
import weakRewrite from "../../../tests/fixtures/provider/fake_provider_outputs/send_ready.rewrite_v1.weak_input.json";
import { diagnoseDefinition, rewriteDefinition } from "../src/products/sendReady/SendReadyProduct";
import { AXES, MIN_SCORE, MAX_SCORE, COMMENTARY_MAX_LENGTH, REWRITE_COUNT, SEVERITIES, SOURCE_MAX_LENGTH, parseDiagnosis, parseRewrite, readyToSend, selectableGaps } from "../src/products/sendReady/parseSendReady";

const SOURCE = "You ignored my message.\nPlease confirm.";
const GAP = "Specify what the recipient should confirm.";
const output = () => ({ source_text: SOURCE, issues: structuredClone(detect.response_json.issues), assessment: structuredClone(score.response_json) });

describe("Send-Ready contracts", () => {
  it("pins the frontend input limits and closed sets to the backend schemas", () => {
    expect(SOURCE_MAX_LENGTH).toBe(diagnoseInput.properties.source_text.maxLength);
    expect(SOURCE_MAX_LENGTH).toBe(rewriteInput.properties.source_text.maxLength);
    expect(AXES).toEqual(diagnoseOutput.properties.issues.items.properties.category.enum);
    const scores = diagnoseOutput.properties.assessment.properties.scores;
    expect(AXES).toEqual(scores.items.properties.axis_id.enum);
    expect(scores).toMatchObject({ minItems: AXES.length, maxItems: AXES.length });
    expect(scores.items.properties.score).toMatchObject({ minimum: MIN_SCORE, maximum: MAX_SCORE });
    expect(scores.items.properties.commentary.maxLength).toBe(COMMENTARY_MAX_LENGTH);
    expect(rewriteOutput.properties.rewrites).toMatchObject({ minItems: REWRITE_COUNT, maxItems: REWRITE_COUNT });
    expect(rewriteOutput.properties.best_pick).toMatchObject({ minimum: 0, maximum: REWRITE_COUNT - 1 });
    expect(SEVERITIES).toEqual(diagnoseOutput.properties.issues.items.properties.severity.enum);
  });
  it("preserves the exact input and counts Unicode code points", () => {
    const sourceText = " \nDraft 😀\n ";
    expect(diagnoseDefinition.toInput({ sourceText })).toEqual({ source_text: sourceText });
    expect(rewriteDefinition.toInput({ sourceText, selectedGap: " gap " })).toEqual({ source_text: sourceText, selected_gap: " gap " });
    expect(diagnoseDefinition.validate({ sourceText: "😀".repeat(4000) })).toEqual({});
    expect(diagnoseDefinition.validate({ sourceText: "😀".repeat(4001) })).toEqual({ sourceText: { code: "max_length", maxLength: 4000 } });
    expect(diagnoseDefinition.validate({ sourceText: "\u200b\ufeff\n" })).toEqual({ sourceText: { code: "required" } });
  });
  it("requires a complete immutable input pair for a new rewrite, not for ordinary editable diagnosis", () => {
    const canStart = rewriteDefinition.canStartFromValues!;
    expect(canStart({ sourceText: SOURCE, selectedGap: GAP })).toBe(true);
    for (const values of [
      { sourceText: "", selectedGap: GAP },
      { sourceText: SOURCE, selectedGap: "" },
      { sourceText: "\u200b\ufeff", selectedGap: GAP },
      { sourceText: SOURCE, selectedGap: "\u200b" },
      { sourceText: "😀".repeat(4001), selectedGap: GAP },
    ]) expect(canStart(values)).toBe(false);
    expect(diagnoseDefinition.canStartFromValues).toBeUndefined();
  });
  it("retains canonical source and optional evidence, deduplicates literal gaps and preserves tied axes", () => {
    const happy = parseDiagnosis(output())!;
    expect(happy.source).toBe(SOURCE);
    expect(happy.issues[0].evidence).toBe("You ignored my message.");
    expect(selectableGaps(happy)).toContain(GAP);
    const weak = parseDiagnosis({ source_text: "Can you help?", issues: weakDetect.response_json.issues, assessment: weakScore.response_json })!;
    expect(weak.weakest).toEqual(["clarity", "actionability"]);
    expect(selectableGaps(weak)).toEqual(["Clarify what help is needed.", "State the subject of the request."]);
    expect(readyToSend(weak)).toBe(false);
    const noEvidence = output();
    const { category, description, severity } = noEvidence.issues[0];
    expect(parseDiagnosis({ ...noEvidence, issues: [{ category, description, severity }] })?.issues[0].evidence).toBeUndefined();
  });
  it("uses the inclusive cutoff and offers commentary without issues", () => {
    const raw = output();
    raw.issues = [];
    raw.assessment.scores.forEach((s) => { s.score = 7; });
    expect(readyToSend(parseDiagnosis(raw)!)).toBe(true);
    expect(selectableGaps(parseDiagnosis(raw)!)).toEqual([]);
    raw.assessment.scores[0].score = 6.99;
    expect(readyToSend(parseDiagnosis(raw)!)).toBe(false);
    expect(selectableGaps(parseDiagnosis(raw)!)).toEqual([raw.assessment.scores[0].commentary]);
  });
  it.each(["unknown", "toString", "tone"])("rejects invalid/duplicate axis %s", (axis) => {
    const raw = output(); raw.assessment.scores[0].axis_id = axis;
    expect(parseDiagnosis(raw)).toBeNull();
  });
  it.each([0, 11, NaN, Infinity, "7"])("rejects invalid score %s", (value) => {
    const raw = output(); const [first, ...rest] = raw.assessment.scores;
    expect(parseDiagnosis({ ...raw, assessment: { ...raw.assessment, scores: [{ ...first, score: value }, ...rest] } })).toBeNull();
  });
  it("rejects malformed issue, tie list and commentary", () => {
    const raw = output();
    expect(parseDiagnosis({ ...raw, issues: [{ ...raw.issues[0], severity: "unknown" }] })).toBeNull();
    expect(parseDiagnosis({ ...raw, assessment: { ...raw.assessment, weakest_axes: ["tone", "tone"] } })).toBeNull();
    raw.assessment.scores[0].commentary = "\u200b";
    expect(parseDiagnosis(raw)).toBeNull();
  });
  it("parses both rewrite fixtures and rejects unusable variants or recommendation", () => {
    for (const fixture of [rewrite, weakRewrite]) {
      const raw = { selected_gap: GAP, ...fixture.response_json };
      expect(parseRewrite(raw)?.variants.map((v) => v.text)).toEqual(raw.rewrites.map((v) => v.text));
      expect(parseRewrite(raw)?.bestPick).toBe(raw.best_pick);
      for (const best_pick of [-1, 3, 1.5, "1"]) expect(parseRewrite({ ...raw, best_pick })).toBeNull();
      expect(parseRewrite({ ...raw, rewrites: raw.rewrites.slice(1) })).toBeNull();
      expect(parseRewrite({ ...raw, rewrites: [raw.rewrites[0], raw.rewrites[0], raw.rewrites[1]] })).toBeNull();
      expect(parseRewrite({ ...raw, selected_gap: "\u200b" })).toBeNull();
    }
  });
});
