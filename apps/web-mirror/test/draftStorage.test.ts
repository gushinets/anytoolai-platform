import { afterEach, describe, expect, it, vi } from "vitest";
import {
  beginDraftSubmission, clearProductDraft, createModeChoice, observeDraft, productDraftKey, readProductDraft, readProductDraftScenario,
  reconcileDraft, removeDraftRun, retryDraftChanges, saveDraftRun, saveDraftValues, saveProductDraftScenario, type DraftRecovery,
} from "../src/products/runtime/draftStorage";
import { blockDraftReads, blockDraftRemoval, blockDraftWrites } from "./support/draftRecovery";

const key = productDraftKey("proposal_ai", "generate");
const run = { scenarioSessionId: "session_1", input: { text: "accepted input" } };
const replacement = { scenarioSessionId: "replacement", input: { text: "Replacement" }, startedAtMs: Date.now() - 1500 };
const later = { scenarioSessionId: "later", input: { text: "Another document" } };
const anyString: unknown = expect.any(String);

function storedRecord() {
  const raw = sessionStorage.getItem(key);
  if (raw === null) return undefined;
  const parsed: unknown = JSON.parse(raw);
  if (typeof parsed !== "object" || parsed === null) throw new Error("Expected a draft record");
  return {
    ...parsed,
    ...("task" in parsed ? { task: parsed.task } : {}),
    ...("fieldsVersion" in parsed ? { fieldsVersion: parsed.fieldsVersion } : {}),
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
});

