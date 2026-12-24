import { Page } from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { expect } from "@playwright/test";
import { verifyAgentIsChosen } from "./chatActions";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { AGENT_PAGE_URL } from "@tests/e2e/pages/AgentEditorPage";

export type AgentParams = {
  name: string;
  description?: string;
  instructions?: string;
};

// Create an assistant via the UI from the app page and wait until it is active
export async function createAgent(page: Page, params: AgentParams) {
  const { name, description = "", instructions = "Test Instructions" } = params;

  // Navigate to creation flow
  // We assume we're on /app; if not, go there first
  if (!page.url().includes("/app")) {
    await page.goto("/app");
  }

  await new AppShellPage(page).openAgents();
  await page.getByLabel("AgentsPage/new-agent-button").click();

  await page.locator('input[name="name"]').fill(name);
  if (description) {
    await page.locator('textarea[name="description"]').fill(description);
  }
  await page.locator('textarea[name="instructions"]').fill(instructions);

  await page.getByRole("button", { name: "Create" }).click();
  await chatWithSavedAgent(page);

  await verifyAgentIsChosen(page, name);
}

/** Create opens the agent's page; Try in chat, in its "…" menu, opens a chat
 * with the agent. */
export async function chatWithSavedAgent(page: Page): Promise<void> {
  await page.waitForURL(AGENT_PAGE_URL);
  await page.getByRole("button", { name: /^More actions for / }).click();
  await page.getByRole("menuitem", { name: "Try in chat" }).click();
  await page.waitForURL(/\/app\?agentId=\d+/);
}

/**
 * Ensures the Image Generation tool is enabled in the default agent configuration.
 * If it's not enabled, it will toggle it on.
 *
 * Navigates to the Chat Preferences page and toggles the Image Generation switch
 * inside the "Actions & Tools" collapsible section (open by default).
 */
export async function ensureImageGenerationEnabled(page: Page): Promise<void> {
  await page.goto(ADMIN_ROUTES.CHAT_PREFERENCES.path);
  await page.waitForLoadState("networkidle");

  const imageGenSwitch = page
    .locator("label")
    .filter({ has: page.getByText("Image Generation", { exact: true }) })
    .locator('button[role="switch"]')
    .first();

  await expect(imageGenSwitch).toBeVisible({ timeout: 10000 });

  const currentState = await imageGenSwitch.getAttribute("aria-checked");

  if (currentState !== "true") {
    // Toggle it on; it auto-saves immediately via PATCH /api/admin/default-assistant/tools
    const saved = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname ===
          "/api/admin/default-assistant/tools" &&
        response.request().method() === "PATCH"
    );
    await imageGenSwitch.click();
    expect((await saved).ok()).toBeTruthy();

    const newState = await imageGenSwitch.getAttribute("aria-checked");
    if (newState !== "true") {
      throw new Error("Failed to enable Image Generation tool");
    }
  }
}
