import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import {
  trackScenarioStarts,
  trackRun,
  expectCopyActivation,
  expectWorkspaceLayout,
  overrideFailedSession,
} from "@anytoolai/smoke-support";

/**
 * ANY-243 browser-evidence smoke: proves the ProposalAI web vertical end to end against a real
 * running platform-api (deterministic fake-provider composition, see ANY-227) and a real served
 * web-mirror -- form -> start -> poll -> canonical result -> copy activation, plus the weak-input,
 * validation, idempotent-retry, quota, and safe-error paths required by the ticket.
 *
 * Requires (see proposal_ai_smoke() in scripts/agent/runner.py, which orchestrates this):
 *  - dev-up already running (platform-api + DB), base URL in PLATFORM_API_BASE_URL
 *  - web-mirror served (`next start`) at WEB_MIRROR_BASE_URL
 *  - DATABASE_URL pointing at the same dev-up Postgres, for the backend-recorded-event assertion
 */
const WEB_MIRROR_BASE_URL = process.env.WEB_MIRROR_BASE_URL ?? "http://localhost:3100";
const PRODUCT_URL = `${WEB_MIRROR_BASE_URL}/products/proposal_ai`;

const START_ROUTE_PATTERN = /\/scenarios\/[^/]+\/start$/;

// The real fake-provider adapter (packages/backend/platform-core/.../providers/adapters/fake.py,
// FakeProviderAdapter._fixture_key_for()) resolves its fixture strictly from the action config id
// -- never from request content -- and ProposalAI's workflow has exactly one action config. So the
// real running dev-up stack (this Playwright suite's own backend) has no way to select this
// fixture via genuine input text; only a test-only _FixedFixtureProviderAdapter can pin a worker
// run to it. Selecting it via input content in the real system would need a Provider Gateway/
// mapping-DSL change, which ANY-243 explicitly forbids introducing.
//
// The worker/workflow -> canonical-artifact half of this path is therefore already proven for
// real, end to end, by
// apps/platform-api/tests/test_proposal_ai_bundle.py::test_proposal_ai_weak_input_end_to_end_produces_the_checked_in_weak_fixture_artifact
// (a real ASGI app + a real worker.process_next_job() call with that adapter injected, asserting
// the persisted result matches this exact fixture file) -- runs on every quick-check/full-check,
// not a one-off. Duplicating that as a second, Docker-based worker composition just to reach it
// from a browser would add real orchestration fragility (racing or pausing the live dev-up
// worker) for coverage that already exists and already passes. What this Playwright test proves
// instead, complementing that backend test rather than re-deriving it: a real start against the
// real backend/worker, and that the frontend correctly renders whatever canonical artifact the
// backend legitimately returns for this documented case -- verified against the same fixture file
// read here (not hand-copied), never a fabricated one.
const WEAK_INPUT_FIXTURE_PATH = join(
  import.meta.dirname,
  "../../../../tests/fixtures/provider/fake_provider_outputs/proposal_ai.compose_persuasive_text_v1.weak_input.json",
);

async function fillValidForm(page: Page): Promise<void> {
  await page.locator("#proposal-ai-task-text").fill("Write a landing page hero section for a bakery.");
  await page.locator("#proposal-ai-positioning").fill("Experienced copywriter for small businesses and local shops.");
}

async function submitAndWaitForResult(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Generate proposal" }).click();
  await expect(page.getByRole("button", { name: "Copy" })).toBeVisible({ timeout: 30_000 });
}

