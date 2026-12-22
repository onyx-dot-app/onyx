/**
 * E2E tests for Discord bot admin workflow flows.
 *
 * These tests verify complete user journeys that span multiple pages/components.
 * Individual component tests are in their respective spec files.
 */

import {
  test,
  expect,
  gotoDiscordBotPage,
} from "@tests/e2e/admin/discord-bot/fixtures";
import { DiscordGuildPage } from "@tests/e2e/pages/DiscordGuildPage";

// Disable retries for Discord bot tests - attempt once at most
test.describe.configure({ retries: 0 });

test.describe("Admin Workflow E2E Flows", () => {
  test("complete setup and configuration flow", async ({
    adminPage,
    mockRegisteredGuild,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    const botPage = await gotoDiscordBotPage(adminPage);
    await expect(botPage.title).toBeVisible();

    await botPage.serverLink(mockRegisteredGuild.name).click();
    await expect(adminPage).toHaveURL(
      new RegExp(`/admin/discord-bot/${mockRegisteredGuild.id}$`)
    );

    const guildPage = new DiscordGuildPage(adminPage);
    const enabledSwitch = guildPage.channelSwitches("general").first();
    await expect(enabledSwitch).toHaveAttribute("aria-checked", "true");
    await expect(guildPage.updateButton).toBeDisabled();

    await enabledSwitch.click();
    await expect(enabledSwitch).toHaveAttribute("aria-checked", "false");

    const generalChannel = mockRegisteredGuild.channels.find(
      (channel) => channel.channel_name === "general"
    );
    expect(generalChannel).toBeDefined();
    const updateRequest = adminPage.waitForRequest(
      (request) =>
        request
          .url()
          .endsWith(
            `/api/manage/admin/discord-bot/guilds/${mockRegisteredGuild.id}/channels/${generalChannel?.id}`
          ) && request.method() === "PATCH"
    );
    await guildPage.updateButton.click();
    expect((await updateRequest).postDataJSON()).toMatchObject({
      enabled: false,
    });
    await guildPage.expectSaved(1);
    await expect(guildPage.updateButton).toBeDisabled();

    await guildPage.cancelButton.click();
    await expect(adminPage).toHaveURL(/\/admin\/discord-bot$/);
  });
});
