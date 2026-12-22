import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { Page } from "@playwright/test";
import { expect } from "@playwright/test";
import { ChatPage } from "@tests/e2e/chat/ChatPage";

export async function verifyDefaultAgentIsChosen(page: Page) {
  await expect(page.getByTestId("onyx-logo")).toBeVisible({ timeout: 5000 });
  await expect(page.getByTestId("agent-name-display")).toBeHidden();
}

/** Any agent but the default one. */
export async function verifyCustomAgentIsChosen(page: Page) {
  await expect(page.getByTestId("agent-name-display")).toBeVisible();
  await expect(page.getByTestId("onyx-logo")).toBeHidden();
}

export async function verifyAgentIsChosen(
  page: Page,
  agentName: string,
  timeout: number = 5000
) {
  await expect(
    page.getByTestId("agent-name-display").getByText(agentName)
  ).toBeVisible({ timeout });
  await verifyCustomAgentIsChosen(page);
}

export async function navigateToAgentInHistorySidebar(
  page: Page,
  testId: string,
  agentName: string
) {
  await page.getByTestId(`assistant-${testId}`).click();
  try {
    await verifyAgentIsChosen(page, agentName);
  } catch (error) {
    console.error("Error in navigateToAgentInHistorySidebar:", error);
    const pageText = await page.textContent("body");
    console.log("Page text:", pageText);
    throw error;
  }
}

export async function sendMessage(page: Page, message: string) {
  const chat = new ChatPage(page);

  await chat.inputBar.textbox.click();
  await chat.inputBar.fill(message);
  await chat.inputBar.sendButton.click();

  // Wait on the latest turn, not on a count of AI messages: a long chat
  // mounts only the messages near the viewport.
  await expect(chat.humanMessages.last()).toContainText(message, {
    timeout: 30000,
  });
  await chat.expectLatestReplyComplete();

  await page.waitForFunction(
    () => window.location.href.includes("chatId="),
    null,
    { timeout: 10000 }
  );
}

export async function switchModel(page: Page, modelName: string) {
  await new ChatPage(page).switchModel(modelName);
}

export async function startNewChat(page: Page) {
  // An agent's page is in the Agents window; the Chats tab brings back the
  // Chat sidebar, where New Session starts over.
  await new AppShellPage(page).clickRailTab("chat");
  await page.getByTestId("AppSidebar/new-session").click();
  await expect(page.getByTestId("chat-intro")).toBeVisible();
}

/**
 * Mark onboarding as complete by setting a display name, so the onboarding
 * prompt doesn't block subsequent chat interactions. Reloads so the cleared
 * onboarding state takes effect.
 */
export async function ensureOnboardingComplete(page: Page): Promise<void> {
  await page.request
    .patch("/api/user/personalization", { data: { name: "Playwright User" } })
    .catch((error) => {
      // Best-effort, but surface the failure so a broken setup is visible.
      console.warn(`Failed to set display name during onboarding: ${error}`);
    });
  await page.reload();
  await page.waitForLoadState("networkidle");
}
