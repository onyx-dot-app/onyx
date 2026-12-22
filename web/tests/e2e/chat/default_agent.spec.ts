import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAsWorkerUser } from "@tests/e2e/utils/auth";
import {
  verifyAgentIsChosen,
  verifyDefaultAgentIsChosen,
} from "@tests/e2e/utils/chatActions";
import { TOOL_NAMES } from "@tests/e2e/utils/tools";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { ToolsPopover } from "@tests/e2e/pages/ToolsPopover";

test.describe("Default agent", () => {
  const agentName = `Greeting Test Agent ${Date.now()}`;
  let agentId: number | null = null;

  test.beforeAll(async ({ browser }) => {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    agentId = await new OnyxApiClient(context.request).createAgent(agentName);
    await context.close();
  });

  test.afterAll(async ({ browser }) => {
    if (agentId === null) return;
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    await new OnyxApiClient(context.request).deleteAgent(agentId);
    await context.close();
  });

  test.beforeEach(async ({ page }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
  });

  test("shows a greeting, and a custom agent shows its name instead", async ({
    page,
  }) => {
    const greeting = page.getByTestId("onyx-logo");
    const agentTitle = page.getByTestId("agent-name-display");

    await page.goto("/app");
    await verifyDefaultAgentIsChosen(page);
    await expect(agentTitle).toBeHidden();

    await page.goto(`/app?agentId=${agentId}`);
    await verifyAgentIsChosen(page, agentName);
    await expect(greeting).toBeHidden();
  });
});

// @exclusive: the active web search provider and the default image model are
// global. A parallel file that deletes one of them removes the tool.
test.describe("Default agent tools @exclusive", () => {
  let webSearchProviderId: number | null = null;
  let imageGenProviderId: number | null = null;

  test.beforeAll(async ({ browser }) => {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const apiClient = new OnyxApiClient(context.request);
    webSearchProviderId = await apiClient.createWebSearchProvider(
      "exa",
      `Default Agent Web Search ${Date.now()}`
    );
    imageGenProviderId = await apiClient.createImageGenerationModel(
      `default-agent-image-gen-${Date.now()}`
    );
    await apiClient.addBuiltInToolsToDefaultAssistant([
      "WebSearchTool",
      "ImageGenerationTool",
    ]);
    await context.close();
  });

  test.afterAll(async ({ browser }) => {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const apiClient = new OnyxApiClient(context.request);
    if (webSearchProviderId !== null) {
      await apiClient.deleteWebSearchProvider(webSearchProviderId);
    }
    if (imageGenProviderId !== null) {
      await apiClient.deleteImageGenerationModel(imageGenProviderId);
    }
    await context.close();
  });

  test("a user sees web search and image generation in the tools menu", async ({
    page,
  }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
    await page.goto("/app");

    const tools = new ToolsPopover(page);
    await tools.open();
    await expect(tools.toolRow(TOOL_NAMES.webSearch)).toBeVisible();
    await expect(tools.toolRow(TOOL_NAMES.imageGeneration)).toBeVisible();
  });
});
