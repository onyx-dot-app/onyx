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
import { DiscordGuildPage } from "@tests/e2e/pages/DiscordGuildPage";

// Disable retries for Discord bot tests - attempt once at most
test.describe.configure({ retries: 0 });

test.describe("Guild Detail Page & Channel Configuration", () => {
  test("guild detail page loads", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    await expect(adminPage).toHaveURL(
      new RegExp(`/admin/discord-bot/${mockRegisteredGuild.id}`)
    );

    await expect(
      adminPage.locator(`text=${mockRegisteredGuild.name}`)
    ).toBeVisible();
  });

  test("guild default agent dropdown shows options", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);
    const guildPage = new DiscordGuildPage(adminPage);

    await expect(guildPage.defaultAgentHeading).toBeVisible({
      timeout: 10000,
    });

    if (
      await guildPage.defaultAgentSelect
        .isVisible({ timeout: 5000 })
        .catch(() => false)
    ) {
      await guildPage.expectDefaultAgentOptions();
    }
  });
});

test.describe("Channel Configuration", () => {
  test("channels table displays with action buttons", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const channelTable = adminPage.locator("table");
    await expect(channelTable).toBeVisible({ timeout: 10000 });

    await expect(adminPage.locator("text=general")).toBeVisible();
    await expect(adminPage.locator("text=help-forum")).toBeVisible();
    await expect(adminPage.locator("text=private-support")).toBeVisible();

    await expect(
      adminPage.locator('button:has-text("Enable All")')
    ).toBeVisible();
    await expect(
      adminPage.locator('button:has-text("Disable All")')
    ).toBeVisible();
    await expect(
      adminPage.locator('button:has-text("Update Configuration")')
    ).toBeVisible();
  });

  test("channels table has correct columns", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    await expect(adminPage.locator("th:has-text('Channel')")).toBeVisible();
    await expect(adminPage.locator("th:has-text('Enabled')")).toBeVisible();
    await expect(
      adminPage.locator("th:has-text('Require @mention')")
    ).toBeVisible();
    await expect(
      adminPage.locator("th:has-text('Thread Only Mode')")
    ).toBeVisible();
    await expect(
      adminPage.locator("th:has-text('Agent Override')")
    ).toBeVisible();
  });

  test("channel enabled toggle updates state", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const generalRow = adminPage.locator("tr").filter({
      hasText: "general",
    });

    // Find the first switch in that row (Enabled toggle)
    const enabledToggle = generalRow.locator('[role="switch"]').first();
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
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const generalRow = adminPage.locator("tr").filter({
      hasText: "general",
    });

    const switches = generalRow.locator('[role="switch"]');
    const requireMentionToggle = switches.nth(1);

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
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const generalRow = adminPage.locator("tr").filter({
      hasText: "general",
    });

    // Find switches - third one should be "thread only mode"
    const switches = generalRow.locator('[role="switch"]');
    const threadOnlyToggle = switches.nth(2);

    await expect(threadOnlyToggle).toBeVisible({ timeout: 10000 });

    await threadOnlyToggle.click();

    const newState = await threadOnlyToggle.getAttribute("aria-checked");
    expect(newState).toBe("true");
  });

  test("forum channels do not show thread only toggle", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const forumRow = adminPage.locator("tr").filter({
      hasText: "help-forum",
    });

    // Forum channels should only have 2 switches (Enabled, Require @mention)
    // Thread Only Mode is not applicable to forums
    const switches = forumRow.locator('[role="switch"]');
    const count = await switches.count();

    expect(count).toBe(2);
  });

  test("enable all button works", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const enableAllButton = adminPage.locator('button:has-text("Enable All")');
    await expect(enableAllButton).toBeVisible({ timeout: 10000 });
    await enableAllButton.click();

    const rows = adminPage.locator("tbody tr");
    const rowCount = await rows.count();

    for (let i = 0; i < rowCount; i++) {
      const toggle = rows.nth(i).locator('[role="switch"]').first();
      if (await toggle.isVisible()) {
        await expect(toggle).toHaveAttribute("aria-checked", "true");
      }
    }
  });

  test("disable all button works", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const disableAllButton = adminPage.locator(
      'button:has-text("Disable All")'
    );
    await expect(disableAllButton).toBeVisible({ timeout: 10000 });
    await disableAllButton.click();

    const rows = adminPage.locator("tbody tr");
    const rowCount = await rows.count();

    for (let i = 0; i < rowCount; i++) {
      const toggle = rows.nth(i).locator('[role="switch"]').first();
      if (await toggle.isVisible()) {
        await expect(toggle).toHaveAttribute("aria-checked", "false");
      }
    }
  });

  test("unsaved changes indicator appears", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoGuildDetailPage(adminPage, mockRegisteredGuild.id);

    const unsavedMessage = adminPage.locator("text=You have unsaved changes");
    const messageContainer = adminPage
      .locator("div.sticky")
      .filter({ has: unsavedMessage })
      .first();

    await expect(messageContainer).toHaveCSS("opacity", "0");

    const generalRow = adminPage.locator("tr").filter({
      hasText: "general",
    });
    const enabledToggle = generalRow.locator('[role="switch"]').first();
    await enabledToggle.click();

    await expect(messageContainer).toHaveCSS("opacity", "1", { timeout: 5000 });
    await expect(unsavedMessage).toBeVisible({ timeout: 5000 });
  });
});
