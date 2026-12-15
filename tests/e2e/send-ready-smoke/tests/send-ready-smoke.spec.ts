import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { countEvents, expectCorrelatedRun, overrideResult, trackScenarioStarts, withDb } from "@anytoolai/smoke-support";

const BASE = process.env.WEB_MIRROR_BASE_URL ?? "http://localhost:3600";
const PRODUCT = `${BASE}/products/send_ready`;
const API = `${BASE}/v1/products/send_ready`;
const DIAGNOSE = "send_ready.diagnose_v1";
const REWRITE = "send_ready.rewrite_v1";
const DRAFT = "You ignored my message.\nPlease confirm.";
const DIAGNOSIS_TIMEOUT_MS = 30_000;
const TWO_RUN_TIMEOUT_MS = 150_000;
const WEAK_DRAFT = "Can you help?";
const GAP = "Specify what the recipient should confirm.";
const FIXTURES = join(import.meta.dirname, "../../../fixtures/provider/fake_provider_outputs");
type Diagnosis = { source_text: string; issues: { description: string }[]; assessment: { scores: { score: number; commentary: string }[] } };
type Rewrites = { selected_gap: string; rewrites: { text: string; explanation: string; change_made: string }[]; best_pick: number };
function fixture<T>(action: string, suffix = ""): T {
  return (JSON.parse(readFileSync(join(FIXTURES, `send_ready.${action}_v1${suffix}.json`), "utf8")) as { response_json: T }).response_json;
}
function diagnosis(source = DRAFT, suffix = ""): Diagnosis {
  return { source_text: source, ...fixture<Pick<Diagnosis, "issues">>("detect", suffix), assessment: fixture("score", suffix) };
}
async function fillAndCheck(page: Page, source = DRAFT) {
  await page.getByLabel("Your draft").fill(source);
  await page.getByRole("button", { name: "Check draft" }).click();
}
// Each down before up produces a real repeat on the currently focused control.
async function repeatAndReleaseEnter(page: Page, target: Locator) {
  await expect(target).toBeFocused();
  for (let i = 0; i < 4; i++) await page.keyboard.down("Enter");
  await page.keyboard.up("Enter");
  await expect(target).toBeFocused();
}
async function expectDraftAfterHeldEnter(page: Page, action: string, expected: string) {
  const draft = page.getByLabel("Your draft");
  await page.getByRole("button", { name: action, exact: true }).focus();
  await page.keyboard.down("Enter");
  await repeatAndReleaseEnter(page, draft);
  await expect(draft).toHaveValue(expected);
}
async function startAndResult(page: Page, scenario: string, submit: () => Promise<void>) {
  const started = page.waitForResponse((r) => r.url().endsWith(`/scenarios/${scenario}/start`) && r.request().method() === "POST");
  const fetched = page.waitForResponse((r) => /\/v1\/results\/[^/?]+$/.test(r.url()) && r.request().method() === "GET");
  await submit();
  const start = await started;
  expect(start.ok()).toBe(true);
  const { scenario_session_id, job_id } = await start.json() as { scenario_session_id: string; job_id: string };
  const ids = { scenario_session_id, job_id };
  const result = await fetched;
  expect(result.ok()).toBe(true);
  const artifact = await result.json() as { scenario_session_id: string; job_id: string; result_artifact_id: string; schema_ref: string; schema_version: number; output: unknown };
  expect(artifact).toMatchObject(ids);
  return { ...ids, artifact, input: (start.request().postDataJSON() as { input: unknown }).input };
}
async function actionEvents(session: string) {
  return withDb(async (db) => (await db.query<{ properties: Record<string, unknown> }>(
    "SELECT properties FROM platform.event_log WHERE scenario_session_id = $1 AND event_type = 'client.next_action_clicked'",
    [session],
  )).rows.map((r) => r.properties));
}
test("real two-run journey: canonical artifacts, checkpoint, explicit rewrite, clipboard and activation", async ({ page, context }) => {
  test.setTimeout(TWO_RUN_TIMEOUT_MS);
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const starts = trackScenarioStarts(page);
  const quotaCalls: string[] = [];
  page.on("request", (r) => { if (r.url().includes("/products/send_ready/quota")) quotaCalls.push(r.url()); });
  const config = await page.request.get(`${API}/runtime-config`);
  expect(config.ok()).toBe(true);
  expect(await config.json()).toMatchObject({
    product_id: "send_ready", scenario_ids: expect.arrayContaining([DIAGNOSE, REWRITE]), quota_summary: null,
    frontends: expect.arrayContaining([expect.objectContaining({ frontend_id: "web_mirror", type: "web", enabled: true })]),
    scenarios: expect.arrayContaining([
      expect.objectContaining({ scenario_id: DIAGNOSE, allowed_next_actions: ["select_gap"], output_renderer_hint: expect.objectContaining({ schema_ref: "send_ready.diagnose_output_v1", schema_version: 1 }) }),
      expect.objectContaining({ scenario_id: REWRITE, allowed_next_actions: ["copy_result"], output_renderer_hint: expect.objectContaining({ schema_ref: "send_ready.rewrite_output_v1", schema_version: 1 }) }),
    ]),
  });
  await page.goto(PRODUCT);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Send-Ready");
  const first = await startAndResult(page, DIAGNOSE, () => fillAndCheck(page));
  expect(first.input).toEqual({ source_text: DRAFT });
  expect(first.artifact).toMatchObject({ schema_ref: "send_ready.diagnose_output_v1", schema_version: 1, output: diagnosis() });
  await expect(page.getByText("Review before sending")).toBeVisible();
  for (const issue of diagnosis().issues) await expect(page.getByRole("radio", { name: issue.description })).toBeVisible();
  for (const score of diagnosis().assessment.scores) await expect(page.getByText(score.commentary, { exact: true }).first()).toBeVisible();
  await expectCorrelatedRun(first.scenario_session_id, first.artifact.result_artifact_id, ["send_ready.detect_v1", "send_ready.score_v1"]);
  await page.getByRole("radio", { name: GAP }).press("Space");
  const ack = page.waitForResponse((r) => r.url().endsWith(`/scenario-sessions/${first.scenario_session_id}/next-actions/select_gap`));
  await page.getByRole("button", { name: "Confirm improvement" }).focus();
  await page.keyboard.down("Enter");
  const acknowledgement = await ack;
  expect(acknowledgement.ok()).toBe(true);
  expect(acknowledgement.request().postDataJSON()).toEqual({ checkpoint_id: "result_ready" });
  await expect(page.getByRole("button", { name: "Generate rewrites" })).toBeEnabled();
  await repeatAndReleaseEnter(page, page.getByRole("button", { name: "Generate rewrites" }));
  expect(starts).toHaveLength(1);
  await expect.poll(() => actionEvents(first.scenario_session_id)).toEqual([{ checkpoint_id: "result_ready", next_action_id: "select_gap" }]);
  await expect.poll(() => countEvents("web.gap_selected", first.scenario_session_id)).toBe(1);
  const gapEvents = await withDb(async (db) => (await db.query<{ properties: Record<string, unknown> }>(
    "SELECT properties FROM platform.event_log WHERE scenario_session_id = $1 AND event_type = 'web.gap_selected'", [first.scenario_session_id],
  )).rows);
  expect(JSON.stringify(gapEvents)).not.toContain(GAP);
  expect(JSON.stringify(gapEvents)).not.toContain("You ignored my message.");
  expect(starts).toHaveLength(1);
  const second = await startAndResult(page, REWRITE, () => page.keyboard.press("Enter"));
  expect(second.input).toEqual({ source_text: DRAFT, selected_gap: GAP });
  const expected = { selected_gap: GAP, ...fixture<Omit<Rewrites, "selected_gap">>("rewrite") };
  expect(second.artifact).toMatchObject({ schema_ref: "send_ready.rewrite_output_v1", schema_version: 1, output: expected });
  expect(second.scenario_session_id).not.toBe(first.scenario_session_id);
  expect(second.job_id).not.toBe(first.job_id);
  expect(second.artifact.result_artifact_id).not.toBe(first.artifact.result_artifact_id);
  await expectCorrelatedRun(second.scenario_session_id, second.artifact.result_artifact_id, ["send_ready.rewrite_v1"]);
  await expect(page.getByRole("heading", { name: "Variant 2 — Recommended" })).toBeVisible();
  for (const variant of expected.rewrites) await expect(page.getByText(variant.text, { exact: true })).toBeVisible();
  const copy = page.getByRole("button", { name: "Copy", exact: true });
  await copy.first().press("Enter");
  await expect(page.getByRole("button", { name: "Copied" })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(expected.rewrites[0].text);
  await expect.poll(() => actionEvents(second.scenario_session_id)).toEqual([{ checkpoint_id: "result_ready", next_action_id: "copy_result" }]);
  expect(await actionEvents(first.scenario_session_id)).toEqual([{ checkpoint_id: "result_ready", next_action_id: "select_gap" }]);
  await copy.last().click();
  await expect(page.getByRole("button", { name: "Copied" })).toHaveCount(2);
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(expected.rewrites[2].text);
  await expect.poll(() => actionEvents(second.scenario_session_id)).toHaveLength(2);
  const activated = await withDb(async (db) => (await db.query<{ count: number }>(
    "SELECT count(DISTINCT scenario_session_id)::int AS count FROM platform.event_log WHERE scenario_session_id IN ($1, $2) AND event_type = 'client.next_action_clicked' AND properties->>'checkpoint_id' = 'result_ready' AND properties->>'next_action_id' = 'copy_result'",
    [first.scenario_session_id, second.scenario_session_id],
  )).rows[0].count);
  expect(activated).toBe(1);
  expect(quotaCalls).toEqual([]);
  expect(starts).toHaveLength(2);
  await test.info().attach("correlated-runs", { contentType: "application/json", body: JSON.stringify({
    diagnosis: { sessionId: first.scenario_session_id, jobId: first.job_id, artifactId: first.artifact.result_artifact_id },
    rewrite: { sessionId: second.scenario_session_id, jobId: second.job_id, artifactId: second.artifact.result_artifact_id },
    activatedSessions: activated,
  }) });
  await expectDraftAfterHeldEnter(page, "New task", "");

  // A real session deep link has a canonical rewrite result but no editable original draft.
  await page.goto(`${PRODUCT}?session=${encodeURIComponent(second.scenario_session_id)}`);
  await expect(page.getByRole("heading", { name: "Variant 2 — Recommended" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Generate (rewrites|again)/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Copy", exact: true })).toHaveCount(3);
  await page.getByRole("button", { name: "Copy", exact: true }).first().click();
  await expect(page.getByRole("button", { name: "Copied" })).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(expected.rewrites[0].text);
  await page.getByRole("button", { name: "Back to diagnosis" }).click();
  await expect(page.getByLabel("Your draft")).toHaveValue("");
  await expect(page.getByRole("button", { name: "Check draft" })).toBeEnabled();
  await expect(page.getByLabel("Your draft")).toBeFocused();
  expect(starts).toHaveLength(2);
});
test("real weak draft retains the input when the worker rejects unrelated evidence", async ({ page }) => {
  // The default fake provider quotes DRAFT. The worker must reject those quotes for WEAK_DRAFT.
  const starts = trackScenarioStarts(page);
  await page.goto(PRODUCT);
  const started = page.waitForResponse((r) => r.url().endsWith(`/scenarios/${DIAGNOSE}/start`) && r.request().method() === "POST");
  await fillAndCheck(page, WEAK_DRAFT);
  const start = await started;
  expect(start.ok()).toBe(true);
  expect(start.request().postDataJSON()).toMatchObject({ input: { source_text: WEAK_DRAFT } });
  const { scenario_session_id, job_id } = await start.json() as { scenario_session_id: string; job_id: string };
  await expect(page.getByText("Could not check the draft. Please try again.")).toBeVisible({ timeout: DIAGNOSIS_TIMEOUT_MS });
  await expect(page.getByLabel("Your draft")).toHaveValue(WEAK_DRAFT);
  await expect(page.getByRole("radio")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Confirm improvement" })).toHaveCount(0);
  expect(starts).toHaveLength(1);
  const jobs = await withDb(async (db) => (await db.query<{ status: string; error_code: string | null; result_artifact_id: string | null }>(
    "SELECT status, error_code, result_artifact_id FROM platform.jobs WHERE scenario_session_id = $1 AND id = $2",
    [scenario_session_id, job_id],
  )).rows);
  expect(jobs).toEqual([{ status: "failed", error_code: "structured_output_validation_failed", result_artifact_id: null }]);
  expect(await countEvents("web.result_viewed", scenario_session_id)).toBe(0);
});
test("weak canonical fixture rendering (intercepted result only)", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  await overrideResult(page, diagnosis(WEAK_DRAFT, ".weak_input"));
  await page.goto(PRODUCT);
  // The default provider serves the happy evidence; a real weak draft is covered by the Python bundle test.
  await fillAndCheck(page);
  await expect(page.getByText("Review before sending")).toBeVisible();
  await expect(page.getByText("Weakest axes: Clarity, Actionability")).toBeVisible();
  await expect(page.getByRole("radio", { name: "Clarify what help is needed." })).toHaveCount(1);
  await page.getByRole("radio", { name: "Clarify what help is needed." }).check();
  // The intercepted diagnosis echoes a different draft from the one sent to the worker.
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Confirm improvement" }).click();
  await expect(page.getByRole("button", { name: "Generate rewrites" })).toBeEnabled();
  expect(starts).toHaveLength(1);
});
test("invalid draft is rejected locally and by real API", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  await page.goto(PRODUCT);
  await fillAndCheck(page, "\u200b\ufeff");
  await expect(page.getByText("Your draft: required.")).toBeVisible();
  expect(starts).toEqual([]);
  const identity = await page.request.post(`${BASE}/v1/identity/guest`, { data: {} });
  expect(identity.ok()).toBe(true);
  const { guest_id } = await identity.json() as { guest_id: string };
  const rejected = await page.request.post(`${API}/scenarios/${DIAGNOSE}/start`, {
    headers: { "Idempotency-Key": crypto.randomUUID() },
    data: { frontend_id: "web_mirror", guest_id, input: { source_text: "\u200b\ufeff" } },
  });
  expect(rejected.status()).toBe(422);
  expect(await rejected.json()).toMatchObject({ error: { code: "scenario_input_invalid" } });
});
test("held Enter on Back preserves the full draft and a fresh check submits it unchanged", async ({ page }) => {
  test.setTimeout(TWO_RUN_TIMEOUT_MS);
  const starts = trackScenarioStarts(page);
  const fullDraft = DRAFT.padEnd(4_000, ".");
  await page.goto(PRODUCT);
  await fillAndCheck(page, fullDraft);
  await expect(page.getByRole("radio", { name: GAP })).toBeVisible();
  await page.getByLabel("Your draft").fill("Edited after diagnosis");
  await page.getByRole("radio", { name: GAP }).press("Space");
  page.once("dialog", dialog => dialog.accept());
  await page.getByRole("button", { name: "Confirm improvement" }).press("Enter");
  await expect(page.getByRole("button", { name: "Generate rewrites" })).toBeFocused();
  await expectDraftAfterHeldEnter(page, "Back to diagnosis", fullDraft);
  await expect(page.getByRole("radio")).toHaveCount(0);
  expect(starts).toHaveLength(1);
  const checked = await startAndResult(page, DIAGNOSE, () => page.getByRole("button", { name: "Check draft" }).click());
  expect(checked.input).toEqual({ source_text: fullDraft });
  expect(starts).toHaveLength(2);
});

test("held Enter preserves the existing editor after validation and diagnosis reset", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  await page.goto(PRODUCT);
  await expectDraftAfterHeldEnter(page, "Check draft", "");
  await expect(page.getByText("Your draft: required.")).toBeVisible();
  expect(starts).toHaveLength(0);
  await fillAndCheck(page);
  await expect(page.getByRole("button", { name: "New task" })).toBeEnabled({ timeout: DIAGNOSIS_TIMEOUT_MS });
  await expectDraftAfterHeldEnter(page, "New task", "");
  expect(starts).toHaveLength(1);
});

test("discarding a missing session with held Enter leaves a blank draft ready for multiline input", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  await page.route("**/scenario-sessions/session_missing", route => route.fulfill({ status: 404, json: { error: {
    code: "scenario_session_not_found", message: "Session not found.", request_id: "missing_session",
  } } }));
  await page.goto(`${PRODUCT}?session=session_missing`);
  await expectDraftAfterHeldEnter(page, "New task", "");
  const draft = page.getByLabel("Your draft");
  await page.keyboard.down("Enter");
  await repeatAndReleaseEnter(page, draft);
  await expect(draft).toHaveValue("\n".repeat(5));
  expect(starts).toHaveLength(0);
});

test("a linked diagnosis protects a new draft before recording a selection", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  const posts: string[] = [];
  page.on("request", request => {
    if (request.url().endsWith("/next-actions/select_gap")) posts.push(request.url());
  });
  await page.goto(PRODUCT);
  const { scenario_session_id: session } = await startAndResult(page, DIAGNOSE, () => fillAndCheck(page));
  await page.goto(`${PRODUCT}?session=${session}`);
  const draft = page.getByLabel("Your draft");
  const choice = page.getByRole("radio", { name: GAP });
  const confirm = page.getByRole("button", { name: "Confirm improvement" });
  const notice = page.getByText("Created from previous details");
  await expect(choice).toBeVisible();
  await expect(draft).toHaveValue("");
  await expect(notice).toHaveCount(0);
  await draft.fill("A new unsent draft");
  await expect(notice).toBeVisible();
  await choice.press("Space");
  const dialogs: string[] = [];
  page.on("dialog", async dialog => {
    dialogs.push(dialog.message());
    if (dialogs.length === 1) await dialog.dismiss();
    else await dialog.accept();
  });
  await confirm.press("Enter");
  await expect(confirm).toBeFocused();
  await expect(choice).toBeChecked();
  await expect(draft).toHaveValue("A new unsent draft");
  await expect(draft).toBeEditable();
  expect(dialogs).toEqual([expect.stringContaining("Discard your edits")]);
  expect(posts).toHaveLength(0);
  expect(await actionEvents(session)).toEqual([]);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Generate rewrites" })).toBeFocused();
  expect(dialogs).toHaveLength(2);
  expect(posts).toHaveLength(1);
  expect(await actionEvents(session)).toEqual([{ checkpoint_id: "result_ready", next_action_id: "select_gap" }]);
  await page.getByRole("button", { name: "Back to diagnosis" }).click();
  await expect(draft).toHaveValue(DRAFT);
  expect(starts).toHaveLength(1);
});

