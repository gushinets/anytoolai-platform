import { describe, expect, it, vi } from "vitest";
import { PlatformApiClient } from "../../src/api/client";
import { prepareScenarioStart, restorePaidScenarioStart } from "../../src/scenarios/prepareScenarioStart";
import { parsePaidStartRecovery, persistPaidStartRecovery, readPaidStartRecovery, rememberPaidResult, type PaidStartPersistence } from "../../src/scenarios/paidStartRecovery";
import { memoryTabStorage } from "../testUtils/tabStorage";

const owner = { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" };
const accepted = () => Response.json({ scenario_session_id: "session_1", job_id: "job_1", status: "started", allowed_next_actions: [], result_artifact_id: null });
const scenarios = ["proposal_ai.generate_v1", "client_update_writer.update_v1", "client_update_writer.prepaid_request_v1", "client_update_writer.reply_draft_v1", "brief_decoder.decode_v1", "acceptance_builder.draft_v1", "acceptance_builder.check_v1"];
function persistence(): PaidStartPersistence { return { storage: memoryTabStorage(), owner, isCurrent: () => true }; }

function failVerification(saved: PaidStartPersistence, kind: "pending" | "accepted", onFailure?: (key: string) => void) {
  const { storage } = saved;
  const write = storage.setItem;
  const read = vi.spyOn(storage, "getItem");
  storage.setItem = (key, value) => {
    write(key, value);
    if (parsePaidStartRecovery(JSON.parse(value))?.kind !== kind) return;
    storage.setItem = write;
    read.mockImplementationOnce(() => {
      onFailure?.(key);
      throw new Error("Verification read failed");
    });
  };
}

describe("paid prepared starts", () => {
  it("reports persisted recovery before sending, never on late acceptance", async () => {
    const saved = persistence();
    const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: { text: "Frozen request" } };
    let finish!: (response: Response) => void;
    const onRecoveryPersisted = vi.fn(() => {
      expect(readPaidStartRecovery(saved, request.productId)).toMatchObject({ kind: "pending", request });
    });
    const fetchImpl = vi.fn(() => {
      expect(onRecoveryPersisted).toHaveBeenCalledOnce();
      return new Promise<Response>((resolve) => { finish = resolve; });
    });
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const inFlight = prepareScenarioStart(request, saved).execute(client, { onRecoveryPersisted });
    expect(onRecoveryPersisted).toHaveBeenCalledOnce();
    finish(accepted());
    expect((await inFlight).ok).toBe(true);
    expect(onRecoveryPersisted).toHaveBeenCalledOnce();
  });
  it("keeps a newer pending across late acceptance and dismissal of the older handle", async () => {
    const saved = persistence();
    let finish!: (response: Response) => void;
    const fetchImpl = vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; }));
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: { text: "Old request" } };
    const old = prepareScenarioStart(request, saved);
    const inFlight = old.execute(client);
    const newer = { version: 1, kind: "pending", owner, productId: request.productId, scenarioId: request.scenarioId, idempotencyKey: "newer_key",
      request: { ...request, input: { text: "Newer frozen request" } } };
    // Emulate an already-restored newer document, independently of this handle's memory.
    saved.storage.setItem(`anytoolai.paid_start.v1.${request.productId}`, JSON.stringify(newer));
    finish(accepted());
    expect((await inFlight).ok).toBe(true);
    old.forgetRecovery();
    expect(readPaidStartRecovery(saved, request.productId)).toEqual(newer);
    expect(await old.execute(client)).toEqual({ ok: false, error: { type: "local_error", code: "paid_recovery_pending" } });
    expect(fetchImpl).toHaveBeenCalledOnce();
  });
  it.each(["cleared", "replaced"].flatMap(change => [false, true].map(unverified => ({ change, unverified }))))(
    "does not reclaim a $change start on retry or replay (unverified=$unverified)", async ({ change, unverified }) => {
      const saved = persistence();
      const fetchImpl = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("lost response"));
      const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
      const productId = "proposal_ai";
      const original = prepareScenarioStart({ productId, scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }, saved);
      if (unverified) failVerification(saved, "pending");
      expect((await original.execute(client)).ok).toBe(false);
      const pending = readPaidStartRecovery(saved, productId);
      if (pending?.kind !== "pending") throw new Error("pending expected");
      const replay = restorePaidScenarioStart(pending, saved);
      replay.forgetRecovery();
      if (change === "replaced") {
        rememberPaidResult(saved, { version: 1, kind: "accepted", owner, productId, scenarioId: scenarios[0], scenarioSessionId: "newer" });
      }
      const expected = readPaidStartRecovery(saved, productId);
      for (const handle of [original, restorePaidScenarioStart(pending, saved)]) {
        expect(await handle.execute(client)).toMatchObject({ ok: false, error: { code: "paid_recovery_pending" } });
        expect(readPaidStartRecovery(saved, productId)).toEqual(expected);
      }
      expect(fetchImpl).toHaveBeenCalledTimes(unverified ? 0 : 1);
    },
  );
  it("can retry a pending write whose verification failed while the same key is current", async () => {
    const saved = persistence();
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async () => accepted());
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const productId = "proposal_ai";
    const handle = prepareScenarioStart({ productId, scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }, saved);
    failVerification(saved, "pending");
    expect(await handle.execute(client)).toMatchObject({ ok: false, error: { code: "paid_storage_unavailable" } });
    expect(fetchImpl).not.toHaveBeenCalled();
    const pending = readPaidStartRecovery(saved, productId);
    if (pending?.kind !== "pending") throw new Error("pending expected");
    expect((await handle.execute(client)).ok).toBe(true);
    expect(new Headers(fetchImpl.mock.calls[0][1]?.headers).get("Idempotency-Key")).toBe(pending.idempotencyKey);
  });
  it.each([true, false])("requires the same pending key after a write reports failure (still current: %s)", async stillCurrent => {
    const saved = persistence();
    const { storage } = saved;
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async () => accepted());
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const productId = "proposal_ai";
    const recoveryKey = `anytoolai.paid_start.v1.${productId}`;
    const write = storage.setItem;
    vi.spyOn(storage, "setItem").mockImplementationOnce((key, raw) => {
      write(key, raw);
      throw new Error("Write reported failure after storage changed");
    });
    const handle = prepareScenarioStart({ productId, scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }, saved);
    expect(await handle.execute(client)).toMatchObject({ ok: false, error: { code: "paid_storage_unavailable" } });
    expect(fetchImpl).not.toHaveBeenCalled();
    const pending = readPaidStartRecovery(saved, productId);
    if (pending?.kind !== "pending") throw new Error("Pending write expected");
    if (!stillCurrent) storage.removeItem(recoveryKey);
    expect((await handle.execute(client)).ok).toBe(stillCurrent);
    expect(fetchImpl).toHaveBeenCalledTimes(stillCurrent ? 1 : 0);
    if (stillCurrent) {
      expect(new Headers(fetchImpl.mock.calls[0][1]?.headers).get("Idempotency-Key")).toBe(pending.idempotencyKey);
    }
  });
  it.each(["unchanged", "cleared", "replaced", "unreadable", "identity changed"])(
    "binds only a confirmed accepted record after a verification error (%s)", async change => {
      const saved = persistence();
      const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl: async () => accepted() });
      const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: {} };
      const onRecoveryAccepted = vi.fn();
      failVerification(saved, "accepted", key => {
        if (change === "cleared") saved.storage.removeItem(key);
        if (change === "replaced") saved.storage.setItem(key, JSON.stringify({
          version: 1, kind: "accepted", owner, productId: request.productId, scenarioId: request.scenarioId, scenarioSessionId: "newer",
        }));
        if (change === "unreadable") saved.storage.getItem = () => { throw new Error("Blocked"); };
        if (change === "identity changed") saved.isCurrent = () => false;
      });
      expect((await prepareScenarioStart(request, saved).execute(client, { onRecoveryAccepted })).ok).toBe(true);
      expect(onRecoveryAccepted).toHaveBeenCalledTimes(change === "unchanged" ? 1 : 0);
      if (change === "cleared") expect(readPaidStartRecovery(saved, request.productId)).toBeNull();
      if (change === "replaced") expect(readPaidStartRecovery(saved, request.productId)).toMatchObject({ scenarioSessionId: "newer" });
    },
  );
  it("does not let an old handle dismiss a newer accepted result", async () => {
    const saved = persistence();
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl: vi.fn(async () => accepted()) });
    const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: {} };
    const old = prepareScenarioStart(request, saved);
    await old.execute(client);
    const newer = { version: 1 as const, kind: "accepted" as const, owner, productId: request.productId, scenarioId: request.scenarioId, scenarioSessionId: "newer_session" };
    persistPaidStartRecovery(saved, newer);
    old.forgetRecovery();
    expect(readPaidStartRecovery(saved, request.productId)).toEqual(newer);
  });
  it("does not replace a newer accepted reference with an older late acceptance", async () => {
    const saved = persistence();
    let finish!: (response: Response) => void;
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl: vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; })) });
    const productId = "proposal_ai";
    const old = prepareScenarioStart({ productId, scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }, saved);
    const inFlight = old.execute(client);
    const newer = { version: 1, kind: "accepted", owner, productId, scenarioId: scenarios[0], scenarioSessionId: "newer_session" };
    saved.storage.setItem(`anytoolai.paid_start.v1.${productId}`, JSON.stringify(newer));
    finish(accepted());
    expect((await inFlight).ok).toBe(true);
    old.forgetRecovery();
    expect(readPaidStartRecovery(saved, productId)).toEqual(newer);
  });
  it.each(["same", "edited"])("releases a definitely rejected request before retry with %s input", async input => {
    const saved = persistence();
    const fetchImpl = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({ error: { code: "quota_capacity_reserved", message: "Busy", request_id: "req_1" } }, { status: 429 })).mockImplementation(async () => accepted());
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: { text: "Original input" } };
    const prepared = prepareScenarioStart(request, saved);
    expect((await prepared.execute(client)).ok).toBe(false);
    const remove = saved.storage.removeItem;
    const read = vi.spyOn(saved.storage, "getItem");
    saved.storage.removeItem = key => {
      remove(key);
      read.mockImplementation(() => { throw new Error("Unavailable after removal"); });
    };
    try {
      expect(() => prepared.forgetRecovery()).toThrow("Unavailable after removal");
    } finally {
      read.mockRestore();
    }
    expect(readPaidStartRecovery(saved, request.productId)).toBeNull();
    prepared.forgetRecovery();
    const retry = input === "same" ? prepared : prepareScenarioStart({ ...request, input: { text: "Edited input" } }, saved);
    expect((await retry.execute(client)).ok).toBe(true);
    const keys = fetchImpl.mock.calls.map(([, options]) => new Headers(options?.headers).get("Idempotency-Key"));
    expect(keys[0]).toBeTruthy();
    expect(keys[0] === keys[1]).toBe(input === "same");
  });
  it("does not replace the frozen request under the same pending key", async () => {
    const saved = persistence();
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl: vi.fn().mockRejectedValue(new TypeError("lost response")) });
    const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: { text: "Original input" } };
    await prepareScenarioStart(request, saved).execute(client);
    const pending = readPaidStartRecovery(saved, request.productId)!;
    if (pending.kind !== "pending") throw new Error("pending expected");
    expect(() => persistPaidStartRecovery(saved, { ...pending, request: { ...request, input: { text: "Changed input" } } })).toThrow("paid_recovery_pending");
    expect(readPaidStartRecovery(saved, request.productId)).toEqual(pending);
  });
  it("refuses a fresh key when another pending is current and still permits its same-key recovery", async () => {
    const saved = persistence();
    const fetchImpl = vi.fn<typeof fetch>().mockRejectedValueOnce(new TypeError("lost response")).mockImplementation(async () => accepted());
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: { text: "Frozen request" } };
    await prepareScenarioStart(request, saved).execute(client);
    const pending = readPaidStartRecovery(saved, request.productId)!;
    const onRecoveryPersisted = vi.fn();
    expect(await prepareScenarioStart({ ...request, input: { text: "New request" } }, saved).execute(client, { onRecoveryPersisted })).toEqual({
      ok: false, error: { type: "local_error", code: "paid_recovery_pending" },
    });
    expect(onRecoveryPersisted).not.toHaveBeenCalled();
    expect(fetchImpl).toHaveBeenCalledOnce();
    expect(readPaidStartRecovery(saved, request.productId)).toEqual(pending);
    if (pending.kind !== "pending") throw new Error("pending expected");
    expect((await restorePaidScenarioStart(pending, saved).execute(client)).ok).toBe(true);
    expect(fetchImpl.mock.calls[1][1]?.headers).toEqual(fetchImpl.mock.calls[0][1]?.headers);
    expect(fetchImpl.mock.calls[1][1]?.body).toBe(fetchImpl.mock.calls[0][1]?.body);
  });
  it("preserves a pending request/key when selecting a historical result in another scenario", () => {
    const saved = persistence();
    const productId = "acceptance_builder";
    const scenarioId = "acceptance_builder.draft_v1";
    const pending = { version: 1 as const, kind: "pending" as const, owner, productId, scenarioId, idempotencyKey: "original_key",
      request: { productId, scenarioId, frontendId: "web_mirror", input: { brief_text: "Frozen input" } } };
    persistPaidStartRecovery(saved, pending);
    rememberPaidResult(saved, { version: 1, kind: "accepted", owner, productId, scenarioId: "acceptance_builder.check_v1", scenarioSessionId: "historical_check" });
    expect(readPaidStartRecovery(saved, productId)).toEqual(pending);
  });
  it("remembers a selected result when there is no pending operation", () => {
    const saved = persistence();
    const selected = { version: 1 as const, kind: "accepted" as const, owner, productId: "proposal_ai", scenarioId: scenarios[0], scenarioSessionId: "selected" };
    rememberPaidResult(saved, { ...selected, scenarioSessionId: "old" });
    rememberPaidResult(saved, selected);
    expect(readPaidStartRecovery(saved, selected.productId)).toEqual(selected);
  });
  it.each(scenarios)("replays %s with the original frozen body/key after a lost response and reload", async (scenarioId) => {
    const saved = persistence();
    const requests: RequestInit[] = [];
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (_, init) => {
      requests.push(init!);
      if (requests.length === 1) throw new TypeError("lost response");
      return accepted();
    });
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const request = { productId: scenarioId.split(".")[0], scenarioId, frontendId: "web_mirror", input: { text: "original" } };
    expect((await prepareScenarioStart(request, saved).execute(client)).ok).toBe(false);
    request.input.text = "changed";
    const recovery = readPaidStartRecovery(saved, request.productId)!;
    expect(recovery.kind).toBe("pending");
    if (recovery.kind !== "pending") throw new Error("pending expected");
    await restorePaidScenarioStart(recovery, saved).execute(client);
    expect(requests[1].headers).toEqual(requests[0].headers);
    expect(requests[1].body).toBe(requests[0].body);
    expect(requests[1].body).toContain("original");
    const final = readPaidStartRecovery(saved, request.productId)!;
    expect(final).toMatchObject({ version: 1, kind: "accepted", scenarioSessionId: "session_1", owner });
    expect(final).not.toHaveProperty("request");
  });
  it.each(["throw", "silent refusal"])("allows a fresh retry after a failed first write (%s)", async failure => {
    const saved = persistence();
    vi.spyOn(saved.storage, "setItem").mockImplementationOnce(() => {
      if (failure === "throw") throw new Error("storage denied");
    });
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async () => accepted());
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    const onRecoveryPersisted = vi.fn();
    const handle = prepareScenarioStart({ productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }, saved);
    const result = await handle.execute(client, { onRecoveryPersisted });
    expect(result).toEqual({ ok: false, error: { type: "local_error", code: "paid_storage_unavailable" } });
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(onRecoveryPersisted).not.toHaveBeenCalled();
    expect(readPaidStartRecovery(saved, "proposal_ai")).toBeNull();
    expect((await handle.execute(client, { onRecoveryPersisted })).ok).toBe(true);
    expect(onRecoveryPersisted).toHaveBeenCalledOnce();
    expect(fetchImpl).toHaveBeenCalledOnce();
    expect(readPaidStartRecovery(saved, "proposal_ai")).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
  });
  it("clears a different owner's frozen input", async () => {
    const saved = persistence();
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl: vi.fn().mockRejectedValue(new Error()) });
    await prepareScenarioStart({ productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: { private: "text" } }, saved).execute(client);
    expect(readPaidStartRecovery({ ...saved, owner: { ...owner, userId: "22222222-2222-2222-2222-222222222222" } }, "proposal_ai")).toBeNull();
    expect(readPaidStartRecovery(saved, "proposal_ai")).toBeNull();
  });
  it("preserves a newer owner's pending across an old document read, response and dismissal", async () => {
    const saved = persistence();
    const productId = "proposal_ai";
    const scenarioId = scenarios[0];
    const request = { productId, scenarioId, frontendId: "web_mirror", input: {} };
    let finish!: (response: Response) => void;
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid",
      fetchImpl: async () => new Promise<Response>(resolve => { finish = resolve; }) });
    const handle = prepareScenarioStart(request, saved);
    const inFlight = handle.execute(client);
    saved.isCurrent = () => false;
    const next = { ...saved, owner: { ...owner, userId: "22222222-2222-2222-2222-222222222222" }, isCurrent: () => true };
    expect(readPaidStartRecovery(next, productId)).toBeNull();
    const pending = { version: 1, kind: "pending", owner: next.owner, productId, scenarioId, request, idempotencyKey: "next_key" } as const;
    persistPaidStartRecovery(next, pending);
    expect(readPaidStartRecovery(saved, productId)).toBeNull();
    finish(accepted());
    expect(await inFlight).toMatchObject({ ok: false, error: { type: "aborted" } });
    handle.forgetRecovery();
    expect(readPaidStartRecovery(next, productId)).toEqual(pending);
  });
  it("ignores late acceptance after the identity generation changed", async () => {
    const saved = persistence();
    let current = true;
    saved.isCurrent = () => current;
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl: vi.fn().mockImplementation(async () => { current = false; return accepted(); }) });
    expect(await prepareScenarioStart({ productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }, saved).execute(client)).toEqual({ ok: false, error: { type: "aborted" } });
    expect(readPaidStartRecovery(saved, "proposal_ai")?.kind).toBe("pending");
  });
  it("keeps an accepted response readable if replacing its pending descriptor fails", async () => {
    const saved = persistence();
    const write = saved.storage.setItem;
    let writes = 0;
    saved.storage.setItem = (key, value) => {
      if (++writes > 1) throw new Error("storage became full");
      write(key, value);
    };
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl: vi.fn().mockImplementation(async () => accepted()) });
    const result = await prepareScenarioStart({ productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }, saved).execute(client);
    expect(result.ok).toBe(true);
    expect(readPaidStartRecovery(saved, "proposal_ai")?.kind).toBe("pending");
  });
  it("refuses paid execution without the owner's required persistence", async () => {
    const fetchImpl = vi.fn<typeof fetch>();
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl, portalIdentity: { owner, isCurrent: () => true, refuse: () => {} } });
    const result = await prepareScenarioStart({ productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: {} }).execute(client);
    expect(result).toEqual({ ok: false, error: { type: "local_error", code: "paid_storage_unavailable" } });
    expect(fetchImpl).not.toHaveBeenCalled();
  });
  it.each([null, { version: 2 }, { version: 1, kind: "unknown", owner, productId: "proposal_ai", scenarioId: scenarios[0] }])("rejects invalid recovery %o", (value) => {
    expect(parsePaidStartRecovery(value)).toBeNull();
  });
});

