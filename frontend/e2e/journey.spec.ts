import path from "node:path";

import { expect, test, type BrowserContext, type Locator, type Page } from "@playwright/test";

/**
 * The whole product in one sitting, as a person would use it: create an organization,
 * add documents, ask questions, follow citations, invite a colleague, sign out.
 *
 * Two things to know when adding steps:
 *  - Next.js keeps pages you navigate away from mounted but hidden, so always target
 *    visible elements (the helpers below do).
 *  - Accounts are unique per run, so the suite can be re-run against the same database.
 */
const run = Date.now().toString(36);
const OWNER = { name: "Asha Rao", email: `asha-${run}@example.com`, password: "a-long-passphrase" };
const MEMBER = { name: "Dev Patel", email: `dev-${run}@example.com`, password: "another-long-passphrase" };
const ORG = `Acme Labs ${run}`;
const LEAVE_QUESTION = "How many days of annual leave do employees receive?";
const fixture = (name: string) => path.join(__dirname, "fixtures", name);

test.describe.configure({ mode: "serial" });

let context: BrowserContext;
let page: Page;
let conversationUrl: string;

const visible = (locator: Locator) => locator.locator("visible=true");
const field = (p: Page, label: string) => visible(p.getByLabel(label, { exact: true }));
const turns = () => page.locator("ol > li:visible");
const citations = () => page.locator("button.cite:visible");
const sidebar = () => page.locator("#sidebar");
const ready = (p: Page = page) => p.locator("span:visible", { hasText: /^Ready$/ });

async function ask(question: string) {
  await page.locator("textarea:visible").fill(question);
  await page.keyboard.press("Enter");
}

test.beforeAll(async ({ browser }) => {
  context = await browser.newContext();
  page = await context.newPage();
});

test.afterAll(async () => {
  await context.close();
});

test("signed-out visitors are sent to sign in, and a wrong password is explained", async () => {
  await page.goto("/");
  await page.waitForURL("**/login");

  await field(page, "Work email").fill("nobody@example.com");
  await field(page, "Password").fill("wrong-password-123");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.locator("p[role=alert]")).toHaveText("Invalid email or password.");
});

test("creating an organization lands in an app that says what to do first", async ({ baseURL }) => {
  await page.getByRole("link", { name: "Create an organization" }).click();
  await page.waitForURL("**/signup");
  await field(page, "Your name").fill(OWNER.name);
  await field(page, "Organization name").fill(ORG);
  await field(page, "Work email").fill(OWNER.email);
  await field(page, "Password").fill(OWNER.password);
  await page.getByRole("button", { name: "Create organization" }).click();

  await page.waitForURL(`${baseURL}/`);
  await expect(page.getByRole("heading", { name: "Ask your documents" })).toBeVisible();
  await expect(page.getByText("There is nothing to search yet")).toBeVisible();
  await expect(sidebar().getByText(ORG)).toBeVisible();
});

test("API tokens are out of reach of page scripts", async () => {
  expect(await page.evaluate(() => document.cookie)).not.toContain("kos_");
  const cookies = (await context.cookies()).filter((cookie) => cookie.name.startsWith("kos_"));
  expect(cookies.map((cookie) => cookie.name).sort()).toEqual(["kos_access", "kos_refresh"]);
  for (const cookie of cookies) {
    expect(cookie.httpOnly).toBe(true);
    expect(cookie.sameSite).toBe("Lax");
  }
});

test("uploaded documents become ready, and a bad file is reported by name", async () => {
  await page.getByRole("link", { name: "Add a document" }).click();
  await page.waitForURL("**/documents");
  await page
    .locator("input[type=file]")
    .setInputFiles([fixture("handbook.md"), fixture("remote-work.pdf"), fixture("not-a-document.exe")]);

  await expect(ready()).toHaveCount(2);
  await expect(page.getByText("3 passages")).toBeVisible();
  await expect(page.locator("p[role=alert]")).toContainText("not-a-document.exe: Unsupported file type");
});

test("a question is answered with citations that highlight their passage", async () => {
  await page.getByRole("link", { name: "New question" }).click();
  await expect(page.getByText("2 documents are ready to search")).toBeVisible();
  await ask(LEAVE_QUESTION);

  await expect(citations().first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Cited in this answer" })).toBeVisible();
  await page.waitForURL(/\/c\/[0-9a-f-]{36}$/);
  conversationUrl = page.url();
  await expect(sidebar().getByText(LEAVE_QUESTION)).toBeVisible();

  const chip = citations().first();
  const number = await chip.innerText();
  await chip.click();
  await expect(chip).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(`[data-source="${number}"] mark.marked:visible`)).toBeVisible();
});

test("a follow-up continues the conversation and is searched as a full question", async () => {
  await ask("And how many carry over?");
  await expect(turns()).toHaveCount(2);
  await expect(turns().nth(1).locator("button.cite").first()).toBeVisible();
  await expect(turns().nth(1)).toContainText(`Searched for: ${LEAVE_QUESTION} And how many carry over?`);
  expect(page.url()).toBe(conversationUrl);
});

test("asking the same first question again reuses the saved answer", async ({ baseURL }) => {
  await page.getByRole("link", { name: "New question" }).click();
  await page.waitForURL(`${baseURL}/`);
  await expect(turns()).toHaveCount(0);

  await ask(LEAVE_QUESTION);
  await expect(visible(page.getByText("Reused the saved answer to this question"))).toBeVisible();
  await expect(citations().first()).toBeVisible();
});