test("a missing session retires its confirmation and allows a fresh check (intercepted 404)", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  await page.goto(PRODUCT);
  const { scenario_session_id: session } = await startAndResult(page, DIAGNOSE, () => fillAndCheck(page));
  let attempts = 0;
  await page.route(`**/scenario-sessions/${session}/next-actions/select_gap`, async route => {
    attempts++;
    await route.fulfill({ status: 404, json: { error: {
      code: "scenario_session_not_found", message: "Scenario session not found.", request_id: "missing_session",
    } } });
  });
  const choice = page.getByRole("radio", { name: GAP });
  const confirm = page.getByRole("button", { name: "Confirm improvement" });
  await choice.check();
  await confirm.press("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "Check the draft again" })).toBeVisible();
  await expect(page.getByText("Review before sending")).toBeVisible();
  await expect(page.getByLabel("Your draft")).toHaveValue(DRAFT);
  await expect(page.getByLabel("Your draft")).toBeEditable();
  await expect(confirm).toHaveCount(0);
  await expect(choice).toHaveCount(0);
  await page.keyboard.press("Enter");
  expect(starts).toHaveLength(1);
  const replacement = await startAndResult(page, DIAGNOSE, () => page.getByRole("button", { name: "Check again" }).click());
  expect(replacement.scenario_session_id).not.toBe(session);
  await choice.check();
  await confirm.click();
  await expect(page.getByRole("button", { name: "Generate rewrites" })).toBeEnabled();
  expect(attempts).toBe(1);
  expect(await actionEvents(session)).toEqual([]);
  expect(await actionEvents(replacement.scenario_session_id)).toEqual([{ checkpoint_id: "result_ready", next_action_id: "select_gap" }]);
  expect(starts).toHaveLength(2);
});

