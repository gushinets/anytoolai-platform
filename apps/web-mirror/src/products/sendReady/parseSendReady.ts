import { hasAuthoredText } from "../shared/authoredText";
import { isOneOf, isRecord } from "../shared/resultGuards";

export const AXES = ["clarity", "tone", "actionability"] as const;
export const SEVERITIES = ["low", "medium", "high"] as const;
export const MIN_SCORE = 1;
export const MAX_SCORE = 10;
export const COMMENTARY_MAX_LENGTH = 500;
export const REWRITE_COUNT = 3;
export const READY_SCORE = 7;
export const SOURCE_MAX_LENGTH = 4000;
type Axis = typeof AXES[number];
type Severity = typeof SEVERITIES[number];
type Issue = { category: Axis; severity: Severity; description: string; evidence?: string };
type Score = { axis: Axis; score: number; commentary: string };
export type Diagnosis = {
  source: string; issues: Issue[]; scores: Score[]; dominant: Axis[]; weakest: Axis[];
};
export type Rewrite = {
  gap: string; variants: { text: string; explanation: string; change: string }[]; bestPick: number;
};

export function authored(value: unknown): value is string {
  return typeof value === "string" && hasAuthoredText(value);
}
export function validSource(value: unknown): value is string {
  return authored(value) && [...value].length <= SOURCE_MAX_LENGTH;
}
function axes(value: unknown): Axis[] | null {
  if (!Array.isArray(value) || !value.length || !value.every((axis) => isOneOf(AXES, axis)) ||
    new Set(value).size !== value.length) return null;
  return value;
}
export function parseDiagnosis(output: Record<string, unknown>): Diagnosis | null {
  const { source_text, issues, assessment } = output;
  if (!validSource(source_text) || !Array.isArray(issues) || !isRecord(assessment) ||
    !Array.isArray(assessment.scores) || assessment.scores.length !== AXES.length) return null;
  const dominant = axes(assessment.dominant_axes);
  const weakest = axes(assessment.weakest_axes);
  if (!dominant || !weakest) return null;
  const parsedIssues: Issue[] = [];
  for (const item of issues) {
    if (!isRecord(item) || !isOneOf(AXES, item.category) || !isOneOf(SEVERITIES, item.severity) ||
      !authored(item.description) || (item.evidence !== undefined && !authored(item.evidence))) return null;
    parsedIssues.push({ category: item.category, severity: item.severity, description: item.description, evidence: item.evidence });
  }
  const scores: Score[] = [];
  for (const item of assessment.scores) {
    if (!isRecord(item) || !isOneOf(AXES, item.axis_id) || scores.some((s) => s.axis === item.axis_id) ||
      typeof item.score !== "number" || !Number.isFinite(item.score) || item.score < MIN_SCORE || item.score > MAX_SCORE ||
      !authored(item.commentary) || [...item.commentary].length > COMMENTARY_MAX_LENGTH) return null;
    scores.push({ axis: item.axis_id, score: item.score, commentary: item.commentary });
  }
  return { source: source_text, issues: parsedIssues, scores, dominant, weakest };
}
export function readyToSend(result: Diagnosis): boolean {
  return result.issues.length === 0 && result.scores.every((s) => s.score >= READY_SCORE);
}
export function selectableGaps(result: Diagnosis): string[] {
  return [...new Set([...result.issues.map((i) => i.description),
    ...result.scores.filter((s) => s.score < READY_SCORE).map((s) => s.commentary)])];
}
export function parseRewrite(output: Record<string, unknown>): Rewrite | null {
  const { selected_gap, rewrites, best_pick } = output;
  if (!authored(selected_gap) || !Array.isArray(rewrites) || rewrites.length !== REWRITE_COUNT ||
    typeof best_pick !== "number" || !Number.isInteger(best_pick) || best_pick < 0 || best_pick >= rewrites.length) return null;
  const variants: Rewrite["variants"] = [];
  for (const item of rewrites) {
    if (!isRecord(item) || !authored(item.text) || !authored(item.explanation) || !authored(item.change_made)) return null;
    if (variants.some((v) => v.text === item.text && v.explanation === item.explanation && v.change === item.change_made)) return null;
    variants.push({ text: item.text, explanation: item.explanation, change: item.change_made });
  }
  return { gap: selected_gap, variants, bestPick: best_pick };
}
