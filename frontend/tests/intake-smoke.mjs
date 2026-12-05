import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const origin = process.env.UPTAKE_BROWSER_ORIGIN ?? "http://127.0.0.1:3000";
const fixture = fileURLToPath(new URL("../../backend/tests/recordings/intake/conversations.json", import.meta.url));
const quote = "The simulated itch reached 4 out of 10.";
const history = "subjective.presenting_concern.history_of_present_illness";
const browser = await chromium.launch();

try {
  const page = await browser.newPage({ viewport: { width: 375, height: 800 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));

  async function upload() {
    await page.goto(origin);
    await page.locator("h1:focus").filter({ hasText: "Add conversations" }).waitFor();
    await page.getByLabel("Conversation export").setInputFiles(fixture);
    await page.getByRole("button", { name: "Review conversations" }).click();
    await page.locator("h1:focus").filter({ hasText: "Choose conversations" }).waitFor();
    assert.equal(await page.getByRole("checkbox", { name: "Sample recipe" }).isDisabled(), true);
  }

  async function download(format) {
    const [result] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("link", { name: `Download ${format.toUpperCase()}` }).click(),
    ]);
    assert.equal(result.suggestedFilename(), `uptake-summary.${format}`);
    return readFile(await result.path());
  }

  await upload();
  assert.equal(await page.getByRole("checkbox", { name: "Simulated itch" }).isChecked(), true);
  await page.getByRole("checkbox", { name: "Simulated urgent chat" }).uncheck();
  await page.getByRole("button", { name: "Generate summary" }).click();
  await page.locator("h1:focus").filter({ hasText: "Pre-visit summary" }).waitFor();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 375);

  const output = JSON.parse(await download("json"));
  const hpi = page.locator(`[data-field-id="${history}"]`);
  const citations = hpi.locator("summary");
  const historyField = output.summary.fields.find(({ field_id }) => field_id === history);
  assert.ok(historyField.content.length);
  assert.equal(await citations.count(), historyField.content.length);
  for (const citation of await citations.all()) {
    await citation.focus();
    await page.keyboard.press("Space");
    await hpi.locator("details[open] blockquote").filter({ hasText: quote }).waitFor();
    await page.keyboard.press("Enter");
  }
  for (const section of ["objective", "assessment", "plan"]) {
    const fields = output.summary.fields.filter(({ field_id }) => field_id.split(".")[0] === section);
    assert.ok(fields.length);
    assert.ok(fields.every(({ content }) => content === null));
  }
  const timeline = page.getByRole("region", { name: "Timeline table" });
  await timeline.locator("summary").first().click();
  await timeline.locator("details[open] blockquote").filter({ hasText: quote }).waitFor();
  assert.match(await page.getByRole("figure").filter({ hasText: "Reported severity over time" }).textContent(), /4\/10/);

  const pdf = await download("pdf");
  assert.equal(pdf.subarray(0, 5).toString(), "%PDF-");
  assert.ok(pdf.includes(quote));

  await upload();
  await page.getByRole("button", { name: "Generate summary" }).click();
  await page.locator("h1:focus").filter({ hasText: "Urgent safety instruction" }).waitFor();
  assert.equal(await page.getByRole("main").getByRole("alert").textContent(),
    "Call your local emergency number now. In the United States, call 911.");
  assert.equal(await page.getByRole("link", { name: "Download PDF" }).count(), 0);
  assert.equal(await page.getByRole("heading", { name: "Pre-visit summary" }).count(), 0);
  await page.goto(origin);
  await page.getByRole("radio", { name: "Paste text" }).check();
  await page.getByLabel("Conversation text").fill(quote);
  await page.getByLabel("Conversation date (optional)").fill("2026-01-02");
  const review = page.getByRole("button", { name: "Review conversations" });
  await review.focus();
  await page.keyboard.press("Enter");
  await page.locator("h1:focus").filter({ hasText: "Choose conversations" }).waitFor();
  assert.equal(await page.getByRole("checkbox", { name: "Pasted text" }).isChecked(), true);
  assert.deepEqual(errors, []);
  console.log("Offline intake browser smoke passed through Next and FastAPI");
} finally {
  await browser.close();
}
