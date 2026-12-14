import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { sendMessage, switchModel } from "@tests/e2e/utils/chatActions";
import {
  MOCK_LLM_MODELS,
  addMockLlmConversation,
  getMockLlmConversationRequests,
  mockLlmNonce,
} from "@tests/e2e/utils/mockLlm";
import {
  createSkill,
  deleteSkill,
  skillMessage,
  uniqueSkillName,
} from "@tests/e2e/utils/skills";

test.describe("Message Edit and Regenerate Tests @code-mode", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAsRandomUser(page);

    await page.goto("/app");
    await page.waitForLoadState("networkidle");
  });

  test("Complete message editing functionality", async ({ page }) => {
    const chat = new ChatPage(page);
    const nonce = mockLlmNonce();
    await addMockLlmConversation({
      name: nonce,
      conditions: { prompt_contains: [nonce] },
      replies: [{ text: "Four." }, { text: "Six." }, { text: "Eight." }],
    });
    await sendMessage(page, `What is 2+2? ${nonce}`);

    await chat.editHumanMessage("This edit will be cancelled");
    await chat.cancelHumanMessageEdit();
    await chat.expectHumanMessage("What is 2+2?");
    await expect(chat.humanMessage()).not.toContainText(
      "This edit will be cancelled"
    );

    await chat.editHumanMessage(`What is 3+3? ${nonce}`);
    await chat.submitHumanMessageEdit();

    await chat.expectCompleteAnswers(1);
    await expect(chat.aiMessage()).toContainText("Six.");
    await chat.expectCopyButton();

    await chat.expectHumanMessage("What is 3+3?");

    let messageSwitcher = page.getByTestId("MessageSwitcher/container").first();
    await expect(messageSwitcher).toBeVisible();
    await expect(messageSwitcher).toContainText("2/2");

    await chat.editHumanMessage(`What is 4+4? ${nonce}`);
    await chat.submitHumanMessageEdit();

    await chat.expectCompleteAnswers(1);
    await expect(chat.aiMessage()).toContainText("Eight.");
    await chat.expectCopyButton();

    let switcherSpan = page.getByTestId("MessageSwitcher/container").first();
    await expect(switcherSpan).toBeVisible();
    await expect(switcherSpan).toContainText("3/3");

    await chat.selectPreviousVersion();

    switcherSpan = page.getByTestId("MessageSwitcher/container").first();
    await expect(switcherSpan).toBeVisible({ timeout: 5000 });
    await expect(switcherSpan).toContainText("2/3");
    await expect(chat.aiMessage()).toContainText("Six.");

    // Navigate to first version - re-find the button each time
    await chat.selectPreviousVersion();

    switcherSpan = page.getByTestId("MessageSwitcher/container").first();
    await expect(switcherSpan).toBeVisible({ timeout: 5000 });
    await expect(switcherSpan).toContainText("1/3");
    await expect(chat.aiMessage()).toContainText("Four.");

    await chat.selectNextVersion();

    switcherSpan = page.getByTestId("MessageSwitcher/container").first();
    await expect(switcherSpan).toBeVisible({ timeout: 5000 });
    await expect(switcherSpan).toContainText("2/3");
    await expect(chat.aiMessage()).toContainText("Six.");
  });

  test("an edit that keeps a picked skill's text resends its mention", async ({
    page,
  }) => {
    const chat = new ChatPage(page);
    const nonce = mockLlmNonce();
    const name = uniqueSkillName("edited");
    const instructions = `Edited skill ${nonce}.`;
    const skill = await createSkill(page.request, name, instructions);
    try {
      await addMockLlmConversation({
        name: nonce,
        conditions: { prompt_contains: [nonce] },
        replies: [{ text: "First answer." }, { text: "Edited answer." }],
      });
      // The composer fetched the user's skills before this one existed.
      await chat.goto(undefined, { skills: true });
      await chat.inputBar.typeText(
        `Review ${nonce} with /${name.slice(0, -1)}`
      );
      await chat.inputBar.pickSkill(name, "Enter");
      await chat.inputBar.send();
      await chat.expectAnswerParagraph("First answer.");
      await chat.inputBar.expectIdle();

      // The composer keeps the skill tile; typed text adds to the message.
      await chat.startHumanMessageEdit();
      await chat.inputBar.typeText(" again");
      await chat.submitHumanMessageEdit();
      await chat.expectAnswerParagraph("Edited answer.");
      await chat.expectHumanMessage(`Review ${nonce} with ${name} again`);
      await expect(chat.skillMentionChips(0)).toHaveText([name]);
      const [, edited] = await getMockLlmConversationRequests(nonce);
      const text = edited!.messages
        .map((message) => message.content)
        .join("\n");
      expect(text).toContain(" again");
      expect(text).toContain(skillMessage(name, instructions));
    } finally {
      await deleteSkill(page.request, skill.id);
    }
  });

  test("Message regeneration with model selection", async ({ page }) => {
    const chat = new ChatPage(page);
    // make sure we're using something other than the default mock model, otherwise
    // the below will fail since we need to switch to a different model for the test
    await switchModel(page, MOCK_LLM_MODELS[1].displayName);

    const nonce = mockLlmNonce();
    const originalAnswer = "The first model gave the original answer.";
    const regeneratedAnswer = "The selected model gave a different answer.";
    await addMockLlmConversation({
      name: nonce,
      conditions: { prompt_contains: [nonce] },
      replies: [{ text: originalAnswer }, { text: regeneratedAnswer }],
    });
    await sendMessage(page, `Answer briefly. ${nonce}`);

    const aiMessage = page.locator('[data-testid="onyx-ai-message"]').first();
    const messageContent = aiMessage.locator(".select-text").first();
    await expect(messageContent).toHaveText(originalAnswer);

    await chat.regenerateAnswer();

    await expect(chat.regenerateButton()).toBeVisible({ timeout: 15000 });

    const messageSwitcher = page
      .getByTestId("MessageSwitcher/container")
      .first();
    await expect(messageSwitcher).toBeVisible({ timeout: 5000 });
    await expect(messageSwitcher).toContainText("2/2");

    await expect(messageContent).toHaveText(regeneratedAnswer);

    await chat.selectPreviousVersion();

    let switcherSpan = page.getByTestId("MessageSwitcher/container").first();
    await expect(switcherSpan).toBeVisible({ timeout: 5000 });
    await expect(switcherSpan).toContainText("1/2");

    await expect(messageContent).toHaveText(originalAnswer);

    await chat.selectNextVersion();

    switcherSpan = page.getByTestId("MessageSwitcher/container").first();
    await expect(switcherSpan).toBeVisible({ timeout: 5000 });
    await expect(switcherSpan).toContainText("2/2");
    await expect(messageContent).toHaveText(regeneratedAnswer);
  });

  test("Message editing with files", async ({ page }) => {
    const chat = new ChatPage(page);
    const testFileName = `test-edit-${Date.now()}.txt`;
    const testFileContent = "This is a test file for editing with attachments.";
    const buffer = Buffer.from(testFileContent, "utf-8");

    // Trigger the native file dialog by clicking the hidden file input,
    // then intercept it with the filechooser event (same pattern as
    // user_file_attachment.spec.ts).
    const fileInput = page.locator('input[type="file"]').first();
    const fileChooserPromise = page.waitForEvent("filechooser");
    await fileInput.dispatchEvent("click");
    const fileChooser = await fileChooserPromise;

    const uploadResponsePromise = page.waitForResponse(
      (response) =>
        response.url().includes("/api/user/projects/file/upload") &&
        response.request().method() === "POST"
    );

    await fileChooser.setFiles({
      name: testFileName,
      mimeType: "text/plain",
      buffer: buffer,
    });

    const uploadResponse = await uploadResponsePromise;
    expect(uploadResponse.ok()).toBeTruthy();

    await page.waitForLoadState("networkidle", { timeout: 10000 });
    await expect(page.getByText(testFileName).first()).toBeVisible({
      timeout: 10000,
    });

    await sendMessage(page, "Summarize this file");

    const humanMessage = page.locator("#onyx-human-message").first();

    const messageContent = await humanMessage.textContent();
    expect(messageContent).toContain("Summarize this file");

    await chat.editHumanMessage("What does this file contain?");
    await chat.submitHumanMessageEdit();

    await page.waitForSelector('[data-testid="AgentMessage/copy-button"]', {
      state: "detached",
    });
    await page.waitForSelector('[data-testid="AgentMessage/copy-button"]', {
      state: "visible",
      timeout: 30000,
    });

    const editedHumanMessage = page.locator("#onyx-human-message").first();
    const editedMessageContent = await editedHumanMessage.textContent();
    expect(editedMessageContent).toContain("What does this file contain?");
    expect(editedMessageContent).not.toContain("Summarize this file");

    // Verify the file is still attached after editing
    const editedFileDisplay = editedHumanMessage.locator("#onyx-file");
    await expect(editedFileDisplay).toBeVisible();
    await expect(editedFileDisplay.getByText(testFileName)).toBeVisible();

    const messageSwitcher = page
      .getByTestId("MessageSwitcher/container")
      .first();
    await expect(messageSwitcher).toBeVisible();
    await expect(messageSwitcher).toContainText("2/2");
  });
});