test("an attached diagnosis survives a guest identity outage (intercepted 503)", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  await page.goto(PRODUCT);
  const { scenario_session_id: session } = await startAndResult(page, DIAGNOSE, () => fillAndCheck(page));
  await expect(page.getByRole("radio", { name: GAP })).toBeVisible();
  await page.evaluate(() => localStorage.removeItem("anytoolai.guest_id"));
  await page.route("**/v1/identity/guest", route => route.fulfill({ status: 503 }), { times: 1 });
  await page.goto(`${PRODUCT}?session=${session}`);
  await expect(page.getByText("Review before sending")).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: "verify your identity" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm improvement" })).toHaveCount(0);
  await expect(page).toHaveURL(PRODUCT);
  expect(await actionEvents(session)).toEqual([]);

  await page.reload();
  await page.getByRole("radio", { name: GAP }).press("Space");
  await expect(page.getByLabel("Your draft")).toHaveValue("");
  await expect(page.getByText("Created from previous details")).toHaveCount(0);
  await page.getByRole("button", { name: "Confirm improvement" }).press("Enter");
  await expect(page.getByRole("button", { name: "Generate rewrites" })).toBeEnabled();
  expect(await actionEvents(session)).toEqual([{ checkpoint_id: "result_ready", next_action_id: "select_gap" }]);
  expect(starts).toHaveLength(1);
});

