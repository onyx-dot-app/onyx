import { test, expect } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

test.describe("Default App Mode", () => {
  test("loads persisted Search mode after refresh", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");

    // Arrange
    const apiClient = new OnyxApiClient(page.request);
    const ccPairId = await apiClient.createFileConnector(
      "Default App Mode Test Connector"
    );
    await apiClient.setDefaultAppMode("SEARCH");

    try {
      // Act
      await page.goto("/app");
      await page.waitForLoadState("networkidle");

      // Assert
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

      const placeholder = page
        .getByTestId("app-composer-row")
        .getByRole("status");
      await expect
        .poll(async () => (await placeholder.boundingBox())?.height)
        .toBe(44);
      const placeholderTop = (await placeholder.boundingBox())?.y ?? Number.NaN;
      release();

      const input = page.locator("#onyx-chat-input");
      await expect(input).toBeVisible({ timeout: 15000 });
      await expect
        .poll(async () =>
          Math.abs(
            ((await input.boundingBox())?.y ?? Number.NaN) - placeholderTop
          )
        )
        .toBeLessThanOrEqual(2);
    } finally {
      await apiClient.setDefaultAppMode("CHAT");
      await apiClient.deleteCCPair(ccPairId);
    }
  });
});
