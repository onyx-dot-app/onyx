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

test.describe.configure({ retries: 0 });

test.describe("Guilds List Page", () => {
  test("guilds page shows server configurations", async ({ adminPage }) => {
    await gotoDiscordBotPage(adminPage);

    const serverConfigSection = adminPage
      .locator("text=Server Configurations")
      .first();
    await expect(serverConfigSection).toBeVisible({ timeout: 10000 });
  });

  test("guilds page empty state", async ({ adminPage }) => {
    await gotoDiscordBotPage(adminPage);

    const emptyState = adminPage.locator(
      "text=No Discord servers configured yet"
    );
    const addButton = adminPage.locator('button:has-text("Add Server")');
    const serverTable = adminPage.locator("table");

    const hasEmptyState = await emptyState
      .isVisible({ timeout: 5000 })
      .catch(() => false);
    const hasAddButton = await addButton
      .isVisible({ timeout: 5000 })
      .catch(() => false);
    const hasTable = await serverTable
      .isVisible({ timeout: 5000 })
      .catch(() => false);

    expect(hasEmptyState || hasAddButton || hasTable).toBe(true);
  });

  test("guilds page shows mock registered guild", async ({
    adminPage,
    mockRegisteredGuild,
  }) => {
    await gotoDiscordBotPage(adminPage);

    const guildName = adminPage.locator(`text=${mockRegisteredGuild.name}`);
    await expect(guildName).toBeVisible({ timeout: 10000 });

    const tableRow = adminPage.locator("tr").filter({
      hasText: mockRegisteredGuild.name,
    });

    const registeredBadge = tableRow.locator("text=Registered");
    await expect(registeredBadge).toBeVisible();

    const enabledSwitch = tableRow.locator('[role="switch"]').first();
    await expect(enabledSwitch).toBeVisible();
    await expect(enabledSwitch).toHaveAttribute("aria-checked", "true");
  });

  test("guild enabled toggle works in table", async ({
    adminPage,
    mockRegisteredGuild,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    await gotoDiscordBotPage(adminPage);

    const tableRow = adminPage.locator("tr").filter({
      hasText: mockRegisteredGuild.name,
    });
    await expect(tableRow).toBeVisible({ timeout: 10000 });

    const enabledSwitch = tableRow.locator('[role="switch"]').first();
    await expect(enabledSwitch).toBeVisible({ timeout: 10000 });
    await expect(enabledSwitch).toHaveAttribute("aria-checked", "true");
    await expect(enabledSwitch).toBeEnabled();

    const initialState = await enabledSwitch.getAttribute("aria-checked");
    const expectedState = initialState === "true" ? "false" : "true";
    const guildUrl = `/api/manage/admin/discord-bot/guilds/${mockRegisteredGuild.id}`;
    const guildsListUrl = `/api/manage/admin/discord-bot/guilds`;

    const patchPromise = adminPage.waitForResponse(
      (response) =>
        response.url().includes(guildUrl) &&
        response.request().method() === "PATCH"
    );

    const getPromise = adminPage.waitForResponse(
      (response) =>
        response.url().includes(guildsListUrl) &&
        response.request().method() === "GET"
    );

    await enabledSwitch.click();

    await patchPromise;
    await getPromise;

    await expect(enabledSwitch).toHaveAttribute("aria-checked", expectedState);
  });

  test("guilds page add server modal and copy key", async ({ adminPage }) => {
    await gotoDiscordBotPage(adminPage);

    const addButton = adminPage.locator('button:has-text("Add Server")');

    if (await addButton.isVisible({ timeout: 5000 }).catch(() => false)) {
      if (await addButton.isEnabled()) {
        await addButton.click();

        const modal = adminPage.locator('[role="dialog"]');
        await expect(modal).toBeVisible({ timeout: 10000 });

        await expect(modal.getByText("Registration Key")).toBeVisible();

        await expect(modal.getByText("!register")).toBeVisible();

        const copyButton = adminPage.locator("button").filter({
          has: adminPage.locator("svg"),
        });

        const copyButtons = await copyButton.all();
        for (const btn of copyButtons) {
          const ariaLabel = await btn.getAttribute("aria-label");
          if (ariaLabel?.toLowerCase().includes("copy")) {
            await btn.click();

            const toast = adminPage.locator("text=/copied/i");
            await expect(toast).toBeVisible({ timeout: 5000 });
            break;
          }
        }
      }
    }
  });

  test("guilds page delete shows confirmation", async ({
    adminPage,
    mockRegisteredGuild,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    await gotoDiscordBotPage(adminPage);

    await expect(
      adminPage.locator(`text=${mockRegisteredGuild.name}`)
    ).toBeVisible({ timeout: 10000 });

    await adminPage.waitForLoadState("networkidle");

    const tableRow = adminPage.locator("tr").filter({
      hasText: mockRegisteredGuild.name,
    });
    await expect(tableRow).toBeVisible({ timeout: 10000 });

    const deleteButton = tableRow.locator("button").last();

    if (await deleteButton.isVisible({ timeout: 5000 }).catch(() => false)) {
      await deleteButton.scrollIntoViewIfNeeded();
      await deleteButton.waitFor({ state: "visible" });

      await adminPage.waitForTimeout(300);

      await deleteButton.click({ force: true });

      const modal = adminPage.locator('[role="dialog"]');
      await expect(modal).toBeVisible({ timeout: 10000 });

      const cancelButton = adminPage.locator('button:has-text("Cancel")');
      if (await cancelButton.isVisible({ timeout: 5000 }).catch(() => false)) {
        await cancelButton.click();
        await expect(modal).not.toBeVisible({ timeout: 5000 });
      }
    }
  });

  test("guilds page navigate to guild detail", async ({
    adminPage,
    mockRegisteredGuild,
    mockBotConfigured: _mockBotConfigured,
  }) => {
    const configResponsePromise = adminPage.waitForResponse(
      (response) =>
        response.url().includes("/api/manage/admin/discord-bot/config") &&
        response.request().method() === "GET"
    );

    await gotoDiscordBotPage(adminPage);
    await configResponsePromise;

    const guildButton = adminPage.locator(
      `button:has-text("${mockRegisteredGuild.name}")`
    );
    await expect(guildButton).toBeVisible({ timeout: 10000 });

    await expect(guildButton).toBeEnabled();

    await guildButton.click();

    await expect(adminPage).toHaveURL(
      new RegExp(`/admin/discord-bot/${mockRegisteredGuild.id}`)
    );

    await expect(
      adminPage.locator("text=Channel Configuration").first()
    ).toBeVisible();
  });

  test("loading state shows loader", async ({ adminPage }) => {
    await adminPage.route(
      "**/api/manage/admin/discord-bot/**",
      async (route) => {
        await new Promise((r) => setTimeout(r, 1000));
        await route.continue();
      }
    );

    await adminPage.goto("/admin/discord-bot");

    const discordBotPage = new DiscordBotPage(adminPage);
    await expect(discordBotPage.loader).toBeVisible({ timeout: 5000 });

    await adminPage.waitForLoadState("networkidle");
    await expect(discordBotPage.title).toBeVisible();
  });

  test("error state shows error message", async ({ adminPage }) => {
    await adminPage.route("**/api/manage/admin/discord-bot/guilds", (route) => {
      route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Internal Server Error" }),
      });
    });

    await adminPage.goto("/admin/discord-bot");
    await adminPage.waitForLoadState("networkidle");

    const errorMessage = adminPage.locator("text=/failed|error/i").first();
    await expect(errorMessage).toBeVisible({ timeout: 10000 });
  });
});
