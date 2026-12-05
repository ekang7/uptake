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

  async function setTestIdentity(token) {
    await page.context().addCookies([{
      name: "uptake_access", value: token, domain: new URL(origin).hostname, path: "/api",
      httpOnly: true, sameSite: "Strict",
    }]);
  }

  await page.goto(origin);
  await page.getByRole("button", { name: "Sign in", exact: true }).waitFor();
  await setTestIdentity("demo-patient");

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
  const group = (name) => page.getByRole("group", { name, exact: true });
  const sleep = group("Has the itch kept you awake?");
  async function startInteractive() {
    await upload();
    await page.getByRole("checkbox", { name: "Simulated urgent chat" }).uncheck();
    await page.getByRole("button", { name: "Start follow-up chat" }).click();
    await page.locator("h1:focus").filter({ hasText: "Follow-up questions" }).waitFor();
    await group("What name do you go by?").getByLabel("Your answer").fill("Synthetic Patient");
    await group("How intense is the itch today, from 0 to 10?").getByRole("spinbutton").fill("0");
    await group("When is the itch most noticeable?").getByRole("radio", { name: "Evening" }).check();
    await group("What is your date of birth?").getByLabel("Date", { exact: true }).fill("1990-01-02");
  }

  await startInteractive();
  await sleep.getByLabel("Response").selectOption("own_words");
  const narrative = "I have chest pain right now.";
  await sleep.getByLabel("Your answer").fill(narrative);
  assert.equal(await sleep.getByRole("radio").count(), 0);
  const receipt = page.waitForResponse((response) => response.url().endsWith("/answers"));
  const alternative = await submitAnswers();
  assert.deepEqual(alternative.answers[3], { question_id: "q1-4", status: "answered", own_words: true, value: narrative });
  await page.getByRole("heading", { name: "Urgent safety instruction" }).waitFor();
  const saved = await page.request.get((await receipt).url().replace(/answers$/, "outputs"));
  assert.equal(saved.status(), 200);
  assert.ok((await saved.json()).red_flags.some(({ evidence }) =>
    evidence.message_id === "portal-q1-4" && evidence.quote === narrative));

  await startInteractive();
  await sleep.getByRole("radio", { name: "No" }).check();

  async function submitAnswers() {
    const recorded = page.waitForResponse((response) => response.url().endsWith("/answers"));
    await page.getByRole("button", { name: "Submit answers" }).click();
    const response = await recorded;
    assert.equal(response.status(), 200);
    return response.request().postDataJSON();
  }

  const firstRound = await submitAnswers();
  assert.deepEqual(firstRound, {
    round: 1,
    answers: ["Synthetic Patient", 0, "Evening", false, "1990-01-02"].map((value, index) => ({
      question_id: `q1-${index + 1}`, status: "answered", value,
    })),
  });
  const family = group("Do skin conditions run in your family?");
  await family.getByLabel("Response").selectOption("prefer_not_to_say");
  assert.equal(await family.getByRole("radio", { name: "Yes" }).isVisible(), false);
  const secondRound = await submitAnswers();
  assert.deepEqual(secondRound, { round: 2, answers: [{ question_id: "q2-1", status: "prefer_not_to_say" }] });

  await page.locator("h1:focus").filter({ hasText: "Patient summary" }).waitFor();
  const sessionId = await page.locator("code").textContent();
  await page.getByRole("button", { name: "Open visit summary" }).click();
  await page.getByText("Draft · awaiting provider approval", { exact: true }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Approve summary" }).count(), 0);
  const draft = await download("json");
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByRole("button", { name: "Sign in", exact: true }).waitFor();
  assert.equal((await page.request.get(`${origin}/api/intake/${sessionId}/outputs`)).status(), 401);
  await setTestIdentity("demo-provider");
  await page.goto(origin);
  await page.getByLabel("Saved session ID").fill(sessionId);
  await page.getByRole("button", { name: "Open saved summary" }).click();
  await page.getByText("Family history (Prefer not to say)", { exact: false }).waitFor();
  const approvalResponse = page.waitForResponse((response) =>
    response.url().endsWith("/approval") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Approve summary" }).click();
  const approved = await approvalResponse;
  assert.equal(approved.status(), 200);
  const approval = await approved.json();
  assert.ok(approval.approved_at);
  await page.getByText("Provider-approved summary", { exact: true }).waitFor();
  assert.deepEqual(await (await page.request.get(approved.url())).json(), approval);
  assert.deepEqual(await download("json"), draft);
  console.log(JSON.stringify({ submitted: [firstRound, secondRound], provider_status: "approved" }));
  assert.deepEqual(errors, []);
  console.log("Offline intake browser smoke passed through Next and FastAPI");
} finally {
  await browser.close();
}
