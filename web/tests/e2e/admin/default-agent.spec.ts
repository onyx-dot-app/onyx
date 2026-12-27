import { test, expect } from "@tests/e2e/fixtures/base";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { loginAs } from "@tests/e2e/utils/auth";
import { verifyDefaultAgentIsChosen } from "@tests/e2e/utils/chatActions";
import { TOOL_NAMES } from "@tests/e2e/utils/tools";
import { runCleanup } from "@tests/e2e/utils/cleanup";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { ChatPreferencesPage } from "@tests/e2e/pages/ChatPreferencesPage";
import { ToolsPopover } from "@tests/e2e/pages/ToolsPopover";

const TOOLS = Object.values(TOOL_NAMES);
const TOOL_CODE_IDS = ["SearchTool", "WebSearchTool", "ImageGenerationTool"];

// @exclusive: every test changes the default agent, the active web search
// provider and the default image model, which all users share.
test.describe("Chat Preferences Admin Page @exclusive", () => {
  let ccPairId: number | null = null;
  let webSearchProviderId: number | null = null;
  let imageGenProviderId: number | null = null;
  let originalPrompt: string | null | undefined;

  test.beforeEach(async ({ page }) => {
    ccPairId = null;
    webSearchProviderId = null;
    imageGenProviderId = null;
    originalPrompt = undefined;

    await page.context().clearCookies();
    await loginAs(page, "admin");

    const apiClient = new OnyxApiClient(page.request);
    originalPrompt = (await apiClient.getDefaultAssistantConfig())
      .system_prompt;

    // Each tool is available only when its source or provider exists.
    ccPairId = await apiClient.createFileConnector(
      `Chat Preferences Connector ${Date.now()}`
    );
    webSearchProviderId = await apiClient.createWebSearchProvider(
      "exa",
      `Chat Preferences Web Search ${Date.now()}`
    );
    imageGenProviderId = await apiClient.createImageGenerationModel(
      `chat-preferences-image-gen-${Date.now()}`
    );

    await apiClient.updateDefaultAssistant({ system_prompt: null });
    await apiClient.addBuiltInToolsToDefaultAssistant(TOOL_CODE_IDS);
  });

  test.afterEach(async ({ page }) => {
    const apiClient = new OnyxApiClient(page.request);
    await runCleanup([
      async () => {
        if (originalPrompt === undefined) return;
        await apiClient.updateDefaultAssistant({
          system_prompt: originalPrompt,
        });
      },
      // Before the deletes: a tool without its provider cannot be turned on.
      () => apiClient.addBuiltInToolsToDefaultAssistant(TOOL_CODE_IDS),
      async () => {
        if (ccPairId !== null) await apiClient.deleteCCPair(ccPairId);
      },
      async () => {
        if (webSearchProviderId !== null) {
          await apiClient.deleteWebSearchProvider(webSearchProviderId);
        }
      },
      async () => {
        if (imageGenProviderId !== null) {
          await apiClient.deleteImageGenerationModel(imageGenProviderId);
        }
      },
    ]);
  });

  for (const toolName of TOOLS) {
    test(`saves the ${toolName} switch and no other`, async ({ page }) => {
      const preferences = new ChatPreferencesPage(page);
      const otherTools = TOOLS.filter((name) => name !== toolName);

      await preferences.goto();
      await preferences.setTool(toolName, false);

      await page.reload();
      // A switch reads off until the saved tools load, so wait for the others.
      for (const other of otherTools) {
        await preferences.expectToolEnabled(other, true);
      }
      await preferences.setTool(toolName, true);

      await page.reload();
      for (const name of TOOLS) {
        await preferences.expectToolEnabled(name, true);
      }
    });
  }

  test("chat offers only the tools that are on", async ({ page }) => {
    const preferences = new ChatPreferencesPage(page);
    const tools = new ToolsPopover(page);

    await page.goto("/app");
    await tools.open();
    for (const name of TOOLS) {
      await expect(tools.toolRow(name)).toBeVisible();
    }

    await preferences.goto();
    for (const name of TOOLS) {
      await preferences.setTool(name, false);
    }

    await page.goto("/app");
    await verifyDefaultAgentIsChosen(page);
    await tools.open();
    for (const name of TOOLS) {
      await expect(tools.toolRow(name)).toBeHidden();
    }
  });

  const PROMPTS = [
    { title: "a custom", prompt: "This is a test system prompt." },
    { title: "a very long", prompt: "This is a test. ".repeat(300) },
    // An empty prompt is a real choice, not a request for the built-in one.
    { title: "an empty", prompt: "" },
  ];

  for (const { title, prompt } of PROMPTS) {
    test(`saves ${title} system prompt`, async ({ page }) => {
      const preferences = new ChatPreferencesPage(page);

      await preferences.goto();
      // The dialog copies the saved prompt when it opens, so load it first.
      await preferences.expectToolEnabled(TOOL_NAMES.webSearch, true);
      await preferences.openModifyPrompt();
      await preferences.fillSystemPrompt(prompt);
      await preferences.saveSystemPrompt();

      await page.reload();
      await preferences.expectToolEnabled(TOOL_NAMES.webSearch, true);
      await preferences.openModifyPrompt();
      await preferences.expectSystemPromptValue(prompt);

      const saved = await new OnyxApiClient(
        page.request
      ).getDefaultAssistantConfig();
      expect(saved.system_prompt).toBe(prompt);
    });
  }

  test("rejects a tool id that does not exist", async ({ page }) => {
    const apiClient = new OnyxApiClient(page.request);
    const before = await apiClient.getDefaultAssistantConfig();

    const response = await page.request.patch("/api/admin/default-assistant", {
      data: { tool_ids: [-1] },
    });

    expect(response.status()).toBe(400);
    const after = await apiClient.getDefaultAssistantConfig();
    expect(after.tool_ids.sort()).toEqual(before.tool_ids.sort());
  });
});

test.describe("Chat Preferences signed-out access", () => {
  test("sends a signed-out visitor to the login page", async ({ page }) => {
    await page.context().clearCookies();
    await page.goto(ADMIN_ROUTES.CHAT_PREFERENCES.path);
    await expect(page).toHaveURL(/\/auth\/login/);
  });
});
