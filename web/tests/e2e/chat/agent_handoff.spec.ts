// An `@` pick hands the next messages to an agent in the same chat, until the
// user removes the chip.
import { test, expect, type Browser } from "@tests/e2e/fixtures/base";
import type { Page } from "@playwright/test";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { ProjectPage } from "@tests/e2e/pages/ProjectPage";
import { sendMessage } from "@tests/e2e/utils/chatActions";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

const STARTER = "What is the travel budget?";

/** Sends `message` and returns the id of the agent that its request named. */
async function sentAgent(page: Page, message: string) {
  const request = page.waitForRequest(/\/api\/chat\/send-chat-message/);
  await sendMessage(page, message);
  const { mentions } = (await request).postDataJSON() as {
    mentions: { type: string; persona_id?: number }[];
  };
  return mentions.find((mention) => mention.type === "agent")?.persona_id;
}

test.describe("Agent handoff with @", () => {
  let agentId: number;
  const agentName = `E2E Handoff ${Date.now()}`;

  test.beforeAll(async ({ browser }: { browser: Browser }) => {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    agentId = await new OnyxApiClient(context.request).createAgent(
      agentName,
      "Answers handoff questions.",
      { starterMessages: [STARTER] }
    );
    await context.close();
  });

  test.afterAll(async ({ browser }: { browser: Browser }) => {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    await new OnyxApiClient(context.request).deleteAgent(agentId);
    await context.close();
  });

  test("an @ pick answers follow-ups until the chip is removed", async ({
    page,
  }) => {
    const chat = new ChatPage(page);
    const chip = chat.inputBar.agentChip;
    await chat.goto();
    await chat.inputBar.pickAgent("e2e", agentId);

    await expect(chip).toContainText(agentName);
    await expect(chat.starterPrompt(STARTER)).toBeVisible();
    // An `@` pick keeps the chat's welcome screen; only a bookmark shows the
    // agent's.
    await expect(chat.onyxWelcome).toBeVisible();
    await chat.inputBar.expectNoText("@e2e");

    expect(await sentAgent(page, "first question")).toBe(agentId);
    // A reloaded chat starts with the agent of its latest question.
    await page.reload();
    await expect(chip).toContainText(agentName);
    expect(await sentAgent(page, "follow-up question")).toBe(agentId);
    await chat.inputBar.removeAgentChip();
    expect(await sentAgent(page, "question for Onyx")).toBeUndefined();

    await page.reload();
    await expect(chat.answerAgent(1)).toContainText(agentName);
    await expect(chat.aiMessage(2)).toBeVisible();
    await expect(chat.answerAgent(2)).toBeHidden();
  });

  test("/app?agentId=N opens an Onyx chat with agent N in the chip", async ({
    page,
  }) => {
    const chat = new ChatPage(page);
    await page.goto(`/app?agentId=${agentId}`);
    await expect(chat.agentWelcome).toContainText(agentName);
    await expect(chat.starterPrompt(STARTER)).toBeVisible();

    const created = page.waitForRequest(/\/api\/chat\/create-chat-session/);
    expect(await sentAgent(page, "bookmark question")).toBe(agentId);
    const session = (await created).postDataJSON() as { persona_id: number };
    expect(session.persona_id).toBe(0);
    await expect(chat.answerAgent(0)).toContainText(agentName);
  });

  test("a project chat offers no agents", async ({ page }) => {
    const api = new OnyxApiClient(page.request);
    const projectId = await api.createProject(`E2E Handoff ${Date.now()}`);
    try {
      const chat = new ChatPage(page);
      const agentCatalog = page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === "/api/persona" && response.ok()
      );
      await new ProjectPage(page).goto(projectId);
      await agentCatalog;
      await chat.inputBar.textbox.click();
      await chat.inputBar.textbox.pressSequentially("@e2e");
      await expect(chat.inputBar.skillPicker).toBeHidden();
    } finally {
      await api.deleteProject(projectId);
    }
  });
});
