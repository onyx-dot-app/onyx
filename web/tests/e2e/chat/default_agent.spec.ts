import { GREETING_MESSAGES } from "@/lib/chat/greetingMessages";
import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser, loginAs } from "@tests/e2e/utils/auth";
import {
  sendMessage,
  startNewChat,
  verifyAgentIsChosen,
  verifyDefaultAgentIsChosen,
} from "@tests/e2e/utils/chatActions";
import {
  TOOL_IDS,
  TOOL_NAMES,
  toolOption,
  openActionManagement,
  waitForUnifiedGreeting,
} from "@tests/e2e/utils/tools";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  grantAddAgents,
  deleteGrantGroups,
} from "@tests/e2e/utils/grantPermissions";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";

test.describe("Default Agent Tests", () => {
  const grantGroupIds: number[] = [];
  let imageGenProviderId: number | null = null;

  test.beforeAll(async ({ browser }) => {
    // Create image generation model as admin so ImageGenerationTool becomes available
    // This is needed because the Create Agent form enables Image Generation by default
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminPage = await adminContext.newPage();
    await adminPage.goto("http://localhost:3000/app");
    await adminPage.waitForLoadState("networkidle");

    const apiClient = new OnyxApiClient(adminPage.request);
    try {
      imageGenProviderId = await apiClient.createImageGenerationModel(
        `test-default-assistant-${Date.now()}`
      );
    } catch (error) {
      console.warn(`Failed to create image generation model: ${error}`);
    }

    await adminContext.close();
  });

  test.afterAll(async ({ browser }) => {
    await deleteGrantGroups(browser, grantGroupIds);
    grantGroupIds.length = 0;

    // Cleanup the image generation model
    if (imageGenProviderId) {
      const adminContext = await browser.newContext({
        storageState: "admin_auth.json",
      });
      const adminPage = await adminContext.newPage();
      await adminPage.goto("http://localhost:3000/app");
      await adminPage.waitForLoadState("networkidle");

      const apiClient = new OnyxApiClient(adminPage.request);
      await apiClient.deleteImageGenerationModel(imageGenProviderId);

      await adminContext.close();
    }
  });

  test.beforeEach(async ({ page, browser }) => {
    await page.context().clearCookies();
    const { email } = await loginAsRandomUser(page);
    grantGroupIds.push(await grantAddAgents(browser, email));

    await page.goto("/app");
    await page.waitForLoadState("networkidle");
  });

  test.describe("Greeting Message Display", () => {
    test("should display greeting message when opening new chat with default agent", async ({
      page,
    }) => {
      const greeting = await waitForUnifiedGreeting(page);
      expect(GREETING_MESSAGES).toContain(greeting.trim());
    });

    test("greeting message should remain consistent during session", async ({
      page,
    }) => {
      const initialGreeting = await waitForUnifiedGreeting(page);

      await page.reload();
      await page.waitForLoadState("networkidle");

      // Get greeting after reload
      const greetingAfterReload = await waitForUnifiedGreeting(page);

      // Both greetings should be valid but might differ after reload
      expect(GREETING_MESSAGES).toContain(initialGreeting?.trim());
      expect(GREETING_MESSAGES).toContain(greetingAfterReload?.trim());
    });

    test("greeting should only appear for default agent", async ({ page }) => {
      // First verify greeting appears for default agent
      const greetingElement = await page.waitForSelector(
        '[data-testid="onyx-logo"]',
        { timeout: 5000 }
      );
      expect(greetingElement).toBeTruthy();

      await new AppShellPage(page).clickRailTab("agents");
      await page.getByLabel("AgentsPage/new-agent-button").click();
      await page
        .locator('input[name="name"]')
        .waitFor({ state: "visible", timeout: 10000 });
      await page.locator('input[name="name"]').fill("Custom Test Agent");
      await page
        .locator('textarea[name="description"]')
        .fill("Test Description");
      await page
        .locator('textarea[name="instructions"]')
        .fill("Test Instructions");
      await page.getByRole("button", { name: "Create" }).click();

      await verifyAgentIsChosen(page, "Custom Test Agent");

      const customGreeting = await page.$('[data-testid="onyx-logo"]');
      expect(customGreeting).toBeNull();
    });
  });

  test.describe("Default Agent Branding", () => {
    test("should display Onyx logo for default agent", async ({ page }) => {
      const logoElement = await page.waitForSelector(
        '[data-testid="onyx-logo"]',
        { timeout: 5000 }
      );
      expect(logoElement).toBeTruthy();

      const agentNameElement = await page.$(
        '[data-testid="agent-name-display"]'
      );
      expect(agentNameElement).toBeNull();
    });

    test("custom agents should show name and icon instead of logo", async ({
      page,
    }) => {
      await new AppShellPage(page).clickRailTab("agents");
      await page.getByLabel("AgentsPage/new-agent-button").click();
      await page
        .locator('input[name="name"]')
        .waitFor({ state: "visible", timeout: 10000 });
      await page.locator('input[name="name"]').fill("Custom Agent");
      await page
        .locator('textarea[name="description"]')
        .fill("Test Description");
      await page
        .locator('textarea[name="instructions"]')
        .fill("Test Instructions");
      await page.getByRole("button", { name: "Create" }).click();

      await verifyAgentIsChosen(page, "Custom Agent");

      const agentNameElement = await page.waitForSelector(
        '[data-testid="agent-name-display"]',
        { timeout: 5000 }
      );
      const nameText = await agentNameElement.textContent();
      expect(nameText).toContain("Custom Agent");

      const logoElement = await page.$('[data-testid="onyx-logo"]');
      expect(logoElement).toBeNull();
    });
  });

  test.describe("Starter Messages", () => {
    test("default agent should NOT have starter messages", async ({ page }) => {
      const starterMessagesContainer = await page.$(
        '[data-testid="starter-messages"]'
      );
      expect(starterMessagesContainer).toBeNull();

      const starterButtons = await page.$$('[data-testid^="starter-message-"]');
      expect(starterButtons.length).toBe(0);
    });

    test("custom agents should display starter messages", async ({ page }) => {
      await new AppShellPage(page).clickRailTab("agents");
      await page.getByLabel("AgentsPage/new-agent-button").click();
      await page
        .locator('input[name="name"]')
        .waitFor({ state: "visible", timeout: 10000 });
      await page.locator('input[name="name"]').fill("Test Agent with Starters");
      await page
        .locator('textarea[name="description"]')
        .fill("Test Description");
      await page
        .locator('textarea[name="instructions"]')
        .fill("Test Instructions");

      // Add starter messages (if the UI supports it)
      // For now, we'll create without starter messages and check the behavior
      await page.getByRole("button", { name: "Create" }).click();

      await verifyAgentIsChosen(page, "Test Agent with Starters");

      // Starter messages container might exist but be empty for custom agents
      const starterMessagesContainer = await page.$(
        '[data-testid="starter-messages"]'
      );
      if (starterMessagesContainer) {
        const starterButtons = await page.$$(
          '[data-testid^="starter-message-"]'
        );
        // Custom agent without configured starter messages should have none
        expect(starterButtons.length).toBe(0);
      }
    });
  });

  test.describe("Agent Selection", () => {
    test("default agent should be selected for new chats", async ({ page }) => {
      await verifyDefaultAgentIsChosen(page);
    });

    test("default agent should NOT appear in agent selector", async ({
      page,
    }) => {
      await new AppShellPage(page).clickRailTab("agents");

      await page
        .getByLabel("AgentsPage/new-agent-button")
        .waitFor({ state: "visible", timeout: 5000 });

      const assistantElements = await page.$$('[data-testid^="agent-"]');
      const assistantTexts = await Promise.all(
        assistantElements.map((el) => el.textContent())
      );

      const hasDefaultAssistant = assistantTexts.some(
        (text) =>
          text?.includes("Assistant") &&
          !text?.includes("Test") &&
          !text?.includes("Custom")
      );
      expect(hasDefaultAssistant).toBe(false);

      await page.keyboard.press("Escape");
    });

    test("should be able to switch from default to custom agent", async ({
      page,
    }) => {
      await new AppShellPage(page).clickRailTab("agents");
      await page.getByLabel("AgentsPage/new-agent-button").click();
      await page
        .locator('input[name="name"]')
        .waitFor({ state: "visible", timeout: 10000 });
      await page.locator('input[name="name"]').fill("Switch Test Agent");
      await page
        .locator('textarea[name="description"]')
        .fill("Test Description");
      await page
        .locator('textarea[name="instructions"]')
        .fill("Test Instructions");
      await page.getByRole("button", { name: "Create" }).click();

      await verifyAgentIsChosen(page, "Switch Test Agent");

      await startNewChat(page);

      await verifyDefaultAgentIsChosen(page);
    });
  });

  // @exclusive: these tests depend on the default image model
  // being available and PATCH the global default-assistant `tool_ids`. In the parallel
  // `admin` project, a concurrent file deleting/recreating the default image model
  // makes the Image Generation tool intermittently unavailable (disabled in the popover),
  // and competing default-assistant PATCHes clobber toggle state. Serializing via the
  // isolated `exclusive` project removes the race.
  test.describe("Action Management Toggle @exclusive", () => {
    let imageGenProviderId: number | null = null;

    test.beforeAll(async ({ browser }) => {
      // Create image generation model as admin so ImageGenerationTool becomes available
      // Use saved admin auth state instead of logging in again
      const adminContext = await browser.newContext({
        storageState: "admin_auth.json",
      });
      const adminPage = await adminContext.newPage();
      await adminPage.goto("http://localhost:3000/app");
      await adminPage.waitForLoadState("networkidle");

      const apiClient = new OnyxApiClient(adminPage.request);
      try {
        imageGenProviderId = await apiClient.createImageGenerationModel(
          `test-action-toggle-${Date.now()}`
        );
      } catch (error) {
        console.warn(`Failed to create image generation model: ${error}`);
      }

      await adminContext.close();
    });

    test.afterAll(async ({ browser }) => {
      // Cleanup the image generation model
      if (imageGenProviderId) {
        const adminContext = await browser.newContext({
          storageState: "admin_auth.json",
        });
        const adminPage = await adminContext.newPage();
        await adminPage.goto("http://localhost:3000/app");
        await adminPage.waitForLoadState("networkidle");

        const apiClient = new OnyxApiClient(adminPage.request);
        await apiClient.deleteImageGenerationModel(imageGenProviderId);

        await adminContext.close();
      }
    });

    test("should display action management toggle", async ({ page }) => {
      const actionToggle = await page.waitForSelector(TOOL_IDS.actionToggle, {
        timeout: 5000,
      });
      expect(actionToggle).toBeTruthy();
    });

    test("should show web-search + image-generation tools options when clicked", async ({
      page,
    }) => {
      // This test requires admin permissions to create web search provider
      // Note: Image generation model is already created by beforeAll
      await page.context().clearCookies();
      await loginAs(page, "admin");
      await page.goto("/app");
      await page.waitForLoadState("domcontentloaded");

      const apiClient = new OnyxApiClient(page.request);
      let webSearchProviderId: number | null = null;

      try {
        // Set up a web search provider so the tool is available
        webSearchProviderId = await apiClient.createWebSearchProvider(
          "exa",
          `Test Web Search Provider ${Date.now()}`
        );
      } catch (error) {
        console.warn(
          `Failed to create web search provider for test: ${error}. Test may fail.`
        );
      }

      const toolsListResp = await page.request.get(
        "http://localhost:3000/api/tool"
      );
      const allTools = await toolsListResp.json();
      const toolIdsByCodeId: { [key: string]: number } = {};
      allTools.forEach((tool: any) => {
        if (tool.in_code_tool_id) {
          toolIdsByCodeId[tool.in_code_tool_id] = tool.id;
        }
      });

      const toolIdsToEnable = [
        toolIdsByCodeId["WebSearchTool"],
        toolIdsByCodeId["ImageGenerationTool"],
      ].filter((id) => id !== undefined);
      await apiClient.addToolsToDefaultAssistant(toolIdsToEnable);

      console.log(`[test] Enabled tools via API: ${toolIdsToEnable}`);

      await page.goto("/app");
      await page.waitForLoadState("domcontentloaded");

      // Will NOT show the `internal-search` option since that will be excluded when there are no connectors connected.
      // (Since we removed pre-seeded docs, we will have NO connectors connected on a fresh install; therefore, `internal-search` will not be available.)
      await openActionManagement(page);
      await expect(toolOption(page, TOOL_NAMES.webSearch)).toBeVisible({
        timeout: 10000,
      });
      await expect(toolOption(page, TOOL_NAMES.imageGeneration)).toBeVisible({
        timeout: 10000,
      });

      // Clean up web search provider only (image gen model is managed by beforeAll/afterAll)
      if (webSearchProviderId !== null) {
        try {
          await apiClient.deleteWebSearchProvider(webSearchProviderId);
        } catch (error) {
          console.warn(
            `Failed to delete web search provider ${webSearchProviderId}: ${error}`
          );
        }
      }
    });

    test("should be able to toggle tools on and off", async ({ page }) => {
      await page.click(TOOL_IDS.actionToggle);

      await page.waitForSelector(TOOL_IDS.options, {
        timeout: 5000,
      });

      const imageGenerationToolOption = toolOption(
        page,
        TOOL_NAMES.imageGeneration
      );
      await expect(imageGenerationToolOption).toBeVisible();

      const imageGenerationToggle = imageGenerationToolOption.locator(
        TOOL_IDS.toggleInput
      );

      if ((await imageGenerationToggle.count()) > 0) {
        const wasChecked = await imageGenerationToggle.isChecked();

        // Toggle, then assert with auto-retrying matchers — the React toggle
        // updates its checked state asynchronously after the click, so a
        // one-shot isChecked() read can race ahead of the DOM change.
        await imageGenerationToggle.click();
        await expect(imageGenerationToggle).toBeChecked({
          checked: !wasChecked,
        });

        await imageGenerationToggle.click();
        await expect(imageGenerationToggle).toBeChecked({
          checked: wasChecked,
        });
      } else {
        await imageGenerationToolOption.click();
      }
    });

    test("tool toggle state should persist across page refresh", async ({
      page,
    }) => {
      await page.click(TOOL_IDS.actionToggle);

      await page.waitForSelector(TOOL_IDS.options, {
        timeout: 5000,
      });

      const imageGenerationToolOption = toolOption(
        page,
        TOOL_NAMES.imageGeneration
      );
      await expect(imageGenerationToolOption).toBeVisible();

      const imageGenerationToggle = imageGenerationToolOption
        .locator(TOOL_IDS.toggleInput)
        .first();

      let toggledState = false;
      if ((await imageGenerationToggle.count()) > 0) {
        await imageGenerationToggle.click();
        toggledState = await imageGenerationToggle.isChecked();
      } else {
        await imageGenerationToolOption.click();
        // Assume toggled if clicked
        toggledState = true;
      }

      await page.reload();
      await page.waitForLoadState("networkidle");

      await page.click(TOOL_IDS.actionToggle);
      await page.waitForSelector(TOOL_IDS.options, {
        timeout: 5000,
      });

      const imageGenerationToggleAfterReload = toolOption(
        page,
        TOOL_NAMES.imageGeneration
      )
        .locator(TOOL_IDS.toggleInput)
        .first();

      if ((await imageGenerationToggleAfterReload.count()) > 0) {
        const stateAfterReload =
          await imageGenerationToggleAfterReload.isChecked();
        expect(stateAfterReload).toBe(toggledState);
      }
    });
  });
});

