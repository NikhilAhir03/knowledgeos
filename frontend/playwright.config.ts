import { defineConfig } from "@playwright/test";

/**
 * Browser tests against a running stack (web app + API + worker + database).
 * Start it first (`make up`), then `npm run e2e`. Point elsewhere with E2E_BASE_URL.
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  // One journey, in order: each step builds on the account the first one creates.
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    // E2E_CHANNEL=chrome uses an installed Chrome instead of Playwright's download.
    channel: process.env.E2E_CHANNEL || undefined,
    // For a stack behind a self-signed certificate (the production stack on localhost).
    ignoreHTTPSErrors: process.env.E2E_IGNORE_HTTPS_ERRORS === "true",
    viewport: { width: 1440, height: 900 },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
});
