import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAs } from "@tests/e2e/utils/auth";
import {
  startNewChat,
  verifyDefaultAgentIsChosen,
} from "@tests/e2e/utils/chatActions";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { ChatPreferencesPage } from "@tests/e2e/pages/ChatPreferencesPage";

// Always available, so only the setting can disable its switch.
const OPEN_URL = "Open URL";

// @exclusive: the setting applies to every user.
test.describe("Always Start with an Agent @exclusive", () => {
  let agentId: number | null = null;

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const apiClient = new OnyxApiClient(page.request);
    await apiClient.updateSettings({ disable_default_assistant: false });
    // With the setting on and no other agent, /app has no agent to show.
    agentId = await apiClient.createAgent(`Always Start Agent ${Date.now()}`);
  });

  test.afterEach(async ({ page }) => {
    const apiClient = new OnyxApiClient(page.request);
    await apiClient.updateSettings({ disable_default_assistant: false });
    if (agentId !== null) {
      await apiClient.deleteAgent(agentId);
      agentId = null;
    }
  });

  test("the setting removes the default agent from chat, and turning it off brings it back", async ({
    page,
  }) => {
    const preferences = new ChatPreferencesPage(page);
    const agentTitle = page.getByTestId("agent-name-display");
    const defaultGreeting = page.getByTestId("onyx-logo");

    await test.step("turn the setting on", async () => {
      await preferences.goto();
      await expect(preferences.toolSwitch(OPEN_URL)).toBeEnabled();
      await preferences.openAdvancedOptions();
      await preferences.setAlwaysStartWithAgent(true);

      await page.reload();
      await preferences.openAdvancedOptions();
      await expect(preferences.alwaysStartWithAgentSwitch).toBeChecked();
      await expect(preferences.toolSwitch(OPEN_URL)).toBeDisabled();
      await expect(preferences.modifyPromptButton).toBeVisible();
    });

    await test.step("chat starts in another agent", async () => {
      // A saved link to the default agent must not bring it back.
      for (const path of ["/app", "/app?agentId=0"]) {
        await page.goto(path);
        await expect(agentTitle).toBeVisible();
        await expect(defaultGreeting).toBeHidden();
      }

      await startNewChat(page);
      await expect(agentTitle).toBeVisible();
      await expect(defaultGreeting).toBeHidden();
    });

    await test.step("turn the setting off", async () => {
      await preferences.goto();
      await preferences.openAdvancedOptions();
      await preferences.setAlwaysStartWithAgent(false);

      await page.reload();
      await expect(preferences.toolSwitch(OPEN_URL)).toBeEnabled();

      await page.goto("/app");
      await verifyDefaultAgentIsChosen(page);
      await expect(agentTitle).toBeHidden();
    });
  });
});