test.describe("ProposalAI web product", () => {
  test.beforeEach(async ({ context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  });

  test("happy path: submit, poll to completion, render canonical result, single backend-recorded copy activation", async ({
    page,
  }) => {
    await page.goto(PRODUCT_URL);
    await expect(page.locator("h1")).toHaveText("ProposalAI");
    const example = page.getByTestId("first-run-example");
    await expect(example.getByText("Show an example")).toBeVisible();
    await expect(
      page.getByText("Turn a client brief and your relevant strengths into a proposal ready to send."),
    ).toBeVisible();
    await expect(page.getByText("10 of 10 proposals remaining.")).toBeVisible();
    await expect(page.getByRole("radiogroup", { name: "Proposal style" })).toBeVisible();
    await expect(page.getByRole("radio", { name: "Warm & personable" })).toBeChecked();
    const form = page.getByRole("form", { name: "ProposalAI form" });
    await expect(page.locator("header").getByRole("combobox", { name: "Language" })).toBeVisible();
    // The header selector is the interface language; the form's own select is the proposal
    // language and defaults to "auto" (the task's language, nothing sent).
    await expect(form.getByRole("textbox", { name: /Language/i })).toHaveCount(0);
    await expect(form.getByRole("combobox", { name: "Proposal language" })).toHaveValue("auto");

    const run = trackRun(page, START_ROUTE_PATTERN);

    await fillValidForm(page);
    await example.locator("summary").click();
    await expect(example.getByText("What you get")).toBeVisible();
    await expect(page.locator("#proposal-ai-task-text")).toHaveValue("Write a landing page hero section for a bakery.");
    await expect(page.locator("#proposal-ai-positioning")).toHaveValue("Experienced copywriter for small businesses and local shops.");
    await page.getByRole("button", { name: "Generate proposal" }).click();
    await expect(page.getByRole("status")).toHaveText(/Generating your proposal/);
    const copyButton = page.getByRole("button", { name: "Copy" });
    await expect(copyButton).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("button", { name: "New task" })).toBeVisible();

    // `.last()`, not `.first()`: the advisory quota line is also a `<p>` inside `<main>`, rendered
    // before the result.
    const resultText = await page.locator("main p").last().innerText();
    expect(resultText.trim().length).toBeGreaterThan(0);

    await expectCopyActivation(page, run.sessionId(), resultText);

    await expectWorkspaceLayout(page, "side-by-side");
    await page.setViewportSize({ width: 390, height: 844 });
    await expectWorkspaceLayout(page, "stacked");
    const backToDetails = page.getByRole("link", { name: "Back to details" });
    await expect(backToDetails).toBeVisible();
    expect((await backToDetails.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    await backToDetails.click();
    await expect(page).toHaveURL(/#product-inputs$/);
  });

  test("validation: empty required fields show validation errors and never start a scenario", async ({ page }) => {
    await page.goto(PRODUCT_URL);
    await expect(page.locator("h1")).toHaveText("ProposalAI");

    const starts = trackScenarioStarts(page, START_ROUTE_PATTERN);

    await page.getByRole("button", { name: "Generate proposal" }).click();
    await expect(page.getByText("Task description: required.")).toBeVisible();
    await expect(page.getByText("Your experience and strengths: required.")).toBeVisible();
    expect(starts).toEqual([]);
  });

  test("weak input: a vague-but-schema-valid task reaches the real backend and renders the documented safe result", async ({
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
    // documented weak-input fixture content (see WEAK_INPUT_FIXTURE_PATH's own comment for why the
    // real fake provider can't be made to select it by content alone).
    // Preserve the exact short inputs from the prior failure. Auto must not
    // choose a guessed language, but explicitly selecting both targets must work.
    const starts = trackScenarioStarts(page, START_ROUTE_PATTERN);
    await page.locator("#proposal-ai-task-text").fill("I need a website.");
    await page.locator("#proposal-ai-positioning").fill("I am a freelancer.");
    await page.getByRole("button", { name: "Generate proposal" }).click();
    await expect(page.getByText("Could not determine the language. Choose the output language or add more context, then submit again.")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Generate proposal" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Copy" })).toHaveCount(0);
    await expect(page.locator("#proposal-ai-task-text")).toHaveValue("I need a website.");
    await expect(page.locator("#proposal-ai-positioning")).toHaveValue("I am a freelancer.");
    const proposalLanguage = page.getByLabel("Proposal language");
    const profileLanguage = page.getByLabel("Language of experience gaps");
    const submit = page.getByRole("button", { name: "Generate proposal" });
    await expect(profileLanguage).toHaveAttribute("aria-invalid", "true");
    await expect(proposalLanguage).toHaveAttribute("aria-invalid", "false");
    await proposalLanguage.selectOption("en");
    await expect(submit).toBeDisabled();
    await page.locator('label[for="proposal-ai-tone-firm"]').click();
    await expect(submit).toBeDisabled();
    await proposalLanguage.selectOption("auto");
    await expect(submit).toBeDisabled();
    expect(starts).toHaveLength(1);

    await profileLanguage.selectOption("en");
    await submit.click();
    await expect(proposalLanguage).toHaveAttribute("aria-invalid", "true", { timeout: 30_000 });
    await expect(submit).toBeDisabled();
    await expect(profileLanguage).toHaveAttribute("aria-invalid", "false");
    await profileLanguage.selectOption("auto");
    await expect(profileLanguage).toHaveAttribute("aria-invalid", "true");
    await proposalLanguage.selectOption("en");
    await expect(submit).toBeDisabled();
    expect(starts).toHaveLength(2);
    await profileLanguage.selectOption("en");

    await page.route("**/v1/results/**", async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { output: { text: string; gaps: unknown[] } };
      body.output = { ...body.output, text: weakInputText };
      await route.fulfill({ response, json: body });
    });

    const post = page.waitForRequest(request => request.method() === "POST" && START_ROUTE_PATTERN.test(request.url()));
    await page.getByRole("button", { name: "Generate proposal" }).click();
    expect(((await post).postDataJSON() as { input: unknown }).input).toMatchObject({
      task_text: "I need a website.", freelancer_positioning: "I am a freelancer.",
      language: "en", profile_language: "en",
    });
    await expect(page.getByRole("button", { name: "Copy" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(weakInputText)).toBeVisible();
  });

  test("ambiguous single-word task fails safely without a copyable result", async ({ page }) => {
    await page.goto(PRODUCT_URL);
    await page.locator("#proposal-ai-task-text").fill("website");
    await page.locator("#proposal-ai-positioning").fill("freelancer");
    await page.getByRole("button", { name: "Generate proposal" }).click();
    await expect(page.getByText("Could not determine the language. Choose the output language or add more context, then submit again.")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Generate proposal" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Copy" })).toHaveCount(0);
    await expect(page.locator("#proposal-ai-task-text")).toHaveValue("website");
  });

  /** Lets `failedAttempts` start requests reach the real backend -- each really starts the scenario
   * and consumes a quota unit server-side -- and then replaces the response with a 500, i.e. the
   * ambiguous-outcome class the backend's idempotency-key contract exists for (a dropped connection
   * after the server already committed the write). Fulfilling the failure from a canned response
   * without `route.fetch()` would mean the first attempt never reached the backend, and the retry
   * would be the only real start: it would prove nothing about idempotency. */
  async function failFirstStartAttempts(page: Page, failedAttempts: number) {
    const idempotencyKeys: (string | null)[] = [];
    await page.route(START_ROUTE_PATTERN, async (route) => {
      idempotencyKeys.push(route.request().headers()["idempotency-key"] ?? null);
      if (idempotencyKeys.length <= failedAttempts) {
        await route.fetch();
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ error: { code: "internal_error", message: "x", request_id: "req_1" } }),
        });
        return;
      }
      await route.continue();
    });
    return idempotencyKeys;
  }

  test("idempotent retry: an ambiguous start failure is retried once automatically with the same key and consumes no additional quota", async ({
    page,
  }) => {
    await page.goto(PRODUCT_URL);
    await expect(page.getByText("10 of 10 proposals remaining.")).toBeVisible();
    await fillValidForm(page);
    const idempotencyKeys = await failFirstStartAttempts(page, 1);

    await page.getByRole("button", { name: "Generate proposal" }).click();
    // The page retries the ambiguous failure itself: no error, no "Try again" click.
    await expect(page.getByRole("button", { name: "Copy" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText("Could not start ProposalAI. Please try again.")).toHaveCount(0);

    expect(idempotencyKeys).toHaveLength(2);
    expect(idempotencyKeys[0]).toBeTruthy();
    expect(idempotencyKeys[1]).toBe(idempotencyKeys[0]);

    // Both attempts reached the real backend with the identical Idempotency-Key; the backend's own
    // replay semantics must return the first attempt's already-accepted session on the second
    // call rather than starting (and charging) a new one -- confirmed by exactly one unit gone.
    await page.unroute(START_ROUTE_PATTERN);
    await page.goto(PRODUCT_URL);
    await expect(page.getByText("9 of 10 proposals remaining.")).toBeVisible();
  });

  test("idempotent retry: when the automatic retry fails too, Try again reuses the same key and still consumes one quota unit", async ({
    page,
  }) => {
    await page.goto(PRODUCT_URL);
    await expect(page.getByText("10 of 10 proposals remaining.")).toBeVisible();
    await fillValidForm(page);
    const idempotencyKeys = await failFirstStartAttempts(page, 2);

    await page.getByRole("button", { name: "Generate proposal" }).click();
    await expect(page.getByText("Could not start ProposalAI. Please try again.")).toBeVisible();

    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByRole("button", { name: "Copy" })).toBeVisible({ timeout: 30_000 });

    // Two attempts from the first click (the second one automatic), one more from "Try again".
    expect(idempotencyKeys).toHaveLength(3);
    expect(idempotencyKeys[0]).toBeTruthy();
    expect(new Set(idempotencyKeys).size).toBe(1);

    await page.unroute(START_ROUTE_PATTERN);
    await page.goto(PRODUCT_URL);
    await expect(page.getByText("9 of 10 proposals remaining.")).toBeVisible();
  });

  test("safe-error: a terminal backend failure preserves entered form values and shows no fake progress or result", async ({
    page,
  }) => {
    await page.goto(PRODUCT_URL);
    await fillValidForm(page);

    await overrideFailedSession(page);

    await page.getByRole("button", { name: "Generate proposal" }).click();
    await expect(page.getByText("Something went wrong generating your proposal. Please try again.")).toBeVisible({
      timeout: 15_000,
    });

    // Entered values are preserved -- the form re-renders underneath the error, unchanged.
    await expect(page.locator("#proposal-ai-task-text")).toHaveValue("Write a landing page hero section for a bakery.");
    await expect(page.locator("#proposal-ai-positioning")).toHaveValue("Experienced copywriter for small businesses and local shops.");
    // No fake progress or result for the failed attempt.
    await expect(page.getByRole("status")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Copy" })).toHaveCount(0);
  });

  test("guest identity persists across reload instead of minting a new one", async ({ page }) => {
    // The <h1> is server-rendered and says nothing about the identity bootstrap; the form only
    // appears once the guest identity and runtime config have loaded, so that is the readiness signal.
    const submit = page.getByRole("button", { name: "Generate proposal" });
    const readGuestId = () => page.evaluate(() => window.localStorage.getItem("anytoolai.guest_id"));

    await page.goto(PRODUCT_URL);
    await expect(submit).toBeVisible();
    await expect.poll(readGuestId).toBeTruthy();
    const firstGuestId = await readGuestId();

    await page.reload();
    await expect(submit).toBeVisible();
    expect(await readGuestId()).toBe(firstGuestId);
  });

  test("route titles: the product page and both kinds of 404 name themselves in the document title", async ({ page }) => {
    // Waits for the network to settle before checking: Next re-applies each route's metadata after
    // hydration, so a title that is right in the server HTML but dropped by the client (what a
    // check made at first paint would miss) must fail here.
    await page.goto(PRODUCT_URL, { waitUntil: "networkidle" });
    await expect(page).toHaveTitle("ProposalAI · AnytoolAI");

    // An unmatched route and a registered route with an unknown product both render Next's 404.
    for (const path of ["/no-such-page", "/products/no_such_product"]) {
      const response = await page.goto(`${WEB_MIRROR_BASE_URL}${path}`, { waitUntil: "networkidle" });
      expect(response?.status(), path).toBe(404);
      await expect(page, path).toHaveTitle("Page not found · AnytoolAI");
    }
  });

  test("language switch: the UI changes and persists across reload, entered values and tone stay", async ({
    page,
  }) => {
    // The interface language (header) and the proposal language (form select, default "auto") are
    // separate controls -- this proves entered form state (text + the radio-group tone choice)
    // survives an interface switch.
    await page.goto(PRODUCT_URL);
    await expect(page.getByRole("button", { name: "Generate proposal" })).toBeVisible();
    await page.locator("#proposal-ai-task-text").fill("Write a landing page hero section for a bakery.");
    // The card-style tone radio visually hides the native input under its own <label> (CSS
    // `.toneOption:has(.radio:checked)`), so clicking the label -- the real click target -- rather
    // than .check()-ing the covered input directly.
    await page.locator('label[for="proposal-ai-tone-firm"]').click();

    await page.locator("#ui-language").selectOption("ru");

    // The Russian submit label is asserted by the visible selector state and the document language,
    // not by re-typing translated copy here (the vitest suite owns per-locale copy).
    await expect(page.locator("html")).toHaveAttribute("lang", "ru");
    await expect(page.getByRole("button", { name: "Generate proposal" })).toHaveCount(0);
    await expect(page.locator("h1")).toHaveText("ProposalAI");
    await expect(page.locator("#proposal-ai-task-text")).toHaveValue("Write a landing page hero section for a bakery.");
    await expect(page.locator("#proposal-ai-tone-firm")).toBeChecked();

    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "ru");
    await expect(page.locator("#ui-language")).toHaveValue("ru");
    await expect(page.getByRole("button", { name: "Generate proposal" })).toHaveCount(0);
  });

  test("corrected rejected input waits for the terminal quota read before a fresh START", async ({ page }) => {
    const starts = trackScenarioStarts(page, START_ROUTE_PATTERN);
    await page.goto(PRODUCT_URL);
    await expect(page.getByText("10 of 10 proposals remaining.")).toBeVisible();
    let releaseQuota!: () => void;
    const quotaGate = new Promise<void>((resolve) => { releaseQuota = resolve; });
    let heldReads = 0;
    await page.route("**/v1/products/proposal_ai/quota**", async (route) => {
      const response = await route.fetch();
      heldReads += 1;
      await quotaGate;
      await route.fulfill({ response });
    });
    // The real deterministic worker uses one fixed fixture. Inject only the supported field-error
    // output at the artifact boundary; START, session completion and quota remain real backend calls.
    await page.route("**/v1/results/*", async (route) => {
      const response = await route.fetch();
      const artifact: unknown = await response.json();
      if (typeof artifact !== "object" || artifact === null || Array.isArray(artifact)) {
        throw new Error("Expected a canonical result object");
      }
      await route.fulfill({ response, json: { ...artifact, output: {
        text: "Input needs clarification.",
        gaps: ["missing_task_description", "missing_profile_information"].map((category) => ({
          category, description: "Missing source information.", severity: "high",
        })),
      } } });
    });
    try {
      await fillValidForm(page);
      await page.getByRole("button", { name: "Generate proposal" }).click();
      await expect(page.locator("#proposal-ai-task-text")).toHaveAttribute("aria-invalid", "true");
      await expect(page.locator("#proposal-ai-positioning")).toHaveAttribute("aria-invalid", "true");
      await expect.poll(() => heldReads).toBe(2);
      await page.locator("#proposal-ai-task-text").fill("Write a product description for a bakery.");
      await page.locator("#proposal-ai-positioning").fill("I write product descriptions for local shops.");
      const generate = page.getByRole("button", { name: "Generate proposal" });
      await expect(generate).toBeDisabled();
      await expect(page.getByText("Checking remaining runs…")).toBeVisible();
      await page.locator("form").dispatchEvent("submit");
      expect(starts).toHaveLength(1);
      releaseQuota();
      await expect(page.getByText("9 of 10 proposals remaining.")).toBeVisible();
      await expect(generate).toBeEnabled();
      await page.unroute("**/v1/results/*");
      await generate.click();
      await expect(page.getByRole("button", { name: "Copy" })).toBeVisible({ timeout: 30_000 });
      expect(starts).toHaveLength(2);
    } finally {
      releaseQuota();
    }
  });

  test("quota: known exhaustion blocks submit, and unavailable quota after reload still receives a real 429", async ({
    page,
  }) => {
    // Ten real worker runs exhaust quota; the eleventh START must be rejected before a job.
    test.setTimeout(240_000);
    const starts = trackScenarioStarts(page, START_ROUTE_PATTERN);
    await page.goto(PRODUCT_URL);
    await expect(page.getByText("10 of 10 proposals remaining.")).toBeVisible();
    const guestId = await page.evaluate(() => window.localStorage.getItem("anytoolai.guest_id"));
    expect(guestId).toBeTruthy();

    let releaseFinalQuota!: () => void;
    const finalQuotaGate = new Promise<void>((resolve) => { releaseFinalQuota = resolve; });
    for (const remainingAfter of [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]) {
      if (remainingAfter === 0) {
        await page.route("**/v1/products/proposal_ai/quota**", async (route) => {
          const response = await route.fetch();
          await finalQuotaGate;
          await route.fulfill({ response });
        });
      }
      await fillValidForm(page);
      await submitAndWaitForResult(page);
      if (remainingAfter === 0) {
        try {
          await expect(page.getByText("Checking remaining runs…")).toBeVisible();
          await expect(page.getByRole("button", { name: "Regenerate proposal" })).toBeDisabled();
          await page.locator("#proposal-ai-task-text").fill("Write another bakery landing page.");
          await page.locator("form").dispatchEvent("submit");
          expect(starts).toHaveLength(10);
        } finally {
          releaseFinalQuota();
        }
        await expect(page.getByText("0 of 10 proposals remaining.")).toBeVisible();
        await page.unroute("**/v1/products/proposal_ai/quota**");
      }
      if (remainingAfter > 0) {
        await page.getByRole("button", { name: "New task" }).click();
        // "New task" focuses the first field one frame later; filling before that lands the
        // second field's text in the first one.
        await expect(page.locator("#proposal-ai-task-text")).toBeFocused();
        await expect(page.locator("#proposal-ai-task-text")).toBeEmpty();
        await expect(page.locator("#proposal-ai-positioning")).toBeEmpty();
        await expect(page.getByText(`${remainingAfter} of 10 proposals remaining.`)).toBeVisible();
      }
    }

    // A failed refresh must retain the exhausted snapshot already accepted by this mount.
    await expect(page.getByText("0 of 10 proposals remaining.")).toBeVisible();
    await page.route("**/v1/products/proposal_ai/quota**", (route) => route.abort());
    const quotaRefreshFailed = page.waitForEvent("requestfailed", (request) =>
      new URL(request.url()).pathname === "/v1/products/proposal_ai/quota",
    );
    await page.getByRole("button", { name: "New task" }).click();
    await quotaRefreshFailed;
    await expect(page.locator("#proposal-ai-task-text")).toBeFocused();
    await expect(page.locator("#proposal-ai-task-text")).toBeEmpty();
    await expect(page.locator("#proposal-ai-positioning")).toBeEmpty();
    const generate = page.getByRole("button", { name: "Generate proposal" });
    // Next.js also has an empty route-announcer alert; select the app's quota message.
    const quotaAlert = page.getByRole("alert").filter({ hasText: "used all your" });
    await expect(generate).toBeDisabled();
    await expect(quotaAlert).toHaveText("You've used all your ProposalAI runs for now.");
    await fillValidForm(page);
    await expect(generate).toBeDisabled();
    await page.locator("form").dispatchEvent("submit");
    expect(starts).toHaveLength(10);
    await expect(page.getByRole("status")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Copy" })).toHaveCount(0);

    // Reload keeps the exhausted guest but drops the snapshot; unavailable quota permits a real START.
    await page.reload();
    await expect(generate).toBeEnabled();
    expect(await page.evaluate(() => window.localStorage.getItem("anytoolai.guest_id"))).toBe(guestId);
    await fillValidForm(page);
    const rejectedStart = page.waitForResponse((response) =>
      response.request().method() === "POST" && START_ROUTE_PATTERN.test(response.url()),
    );
    await generate.click();
    expect((await rejectedStart).status()).toBe(429);
    expect(starts).toHaveLength(11);

    await expect(quotaAlert).toHaveText("You've used all your ProposalAI runs for now.", { timeout: 10_000 });
    // No fake progress, scenario session, or job for the rejected attempt.
    await expect(page.getByRole("status")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Copy" })).toHaveCount(0);
  });
});
