import { afterEach, describe, expect, it, vi } from "vitest";
import {
  beginDraftSubmission, clearProductDraft, productDraftKey, readProductDraft, readProductDraftScenario, reconcileDraft,
  removeDraftRun, saveDraftRun, saveDraftValues, saveProductDraftScenario, type DraftRecovery,
} from "../src/products/runtime/draftStorage";
import { blockDraftReads, blockDraftRemoval, blockDraftWrites } from "./support/draftRecovery";

const key = productDraftKey("proposal_ai", "generate");
const run = { scenarioSessionId: "session_1", input: { text: "accepted input" } };

afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
});

describe("tab draft storage", () => {
  const retired = { retiredIds: new Set(["A", "B"]) };
  it.each([
    { id: undefined, recovery: retired, keep: false },
    { id: "", recovery: undefined, keep: false },
    { id: "A", recovery: undefined, keep: true },
    { id: "A", recovery: { retiredIds: new Set<string>() }, keep: true },
    { id: "A", recovery: retired, keep: false },
    { id: "B", recovery: retired, keep: false },
    { id: "C", recovery: retired, keep: true },
  ] as const)("saves and resumes candidate $id with $recovery (keep=$keep)", ({ id, recovery, keep }) => {
    const candidate = { ...run, scenarioSessionId: id, startedAtMs: Date.now() - 25_000 };
    const values = { text: "  edited draft\n" };
    window.sessionStorage.setItem(key, JSON.stringify({ v: 1, run: id === undefined ? undefined : candidate }));
    const stored = readProductDraft(key)?.run;
    expect(readProductDraft(key, recovery)?.run).toEqual(keep ? stored : undefined);
    const set = vi.spyOn(Storage.prototype, "setItem");
    const remove = vi.spyOn(Storage.prototype, "removeItem");
    saveDraftValues(key, values, recovery);
    expect(set).toHaveBeenCalledOnce();
    expect(remove).not.toHaveBeenCalled();
    expect(JSON.parse(window.sessionStorage.getItem(key)!)).toEqual({ v: 1, values, ...(keep ? { run: candidate } : {}) });
  });

  const replacement = { scenarioSessionId: "replacement", input: { text: "Replacement" } };
  const later = { scenarioSessionId: "later", input: { text: "Another document" } };

  it.each(["same task", "new task", "removal blocked", "mutations blocked", "storage blocked", "other mode"])(
    "checks task identity even when a cached edit and submission see identical fields (%s)", change => {
      const recovery: DraftRecovery = { retiredIds: new Set() };
      saveDraftValues(key, "same");
      const writes = blockDraftWrites(key, "all");
      try {
        saveDraftValues(key, "missed", recovery);
        beginDraftSubmission(key, recovery);
        reconcileDraft(key, recovery);
      } finally {
        writes.mockRestore();
      }
      const next: DraftRecovery = { retiredIds: new Set() };
      const deny = () => { throw new Error("Storage blocked"); };
      if (change.endsWith("blocked")) vi.spyOn(Storage.prototype, "removeItem").mockImplementation(deny);
      if (change === "mutations blocked" || change === "storage blocked") vi.spyOn(Storage.prototype, "setItem").mockImplementation(deny);
      if (change === "storage blocked") vi.spyOn(Storage.prototype, "getItem").mockImplementation(deny);
      try {
        if (change !== "same task") clearProductDraft(change === "other mode" ? productDraftKey("proposal_ai", "other") : key, next);
      } finally {
        vi.restoreAllMocks();
      }
      saveDraftValues(key, "same", next);
      reconcileDraft(key, recovery);
      saveDraftRun(key, replacement, recovery);
      const reset = change !== "same task" && change !== "other mode";
      expect(readProductDraft(key)).toEqual(reset ? { values: "same" } : { values: "missed", run: replacement });
    },
  );

  describe.each(["empty", "fields", "run"])("initial draft with %s", initial => {
    it.each(["edit", "submit", "pagehide", "accept"].flatMap(stage => [false, true].map(edited => ({ stage, edited }))))(
      "saves fields first at $stage, then accepts the run (later edit=$edited)", ({ stage, edited }) => {
        const recovery: DraftRecovery = { retiredIds: new Set() };
        if (initial !== "empty") saveDraftValues(key, "A");
        if (initial === "run") saveDraftRun(key, run);
        const writes = blockDraftWrites(key, "all");
        try {
          if (stage === "edit") writes.mockRestore();
          saveDraftValues(key, "B", recovery);
          if (stage === "submit") writes.mockRestore();
          beginDraftSubmission(key, recovery);
          if (stage === "pagehide") writes.mockRestore();
          reconcileDraft(key, recovery);
        } finally {
          writes.mockRestore();
        }
        const original = initial === "empty" ? undefined : "A";
        expect(readProductDraft(key)?.values).toBe(stage === "accept" ? original : "B");
        if (edited) saveDraftValues(key, "C");
        const set = vi.spyOn(Storage.prototype, "setItem");
        saveDraftRun(key, replacement, recovery);
        reconcileDraft(key, recovery);
        expect(set).toHaveBeenCalledOnce();
        expect(readProductDraft(key)).toEqual({ values: edited ? "C" : "B", run: replacement });
      },
    );
  });

  it("does not adopt a later document's run as the predecessor after an unreadable first exit", () => {
    const recovery: DraftRecovery = { retiredIds: new Set() };
    saveDraftRun(key, run);
    const reads = blockDraftReads(key);
    try {
      beginDraftSubmission(key, recovery);
      reconcileDraft(key, recovery);
    } finally {
      reads.mockRestore();
    }
    saveDraftRun(key, later);
    reconcileDraft(key, recovery);
    saveDraftRun(key, replacement, recovery);
    expect(readProductDraft(key, recovery)).toEqual({ run: later });
  });

  it.each([false, true])("retries after blocked edit and exit reads unless another document edited (changed=%s)", changed => {
    const recovery: DraftRecovery = { retiredIds: new Set() };
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const removal = blockDraftRemoval(key);
    try {
      clearProductDraft(key, recovery);
    } finally {
      removal.mockRestore();
    }
    const reads = blockDraftReads(key);
    try {
      saveDraftValues(key, "missed", recovery);
      reconcileDraft(key, recovery);
    } finally {
      reads.mockRestore();
    }
    if (changed) {
      saveDraftValues(key, "newer");
      saveDraftRun(key, later);
    }
    reconcileDraft(key, recovery);
    expect(readProductDraft(key)).toEqual(changed ? { values: "newer", run: later } : { values: "missed" });
  });

  it.each(["reset", "run", "unreadable", "unreadable task", "changed task"])("leaves a later document's choice intact on delayed acceptance (%s)", change => {
    const recovery: DraftRecovery = { retiredIds: new Set() };
    saveDraftValues(key, "submitted");
    beginDraftSubmission(key, recovery);
    reconcileDraft(key, recovery);
    if (change === "reset") clearProductDraft(key);
    else saveDraftValues(key, "newer");
    if (change === "run") saveDraftRun(key, later);
    const expected = readProductDraft(key);
    const marker = `${key}.task`;
    if (change === "changed task") sessionStorage.setItem(marker, "different");
    const reads = change === "unreadable" ? blockDraftReads(key)
      : change.endsWith("task") ? blockDraftReads(marker, change === "changed task" ? 1 : Infinity) : undefined;
    try {
      saveDraftRun(key, replacement, recovery);
    } finally {
      reads?.mockRestore();
    }
    reconcileDraft(key, recovery);
    expect(readProductDraft(key, recovery)).toEqual(expected);
    expect(readProductDraft(key)).toEqual(expected);
  });

  it.each(["write", "edit", "reset", "run", "other document"])("retries only the last unsaved edit (%s)", change => {
    const recovery: DraftRecovery = { retiredIds: new Set() };
    saveDraftValues(key, "before");
    saveDraftRun(key, run);
    const writes = blockDraftWrites(key, "all");
    try {
      saveDraftValues(key, "missed", recovery);
      saveDraftValues(key, "last", recovery);
      reconcileDraft(key, recovery);
    } finally {
      writes.mockRestore();
    }
    if (change === "edit") saveDraftValues(key, "new", recovery);
    if (change === "reset") clearProductDraft(key, recovery);
    if (change === "run") saveDraftRun(key, later);
    if (change === "other document") saveDraftValues(key, "new");
    reconcileDraft(key, recovery);
    const values = change === "edit" || change === "other document" ? "new" : "last";
    expect(readProductDraft(key)).toEqual(change === "reset" ? undefined : { values, run: change === "run" ? later : run });
    const set = vi.spyOn(Storage.prototype, "setItem");
    reconcileDraft(key, recovery);
    expect(set).not.toHaveBeenCalled();
  });

  function attemptChange(change: "reset" | "replace", unreadable: boolean, blocked: boolean) {
    const recovery: DraftRecovery = { retiredIds: new Set() };
    const reads = unreadable ? blockDraftReads(key) : undefined;
    const writes = blocked ? (change === "reset" ? blockDraftRemoval(key) : blockDraftWrites(key, "all")) : undefined;
    try {
      if (change === "reset") clearProductDraft(key, recovery);
      else {
        saveDraftValues(key, replacement.input, recovery);
        beginDraftSubmission(key, recovery);
        saveDraftRun(key, replacement, recovery);
      }
      if (reads) expect(reads).toHaveBeenCalledWith(key);
      if (writes) expect(writes.mock.calls.some(([item]) => item === key)).toBe(true);
    } finally {
      reads?.mockRestore();
      writes?.mockRestore();
    }
    return recovery;
  }

  describe.each(["reset", "replace"] as const)("%s", change => {
    it.each(["original", "new", "legacy", "unknown owner", "unreadable on Back"])(
      "only retires the original binding after an unreadable exit (%s)", candidate => {
        saveDraftRun(key, run);
        const recovery = attemptChange(change, true, true);
        const reads = blockDraftReads(key);
        try {
          reconcileDraft(key, recovery);
        } finally {
          reads.mockRestore();
        }
        if (candidate === "legacy") {
          sessionStorage.setItem(key, JSON.stringify({ v: 1, run: later }));
        } else if (candidate !== "original") {
          const blocked = candidate === "unknown owner" ? blockDraftReads(`${key}.task`) : undefined;
          try {
            saveDraftRun(key, later);
          } finally {
            blocked?.mockRestore();
          }
        }
        if (candidate === "unreadable on Back") {
          const blocked = blockDraftReads(key);
          try {
            saveDraftValues(key, "edited", recovery);
          } finally {
            blocked.mockRestore();
          }
          expect(readProductDraft(key)?.run).toEqual(later);
          reconcileDraft(key, recovery);
        } else saveDraftValues(key, "edited", recovery);
        expect(readProductDraft(key)).toEqual({ values: "edited", run: candidate === "original" ? undefined : later });
      },
    );

    it.each([
      { unreadable: false, blocked: false },
      { unreadable: false, blocked: true },
      { unreadable: true, blocked: false },
      { unreadable: true, blocked: true },
    ])("handles independent read and write outcomes ($unreadable, $blocked)", ({ unreadable, blocked }) => {
      saveDraftRun(key, run);
      const recovery = attemptChange(change, unreadable, blocked);
      const expected = change === "replace" && !blocked ? replacement : undefined;
      expect(readProductDraft(key)?.run).toEqual(blocked ? run : expected);
      expect(readProductDraft(key, recovery)?.run).toEqual(expected);
      saveDraftValues(key, "edited", recovery);
      expect(readProductDraft(key)).toEqual({ values: "edited", run: expected });
      saveDraftRun(key, later);
      expect(readProductDraft(key, recovery)?.run).toEqual(later);
    });

    it.each([
      { unreadable: false, blocked: true },
      { unreadable: true, blocked: false },
    ])("keeps a later document's run when one operation succeeds ($unreadable, $blocked)", ({ unreadable, blocked }) => {
      saveDraftRun(key, run);
      const recovery = attemptChange(change, unreadable, blocked);
      saveDraftRun(key, later);
      saveDraftValues(key, "edited", recovery);
      expect(readProductDraft(key)).toEqual({ values: "edited", run: later });
    });

    it("keeps the decision across repeated faults and narrows it to the first observed predecessor", () => {
      saveDraftRun(key, run);
      const recovery = attemptChange(change, true, true);
      const reads = blockDraftReads(key);
      const writes = blockDraftWrites(key, "all");
      try {
        expect(readProductDraft(key, recovery)).toBeUndefined();
        saveDraftValues(key, "still blocked", recovery);
        reads.mockRestore();
        saveDraftValues(key, "readable but still blocked", recovery);
        expect(readProductDraft(key)?.run).toEqual(run);
        expect(readProductDraft(key, recovery)?.run).toBeUndefined();
      } finally {
        writes.mockRestore();
        reads.mockRestore();
      }
      saveDraftRun(key, later);
      saveDraftValues(key, "edited", recovery);
      expect(readProductDraft(key)).toEqual({ values: "edited", run: later });
    });

    it.each(["empty read", "values saved", "new acceptance"])("releases the pending change after %s", evidence => {
      saveDraftRun(key, run);
      const recovery = attemptChange(change, true, true);
      if (evidence === "empty read") {
        clearProductDraft(key);
        expect(readProductDraft(key, recovery)).toBeUndefined();
      } else {
        const reads = blockDraftReads(key);
        try {
          if (evidence === "values saved") saveDraftValues(key, "edited", recovery);
          else {
            saveDraftValues(key, later.input, recovery);
            beginDraftSubmission(key, recovery);
            saveDraftRun(key, later, recovery);
          }
        } finally {
          reads.mockRestore();
        }
        if (evidence === "values saved") expect(readProductDraft(key)).toEqual({ values: "edited" });
        else expect(readProductDraft(key, recovery)?.run).toEqual(later);
      }
      saveDraftRun(key, later);
      expect(readProductDraft(key, recovery)?.run).toEqual(later);
    });
  });

  it.each([false, true])("saves live fields independently of the accepted input (unreadable=%s)", unreadable => {
    saveDraftValues(key, { text: "Stale fields" });
    const values = { text: "  latest raw edit  " };
    const reads = unreadable ? blockDraftReads(key) : undefined;
    try {
      const recovery = { retiredIds: new Set<string>() };
      saveDraftValues(key, values, recovery);
      beginDraftSubmission(key, recovery);
      saveDraftRun(key, replacement, recovery);
    } finally {
      reads?.mockRestore();
    }
    expect(readProductDraft(key)).toEqual({ values, run: replacement });
  });

  it("keeps the accepted ID when a replay cannot read or rewrite its own matching binding", () => {
    saveDraftRun(key, replacement);
    const recovery = attemptChange("replace", true, true);
    expect(readProductDraft(key, recovery)?.run).toEqual(replacement);
  });

  it("does not erase an unobserved binding on an ordinary edit or an unrelated terminal failure", () => {
    saveDraftRun(key, later);
    const recovery = { retiredIds: new Set<string>() };
    const reads = blockDraftReads(key);
    try {
      removeDraftRun(key, run.scenarioSessionId, recovery);
      saveDraftValues(key, "edited", recovery);
    } finally {
      reads.mockRestore();
    }
    expect(readProductDraft(key, recovery)?.run).toEqual(later);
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
