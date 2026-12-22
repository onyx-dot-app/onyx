/**
 * Playwright fixtures for Discord bot admin UI tests.
 *
 * These fixtures provide:
 * - Authenticated admin page
 * - Mock data for guilds and channels (since real Discord integration isn't available in tests)
 */

import { test as base, expect, Page } from "@tests/e2e/fixtures/base";
import { loginAs } from "@tests/e2e/utils/auth";
import { DiscordBotPage } from "@tests/e2e/pages/DiscordBotPage";
import { DiscordGuildPage } from "@tests/e2e/pages/DiscordGuildPage";

/**
 * Mock data types matching backend response schemas
 */
interface MockGuild {
  id: number;
  guild_id: string | null;
  guild_name: string | null;
  registration_key: string;
  registered_at: string | null;
  enabled: boolean;
  default_persona_id: number | null;
}

interface MockChannel {
  id: number;
  channel_id: string;
  channel_name: string;
  channel_type: "text" | "forum";
  is_private: boolean;
  enabled: boolean;
  require_bot_invocation: boolean;
  thread_only_mode: boolean;
  persona_override_id: number | null;
}

/**
 * Constants for mock data
 */
const MOCK_GUILD_ID = 999;

/**
 * Helper to authenticate and clear cookies
 */
async function authenticateAdmin(page: Page): Promise<void> {
  await page.context().clearCookies();
  await loginAs(page, "admin");
}

/**
 * Helper to create JSON response
 */
function jsonResponse(data: unknown, status = 200) {
  return {
    status,
    contentType: "application/json",
    body: JSON.stringify(data),
  };
}

/**
 * Creates mock channel data for a registered guild
 */
function createMockChannels(): MockChannel[] {
  return [
    {
      id: 1,
      channel_id: "1234567890123456789",
      channel_name: "general",
      channel_type: "text",
      is_private: false,
      enabled: true,
      require_bot_invocation: false,
      thread_only_mode: false,
      persona_override_id: null,
    },
    {
      id: 2,
      channel_id: "1234567890123456790",
      channel_name: "help-forum",
      channel_type: "forum",
      is_private: false,
      enabled: false,
      require_bot_invocation: true,
      thread_only_mode: false,
      persona_override_id: null,
    },
    {
      id: 3,
      channel_id: "1234567890123456791",
      channel_name: "private-support",
      channel_type: "text",
      is_private: true,
      enabled: true,
      require_bot_invocation: true,
      thread_only_mode: true,
      persona_override_id: null,
    },
  ];
}

/**
 * Creates a mock registered guild
 */
function createMockRegisteredGuild(id: number): MockGuild {
  return {
    id,
    guild_id: "987654321098765432",
    guild_name: "Test Discord Server",
    registration_key: "test-key-12345",
    registered_at: new Date().toISOString(),
    enabled: true,
    default_persona_id: null,
  };
}

/**
 * Creates a mock pending guild (not yet registered)
 */
function createMockPendingGuild(id: number): MockGuild {
  return {
    id,
    guild_id: null,
    guild_name: null,
    registration_key: "pending-key-67890",
    registered_at: null,
    enabled: false,
    default_persona_id: null,
  };
}

/** Mocks the bot token config. Save and delete change the state it returns. */
async function mockBotConfig(page: Page, configured: boolean): Promise<void> {
  let isConfigured = configured;
  await page.route("**/api/manage/admin/discord-bot/config", async (route) => {
    const method = route.request().method();
    if (method === "DELETE") {
      isConfigured = false;
      await route.fulfill({ status: 204, body: "" });
      return;
    }
    if (method === "POST") isConfigured = true;
    await route.fulfill(
      jsonResponse({
        configured: isConfigured,
        created_at: isConfigured ? new Date().toISOString() : null,
      })
    );
  });
}

