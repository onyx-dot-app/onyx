import { ToolsPopover } from "@tests/e2e/pages/ToolsPopover";
import { test, expect, type Page } from "@tests/e2e/fixtures/base";
import { loginAs } from "@tests/e2e/utils/auth";
import {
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

  test.beforeAll(async ({ browser }) => {
    const ctx = await browser.newContext({ storageState: "admin_auth.json" });
    const apiClient = new OnyxApiClient(ctx.request);

    // Internal Search is available only when a connector exists.
    ccPairId = await apiClient.createFileConnector(
      `actions-popover-test-${Date.now()}`
    );
    await apiClient.addBuiltInToolsToDefaultAssistant(["SearchTool"]);

    await ctx.close();
  });

  test.afterAll(async ({ browser }) => {
    if (ccPairId === null) return;
    const ctx = await browser.newContext({ storageState: "admin_auth.json" });
    await new OnyxApiClient(ctx.request).deleteCCPair(ccPairId);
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
    const sourceName = (await firstSwitch.textContent())?.trim() || "";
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
    await toolsPopover.expectEnabledSourceCount(enabledBefore);

    await toolsPopover.closeSearchSources();
    await toggleToolDisabled(toolOption(page, TOOL_NAMES.internalSearch));
    await toolsPopover.openSearchSources();
    await toolsPopover.expectEnabledSourceCount(enabledBefore);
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
