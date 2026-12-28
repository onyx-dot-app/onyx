import { defineConfig, devices } from "@playwright/test";
import * as dotenv from "dotenv";

dotenv.config({ path: ".vscode/.env" });

export default defineConfig({
  globalSetup: require.resolve("./tests/e2e/global-setup"),
  timeout: 100000, // 100 seconds timeout
  expect: {
    timeout: 15000, // 15 seconds timeout for all assertions to reduce flakiness
    toHaveScreenshot: {
      maxDiffPixelRatio: 0.01,
      // Threshold per-channel (0-1): how different a pixel can be before it counts as changed
      threshold: 0.2,
    },
  },
  retries: process.env.CI ? 2 : 0, // Retry failed tests 2 times in CI, 0 locally

  // When debugging, comment out the first `workers` line and uncomment the second one.
  // The second one runs the tests in serial, which helps when using the playwright-debugger to step through each test-step.
  // - @raunakab
  workers: process.env.CI ? 4 : undefined,

  reporter: process.env.GITHUB_STEP_SUMMARY
    ? [
        ["list"],
        ["./tests/e2e/utils/flakyReporter.ts"],
        ["./tests/e2e/utils/skipReporter.ts"],
      ]
    : [["list"]],
  // Only run Playwright tests from tests/e2e directory (ignore Jest tests in src/)
  testMatch: /.*\/tests\/e2e\/.*\.spec\.ts/,
  outputDir: "output/playwright",
  use: {
    baseURL: process.env.BASE_URL || "http://localhost:3000",
    trace: "retain-on-failure",
    // Elements in a transition move and resize under the cursor, so actions
    // and screenshots wait on them or miss them.
    reducedMotion: "reduce",
  },
  projects: [
    {
      name: "admin",
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1280, height: 720 },
        storageState: "admin_auth.json",
      },
      grepInvert: [/@exclusive/, /@lite/],
    },
    {
      name: "exclusive",
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1280, height: 720 },
        storageState: "admin_auth.json",
      },
      grep: /@exclusive/,
      workers: 1,
    },
    {
      name: "lite",
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1280, height: 720 },
        storageState: "admin_auth.json",
      },
      grep: /@lite/,
    },
    {
      name: "code-mode",
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1280, height: 720 },
        storageState: "admin_auth.json",
      },
      grep: /@code-mode/,
    },
  ],
});
