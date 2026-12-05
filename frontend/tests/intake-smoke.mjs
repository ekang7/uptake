// Run after the production build with Playwright and its Chromium installed:
// node tests/intake-smoke.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const origin = "http://uptake.test";

const quote = "The simulated itch reached 4 out of 10.";
const source = { chat_id: "home", message_id: "test-message", quote };
const history = "subjective.presenting_concern.history_of_present_illness";
const blankFields = ["objective", "assessment", "plan", "signature"];
const output = {
  summary: {
    fields: [
      { field_id: history, content: [
        { text: "The simulated itch reached 4/10.", fact_ids: ["test-fact"] },
        { text: "Itching was reported.", fact_ids: ["test-fact"] },
      ] },
      ...blankFields.map((field_id) => ({ field_id, content: null })),
    ],
    open_gaps: [],
    contradictions: [],
    red_flags: [],
    provenance: [{ chat_id: "home", first_message_at: "2026-01-02T00:00:00Z", last_message_at: "2026-01-02T00:00:00Z" }],
  },
  facts: [{
    id: "test-fact", evidence: [source], category: "symptom", name: "Itch",
    attributes: { severity_0_10: 4 }, subject: "self", negated: false,
    asserted_by: "patient", certainty: "confirmed", reported_at: "2026-01-02T00:00:00Z",
  }],
  timeline: [
    { date: "2026-01-02", symptom: "Itch", attribute: "severity", value: 4, severity: 4, source },
    { date: "2026-01-01", symptom: "Itch", attribute: "location", value: "Arm", source },
  ],
};

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 375, height: 800 } });
  const errors = [];
  const intakes = [];
  const selections = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/*", async (route) => {
    const { pathname, origin: requestOrigin } = new URL(route.request().url());
    if (requestOrigin !== origin) {
      errors.push("Unexpected external request");
      await route.abort();
    } else if (pathname === "/api/intake") {
      intakes.push(route.request().postData());
      await route.fulfill({ json: {
        session_id: "test-session",
        conversations: [
          { chat_id: "home", chat_title: "Simulated itch", relevant: true },
          { chat_id: "other", chat_title: "Other simulated conversation", relevant: true },
          { chat_id: "recipe", chat_title: "Sample recipe", relevant: false },
        ],
      } });
    } else if (pathname === "/api/intake/test-session/outputs") {
      selections.push(route.request().postDataJSON());
      await route.fulfill({ json: output });
    } else if (pathname === "/") {
      await route.fulfill({
        contentType: "text/html",
        body: await readFile(new URL("../.next/server/app/index.html", import.meta.url)),
      });
    } else if (/^\/_next\/static\/[\w/.-]+\.(js|css)$/.test(pathname)) {
      await route.fulfill({ path: new URL(pathname.replace("/_next/", "../.next/"), import.meta.url).pathname });
    } else {
      await route.fulfill({ status: 404 });
    }
  });

  async function tabTo(locator, tabLimit = 1) {
    const visited = [];
    for (let count = 0; count < tabLimit; count++) {
      await page.keyboard.press("Tab");
      if (await locator.evaluate((element) => document.activeElement === element)) return;
      visited.push(await page.evaluate(() => document.activeElement?.outerHTML.split(">")[0]));
    }
    assert.fail(`Expected keyboard focus on ${locator}. Visited: ${visited.join(", ")}`);
  }

  await page.goto(origin);
  await page.locator("h1:focus").waitFor();
  await tabTo(page.getByRole("radio", { name: "Upload export" }));
  await page.keyboard.press("ArrowRight");
  assert.equal(await page.getByRole("radio", { name: "Paste text" }).isChecked(), true);
  await tabTo(page.getByLabel("Conversation text"));
  await page.keyboard.insertText(quote);
  await tabTo(page.getByLabel("Conversation date (optional)"));
  await page.getByLabel("Conversation date (optional)").fill("2026-01-02");
  await tabTo(page.getByRole("button", { name: "Review conversations" }), 8);
  await page.keyboard.press("Enter");

  await page.locator("h1:focus").filter({ hasText: "Choose conversations" }).waitFor();
  const health = page.getByRole("checkbox", { name: "Simulated itch" });
  const other = page.getByRole("checkbox", { name: "Other simulated conversation" });
  const recipe = page.getByRole("checkbox", { name: "Sample recipe" });
  assert.equal(await health.isChecked(), true);
  assert.equal(await recipe.isChecked(), false);
  await tabTo(health);
  await tabTo(other);
  await page.keyboard.press("Space");
  assert.equal(await other.isChecked(), false);
  await tabTo(recipe);
  await tabTo(page.getByRole("button", { name: "Generate summary" }));
  await page.keyboard.press("Enter");

  await page.locator("h1:focus").filter({ hasText: "Pre-visit summary" }).waitFor();
  assert.deepEqual(selections, [{ chat_ids: ["home"] }]);
  assert.ok(intakes[0].includes(quote));
  assert.ok(intakes[0].includes("2026-01-02"));
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 375);

  await page.evaluate(() => { window.print = () => { document.body.dataset.printed = "yes"; }; });
  await tabTo(page.getByRole("button", { name: "Print / Save as PDF" }));
  await page.keyboard.press("Enter");
  assert.equal(await page.locator("body").getAttribute("data-printed"), "yes");
  await tabTo(page.getByRole("button", { name: "Download JSON" }));
  const [download] = await Promise.all([page.waitForEvent("download"), page.keyboard.press("Enter")]);
  assert.equal(download.suggestedFilename(), "uptake-summary.json");
  const stream = await download.createReadStream();
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  assert.deepEqual(JSON.parse(Buffer.concat(chunks)), output);

  const hpi = page.locator(`[data-field-id="${history}"]`);
  const citations = hpi.locator("summary");
  assert.equal(await citations.count(), 2);
  for (let index = 0; index < 2; index++) {
    await tabTo(citations.nth(index));
    await page.keyboard.press("Space");
    await hpi.locator("details[open] blockquote").filter({ hasText: quote }).waitFor();
    await page.keyboard.press("Enter");
    assert.equal(await hpi.locator("details[open]").count(), 0);
  }
  for (const field of blankFields) {
    assert.equal((await page.locator(`[data-field-id="${field}"]`).textContent()).trim(), "");
  }

  const timeline = page.getByRole("region", { name: "Timeline table" });
  await tabTo(timeline);
  assert.equal(await timeline.getByRole("row").nth(1).getByRole("cell").first().textContent(), "2026-01-01");
  await tabTo(timeline.locator("summary").first());
  await page.keyboard.press("Enter");
  await timeline.locator("details[open] blockquote").filter({ hasText: quote }).waitFor();
  assert.match(await page.getByRole("figure").filter({ hasText: "Reported severity over time" }).textContent(), /4\/10/);
  const pdf = await page.pdf();
  assert.equal(pdf.subarray(0, 4).toString(), "%PDF");

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.reload();
  await page.locator("h1:focus").waitFor();
  await tabTo(page.getByRole("radio", { name: "Upload export" }));
  const file = page.getByLabel("Conversation export");
  await tabTo(file);
  await file.setInputFiles({ name: "conversations.json", mimeType: "application/json", buffer: Buffer.from("[]") });
  await tabTo(page.getByRole("button", { name: "Review conversations" }));
  await page.keyboard.press("Enter");
  await page.locator("h1:focus").filter({ hasText: "Choose conversations" }).waitFor();
  assert.match(intakes[1], /filename="conversations.json"/);
  assert.deepEqual(errors, []);
  console.log("Offline intake browser smoke passed");
} finally {
  await browser.close();
}
