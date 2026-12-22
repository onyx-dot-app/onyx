/**
 * E2E tests for Discord bot configuration page.
 *
 * Tests the bot token configuration card which allows admins to:
 * - Enter and save a Discord bot token
 * - View configuration status (Configured/Not Configured badge)
 * - Delete the bot token configuration
 */

import {
  test,
  expect,
  gotoDiscordBotPage,
} from "@tests/e2e/admin/discord-bot/fixtures";

// Disable retries for Discord bot tests - attempt once at most
test.describe.configure({ retries: 0 });

test.describe("Bot Configuration Page", () => {
  test("bot config page loads", async ({ adminPage }) => {
    await gotoDiscordBotPage(adminPage);

    // Page should load without errors
    await expect(adminPage).toHaveURL(/\/admin\/discord-bot/);
    await expect(
      adminPage
        .locator('[aria-label="admin-page-title"]')
        .getByText("Discord Bot")
    ).toBeVisible();
  });

  test("bot config shows token input when not configured", async ({
    adminPage,
    mockBotNotConfigured: _mockBotNotConfigured,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    await expect(botPage.notConfiguredBadge).toBeVisible();
    await expect(botPage.tokenInput).toBeVisible();
    await expect(botPage.saveTokenButton).toBeVisible();
    await expect(botPage.deleteTokenButton).toHaveCount(0);
    await expect(botPage.addServerButton).toBeDisabled();
  });

  test("bot config saves a token only when one is entered", async ({
    adminPage,
    mockBotNotConfigured: _mockBotNotConfigured,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);
    await expect(botPage.saveTokenButton).toBeDisabled();

    await botPage.tokenInput.fill("test_bot_token_12345");
    await expect(botPage.saveTokenButton).toBeEnabled();

    await botPage.tokenInput.clear();
    await expect(botPage.saveTokenButton).toBeDisabled();

    await botPage.tokenInput.fill("test_bot_token_12345");
    const saveRequest = adminPage.waitForRequest(
      (request) =>
        request.url().endsWith("/api/manage/admin/discord-bot/config") &&
        request.method() === "POST"
    );
    await botPage.saveTokenButton.click();
    expect((await saveRequest).postDataJSON()).toEqual({
      bot_token: "test_bot_token_12345",
    });
    await expect(botPage.configuredBadge).toBeVisible();
  });

  test("bot config shows configured state", async ({
    adminPage,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    await expect(botPage.configuredBadge).toBeVisible();
    await expect(botPage.deleteTokenButton).toBeVisible();
    await expect(botPage.tokenInput).toHaveCount(0);
  });

  test("bot config deletes the token only after confirmation", async ({
    adminPage,
    mockNoGuilds: _mockNoGuilds,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    await botPage.deleteTokenButton.click();
    await botPage.answerDelete(botPage.deleteTokenDialog, "Cancel");
    await expect(botPage.configuredBadge).toBeVisible();

    await botPage.deleteTokenButton.click();
    await botPage.answerDelete(botPage.deleteTokenDialog, "Delete");
    await expect(botPage.notConfiguredBadge).toBeVisible();
  });
});
