/**
 * E2E tests for Discord guilds list page.
 *
 * Tests the server configurations table which shows:
 * - List of registered and pending Discord servers
 * - Status badges (Registered/Pending)
 * - Enabled/Disabled status
 * - Add Server and Delete actions
 */

import {
  test,
  expect,
  gotoDiscordBotPage,
} from "@tests/e2e/admin/discord-bot/fixtures";
import { DiscordBotPage } from "@tests/e2e/pages/DiscordBotPage";
import { DiscordGuildPage } from "@tests/e2e/pages/DiscordGuildPage";

// Disable retries for Discord bot tests - attempt once at most
test.describe.configure({ retries: 0 });

test.describe("Guilds List Page", () => {
  test("guilds page shows server configurations", async ({ adminPage }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    await expect(botPage.serverConfigurationsHeading).toBeVisible();
  });

  test("guilds page empty state", async ({
    adminPage,
    mockNoGuilds: _mockNoGuilds,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    await expect(botPage.emptyState).toBeVisible();
    await expect(botPage.serverTable).toHaveCount(0);
  });

  test("guilds page shows mock registered guild", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    await expect(botPage.serverRow(mockRegisteredGuild.name)).toContainText(
      "Registered"
    );

    const enabledSwitch = botPage.serverEnabledSwitch(mockRegisteredGuild.name);
    await expect(enabledSwitch).toBeVisible();
    await expect(enabledSwitch).toHaveAttribute("aria-checked", "true");
  });

  test("guild enabled toggle works in table", async ({
    adminPage,
    mockRegisteredGuild,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    const enabledSwitch = botPage.serverEnabledSwitch(mockRegisteredGuild.name);
    await expect(enabledSwitch).toBeVisible({ timeout: 10000 });
    await expect(enabledSwitch).toHaveAttribute("aria-checked", "true");
    await expect(enabledSwitch).toBeEnabled();

    const initialState = await enabledSwitch.getAttribute("aria-checked");
    const expectedState = initialState === "true" ? "false" : "true";
    const guildUrl = `/api/manage/admin/discord-bot/guilds/${mockRegisteredGuild.id}`;
    const guildsListUrl = `/api/manage/admin/discord-bot/guilds`;

    // Set up response waiters before clicking
    const patchPromise = adminPage.waitForResponse(
      (response) =>
        response.url().endsWith(guildUrl) &&
        response.request().method() === "PATCH"
    );

    const getPromise = adminPage.waitForResponse(
      (response) =>
        response.url().endsWith(guildsListUrl) &&
        response.request().method() === "GET"
    );

    await enabledSwitch.click();

    await patchPromise;
    await getPromise;

    await expect(enabledSwitch).toHaveAttribute("aria-checked", expectedState);
  });

  test("guilds page add server modal and copy key", async ({
    adminPage,
    mockNoGuilds,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    await adminPage
      .context()
      .grantPermissions(["clipboard-read", "clipboard-write"]);
    const botPage = await gotoDiscordBotPage(adminPage);

    await botPage.addServerButton.click();

    const command = `!register ${mockNoGuilds.registrationKey}`;
    await expect(botPage.registrationKeyDialog).toContainText(command);
    await botPage.copyRegistrationCommand(command);

    await botPage.closeRegistrationKey();
    await expect(botPage.serverRow(mockNoGuilds.pendingName)).toContainText(
      "Pending"
    );
  });

  test("guilds page deletes a server only after confirmation", async ({
    adminPage,
    mockRegisteredGuild,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);

    await botPage.startDeletingServer(mockRegisteredGuild.name);
    await botPage.answerDelete(botPage.deleteServerDialog, "Cancel");
    await expect(botPage.serverRow(mockRegisteredGuild.name)).toBeVisible();

    await botPage.startDeletingServer(mockRegisteredGuild.name);
    await botPage.answerDelete(botPage.deleteServerDialog, "Delete");
    await expect(botPage.emptyState).toBeVisible();
  });

  test("guilds page navigate to guild detail", async ({
    adminPage,
    mockRegisteredGuild,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    // Wait for bot config API to complete to ensure Card is enabled
    // The Card is disabled when bot is not configured
    // Set up the wait BEFORE navigation so we can catch the response
    const configResponsePromise = adminPage.waitForResponse(
      (response) =>
        response.url().includes("/api/manage/admin/discord-bot/config") &&
        response.request().method() === "GET"
    );

    const botPage = await gotoDiscordBotPage(adminPage);
    await configResponsePromise;

    const guildButton = botPage.serverLink(mockRegisteredGuild.name);
    await expect(guildButton).toBeVisible({ timeout: 10000 });

    // Ensure button is enabled (it's disabled if bot not configured or guild not registered)
    // mockBotConfigured ensures bot is configured, mockRegisteredGuild ensures guild is registered
    await expect(guildButton).toBeEnabled();

    await guildButton.click();

    await expect(adminPage).toHaveURL(
      new RegExp(`/admin/discord-bot/${mockRegisteredGuild.id}`)
    );

    await expect(
      new DiscordGuildPage(adminPage).channelConfigurationHeading
    ).toBeVisible();
  });

  test("loading state shows loader", async ({ adminPage }) => {
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    await adminPage.route(
      "**/api/manage/admin/discord-bot/**",
      async (route) => {
        await held;
        await route.continue();
      }
    );

    await adminPage.goto("/admin/discord-bot");

    const botPage = new DiscordBotPage(adminPage);
    await expect(botPage.loader).toBeVisible();

    release();
    await expect(botPage.title).toBeVisible();
    await expect(botPage.loader).toBeHidden();
  });

  test("error state shows error message", async ({ adminPage }) => {
    await adminPage.route("**/api/manage/admin/discord-bot/guilds", (route) =>
      route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Internal Server Error" }),
      })
    );

    await adminPage.goto("/admin/discord-bot");

    await new DiscordBotPage(adminPage).expectLoadError(
      "Internal Server Error"
    );
  });
});