test.describe("End-to-End Default Agent Flow", () => {
  let imageGenProviderId: number | null = null;

  test.beforeAll(async ({ browser }) => {
    // Create image generation model as admin so ImageGenerationTool becomes available
    // Use saved admin auth state instead of logging in again
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminPage = await adminContext.newPage();
    await adminPage.goto("http://localhost:3000/app");
    await adminPage.waitForLoadState("networkidle");

    const apiClient = new OnyxApiClient(adminPage.request);
    try {
      imageGenProviderId = await apiClient.createImageGenerationModel(
        `test-e2e-journey-${Date.now()}`
      );
    } catch (error) {
      console.warn(`Failed to create image generation model: ${error}`);
    }

    await adminContext.close();
  });

  test.afterAll(async ({ browser }) => {
    // Cleanup the image generation model
    if (imageGenProviderId) {
      const adminContext = await browser.newContext({
        storageState: "admin_auth.json",
      });
      const adminPage = await adminContext.newPage();
      await adminPage.goto("http://localhost:3000/app");
      await adminPage.waitForLoadState("networkidle");

      const apiClient = new OnyxApiClient(adminPage.request);
      await apiClient.deleteImageGenerationModel(imageGenProviderId);

      await adminContext.close();
    }
  });

  test("complete user journey with default agent", async ({ page }) => {
    await page.context().clearCookies();
    await loginAsRandomUser(page);

    await page.goto("/app");
    await page.waitForLoadState("networkidle");

    await expect(page.locator('[data-testid="onyx-logo"]')).toBeVisible();

    await expect(page.locator('[data-testid="onyx-logo"]')).toBeVisible();

    await sendMessage(page, "Hello, can you help me?");

    await openActionManagement(page);

    await page.keyboard.press("Escape");

    await startNewChat(page);

    await expect(page.locator('[data-testid="onyx-logo"]')).toBeVisible();
  });
});
