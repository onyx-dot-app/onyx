import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { AppComposerPage } from "@tests/e2e/pages/AppComposerPage";

// @exclusive: sets the default app mode of the admin user that the other
// specs share.
test.describe("Default App Mode @exclusive", () => {
  test("loads persisted Search mode after refresh", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");

    const apiClient = new OnyxApiClient(page.request);
    const ccPairId = await apiClient.createFileConnector(
      "Default App Mode Test Connector"
    );
    await apiClient.setDefaultAppMode("SEARCH");

    try {
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      const appModeButton = page.getByLabel("Change app mode");
      await appModeButton.waitFor({ state: "visible", timeout: 10000 });
      await expect(appModeButton).toHaveText(/Search/);
    } finally {
      await apiClient.setDefaultAppMode("CHAT");
      await apiClient.deleteCCPair(ccPairId);
    }
  });

  test("the search input replaces its placeholder in place", async ({
    page,
  }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");

    const apiClient = new OnyxApiClient(page.request);
    const ccPairId = await apiClient.createFileConnector(
      "Default App Mode Placeholder Connector"
    );
    await apiClient.setDefaultAppMode("SEARCH");

    try {
      // Hold the chat sessions so the welcome screen waits on its
      // onboarding decision after the user, and so the mode, has loaded
      let release = () => {};
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      await page.route("**/api/chat/get-user-chat-sessions*", async (route) => {
        await held;
        await route.continue();
      });
      await page.goto("/app");

      const composer = new AppComposerPage(page);
      await expect
        .poll(async () => (await composer.loaderBox()).height)
        .toBe(44);
      const placeholderTop = (await composer.loaderBox()).top;
      release();

      await expect(composer.input).toBeVisible({ timeout: 15000 });
      expect(
        Math.abs((await composer.settledInputTop()) - placeholderTop)
      ).toBeLessThanOrEqual(2);
    } finally {
      await apiClient.setDefaultAppMode("CHAT");
      await apiClient.deleteCCPair(ccPairId);
    }
  });
});
