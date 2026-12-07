import { test } from "@playwright/test";
import { PlaygroundLoginPage } from "@tests/e2e/pages/PlaygroundLoginPage";

// Needs a playground deployment (IS_PLAYGROUND, MULTI_TENANT, magic link on).
test.describe("Playground onboarding @playground", () => {
  test.skip(
    process.env.PLAYGROUND_E2E !== "1",
    "Set PLAYGROUND_E2E=1 against a playground deployment."
  );

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
  });

  test("the sign-in card sends a sign-in link", async ({ page }) => {
    const login = new PlaygroundLoginPage(page);

    await login.goto();
    await login.expectCard();
    await login.requestLink(`e2e-${Date.now()}@playground-e2e.com`);
    await login.expectLinkSent();
  });
});
