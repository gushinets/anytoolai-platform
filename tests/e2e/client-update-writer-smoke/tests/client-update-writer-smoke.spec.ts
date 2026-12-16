import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import {
  trackScenarioStarts,
  trackRun,
  expectCopyActivation,
  expectMobileTaskReset,
  expectWorkspaceLayout,
  overrideResult,
} from "@anytoolai/smoke-support";

/**
 * ANY-414 browser-evidence smoke: proves the Client Update Writer web vertical end to end against
 * a real running platform-api (deterministic fake-provider composition, see ANY-227) and a real
 * served web-mirror -- form -> start -> poll -> canonical result -> copy activation, plus the
 * client-side-validation and weak-input paths, closing the "no test crosses the real client ->
 * backend seam" code review finding (the routed-fake Vitest suite and the backend-only pytest
 * suite each individually stop short of it). Mirrors tests/e2e/proposal-ai-smoke's own scope and
 * structure; Update mode is this product's representative mode here, the same way ProposalAI's
 * own single scenario is proposal-ai-smoke's whole scope -- the other two modes' meaning (mapping,
 * renderer composition, weak-input fixtures) is already proven end to end at the backend-pipeline
 * level by apps/platform-api/tests/test_client_update_writer_bundle.py, including PrepaidRequest's
 * two-step chain; this suite's job is the client<->backend seam itself, not re-proving every mode.
 *
 * Requires (see client_update_writer_smoke() in scripts/agent/runner.py, which orchestrates this):
 *  - dev-up already running (platform-api + DB), base URL in PLATFORM_API_BASE_URL
 *  - web-mirror served (`next start`) at WEB_MIRROR_BASE_URL
 *  - DATABASE_URL pointing at the same dev-up Postgres, for the backend-recorded-event assertion
 */
const WEB_MIRROR_BASE_URL = process.env.WEB_MIRROR_BASE_URL ?? "http://localhost:3200";
const PRODUCT_URL = `${WEB_MIRROR_BASE_URL}/products/client_update_writer`;

const START_ROUTE_PATTERN = /\/scenarios\/[^/]+\/start$/;

// Same reasoning as proposal-ai-smoke's own WEAK_INPUT_FIXTURE_PATH: the real fake-provider
// adapter resolves its fixture strictly from the action config id, never from request content, so
// the real running dev-up stack has no way to select this fixture via genuine input text alone.
// The worker/workflow -> canonical-artifact half of the weak-input path is already proven for real
// by apps/platform-api/tests/test_client_update_writer_bundle.py::test_weak_input_fixture_is_reachable_end_to_end
// (a real ASGI app + a real worker.process_next_job() call with a fixed-fixture adapter injected).
// What this Playwright test proves instead: a real start against the real backend/worker, and that
// the frontend correctly renders whatever canonical artifact the backend legitimately returns --
// verified against the same checked-in fixture file read here, never a fabricated one.
const WEAK_INPUT_FIXTURE_PATH = join(
  import.meta.dirname,
  "../../../../tests/fixtures/provider/fake_provider_outputs/client_update_writer.update_compose_reply_v1.weak_input.json",
);

async function fillValidForm(page: Page): Promise<void> {
  await page
    .locator("#client-update-writer-progress-notes")
    .fill("Homepage redesign is done and ready for review by Friday.");
  await page.locator('label[for="client-update-writer-tone-warm"]').click();
}