test("a question the documents cannot answer is shown as uncited", async ({ baseURL }) => {
  await page.getByRole("link", { name: "New question" }).click();
  await page.waitForURL(`${baseURL}/`);
  await ask("Which zoo has pandas?");
  await expect(visible(page.getByText("I couldn't find anything about that"))).toBeVisible();
  await expect(visible(page.getByText("This answer cites no passage"))).toBeVisible();
});

test("a saved conversation reopens with its answers and citations", async () => {
  await sidebar().getByText(LEAVE_QUESTION).first().click();
  await expect(turns().first().locator("button.cite").first()).toBeVisible();
  await page.goto(conversationUrl);
  await expect(turns()).toHaveCount(2);
  await expect(turns().first().locator("button.cite").first()).toBeVisible();

  const duplicateIds = await page.evaluate(() => {
    const ids = [...document.querySelectorAll("[id]")].map((element) => element.id);
    return ids.filter((id, index) => ids.indexOf(id) !== index);
  });
  expect(duplicateIds).toEqual([]);
});

test("an expired access token is refreshed without the person noticing", async () => {
  await context.clearCookies({ name: "kos_access" });
  await page.goto("/documents");
  await expect(ready()).toHaveCount(2);
  expect((await context.cookies()).some((cookie) => cookie.name === "kos_access")).toBe(true);
});

test("an invited colleague joins, sees shared documents only, and can be removed", async ({
  browser,
  baseURL,
}) => {
  await page.goto("/members");
  await field(page, "Their work email").fill(MEMBER.email);
  await page.getByRole("button", { name: "Create invite link" }).click();
  const link = await field(page, "Invite link").inputValue();
  expect(link).toContain("/invite?token=");

  const theirs = await browser.newContext();
  const colleague = await theirs.newPage();
  await colleague.goto(link);
  await field(colleague, "Your name").fill(MEMBER.name);
  await field(colleague, "Password").fill(MEMBER.password);
  await colleague.getByRole("button", { name: "Join organization" }).click();
  await colleague.waitForURL(`${baseURL}/`);
  await expect(colleague.locator("#sidebar").getByText(ORG)).toBeVisible();
  await expect(colleague.getByText("Questions you ask are kept here")).toBeVisible(); // not Asha's

  await colleague.goto("/documents");
  await expect(ready(colleague)).toHaveCount(2);
  await colleague.goto("/members");
  await expect(colleague.getByText(OWNER.email)).toBeVisible();
  await expect(colleague.getByRole("button", { name: "Create invite link" })).toHaveCount(0);
  await expect(colleague.getByRole("button", { name: /^Remove/ })).toHaveCount(0);
  await expect(colleague.locator("#sidebar").getByRole("link", { name: "Usage" })).toHaveCount(0);

  await page.reload();
  await page.getByRole("button", { name: `Remove ${MEMBER.name}` }).click();
  await expect(page.getByText(MEMBER.name)).toHaveCount(0);

  await colleague.goto("/documents"); // their next request ends their session
  await colleague.waitForURL("**/login");
  await theirs.close();
});

test("admins can see what answering has cost", async () => {
  await sidebar().getByRole("link", { name: "Usage" }).click();
  await page.waitForURL("**/usage");
  await expect(page.getByRole("heading", { name: "By model" })).toBeVisible();
  await expect(page.getByText("Reused answers")).toBeVisible();
  await expect(page.getByRole("cell", { name: "Saved answer" })).toBeVisible();
});

test("admins can open Connections, and a malformed key is caught before it is sent", async () => {
  await sidebar().getByRole("link", { name: "Connections" }).click();
  await page.waitForURL("**/connections");
  await expect(page.getByText("Nothing is connected yet")).toBeVisible();

  await field(page, "Where the documents are").selectOption("google_drive");
  await field(page, "Name for this connection").fill("Shared drive");
  await field(page, "Folder ID").fill("folder-123");
  await field(page, "Service account key").fill("this is not json");
  await page.getByRole("button", { name: "Connect and sync" }).click();
  await expect(visible(page.locator("p[role=alert]"))).toContainText("isn't valid JSON");
  await expect(page.getByText("Nothing is connected yet")).toBeVisible(); // nothing was created
});

test("deleting a document asks first", async () => {
  await page.goto("/documents");
  await page.getByRole("button", { name: "Delete remote-work.pdf" }).click();
  await page.getByRole("button", { name: "Delete permanently" }).click();
  await expect(page.getByText("remote-work.pdf")).toHaveCount(0);
});

test("on a narrow screen, sources open as a sheet and nothing overflows", async () => {
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto(conversationUrl);
  await expect(turns()).toHaveCount(2);
  const sources = page.getByRole("complementary", { name: "Sources" });
  await expect(sources).toBeHidden();
  await citations().first().click();
  await expect(sources).toBeVisible();
  await page.getByRole("button", { name: "Close" }).click();

  await page.getByRole("button", { name: "Menu" }).click();
  await expect(sidebar()).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);
  await page.setViewportSize({ width: 1440, height: 900 });
});

test("signing out ends the session on the server, not just in the browser", async () => {
  const before = await context.cookies();
  expect((await context.request.get("/api/backend/documents")).status()).toBe(200);
  await page.goto("/members");
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.waitForURL("**/login");
  await page.goto("/");
  await page.waitForURL("**/login");

  // Someone who had copied the cookies before sign-out gets nothing from them now.
  // (The short-lived access cookie is left out: only the refresh token can be revoked.)
  await context.addCookies(before.filter((cookie) => cookie.name === "kos_refresh"));
  const response = await context.request.get("/api/backend/documents");
  expect(response.status()).toBe(401);
});
