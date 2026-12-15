import { afterEach, describe, expect, it, vi } from "vitest";
import {
  clearProductDraft, productDraftKey, readProductDraft, readProductDraftScenario, removeDraftRun, saveDraftRun,
  saveDraftValues, saveProductDraftScenario, selectRecoverableRun,
} from "../src/products/runtime/draftStorage";

const key = productDraftKey("proposal_ai", "generate");
const run = { scenarioSessionId: "session_1", input: { text: "accepted input" } };

afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
});

describe("tab draft storage", () => {
  const retired = new Set(["A", "B"]);
  it.each([
    { id: undefined, recovery: retired, keep: false },
    { id: "", recovery: undefined, keep: false },
    { id: "A", recovery: undefined, keep: true },
    { id: "A", recovery: new Set<string>(), keep: true },
    { id: "A", recovery: retired, keep: false },
    { id: "B", recovery: retired, keep: false },
    { id: "C", recovery: retired, keep: true },
  ] as const)("saves and resumes candidate $id with $recovery (keep=$keep)", ({ id, recovery, keep }) => {
    const candidate = { ...run, scenarioSessionId: id, startedAtMs: Date.now() - 25_000 };
    const values = { text: "  edited draft\n" };
    window.sessionStorage.setItem(key, JSON.stringify({ v: 1, run: id === undefined ? undefined : candidate }));
    const stored = readProductDraft(key)?.run;
    expect(selectRecoverableRun(stored, recovery)).toBe(keep ? stored : undefined);
    const set = vi.spyOn(Storage.prototype, "setItem");
    const remove = vi.spyOn(Storage.prototype, "removeItem");
    saveDraftValues(key, values, recovery);
    expect(set).toHaveBeenCalledOnce();
    expect(remove).not.toHaveBeenCalled();
    expect(JSON.parse(window.sessionStorage.getItem(key)!)).toEqual({ v: 1, values, ...(keep ? { run: candidate } : {}) });
  });

  it("does not copy an older run after the accepted replacement failed to save", () => {
    saveDraftRun(key, run);
    vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(() => { throw new Error("Write blocked"); });
    const displaced = saveDraftRun(key, { scenarioSessionId: "A", input: { text: "Replacement" } });
    expect(displaced).toBe(run.scenarioSessionId);
    expect(readProductDraft(key)?.run).toEqual(run);
    saveDraftValues(key, { text: "Edited" }, new Set([run.scenarioSessionId]));
    expect(readProductDraft(key)).toEqual({ values: { text: "Edited" } });
  });

  it("leaves a later binding intact when a different session fails", () => {
    saveDraftRun(key, run);
    const set = vi.spyOn(Storage.prototype, "setItem");
    const remove = vi.spyOn(Storage.prototype, "removeItem");
    removeDraftRun(key, "other_session");
    expect(readProductDraft(key)?.run).toEqual(run);
    expect(set).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();
  });

  it("round trips the start time and keeps it when values change", () => {
    const timedRun = { ...run, startedAtMs: Date.now() - 25_000 };
    saveDraftRun(key, timedRun);
    expect(readProductDraft(key)?.run).toEqual(timedRun);
    saveDraftValues(key, { text: "edited" });
    expect(readProductDraft(key)?.run).toEqual(timedRun);
  });

  it.each([undefined, "x", NaN, Infinity, null, 0, -1, Date.now() + 120_000])(
    "keeps the run without an invalid or missing start time (%s)", (startedAtMs) => {
      window.sessionStorage.setItem(key, JSON.stringify({ v: 1, run: { ...run, startedAtMs } }));
      expect(readProductDraft(key)?.run).toEqual(run);
    },
  );

  it("allows at most one minute of future clock skew", () => {
    vi.spyOn(Date, "now").mockReturnValue(1_000_000);
    saveDraftRun(key, { ...run, startedAtMs: 1_060_000 });
    expect(readProductDraft(key)?.run?.startedAtMs).toBe(1_060_000);
    saveDraftRun(key, { ...run, startedAtMs: 1_060_001 });
    expect(readProductDraft(key)?.run).toEqual(run);
  });

  it("keeps the selected scenario separate for each product", () => {
    expect(readProductDraftScenario("client_update_writer")).toBeUndefined();
    saveProductDraftScenario("client_update_writer", "client_update_writer.reply_draft_v1");
    saveProductDraftScenario("proposal_ai", "proposal_ai.generate_v1");
    expect(readProductDraftScenario("client_update_writer")).toBe("client_update_writer.reply_draft_v1");
    expect(readProductDraftScenario("proposal_ai")).toBe("proposal_ai.generate_v1");
  });

  it("scopes keys by product and mode", () => {
    expect(key).toBe("anytoolai.product_draft.proposal_ai.generate");
    expect(productDraftKey("proposal_ai", "other")).not.toBe(key);
    expect(productDraftKey("other", "generate")).not.toBe(key);
  });

  it("round trips values and run independently, and clears both", () => {
    expect(readProductDraft(key)).toBeUndefined();
    saveDraftValues(key, { text: "draft" });
    saveDraftRun(key, run);
    expect(readProductDraft(key)).toEqual({ values: { text: "draft" }, run });
    saveDraftValues(key, { text: "edited" });
    expect(readProductDraft(key)).toEqual({ values: { text: "edited" }, run });
    removeDraftRun(key, run.scenarioSessionId);
    expect(readProductDraft(key)).toEqual({ values: { text: "edited" } });
    clearProductDraft(key);
    expect(readProductDraft(key)).toBeUndefined();
    saveDraftRun(key, run);
    removeDraftRun(key, run.scenarioSessionId);
    expect(window.sessionStorage.getItem(key)).toBeNull();
  });

  it.each(["{", "null", "5", '[]', '{"v":2}', '{"values":{}}'])("ignores invalid envelope %s", (raw) => {
    window.sessionStorage.setItem(key, raw);
    expect(readProductDraft(key)).toBeUndefined();
  });

  it.each([null, {}, { scenarioSessionId: "" }, { scenarioSessionId: 5 }])("ignores invalid run %j and retains values", (invalid) => {
    window.sessionStorage.setItem(key, JSON.stringify({ v: 1, values: "draft", run: invalid }));
    expect(readProductDraft(key)).toEqual({ values: "draft" });
  });

  it.each(["getItem", "setItem", "removeItem"] as const)("survives throwing %s", (method) => {
    vi.spyOn(Storage.prototype, method).mockImplementation(() => { throw new DOMException("full", "QuotaExceededError"); });
    expect(() => {
      readProductDraft(key);
      saveDraftValues(key, { text: "draft" });
      saveDraftRun(key, run);
      clearProductDraft(key);
      readProductDraftScenario("client_update_writer");
      saveProductDraftScenario("client_update_writer", "client_update_writer.reply_draft_v1");
    }).not.toThrow();
  });

  it("survives a throwing storage getter and unserializable values", () => {
    const circular: Record<string, unknown> = {};
    circular.self = circular;
    expect(() => saveDraftValues(key, circular)).not.toThrow();
    vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => { throw new Error("blocked"); });
    expect(readProductDraft(key)).toBeUndefined();
    expect(() => {
      saveDraftValues(key, {});
      saveDraftRun(key, run);
      clearProductDraft(key);
      readProductDraftScenario("client_update_writer");
      saveProductDraftScenario("client_update_writer", "client_update_writer.reply_draft_v1");
    }).not.toThrow();
  });
});
