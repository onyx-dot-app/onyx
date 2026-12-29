/**
 * E2E tests for Discord guild detail page and channel configuration.
 *
 * Tests the guild detail page which includes:
 * - Guild enabled/disabled toggle
 * - Default Agent (persona) selector
 * - Channel Configuration section with:
 *   - List of channels with icons (text/forum)
 *   - Enabled toggle per channel
 *   - Require @mention toggle
 *   - Thread Only Mode toggle
 *   - Agent Override dropdown
 */

import {
  test,
  expect,
  gotoGuildDetailPage,
} from "@tests/e2e/admin/discord-bot/fixtures";

// Disable retries for Discord bot tests - attempt once at most
test.describe.configure({ retries: 0 });

test.describe("Guild Detail Page & Channel Configuration", () => {
  test("guild detail page loads", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    await expect(adminPage).toHaveURL(
      new RegExp(`/admin/discord-bot/${mockRegisteredGuild.id}`)
    );

    await expect(guildPage.serverName(mockRegisteredGuild.name)).toBeVisible();
  });

  test("guild default agent dropdown shows options", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    await guildPage.expectDefaultAgentOptions();
  });
});

test.describe("Channel Configuration", () => {
  test("channels table displays with action buttons", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    await expect(guildPage.channelTable).toBeVisible();
    for (const channel of mockRegisteredGuild.channels) {
      await expect(guildPage.channelRow(channel.channel_name)).toBeVisible();
    }

    await expect(guildPage.enableAllButton).toBeVisible();
    await expect(guildPage.disableAllButton).toBeVisible();
    await expect(guildPage.updateButton).toBeVisible();
  });

  test("channels table has correct columns", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    for (const column of [
      "Channel",
      "Enabled",
      "Require @mention",
      "Thread Only Mode",
      "Agent Override",
    ]) {
      await expect(guildPage.columnHeader(column)).toBeVisible();
    }
  });

  test("channel enabled toggle updates state", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    const enabledToggle = guildPage.channelSwitches("general").first();
    await expect(enabledToggle).toBeVisible({ timeout: 10000 });

    const initialState = await enabledToggle.getAttribute("aria-checked");

    await enabledToggle.click();

    await expect(enabledToggle).toHaveAttribute(
      "aria-checked",
      initialState === "true" ? "false" : "true"
    );
  });

  test("channel require mention toggle works", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    const requireMentionToggle = guildPage.channelSwitches("general").nth(1);

    await expect(requireMentionToggle).toBeVisible({ timeout: 10000 });

    const initialState =
      await requireMentionToggle.getAttribute("aria-checked");

    await requireMentionToggle.click();

    await expect(requireMentionToggle).toHaveAttribute(
      "aria-checked",
      initialState === "true" ? "false" : "true"
    );
  });

  test("channel thread only mode toggle works for text channels", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    const threadOnlyToggle = guildPage.channelSwitches("general").nth(2);
    await expect(threadOnlyToggle).toHaveAttribute("aria-checked", "false");
    await threadOnlyToggle.click();
    await expect(threadOnlyToggle).toHaveAttribute("aria-checked", "true");
  });

  test("forum channels do not show thread only toggle", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    // Forum channels have only Enabled and Require @mention.
    await expect(guildPage.channelSwitches("help-forum")).toHaveCount(2);
  });

  test("enable all button works", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );
    // One channel starts disabled, so this fails if the button does nothing.
    await expect(
      guildPage.channelSwitches("help-forum").first()
    ).toHaveAttribute("aria-checked", "false");

    await guildPage.enableAllButton.click();

    await guildPage.expectChannelsEnabled(
      mockRegisteredGuild.channels.map((channel) => channel.channel_name),
      true
    );
  });

  test("disable all button works", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );
    await expect(guildPage.channelSwitches("general").first()).toHaveAttribute(
      "aria-checked",
      "true"
    );

    await guildPage.disableAllButton.click();

    await guildPage.expectChannelsEnabled(
      mockRegisteredGuild.channels.map((channel) => channel.channel_name),
      false
    );
  });

  test("unsaved changes indicator appears", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    const guildPage = await gotoGuildDetailPage(
      adminPage,
      mockRegisteredGuild.id
    );

    await expect(guildPage.unsavedChangesBar).toHaveCSS("opacity", "0");

    const enabledToggle = guildPage.channelSwitches("general").first();
    await enabledToggle.click();

    await expect(guildPage.unsavedChangesBar).toHaveCSS("opacity", "1", {
      timeout: 5000,
    });
    await expect(guildPage.unsavedChangesMessage).toBeVisible({
      timeout: 5000,
    });
  });
});