test("a linked diagnosis requires fresh Enter after both a fast 409 and a successful confirmation", async ({ page }) => {
  test.setTimeout(TWO_RUN_TIMEOUT_MS);
  const starts = trackScenarioStarts(page);
  await page.goto(PRODUCT);
  const { scenario_session_id: session } = await startAndResult(page, DIAGNOSE, () => fillAndCheck(page));
  await page.goto(`${PRODUCT}?session=${session}`);
  let confirmations = 0;
  await page.route(`**/scenario-sessions/${session}/next-actions/select_gap`, async route => {
    if (++confirmations === 1) {
      await route.fulfill({ status: 409, json: { error: {
        code: "scenario_checkpoint_conflict", message: "Checkpoint conflict", request_id: "fast_conflict",
      } } });
    } else await route.continue();
  });
  await page.getByRole("radio", { name: GAP }).check();
  const confirm = page.getByRole("button", { name: "Confirm improvement" });
  await confirm.focus();
  await page.keyboard.down("Enter");
  await expect(page.getByRole("alert").filter({ hasText: "Please try again." })).toBeVisible();
  await repeatAndReleaseEnter(page, confirm);
  expect(confirmations).toBe(1);
  expect(await actionEvents(session)).toEqual([]);

  await page.keyboard.down("Enter");
  await repeatAndReleaseEnter(page, page.getByRole("button", { name: "Generate rewrites" }));
  expect(confirmations).toBe(2);
  expect(await actionEvents(session)).toEqual([{ checkpoint_id: "result_ready", next_action_id: "select_gap" }]);
  expect(starts).toHaveLength(1);
  await startAndResult(page, REWRITE, () => page.keyboard.press("Enter"));
  expect(starts).toHaveLength(2);
});