export const test = base.extend<{
  adminPage: Page;
  mockRegisteredGuild: {
    id: number;
    name: string;
    guild: MockGuild;
    channels: MockChannel[];
  };
  mockNoGuilds: { registrationKey: string; pendingName: string };
  mockBotConfigured: boolean;
  mockBotNotConfigured: boolean;
}>({
  // Admin page fixture - ensures proper authentication before each test
  adminPage: async ({ page }, use) => {
    await authenticateAdmin(page);
    await use(page);
  },

  // Mock registered guild fixture - provides a fully mocked registered guild with channels
  // This intercepts API calls to simulate a registered guild without needing Discord
  mockRegisteredGuild: async ({ page }, use) => {
    await authenticateAdmin(page);

    // Use a mutable object so we can update it when PATCH requests come in
    let mockGuild = createMockRegisteredGuild(MOCK_GUILD_ID);
    let deleted = false;
    const mockChannels = createMockChannels();

    await page.route(
      "**/api/manage/admin/discord-bot/guilds",
      async (route) => {
        const method = route.request().method();
        if (method === "GET") {
          await route.fulfill(jsonResponse(deleted ? [] : [mockGuild]));
        } else if (method === "POST") {
          const newGuild = createMockPendingGuild(MOCK_GUILD_ID + 1);
          await route.fulfill(jsonResponse(newGuild));
        } else {
          await route.continue();
        }
      }
    );

    await page.route(
      `**/api/manage/admin/discord-bot/guilds/${MOCK_GUILD_ID}`,
      async (route) => {
        const method = route.request().method();
        if (method === "GET") {
          await route.fulfill(jsonResponse(mockGuild));
        } else if (method === "PATCH") {
          const body = (await route.request().postDataJSON()) || {};
          mockGuild = { ...mockGuild, ...body };
          await route.fulfill(jsonResponse(mockGuild));
        } else if (method === "DELETE") {
          deleted = true;
          await route.fulfill({ status: 204, body: "" });
        } else {
          await route.continue();
        }
      }
    );

    await page.route(
      `**/api/manage/admin/discord-bot/guilds/${MOCK_GUILD_ID}/channels`,
      async (route) => {
        await route.fulfill(jsonResponse(mockChannels));
      }
    );

    await page.route(
      `**/api/manage/admin/discord-bot/guilds/${MOCK_GUILD_ID}/channels/*`,
      async (route) => {
        if (route.request().method() === "PATCH") {
          const body = (await route.request().postDataJSON()) || {};
          const urlMatch = route
            .request()
            .url()
            .match(/\/channels\/(\d+)/);
          const channelIdStr = urlMatch?.[1];
          const channelId = channelIdStr ? parseInt(channelIdStr, 10) : null;
          const channel = channelId
            ? mockChannels.find((c) => c.id === channelId)
            : null;

          if (channel) {
            const updatedChannel = { ...channel, ...body };
            await route.fulfill(jsonResponse(updatedChannel));
          } else {
            await route.fulfill(
              jsonResponse({ error: "Channel not found" }, 404)
            );
          }
        } else {
          await route.continue();
        }
      }
    );

    await use({
      id: MOCK_GUILD_ID,
      name: mockGuild.guild_name!,
      guild: mockGuild,
      channels: mockChannels,
    });
  },

  // An empty server list. Add Server adds one pending guild to it.
  mockNoGuilds: async ({ page }, use) => {
    const guilds: MockGuild[] = [];
    const pendingGuild = createMockPendingGuild(MOCK_GUILD_ID + 1);
    await page.route(
      "**/api/manage/admin/discord-bot/guilds",
      async (route) => {
        const method = route.request().method();
        if (method === "GET") {
          await route.fulfill(jsonResponse(guilds));
        } else if (method === "POST") {
          guilds.push(pendingGuild);
          await route.fulfill(jsonResponse(pendingGuild));
        } else {
          await route.continue();
        }
      }
    );
    await use({
      registrationKey: pendingGuild.registration_key,
      pendingName: `Server #${pendingGuild.id}`,
    });
  },

  mockBotConfigured: async ({ page }, use) => {
    await mockBotConfig(page, true);
    await use(true);
  },

  mockBotNotConfigured: async ({ page }, use) => {
    await mockBotConfig(page, false);
    await use(true);
  },
});

export { expect };

/**
 * Navigation helpers for Discord bot pages.
 * These wait for specific UI elements that indicate the page has loaded.
 */
export async function gotoDiscordBotPage(
  adminPage: Page
): Promise<DiscordBotPage> {
  const botPage = new DiscordBotPage(adminPage);
  await botPage.goto();
  return botPage;
}

export async function gotoGuildDetailPage(
  adminPage: Page,
  guildId: number
): Promise<DiscordGuildPage> {
  await adminPage.goto(`/admin/discord-bot/${guildId}`);
  const guildPage = new DiscordGuildPage(adminPage);
  await expect(guildPage.channelConfigurationHeading).toBeVisible();
  return guildPage;
}
