import { expect, vi } from "vitest";

export function blockDraftReads(key: string, failures = Infinity, when = (_raw: string | null) => true) {
  const get = Storage.prototype.getItem;
  return vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, item) {
    const raw = get.call(this, item);
    if (this === window.sessionStorage && item === key && when(raw) && failures-- > 0) throw new Error("Read blocked");
    return raw;
  });
}

export function blockDraftRemoval(...keys: string[]) {
  const remove = Storage.prototype.removeItem;
  return vi.spyOn(Storage.prototype, "removeItem").mockImplementation(function (this: Storage, item) {
    if (this === window.sessionStorage && keys.includes(item)) throw new Error("Removal blocked");
    remove.call(this, item);
  });
}

export function blockDraftWrites(key: string, scope: "all" | "values-only") {
  const set = Storage.prototype.setItem;
  return vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, item, value) {
    if (this === window.sessionStorage && item === key) {
      // The selected Writer mode is a plain string, unlike a form draft.
      const draft: unknown = scope === "values-only" ? JSON.parse(value) : null;
      if (scope === "all" || (draft !== null && typeof draft === "object" && "values" in draft && !("run" in draft))) {
        throw new DOMException("Full", "QuotaExceededError");
      }
    }
    set.call(this, item, value);
  });
}

export function expectNoRunRequests(calls: { key: string }[]) {
  expect(calls.map(({ key }) => key).filter(key =>
    key.startsWith("GET /v1/scenario-sessions/") || key.startsWith("GET /v1/results/") || key.endsWith("/start"),
  )).toEqual([]);
}