test.describe("Client Update Writer web product (Update mode)", () => {
  test.beforeEach(async ({ context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  });

  test("happy path: submit, poll to completion, render canonical result, single backend-recorded copy activation", async ({
    page,
  }) => {
    await page.goto(PRODUCT_URL);
    await expect(page.locator("h1")).toHaveText("Client Update Writer");

    const run = trackRun(page, START_ROUTE_PATTERN);

    await fillValidForm(page);
    await page.getByRole("button", { name: "Write update" }).click();
    await expect(page.getByRole("status")).toHaveText(/Writing your update/);
    const copyButton = page.getByRole("button", { name: "Copy" });
    await expect(copyButton).toBeVisible({ timeout: 30_000 });

    // Scoped to the result card: the form card's own `<p>`s (and any quota line) sit outside it.
    const resultText = await page
      .locator('section[aria-labelledby="product-result-heading"] p')
      .last()
      .innerText();
    expect(resultText.trim().length).toBeGreaterThan(0);

    await expectCopyActivation(page, run.sessionId(), resultText);
  });

  test("workspace: inputs and result side by side on wide screens, stacked on narrow, repeat and new task reset", async ({
    page,
  }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto(PRODUCT_URL);
    await fillValidForm(page);
    await page.getByRole("button", { name: "Write update" }).click();
    await expect(page.getByRole("button", { name: "Copy" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("button", { name: "New task" })).toBeVisible();
    await expect(page.locator("#client-update-writer-progress-notes")).not.toBeEmpty();
    await expect(page.locator("#client-update-writer-tone-warm")).toBeChecked();
    await expectWorkspaceLayout(page, "side-by-side");

    // Edited notes: the earlier result stays, marked as made from earlier details, then repeats.
    await page.locator("#client-update-writer-progress-notes").fill("Homepage redesign shipped a day early.");
    await expect(page.getByText("Created from previous details")).toBeVisible();
    await page.getByRole("button", { name: "Rewrite update" }).click();
    // The progress line sits next to the "previous details" notice, both announced as status.
    await expect(page.getByRole("status").filter({ hasText: "Writing your update" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Copy" })).toBeVisible();
    await expect(page.getByRole("status")).toHaveCount(0, { timeout: 30_000 });

    await expectMobileTaskReset(page, "#client-update-writer-progress-notes");
    await expect(page.locator("#client-update-writer-tone-neutral")).toBeChecked();
  });

  test("validation: empty required fields show validation errors and never start a scenario", async ({ page }) => {
    await page.goto(PRODUCT_URL);
    await expect(page.locator("h1")).toHaveText("Client Update Writer");

    const starts = trackScenarioStarts(page, START_ROUTE_PATTERN);

    await page.getByRole("button", { name: "Write update" }).click();
    await expect(page.getByText("Progress notes: required.")).toBeVisible();
    await expect(page.locator("#client-update-writer-tone-neutral")).toBeChecked();
    await expect(page.getByText("Tone: required.")).toHaveCount(0);
    expect(starts).toEqual([]);
    const toneGroup = page.getByRole("radiogroup", { name: "Tone" });
    await expect(toneGroup.getByRole("radio")).toHaveCount(3);
    await page.locator('label[for="client-update-writer-tone-warm"]').click();
    await expect(page.locator("#client-update-writer-tone-warm")).toBeChecked();
    await expect(page.getByText("Tone: required.")).toHaveCount(0);
    expect(starts).toEqual([]);
  });

  test("weak input: a vague-but-schema-valid update reaches the real backend and renders the documented safe result", async ({
    page,
  }) => {
    const weakInputFixture = JSON.parse(readFileSync(WEAK_INPUT_FIXTURE_PATH, "utf8")) as {
      response_json: { text: string };
    };
    const weakInputText = weakInputFixture.response_json.text;

    await page.goto(PRODUCT_URL);
    // Vague but schema-valid: passes both client and backend validation (non-empty, no leading/
    // trailing whitespace, under the length cap), so this is a genuine start against the real
    // backend/worker -- only the final canonical-result fetch is substituted below with the real
    // documented weak-input fixture content (see WEAK_INPUT_FIXTURE_PATH's own comment for why).
    await page.locator("#client-update-writer-progress-notes").fill("Still working on it.");
    await page.locator('label[for="client-update-writer-tone-neutral"]').click();

    await overrideResult(page, { text: weakInputText });

    await page.getByRole("button", { name: "Write update" }).click();
    await expect(page.getByRole("button", { name: "Copy" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(weakInputText)).toBeVisible();
  });
});


test.describe("Prepaid Request language contract", () => {
  test.beforeEach(async ({ page, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.goto(PRODUCT_URL);
    await page.locator("#ui-language").selectOption("ru");
    await page.locator('label:has(input[name="client-update-writer-mode"][value="prepaid_request"])').click();
  });

  test("held Enter cannot resubmit from a focused invalid amount and still inserts newlines in notes", async ({ page }) => {
    const notes = page.locator("#client-update-writer-billing-notes");
    const amount = page.locator("#client-update-writer-billing-amount");
    await notes.fill("Request a deposit for the approved design.");
    await notes.press("End");
    await page.keyboard.down("Enter");
    await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    await expect(notes).toHaveValue("Request a deposit for the approved design.\n\n");
    await page.locator("form").evaluate(form => {
      form.addEventListener("submit", () => { form.dataset.submits = String(Number(form.dataset.submits ?? 0) + 1); });
    });
    await page.getByRole("button", { name: "Написать запрос" }).focus();
    await page.keyboard.down("Enter");
    await expect(amount).toBeFocused();
    await page.keyboard.down("Enter");
    await page.keyboard.up("Enter");
    await expect(page.locator("form")).toHaveAttribute("data-submits", "1");
    await page.keyboard.press("Enter");
    await expect(page.locator("form")).toHaveAttribute("data-submits", "2");
  });

  test("Russian UI forwards locale but English notes and validated Copy stay English", async ({ page }) => {
    const notes = "The approved design phase wraps up this week; phase 2 starts next.";
    await page.locator("#client-update-writer-billing-notes").fill(notes);
    await page.locator("#client-update-writer-billing-amount").fill("$500");
    await page.locator("#client-update-writer-billing-due-date").fill("Friday");
    const post = page.waitForRequest(request => request.method() === "POST" && START_ROUTE_PATTERN.test(request.url()));
    await page.getByRole("button", { name: "Написать запрос" }).click();
    expect(((await post).postDataJSON() as { input: unknown }).input).toEqual({
      billing_context: { notes, amount: "$500", due_date: "Friday" },
      tone: "neutral",
      ui_locale: "ru",
    });
    const fixture = JSON.parse(readFileSync(join(
      import.meta.dirname,
      "../../../../tests/fixtures/provider/fake_provider_outputs/client_update_writer.prepaid_request_compose_persuasive_text_v1.json",
    ), "utf8")) as { response_json: { text: string } };
    const expected = fixture.response_json.text;
    await expect(page.getByText(expected, { exact: true })).toBeVisible({ timeout: 30_000 });
    await page.getByRole("button", { name: "Скопировать" }).click();
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(expected);
  });

  test("short billing notes fail in Auto and recover with an explicit request language", async ({ page }) => {
    const notes = "Request deposit.";
    const starts = trackScenarioStarts(page, START_ROUTE_PATTERN);
    const submit = page.getByRole("button", { name: "Написать запрос" });
    await page.locator("#client-update-writer-billing-notes").fill(notes);
    await page.locator("#client-update-writer-billing-amount").fill("$500");
    await submit.click();
    await expect(page.getByText("Не удалось определить язык. Выберите язык результата или добавьте больше контекста, затем отправьте запрос снова.")).toBeVisible({ timeout: 30_000 });
    await expect(submit).toBeDisabled();
    await expect(page.getByRole("button", { name: "Скопировать" })).toHaveCount(0);
    await expect(page.locator("#client-update-writer-billing-notes")).toHaveValue(notes);
    const language = page.getByLabel("Язык запроса");
    await expect(language).toHaveAttribute("aria-invalid", "true");
    await page.locator('label[for="client-update-writer-tone-warm"]').click();
    await expect(submit).toBeDisabled();
    await page.locator('label[for="client-update-writer-tone-neutral"]').click();
    await page.locator("#client-update-writer-billing-amount").fill("$600");
    await expect(submit).toBeEnabled();
    await page.locator("#client-update-writer-billing-amount").fill("$500");
    await expect(submit).toBeDisabled();
    await page.locator("#client-update-writer-billing-due-date").fill("Friday");
    await expect(submit).toBeEnabled();
    await page.locator("#client-update-writer-billing-due-date").fill("");
    await expect(submit).toBeDisabled();
    await page.locator('label:has(input[name="client-update-writer-mode"][value="update"])').click();
    await page.locator('label:has(input[name="client-update-writer-mode"][value="prepaid_request"])').click();
    await expect(language).toHaveAttribute("aria-invalid", "true");
    await expect(submit).toBeDisabled();
    expect(starts).toHaveLength(1);
    await language.selectOption("en");
    const post = page.waitForRequest(request => request.method() === "POST" && START_ROUTE_PATTERN.test(request.url()));
    await submit.click();
    expect(((await post).postDataJSON() as { input: unknown }).input).toEqual({
      billing_context: { notes, amount: "$500" },
      tone: "neutral", ui_locale: "ru", constraints: { language: "en" },
    });
    await expect(page.getByRole("button", { name: "Скопировать" })).toBeVisible({ timeout: 30_000 });
  });

  test("required field controls and wrong-language S8 fake result never become copyable", async ({ page }) => {
    const starts = trackScenarioStarts(page, START_ROUTE_PATTERN);
    const submit = page.getByRole("button", { name: "Написать запрос" });
    const notes = page.locator("#client-update-writer-billing-notes");
    const amount = page.locator("#client-update-writer-billing-amount");
    await amount.fill("10");
    await submit.click();
    await expect(page.getByText("Заметки по оплате: обязательное поле.")).toBeVisible();
    await notes.fill("asdf ;;;; 12345 !!!");
    await amount.fill("");
    await submit.click();
    await expect(page.getByText("Сумма: обязательное поле.")).toBeVisible();
    expect(starts).toHaveLength(0);

    await amount.fill("10");
    const post = page.waitForRequest(request => request.method() === "POST" && START_ROUTE_PATTERN.test(request.url()));
    await submit.click();
    expect(((await post).postDataJSON() as { input: unknown }).input).toEqual({
      billing_context: { notes: "asdf ;;;; 12345 !!!", amount: "10" },
      tone: "neutral",
      ui_locale: "ru",
    });
    // The fixture always returns English. The worker must reject it rather than render/copy it.
    await expect(page.getByText("При написании запроса что-то пошло не так. Пожалуйста, попробуйте ещё раз.")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("button", { name: "Скопировать" })).toHaveCount(0);
    expect(starts).toHaveLength(1);
  });
});