describe("confirming a paid start after acceptance", () => {
  const request = { productId: "proposal_ai", scenarioId: scenarios[0], frontendId: "web_mirror", input: { text: "Frozen input" } };
  const key = `anytoolai.paid_start.v1.${request.productId}`;

  function setup() {
    const saved = persistence();
    const handle = prepareScenarioStart(request, saved);
    const fetchImpl = vi.fn(async () => accepted());
    const client = new PlatformApiClient({ baseUrl: "https://kernel.invalid", fetchImpl });
    return { saved, storage: saved.storage, handle, fetchImpl, client };
  }

  it("supports the existing pending-key transition for direct SDK callers", () => {
    const saved = persistence();
    const base = { version: 1, owner, productId: request.productId, scenarioId: request.scenarioId } as const;
    persistPaidStartRecovery(saved, { ...base, kind: "pending", request, idempotencyKey: "original" });
    const result = { ...base, kind: "accepted", scenarioSessionId: "session_1" } as const;
    expect(() => persistPaidStartRecovery(saved, result, "other")).toThrow("paid_recovery_pending");
    persistPaidStartRecovery(saved, result, "original");
    expect(readPaidStartRecovery(saved, request.productId)).toEqual(result);
  });

  it.each(["verification", "silent refusal"])("recovers from failed %s without another POST", async failure => {
    const { saved, storage, handle, client, fetchImpl } = setup();
    const onRecoveryAccepted = vi.fn();
    const write = storage.setItem;
    const read = storage.getItem;
    let unreadable = false;
    const writes = vi.spyOn(storage, "setItem").mockImplementation((name, raw) => {
      if (parsePaidStartRecovery(JSON.parse(raw))?.kind === "accepted") {
        if (failure === "silent refusal") return;
        unreadable = true;
      }
      write(name, raw);
    });
    storage.getItem = name => {
      if (unreadable) throw new Error("storage unavailable");
      return read(name);
    };
    expect((await handle.execute(client, { onRecoveryAccepted })).ok).toBe(true);
    expect(onRecoveryAccepted).not.toHaveBeenCalled();
    expect(() => handle.confirmRecovery()).toThrow();
    unreadable = false;
    writes.mockImplementation(write);
    writes.mockClear();
    expect(handle.confirmRecovery()).toBe(true);
    expect(handle.confirmRecovery()).toBe(true);
    expect(writes).toHaveBeenCalledTimes(failure === "silent refusal" ? 1 : 0);
    expect(readPaidStartRecovery(saved, request.productId)).toMatchObject({ kind: "accepted", scenarioSessionId: "session_1" });
    expect(fetchImpl).toHaveBeenCalledOnce();
  });

  it.each(["cleared", "owner", "product", "scenario", "session", "identity"])(
    "does not reclaim a changed accepted reference (%s)", async change => {
      const { storage, saved, handle, client } = setup();
      expect((await handle.execute(client)).ok).toBe(true);
      const current = readPaidStartRecovery(saved, request.productId);
      if (current?.kind !== "accepted") throw new Error("Expected an accepted start");
      if (change === "cleared") storage.removeItem(key);
      if (change === "owner") storage.setItem(key, JSON.stringify({ ...current, owner: { ...owner, region: "eu" } }));
      if (change === "product") storage.setItem(key, JSON.stringify({ ...current, productId: "brief_decoder" }));
      if (change === "scenario") storage.setItem(key, JSON.stringify({ ...current, scenarioId: "proposal_ai.other_v1" }));
      if (change === "session") storage.setItem(key, JSON.stringify({ ...current, scenarioSessionId: "session_2" }));
      if (change === "identity") saved.isCurrent = () => false;
      const stored = storage.getItem(key);
      expect(handle.confirmRecovery()).toBe(false);
      expect(storage.getItem(key)).toBe(stored);
    },
  );

  it.each(["request", "idempotencyKey"])("preserves a pending start with a different %s", async field => {
    const { storage, saved, handle, client } = setup();
    const write = storage.setItem;
    const writes = vi.spyOn(storage, "setItem").mockImplementation((name, raw) => {
      if (parsePaidStartRecovery(JSON.parse(raw))?.kind === "accepted") throw new Error("Unavailable");
      write(name, raw);
    });
    expect((await handle.execute(client)).ok).toBe(true);
    writes.mockRestore();
    const pending = readPaidStartRecovery(saved, request.productId);
    if (pending?.kind !== "pending") throw new Error("Expected a pending start");
    const replacement = field === "request"
      ? { ...pending, request: { ...request, input: { text: "Changed input" } } }
      : { ...pending, idempotencyKey: "new_key" };
    storage.setItem(key, JSON.stringify(replacement));
    expect(handle.confirmRecovery()).toBe(false);
    expect(readPaidStartRecovery(saved, request.productId)).toEqual(replacement);
  });
});
