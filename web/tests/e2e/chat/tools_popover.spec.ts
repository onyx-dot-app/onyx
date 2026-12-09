import { ToolsPopover } from "@tests/e2e/pages/ToolsPopover";
import { test, expect, type Page } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import {
  TOOL_IDS,
  TOOL_NAMES,
  toolOption,
  openActionManagement,
  toggleToolDisabled,
} from "@tests/e2e/utils/tools";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { sendMessage } from "@tests/e2e/utils/chatActions";

test.describe("ToolsPopover Tool Toggles", () => {
  test.describe.configure({ mode: "serial" });

  let ccPairId: number | null = null;
  let webSearchProviderId: number | null = null;
  let imageGenProviderId: number | null = null;

  test.beforeAll(async ({ browser }) => {
    const ctx = await browser.newContext({ storageState: "admin_auth.json" });
    const page = await ctx.newPage();
    await page.goto("http://localhost:3000/app");
    await page.waitForLoadState("networkidle");

    const apiClient = new OnyxApiClient(page.request);

    // Create a file connector so internal search tool is available
    ccPairId = await apiClient.createFileConnector(
      `actions-popover-test-${Date.now()}`
    );

    try {
      webSearchProviderId = await apiClient.createWebSearchProvider(
        "exa",
        `actions-popover-web-search-${Date.now()}`
      );
    } catch (error) {
      console.warn(`Failed to create web search provider: ${error}`);
    }

    try {
      imageGenProviderId = await apiClient.createImageGenerationModel(
        `actions-popover-image-gen-${Date.now()}`
      );
    } catch (error) {
      console.warn(`Failed to create image gen model: ${error}`);
    }

    // Ensure all tools are enabled on the default agent
    const toolsResp = await page.request.get("/api/tool");
    const allTools = await toolsResp.json();
    const toolIdsByCodeId: Record<string, number> = {};
    allTools.forEach((t: any) => {
      if (t.in_code_tool_id) toolIdsByCodeId[t.in_code_tool_id] = t.id;
    });

    const desiredToolIds = [
      toolIdsByCodeId["SearchTool"],
      toolIdsByCodeId["WebSearchTool"],
      toolIdsByCodeId["ImageGenerationTool"],
    ].filter((id) => id !== undefined);

    await apiClient.addToolsToDefaultAssistant(desiredToolIds);

    await ctx.close();
  });

  test.afterAll(async ({ browser }) => {
    const ctx = await browser.newContext({ storageState: "admin_auth.json" });
    const page = await ctx.newPage();
    await page.goto("http://localhost:3000/app");
    await page.waitForLoadState("networkidle");

    const apiClient = new OnyxApiClient(page.request);

    if (ccPairId !== null) {
      try {
        await apiClient.deleteCCPair(ccPairId);
      } catch (error) {
        console.warn(`Cleanup: failed to delete connector: ${error}`);
      }
    }
    if (webSearchProviderId !== null) {
      try {
        await apiClient.deleteWebSearchProvider(webSearchProviderId);
      } catch (error) {
        console.warn(`Cleanup: failed to delete web search provider: ${error}`);
      }
    }
    if (imageGenProviderId !== null) {
      try {
        await apiClient.deleteImageGenerationModel(imageGenProviderId);
      } catch (error) {
        console.warn(`Cleanup: failed to delete image gen model: ${error}`);
      }
    }

    await ctx.close();
  });

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    await page.goto("/app");
    await page.waitForLoadState("networkidle");
    // Tool configurations belong to a chat and live in session storage, so a
    // chat left behind by an earlier test would otherwise be read by this one.
    await page.evaluate(() => sessionStorage.clear());
  });

  test("should show internal search and other tools in popover", async ({
    page,
  }) => {
    await openActionManagement(page);

    // Internal search must be visible (connector was created in beforeAll)
    await expect(toolOption(page, TOOL_NAMES.internalSearch)).toBeVisible({
      timeout: 10000,
    });

    const webVisible = await toolOption(page, TOOL_NAMES.webSearch)
      .isVisible()
      .catch(() => false);
    const imgVisible = await toolOption(page, TOOL_NAMES.imageGeneration)
      .isVisible()
      .catch(() => false);
    console.log(`[tools] web_search=${webVisible}, image_gen=${imgVisible}`);
  });

  test("a chat keeps a source selection across a reload", async ({ page }) => {
    const toolsPopover = new ToolsPopover(page);
    // Sources belong to a chat. A composer with no chat yet keeps nothing.
    await sendMessage(page, "hello");
    await page.waitForURL(/chatId=/, { timeout: 30000 });

    await openActionManagement(page);
    await expect(toolOption(page, TOOL_NAMES.internalSearch)).toBeVisible({
      timeout: 10000,
    });
    await toolsPopover.openSearchSources();

    // Find the first source switch
    const switches = toolsPopover.sourceSwitches;
    await expect(switches.first()).toBeVisible({ timeout: 5000 });

    const firstSwitch = switches.first();
    const ariaLabel = await firstSwitch.getAttribute("aria-label");
    const sourceName = ariaLabel?.replace("Toggle ", "") || "";
    expect(sourceName).toBeTruthy();

    // Ensure it's enabled, then disable it
    if ((await firstSwitch.getAttribute("aria-checked")) === "false") {
      await firstSwitch.click();
      await expect(firstSwitch).toHaveAttribute("aria-checked", "true");
    }
    await firstSwitch.click();
    await expect(firstSwitch).toHaveAttribute("aria-checked", "false");

    await page.reload();
    await page.waitForLoadState("networkidle");

    await openActionManagement(page);
    await toolsPopover.openSearchSources();

    const sourceToggle = toolsPopover.sourceToggle(sourceName);
    await expect(sourceToggle).toHaveAttribute("aria-checked", "false", {
      timeout: 10000,
    });
  });

  test("disabling the search tool leaves the source selection alone", async ({
    page,
  }) => {
    const toolsPopover = new ToolsPopover(page);
    await openActionManagement(page);
    await expect(toolOption(page, TOOL_NAMES.internalSearch)).toBeVisible({
      timeout: 10000,
    });

    await toolsPopover.openSearchSources();
    const enabledBefore = await toolsPopover.countEnabledSources();
    expect(enabledBefore).toBeGreaterThan(0);

    await toolsPopover.closeSearchSources();
    await expect(toolOption(page, TOOL_NAMES.internalSearch)).toBeVisible();

    await toggleToolDisabled(toolOption(page, TOOL_NAMES.internalSearch));
    await toolsPopover.openSearchSources();
    expect(await toolsPopover.countEnabledSources()).toBe(enabledBefore);

    await toolsPopover.closeSearchSources();
    await toggleToolDisabled(toolOption(page, TOOL_NAMES.internalSearch));
    await toolsPopover.openSearchSources();
    expect(await toolsPopover.countEnabledSources()).toBe(enabledBefore);
  });

  const CONFIGURED_TOOL = TOOL_NAMES.internalSearch;

  /** The slash button reads "Disable" while the tool is on, "Enable" once off. */
  async function expectToolDisabled(
    page: Page,
    disabled: boolean
  ): Promise<void> {
    await openActionManagement(page);
    const option = toolOption(page, CONFIGURED_TOOL);
    await expect(option).toBeVisible({ timeout: 10000 });
    await option.hover();
    await expect(
      option
        .locator('button[aria-label="Disable"], button[aria-label="Enable"]')
        .first()
    ).toHaveAttribute("aria-label", disabled ? "Enable" : "Disable");
  }

  test("a new session forgets a disabled tool", async ({ page }) => {
    await expectToolDisabled(page, false);
    await toggleToolDisabled(toolOption(page, CONFIGURED_TOOL));
    await expectToolDisabled(page, true);

    // Nothing was chosen for a chat, because there is no chat yet.
    await page.reload();
    await page.waitForLoadState("networkidle");
    await expectToolDisabled(page, false);
  });

  test("a chat keeps a disabled tool across a reload", async ({ page }) => {
    await sendMessage(page, "hello");
    await page.waitForURL(/chatId=/, { timeout: 30000 });

    await expectToolDisabled(page, false);
    await toggleToolDisabled(toolOption(page, CONFIGURED_TOOL));
    await expectToolDisabled(page, true);

    await page.reload();
    await page.waitForLoadState("networkidle");
    await expectToolDisabled(page, true);
  });
});