describe("tab draft storage", () => {
  it.each([false, true])("saves edits after an unverified deletion (fallback saved=%s)", fallback => {
    const recovery: DraftRecovery = {};
    saveDraftValues(key, "old", recovery);
    saveDraftRun(key, run);
    const removal = vi.spyOn(Storage.prototype, "removeItem");
    const reads = blockDraftReads(key, Infinity, () => removal.mock.calls.length > 0);
    const writes = fallback ? undefined : blockDraftWrites(key, "all");
    clearProductDraft(key, recovery);
    saveDraftValues(key, "after reset", recovery);
    expect(reads.mock.results.some(result => result.type === "throw")).toBe(true);
    reads.mockRestore();
    writes?.mockRestore();
    expect(readProductDraft(key)).toBeUndefined();
    reconcileDraft(key, recovery);
    expect(readProductDraft(key)).toEqual({ values: "after reset" });
  });

  it.each([false, true].flatMap(existing => ["applied", "refused", "superseded"].map(outcome => ({ existing, outcome }))))(
    "keeps the latest edit across an unverified write ($outcome, existing=$existing)", ({ existing, outcome }) => {
      const recovery: DraftRecovery = {};
      if (existing) saveDraftValues(key, "old", recovery);
      const write = outcome === "refused" ? blockDraftWrites(key, "all") : vi.spyOn(Storage.prototype, "setItem");
      const read = blockDraftReads(key, Infinity, () => write.mock.calls.length > 0);
      saveDraftValues(key, "first", recovery);
      saveDraftValues(key, "second", recovery);
      expect(read.mock.results.some(result => result.type === "throw")).toBe(true);
      read.mockRestore();
      write.mockRestore();

      if (outcome === "superseded") saveDraftValues(key, "later");
      reconcileDraft(key, recovery);
      expect(readProductDraft(key)).toEqual({ values: outcome === "superseded" ? "later" : "second" });
    },
  );

  it.each(["edit", "accept", "terminal failure", "reset"])("retries a silently ignored %s", action => {
    const recovery: DraftRecovery = {};
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    beginDraftSubmission(key, recovery);
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {});
    const remove = vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {});
    if (action === "edit") saveDraftValues(key, "edited", recovery);
    if (action === "accept") saveDraftRun(key, replacement, recovery);
    if (action === "terminal failure") removeDraftRun(key, run.scenarioSessionId, recovery);
    if (action === "reset") clearProductDraft(key, recovery);
    expect(write).toHaveBeenCalledOnce();
    expect(remove).toHaveBeenCalledTimes(action === "reset" ? 1 : 0);
    expect(readProductDraft(key)).toEqual({ values: "old", run });
    write.mockRestore();
    remove.mockRestore();

    if (action === "edit") retryDraftChanges(key, recovery);
    else saveDraftValues(key, "edited", recovery);
    const expected = action === "edit" ? run : action === "accept" ? replacement : undefined;
    expect(readProductDraft(key)).toEqual({ values: "edited", run: expected });
  });

  it.each(["empty", "legacy", "current"] as const)("applies the same transitions to a %s draft", initial => {
    if (initial === "legacy") sessionStorage.setItem(key, JSON.stringify({ v: 1, values: "old", run }));
    if (initial === "current") {
      saveDraftValues(key, "old");
      saveDraftRun(key, run);
    }
    const before = storedRecord();
    const set = vi.spyOn(Storage.prototype, "setItem");
    const remove = vi.spyOn(Storage.prototype, "removeItem");
    const recovery: DraftRecovery = {};
    expect(observeDraft(key, recovery)).toEqual(initial === "empty" ? undefined : { values: "old", run });
    expect(readProductDraft(key, recovery)).toEqual(readProductDraft(key));
    expect(set).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();

    const values = { text: "  edited draft\n", status: "default" };
    saveDraftValues(key, values, recovery);
    expect(set).toHaveBeenCalledOnce();
    expect(readProductDraft(key)).toEqual(initial === "empty" ? { values } : { values, run });
    const { task, fieldsVersion } = storedRecord()!;
    expect(task).toEqual(expect.any(String));
    expect(fieldsVersion).toEqual(expect.any(String));
    if (before?.task) expect(task).toBe(before.task);
    expect(fieldsVersion).not.toBe(before?.fieldsVersion);

    beginDraftSubmission(key, recovery);
    saveDraftRun(key, replacement, recovery);
    expect(set).toHaveBeenCalledTimes(2);
    expect(storedRecord()).toEqual({ v: 1, task, fieldsVersion, values, run: replacement });
    removeDraftRun(key, replacement.scenarioSessionId, recovery);
    expect(set).toHaveBeenCalledTimes(3);
    expect(storedRecord()).toEqual({ v: 1, task, fieldsVersion, values });

    clearProductDraft(key, recovery);
    expect(remove).toHaveBeenCalledExactlyOnceWith(key);
    expect(readProductDraft(key, recovery)).toBeUndefined();
    expect(sessionStorage.getItem(`${key}.task`)).toBeNull();
  });

  it.each([undefined, "", 5])("ignores an invalid saved session ID %s when editing", scenarioSessionId => {
    sessionStorage.setItem(key, JSON.stringify({ v: 1, run: { ...run, scenarioSessionId } }));
    const recovery: DraftRecovery = {};
    saveDraftValues(key, "edit", recovery);
    expect(readProductDraft(key)).toEqual({ values: "edit" });
  });

  it.each(["empty", "legacy"] as const)("establishes an identity before submitting a %s draft", initial => {
    if (initial === "legacy") sessionStorage.setItem(key, JSON.stringify({ v: 1, values: "old", run }));
    const recovery: DraftRecovery = {};
    beginDraftSubmission(key, recovery);
    expect(storedRecord()).toEqual({ v: 1, task: anyString, ...(initial === "legacy" ? { values: "old", run } : {}) });
    reconcileDraft(key, recovery);
    saveDraftRun(key, replacement, recovery);
    expect(readProductDraft(key)).toEqual(initial === "legacy" ? { values: "old", run: replacement } : { run: replacement });
  });

  it.each(["read at acceptance", "write at acceptance", "read since submission"] as const)(
    "retries the accepted replacement with fresh edited fields after %s", fault => {
      const recovery: DraftRecovery = {};
      saveDraftValues(key, "old");
      saveDraftRun(key, run);
      observeDraft(key, recovery);
      reconcileDraft(key, recovery);
      const submissionRead = fault === "read since submission" ? blockDraftReads(key) : undefined;
      beginDraftSubmission(key, recovery);
      const failure = submissionRead ?? (fault === "read at acceptance" ? blockDraftReads(key) : blockDraftWrites(key, "all"));
      const onSaved = vi.fn();
      try {
        saveDraftRun(key, replacement, recovery, onSaved);
        expect(onSaved).not.toHaveBeenCalled();
      } finally {
        failure.mockRestore();
      }
      expect(readProductDraft(key)).toEqual({ values: "old", run });
      expect(readProductDraft(key, recovery)).toEqual({ values: "old", run: replacement });
      saveDraftValues(key, "   revised\n", recovery);
      expect(readProductDraft(key)).toEqual({ values: "   revised\n", run: replacement });
      expect(onSaved).toHaveBeenCalledOnce();

      const set = vi.spyOn(Storage.prototype, "setItem");
      reconcileDraft(key, recovery);
      expect(set).not.toHaveBeenCalled();
      expect(onSaved).toHaveBeenCalledOnce();
    },
  );

  it.each(["run", "task", "fields"] as const)("checks the saved predecessor when a different document changed %s", change => {
    const recovery: DraftRecovery = {};
    saveDraftValues(key, "original");
    saveDraftRun(key, run);
    beginDraftSubmission(key, recovery);
    reconcileDraft(key, recovery);
    if (change === "task") clearProductDraft(key);
    saveDraftValues(key, "newer");
    if (change === "run") saveDraftRun(key, later);
    if (change === "task") saveDraftRun(key, run);

    const blocked = blockDraftReads(key);
    const onSaved = vi.fn();
    try {
      saveDraftRun(key, replacement, recovery, onSaved);
    } finally {
      blocked.mockRestore();
    }
    reconcileDraft(key, recovery);
    const expected = change === "run" ? later : change === "task" ? run : replacement;
    expect(readProductDraft(key)).toEqual({ values: "newer", run: expected });
    expect(onSaved).toHaveBeenCalledTimes(change === "fields" ? 1 : 0);
  });

  it.each([false, true])("never guesses the predecessor after an unreadable exit (legacy=%s)", legacy => {
    if (legacy) sessionStorage.setItem(key, JSON.stringify({ v: 1, run }));
    else saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    if (legacy) observeDraft(key, recovery);
    const blocked = blockDraftReads(key);
    try {
      beginDraftSubmission(key, recovery);
      reconcileDraft(key, recovery);
      saveDraftRun(key, replacement, recovery);
    } finally {
      blocked.mockRestore();
    }
    expect(readProductDraft(key, recovery)).toEqual({ run });
    reconcileDraft(key, recovery);
    saveDraftValues(key, "new edit", recovery);
    expect(readProductDraft(key)).toEqual({ values: "new edit", run });
  });

  it("retries a missed edit without making a later run the retry's predecessor", () => {
    saveDraftValues(key, "original");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    beginDraftSubmission(key, recovery);
    const writes = blockDraftWrites(key, "all");
    try {
      saveDraftValues(key, "my edit", recovery);
      reconcileDraft(key, recovery);
    } finally {
      writes.mockRestore();
    }
    saveDraftRun(key, later);

    retryDraftChanges(key, recovery);
    expect(readProductDraft(key)).toEqual({ values: "my edit", run: later });
    const onSaved = vi.fn();
    saveDraftRun(key, replacement, recovery, onSaved);
    expect(readProductDraft(key)).toEqual({ values: "my edit", run: later });
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("discovers an unreadable predecessor within the submitting document", () => {
    sessionStorage.setItem(key, JSON.stringify({ v: 1, values: "original", run }));
    const recovery: DraftRecovery = {};
    const blocked = blockDraftReads(key);
    try {
      beginDraftSubmission(key, recovery);
      saveDraftRun(key, replacement, recovery);
    } finally {
      blocked.mockRestore();
    }
    saveDraftValues(key, "new edit", recovery);
    expect(readProductDraft(key)).toEqual({ values: "new edit", run: replacement });
  });

  it.each(["edit", "submit", "exit", "accept"] as const)("flushes the last unsaved fields on %s", stage => {
    saveDraftValues(key, "original");
    saveDraftRun(key, run);
    const writes = blockDraftWrites(key, "all");
    const recovery: DraftRecovery = {};
    try {
      saveDraftValues(key, "first", recovery);
      if (stage === "edit") writes.mockRestore();
      saveDraftValues(key, "last", recovery);
      if (stage === "submit") writes.mockRestore();
      beginDraftSubmission(key, recovery);
      if (stage === "exit") writes.mockRestore();
      reconcileDraft(key, recovery);
    } finally {
      writes.mockRestore();
    }
    expect(readProductDraft(key)?.values).toBe(stage === "accept" ? "original" : "last");
    saveDraftRun(key, replacement, recovery);
    expect(readProductDraft(key)).toEqual({ values: "last", run: replacement });
    const set = vi.spyOn(Storage.prototype, "setItem");
    reconcileDraft(key, recovery);
    expect(set).not.toHaveBeenCalled();
  });

  it.each([false, true])("preserves X → Y → X on a different document (edit saved at exit=%s)", savedAtExit => {
    saveDraftValues(key, "X");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    const writes = blockDraftWrites(key, "all");
    try {
      saveDraftValues(key, "stale", recovery);
      if (savedAtExit) writes.mockRestore();
      reconcileDraft(key, recovery);
    } finally {
      writes.mockRestore();
    }
    saveDraftValues(key, "Y");
    saveDraftValues(key, "X");
    const after = storedRecord();
    const set = vi.spyOn(Storage.prototype, "setItem");
    expect(readProductDraft(key, recovery)).toEqual({ values: "X", run });
    reconcileDraft(key, recovery);
    expect(set).not.toHaveBeenCalled();
    expect(storedRecord()).toEqual(after);
  });

  it.each(["new edit", "reset", "run"] as const)("retries only changes that survive a later %s", change => {
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    const writes = blockDraftWrites(key, "all");
    try {
      saveDraftValues(key, "missed", recovery);
      reconcileDraft(key, recovery);
    } finally {
      writes.mockRestore();
    }
    if (change === "new edit") saveDraftValues(key, "new", recovery);
    if (change === "reset") clearProductDraft(key);
    if (change === "run") saveDraftRun(key, later);
    reconcileDraft(key, recovery);
    const expected = change === "reset" ? undefined : {
      values: change === "new edit" ? "new" : "missed",
      run: change === "run" ? later : run,
    };
    expect(readProductDraft(key)).toEqual(expected);
  });

  it.each([false, true])("retains a reset across read failures (fallback blocked=%s)", fallbackBlocked => {
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const oldTask = storedRecord()?.task;
    const recovery: DraftRecovery = {};
    observeDraft(key, recovery);
    const remove = blockDraftRemoval(key);
    const reads = blockDraftReads(key);
    const writes = fallbackBlocked ? blockDraftWrites(key, "all") : undefined;
    try {
      clearProductDraft(key, recovery);
      expect(remove).toHaveBeenCalledWith(key);
      reconcileDraft(key, recovery);
    } finally {
      reads.mockRestore();
      remove.mockRestore();
      writes?.mockRestore();
    }
    expect(readProductDraft(key, recovery)).toBeUndefined();
    if (fallbackBlocked) expect(readProductDraft(key)).toEqual({ values: "old", run });
    else expect(storedRecord()).toEqual({ v: 1, task: anyString });
    saveDraftValues(key, "new", recovery);
    expect(readProductDraft(key)).toEqual({ values: "new" });
    expect(storedRecord()?.task).not.toBe(oldTask);
  });

  it("applies an unreadable reset explicitly made after Back to the current run", () => {
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    observeDraft(key, recovery);
    reconcileDraft(key, recovery);
    saveDraftValues(key, "later fields");
    saveDraftRun(key, later);
    const reads = blockDraftReads(key);
    const removal = blockDraftRemoval(key);
    const writes = blockDraftWrites(key, "all");
    try {
      clearProductDraft(key, recovery);
      expect(removal).toHaveBeenCalledWith(key);
      expect(writes).toHaveBeenCalledWith(key, anyString);
    } finally {
      reads.mockRestore();
      removal.mockRestore();
      writes.mockRestore();
    }

    expect(readProductDraft(key)).toEqual({ values: "later fields", run: later });
    expect(readProductDraft(key, recovery)).toBeUndefined();
    saveDraftValues(key, "new task", recovery);
    expect(readProductDraft(key)).toEqual({ values: "new task" });
  });

  it.each([
    { afterBack: true, left: false },
    { afterBack: true, left: true },
    { afterBack: false, left: true },
  ])("scopes a submission after an unreadable reset to the new task (Back=$afterBack, left=$left)", ({ afterBack, left }) => {
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    observeDraft(key, recovery);
    if (afterBack) reconcileDraft(key, recovery);
    saveDraftValues(key, "later fields");
    saveDraftRun(key, later);
    if (!afterBack) observeDraft(key, recovery);
    const reads = blockDraftReads(key);
    const removal = blockDraftRemoval(key);
    const writes = blockDraftWrites(key, "all");
    try {
      clearProductDraft(key, recovery);
      saveDraftValues(key, "new task", recovery);
      beginDraftSubmission(key, recovery);
      saveDraftRun(key, replacement, recovery);
      if (left) reconcileDraft(key, recovery);
    } finally {
      reads.mockRestore();
      removal.mockRestore();
      writes.mockRestore();
    }

    expect(readProductDraft(key)).toEqual({ values: "later fields", run: later });
    saveDraftValues(key, "new edit", recovery);
    expect(readProductDraft(key)).toEqual({ values: "new edit", run: afterBack && left ? later : replacement });
  });

  it("persists the pending reset's task before submitting even without an edit", () => {
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    const removal = blockDraftRemoval(key);
    const writes = blockDraftWrites(key, "all");
    try {
      clearProductDraft(key, recovery);
    } finally {
      writes.mockRestore();
      removal.mockRestore();
    }

    beginDraftSubmission(key, recovery);
    expect(storedRecord()).toEqual({ v: 1, task: anyString });
    reconcileDraft(key, recovery);
    saveDraftRun(key, replacement, recovery);
    expect(readProductDraft(key)).toEqual({ run: replacement });
  });

  it.each([false, true])("saves the edit made after a pending reset if its basis still matches (superseded=%s)", superseded => {
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    observeDraft(key, recovery);
    const reads = blockDraftReads(key);
    const removal = blockDraftRemoval(key);
    const writes = blockDraftWrites(key, "all");
    const values = "  new after reset  ";
    try {
      clearProductDraft(key, recovery);
      saveDraftValues(key, values, recovery);
      reconcileDraft(key, recovery);
    } finally {
      reads.mockRestore();
      removal.mockRestore();
      writes.mockRestore();
    }

    if (superseded) {
      saveDraftValues(key, "another document");
      saveDraftRun(key, later);
    }
    reconcileDraft(key, recovery);
    expect(readProductDraft(key)).toEqual(superseded ? { values: "another document", run: later } : { values });
  });

  it("uses the observed reset task for a post-Back edit if a later read fails", () => {
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    const removal = blockDraftRemoval(key);
    const writes = blockDraftWrites(key, "all");
    try {
      clearProductDraft(key, recovery);
      reconcileDraft(key, recovery);
    } finally {
      removal.mockRestore();
      writes.mockRestore();
    }

    expect(observeDraft(key, recovery)).toBeUndefined();
    const reads = blockDraftReads(key);
    try {
      saveDraftValues(key, "fresh edit after Back", recovery);
    } finally {
      reads.mockRestore();
    }
    reconcileDraft(key, recovery);
    expect(readProductDraft(key)).toEqual({ values: "fresh edit after Back" });
  });

  it("uses the physical draft as the basis for consecutive blocked resets", () => {
    saveDraftValues(key, "old");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    const removal = blockDraftRemoval(key);
    const writes = blockDraftWrites(key, "all");
    try {
      clearProductDraft(key, recovery);
      expect(observeDraft(key, recovery)).toBeUndefined();
      const reads = blockDraftReads(key);
      try {
        clearProductDraft(key, recovery);
        saveDraftValues(key, "edit after second reset", recovery);
        reconcileDraft(key, recovery);
      } finally {
        reads.mockRestore();
      }
    } finally {
      removal.mockRestore();
      writes.mockRestore();
    }

    reconcileDraft(key, recovery);
    expect(readProductDraft(key)).toEqual({ values: "edit after second reset" });
  });

  it.each([false, true])("preserves another document's run after a reset failed (known task=%s)", known => {
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    if (known) observeDraft(key, recovery);
    const remove = blockDraftRemoval(key);
    const reads = blockDraftReads(key);
    const writes = blockDraftWrites(key, "all");
    try {
      clearProductDraft(key, recovery);
      reconcileDraft(key, recovery);
    } finally {
      reads.mockRestore();
      writes.mockRestore();
      remove.mockRestore();
    }
    saveDraftRun(key, later);
    const backReads = blockDraftReads(key);
    try {
      saveDraftValues(key, "edited after Back", recovery);
    } finally {
      backReads.mockRestore();
    }
    reconcileDraft(key, recovery);
    expect(readProductDraft(key)).toEqual({ values: "edited after Back", run: later });
  });

  it.each(["local", "elsewhere", "other mode"] as const)("keeps a late acceptance scoped to its task after a reset %s", scope => {
    saveDraftValues(key, "same");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    beginDraftSubmission(key, recovery);
    reconcileDraft(key, recovery);
    clearProductDraft(scope === "other mode" ? productDraftKey("proposal_ai", "other") : key,
      scope === "local" ? recovery : undefined);
    saveDraftValues(key, "same");
    saveDraftRun(key, replacement, recovery);
    expect(readProductDraft(key)).toEqual(scope === "other mode" ? { values: "same", run: replacement } : { values: "same" });
  });

  it.each([false, true])("keeps a failed post-Back rewrite scoped to its visit (another exit=%s)", anotherExit => {
    const visit: DraftRecovery = {};
    saveDraftValues(key, run.input);
    saveDraftRun(key, run);
    observeDraft(key, visit);
    reconcileDraft(key, visit);
    saveDraftValues(key, later.input);
    saveDraftRun(key, later);

    const reads = blockDraftReads(key);
    beginDraftSubmission(key, visit);
    saveDraftRun(key, replacement, visit);
    removeDraftRun(key, replacement.scenarioSessionId, visit);
    if (anotherExit) reconcileDraft(key, visit);
    reads.mockRestore();

    const newer = { scenarioSessionId: "newer", input: later.input };
    if (anotherExit) saveDraftRun(key, newer);
    saveDraftValues(key, "after failure", visit);
    reconcileDraft(key, visit);
    expect(readProductDraft(key)).toEqual(anotherExit
      ? { values: "after failure", run: newer } : { values: "after failure" });
  });

  it.each([false, true])("checks a new start independently of an unrelated link (another exit=%s)", anotherExit => {
    const visit: DraftRecovery = {};
    const reads = blockDraftReads(key);
    clearProductDraft(key, visit, "unavailable-link");
    observeDraft(key, visit);
    saveDraftValues(key, replacement.input, visit);
    beginDraftSubmission(key, visit);
    if (anotherExit) reconcileDraft(key, visit);
    reads.mockRestore();
    if (anotherExit) {
      saveDraftValues(key, later.input);
      saveDraftRun(key, later);
    }

    saveDraftRun(key, replacement, visit);
    reconcileDraft(key, visit);
    const expected = anotherExit ? later : replacement;
    expect(readProductDraft(key)).toEqual({ values: expected.input, run: expected });
  });

  it.each([false, true])("only retires the matching pending acceptance (matches=%s)", matching => {
    saveDraftValues(key, "current");
    saveDraftRun(key, run);
    const recovery: DraftRecovery = {};
    beginDraftSubmission(key, recovery);
    const writes = blockDraftWrites(key, "all");
    const onSaved = vi.fn();
    try {
      saveDraftRun(key, replacement, recovery, onSaved);
      removeDraftRun(key, matching ? replacement.scenarioSessionId : later.scenarioSessionId, recovery);
      expect(readProductDraft(key)).toEqual({ values: "current", run });
      expect(readProductDraft(key, recovery)).toEqual(matching
        ? { values: "current" } : { values: "current", run: replacement });
    } finally {
      writes.mockRestore();
    }
    saveDraftValues(key, "new", recovery);
    expect(readProductDraft(key)).toEqual(matching ? { values: "new" } : { values: "new", run: replacement });
    expect(onSaved).toHaveBeenCalledTimes(matching ? 0 : 1);
  });

  it("removes a known failed ID after a read fault and keeps an unrelated binding", () => {
    saveDraftRun(key, later);
    const recovery: DraftRecovery = {};
    const reads = blockDraftReads(key);
    try {
      removeDraftRun(key, run.scenarioSessionId, recovery);
      saveDraftValues(key, "edited", recovery);
    } finally {
      reads.mockRestore();
    }
    expect(readProductDraft(key, recovery)).toEqual({ values: "edited", run: later });
    reconcileDraft(key, recovery);
    expect(readProductDraft(key)).toEqual({ values: "edited", run: later });
  });

  it("keeps the original input and time on a replay without another write", () => {
    saveDraftRun(key, replacement);
    const recovery: DraftRecovery = {};
    beginDraftSubmission(key, recovery);
    const set = vi.spyOn(Storage.prototype, "setItem");
    const onSaved = vi.fn();
    saveDraftRun(key, { ...replacement, input: "different", startedAtMs: Date.now() }, recovery, onSaved);
    expect(readProductDraft(key)?.run).toEqual(replacement);
    expect(set).not.toHaveBeenCalled();
    expect(onSaved).toHaveBeenCalledOnce();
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
    const nextRun = { ...run, scenarioSessionId: "next" };
    saveDraftRun(key, { ...nextRun, startedAtMs: 1_060_001 });
    expect(readProductDraft(key)?.run).toEqual(nextRun);
  });

  it("keeps the selected scenario separate for each product", () => {
    expect(readProductDraftScenario("client_update_writer")).toBeUndefined();
    saveProductDraftScenario("client_update_writer", "client_update_writer.reply_draft_v1");
    saveProductDraftScenario("proposal_ai", "proposal_ai.generate_v1");
    expect(readProductDraftScenario("client_update_writer")).toBe("client_update_writer.reply_draft_v1");
    expect(readProductDraftScenario("proposal_ai")).toBe("proposal_ai.generate_v1");
  });

  it("recognizes an already selected mode while only the revision write is blocked", () => {
    const product = "client_update_writer";
    const reply = "client_update_writer.reply_draft_v1";
    const choice = createModeChoice(product);
    choice.select(reply);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("Full"); });
    choice.select(reply);
    expect(choice.isSelected(reply)).toBe(true);
    choice.select("client_update_writer.update_v1");
    expect(choice.isSelected("client_update_writer.update_v1")).toBeUndefined();
  });

  it.each([false, true])("retries the latest mode after consecutive unverified choices (reselected=%s)", reselected => {
    const product = "client_update_writer";
    const reply = "client_update_writer.reply_draft_v1";
    const prepaid = "client_update_writer.prepaid_request_v1";
    const choice = createModeChoice(product);
    const reads = blockDraftReads(`anytoolai.product_draft_scenario.${product}`, Infinity, value => value !== null);
    choice.select(reply);
    const writes = blockDraftWrites(`anytoolai.product_draft_scenario.${product}`, "all");
    choice.select(prepaid);
    choice.select(prepaid);
    writes.mockRestore();
    reads.mockRestore();
    expect(readProductDraftScenario(product)).toBe(reply);
    if (reselected) createModeChoice(product).select(reply);
    choice.retry();
    expect(readProductDraftScenario(product)).toBe(reselected ? reply : prepaid);
  });

  it.each([undefined, { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" }])(
    "reads a legacy mode and preserves a later explicit choice after a failed save (owner=%j)", owner => {
      const product = "client_update_writer";
      const reply = "client_update_writer.reply_draft_v1";
      const key = owner
        ? `anytoolai.paid_draft.v1.${JSON.stringify([owner.tenantId, owner.region, owner.userId])}.scenario.${product}`
        : `anytoolai.product_draft_scenario.${product}`;
      sessionStorage.setItem(key, reply);
      expect(readProductDraftScenario(product, owner)).toBe(reply);
      const earlier = createModeChoice(product, owner);
      vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(() => { throw new Error("Full"); });
      earlier.select("client_update_writer.update_v1");
      createModeChoice(product, owner).select(reply);
      earlier.retry();
      expect(readProductDraftScenario(product, owner)).toBe(reply);
    },
  );

  it("retries a transient read of an unsent draft and its selected scenario", () => {
    const productId = "client_update_writer";
    const scenarioId = "client_update_writer.reply_draft_v1";
    const scenarioKey = `anytoolai.product_draft_scenario.${productId}`;
    const values = { text: "Unsent draft with a selected mode" };
    saveDraftValues(key, values);
    saveProductDraftScenario(productId, scenarioId);
    const writes = vi.spyOn(Storage.prototype, "setItem");
    const draftRead = blockDraftReads(key, 1);
    try {
      expect(observeDraft(key, {})).toEqual({ values });
      expect(draftRead.mock.calls.filter(([item]) => item === key)).toHaveLength(2);
    } finally {
      draftRead.mockRestore();
    }
    const scenarioRead = blockDraftReads(scenarioKey, 1);
    expect(readProductDraftScenario(productId)).toBe(scenarioId);
    expect(scenarioRead.mock.calls.filter(([item]) => item === scenarioKey)).toHaveLength(2);
    expect(writes).not.toHaveBeenCalled();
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
    expect(readProductDraft(key)).toBeUndefined();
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