test("failed confirmation restores actual keyboard focus (intercepted checkpoint rejection)", async ({ page }) => {
  const starts = trackScenarioStarts(page);
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  let rejectFirst = true;
  await page.route(/\/next-actions\/select_gap$/, async (route) => {
    if (!rejectFirst) { await route.continue(); return; }
    rejectFirst = false;
    await pending;
    await route.fulfill({ status: 409, json: { error: {
      code: "scenario_checkpoint_conflict", message: "Checkpoint conflict", request_id: "controlled_rejection",
    } } });
  });
  try {
    await page.goto(PRODUCT);
    await fillAndCheck(page);
    await page.getByRole("radio", { name: GAP }).press("Space");
    const confirm = page.getByRole("button", { name: "Confirm improvement" });
    await confirm.press("Enter");
    await expect(confirm).toBeDisabled();
    await expect(page.getByLabel("Your draft")).toBeDisabled();
    await expect.poll(() => page.evaluate(() => document.activeElement === document.body)).toBe(true);
    release();
    await expect(page.getByRole("alert").filter({ hasText: "Please try again." })).toBeVisible();
    await expect(confirm).toBeFocused();
    await expect(page.getByLabel("Your draft")).toBeEditable();
    expect(starts).toHaveLength(1);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "Generate rewrites" })).toBeFocused();
    expect(starts).toHaveLength(1);
  } finally { release(); }
});

