const { defineConfig } = require("@playwright/test");

// Bench-less onboarding-to-chat gate: a paid workspace goes from the "Finish setting up"
// poster, through the wizard's Connect step, to a first chat message. The spec fakes the
// Frappe API (no bench needed), so it only needs the Vite dev server and Chrome. Mirrors
// playwright.layout.config.cjs: CommonJS because the pinned Playwright ESM loader stalls
// on Node 24 during test discovery, and 127.0.0.1 because that is where the dev server
// answers on a bare runner.
module.exports = defineConfig({
  testDir: "./tests/e2e",
  testMatch: "onboarding-to-chat.spec.cjs",
  timeout: 60000,
  workers: 1,
  reporter: "list",
  outputDir: "test-results/onboarding-to-chat",
  use: {
    baseURL: "http://127.0.0.1:8080",
    channel: "chrome",
    trace: "retain-on-failure",
    launchOptions: { args: ["--no-sandbox"] },
  },
  webServer: {
    command: "npm run dev -- --host 127.0.0.1",
    env: { FRAPPE_WEB_SERVER_PORT: "8000" },
    url: "http://127.0.0.1:8080",
    reuseExistingServer: false,
    timeout: 60000,
  },
});
