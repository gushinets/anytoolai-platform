// Drift guard between the web copy text and `renderer_contract.yaml` (the backend product's pinned
// copy contract): the machine-readable fields are compared field by field, and the wording that only
// exists in the contract's prose is checked as required phrases. A contract edit that the web copy
// does not follow fails here instead of shipping stale text to clients.
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  composeCopyText,
  extractCheckResult,
  LIST_FIELDS,
} from "../src/products/acceptanceBuilder/parseAcceptanceBuilder";

import { WORDS } from "../src/products/acceptanceBuilder/presentation";

const CONTRACT = readFileSync(
  resolve(
    dirname(fileURLToPath(import.meta.url)),
    "../../../packages/backend/product-platforms/freelancer-suite/src/anytoolai_freelancer_suite/products/acceptance_builder/renderer_contract.yaml",
  ),
  "utf8",
);

type Block = { id: string; title?: string; whenAbsent?: string; whenEmpty?: string; scenarios?: string };

/** The `copy_text.blocks` entries, read with one regex per scalar field (no YAML dependency). */
function copyBlocks(): Block[] {
  const section = CONTRACT.slice(CONTRACT.indexOf("copy_text:"));
  return section
    .split(/\n {6}- block_id: /)
    .slice(1)
    .map((entry) => {
      const field = (name: string) => new RegExp(`^ {8}${name}: (.+)$`, "m").exec(entry)?.[1]?.trim();
      return {
        id: entry.split("\n")[0]!.trim(),
        title: field("title"),
        whenAbsent: field("when_absent"),
        whenEmpty: field("when_empty"),
        scenarios: /^ {8}scenarios:\n {10}- (.+)$/m.exec(entry)?.[1],
      };
    });
}

const prose = CONTRACT.replace(/\s+/g, " ");

describe("renderer_contract.yaml copy contract vs the web copy text", () => {
  const blocks = copyBlocks();

  it("has the blocks in the renderer's order with only the titles it emits", () => {
    expect(blocks.map((b) => b.id)).toEqual(["verdict", "acceptance_criteria", "assumptions", "deliverables", "risks", "client_questions", "open_gaps"]);
    expect(blocks[0]!.title).toBeUndefined();
    for (const field of LIST_FIELDS) {
      expect(blocks.find((b) => b.id === field)?.title).toBe(WORDS.en!.lists[field]);
    }
    expect(blocks[4]!.title).toBe(WORDS.en!.risks);
    expect(blocks[5]!.title).toBe(WORDS.en!.questions);
    expect(blocks.at(-1)!.title).toBe("Open gaps");
  });

  it("applies the verdict block to check_v1 only (the renderer composes it only when a comparison exists)", () => {
    expect(prose).toContain("scenarios: - acceptance_builder.check_v1");
    for (const block of blocks.slice(1)) {
      if (["risks", "client_questions"].includes(block.id)) expect(block.scenarios).toBe("acceptance_builder.draft_v1");
      else expect(block.scenarios).toBeUndefined();
    }
  });

  it("specifies the Check reading order for findings, evidence, and all-match rationale", () => {
    expect(prose).toContain("show the verdict and distinct nonempty rationale lines in first-seen order before the scope note and collapsed recap");
    expect(prose).toContain("When explanation is present, set raw evidence off with typographic quotation marks, followed by ordinary explanation prose.");
    expect(prose).toContain("Localized verdict label and status on one line (`Verdict: <status>.` in English), without a standalone title. Then distinct nonempty rationale lines as findings for partial or mismatch. Then all four localized per-delta labels/statuses with full evidence in schema order, followed by the ordinary rationale for all-match only.");
  });

  it("starts Check copy with the combined localized verdict line specified by the contract", () => {
    const fixtures = JSON.parse(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), "../../../tests/fixtures/brief_language_eval/canonical.json"), "utf8")) as Record<string, Record<string, unknown>>;
    const result = extractCheckResult(fixtures["ANY761-AB-C-EN-basic"]!);
    expect(result).not.toBeNull();
    expect(composeCopyText(result!).split("\n")[0]).toBe("Verdict: does not meet expectations.");
  });

  it("uses the contract's fallbacks for an absent list and an empty gap list", () => {
    for (const field of LIST_FIELDS) {
      expect(blocks.find((b) => b.id === field)?.whenAbsent).toBe("analysis_language.missing");
    }
    expect(blocks.find((b) => b.id === "open_gaps")?.whenEmpty).toBe("analysis_language.lists_present");
  });

  it("keeps copy_result as the next action the shared runtime records", () => {
    expect(/^ {2}next_action: (.+)$/m.exec(CONTRACT)?.[1]).toBe("copy_result");
  });

  it("binds recap and copy wording to the analysis language rather than UI", () => {
    expect(prose).toContain("language_source: extracted.values.analysis_language");
    expect(prose).toContain("Independent model document content is ignored");
    expect(prose).toContain("no English prose fallback");
  });
});