for (const restored of [false, true]) {
  test(`settings retry requires fresh Enter after 429 (${restored ? "restored" : "fresh"} paid page)`, async ({ page }) => {
    await page.addInitScript(({ restored, scenarioId }) => {
      const owner = { tenantId: "anytoolai", region: "ru", userId: "11111111-1111-1111-1111-111111111111" };
      sessionStorage.setItem("anytoolai.portal_mode.v1", JSON.stringify({ version: 1, owner, custodyId: "test_visit" }));
      sessionStorage.setItem("anytoolai.portal_session.v1", JSON.stringify({
        version: 2, owner, consumerId: "platform-kernel", consumerPolicyRevision: 1,
        accessToken: "t".repeat(43), expiresAt: "2099-01-01T00:00:00Z",
      }));
      if (restored) sessionStorage.setItem("anytoolai.paid_start.v1.send_ready", JSON.stringify({
        version: 1, owner, productId: "send_ready", scenarioId, kind: "accepted", scenarioSessionId: "session_1",
      }));
    }, { restored, scenarioId: REWRITE });
    const ids = { scenario_session_id: "session_1", job_id: "job_1", result_artifact_id: "result_1" };
    const configPath = "/v1/products/send_ready/runtime-config";
    const requests: string[] = [];
    await page.route("**/v1/**", async route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/client-events")) {
        const { event_type } = route.request().postDataJSON() as { event_type: string };
        return route.fulfill({ json: { event_id: "event_1", event_type } });
      }
      requests.push(path);
      if (path === configPath) {
        return route.fulfill({ status: 429, json: { error: { code: "rate_limited", message: "Try later", request_id: "limited" } } });
      }
      if (path.endsWith("/session_1")) return route.fulfill({ json: {
        ...ids, scenario_id: REWRITE, status: "completed", allowed_next_actions: ["copy_result"], current_checkpoint_id: "result_ready",
      } });
      if (path.endsWith("/result_1")) return route.fulfill({ json: {
        ...ids, workflow_id: REWRITE, workflow_version: 1, schema_ref: "send_ready.rewrite_output_v1", schema_version: 1,
        created_at: "2026-09-10T00:00:00Z", output: { selected_gap: GAP, ...fixture<Omit<Rewrites, "selected_gap">>("rewrite") },
      } });
      await route.abort();
    });
    await page.goto(`${PRODUCT}?paid=1`);
    const retry = page.getByRole("button", { name: restored ? "Retry loading settings" : "Try again", exact: true });
    if (restored) await expect(page.getByRole("button", { name: "Copy", exact: true })).toHaveCount(3);
    await retry.focus();
    expect(requests.filter(path => path === configPath)).toHaveLength(1);
    const beforeRetry = requests.length;
    const retryRequests = () => requests.slice(beforeRetry);
    await page.keyboard.down("Enter");
    await expect.poll(retryRequests).toEqual([configPath]);
    await repeatAndReleaseEnter(page, retry);
    expect(retryRequests()).toEqual([configPath]);
    await page.keyboard.press("Enter");
    await expect.poll(retryRequests).toEqual([configPath, configPath]);
    await expect(retry).toBeFocused();
    expect(retryRequests()).toEqual([configPath, configPath]);
  });
}
