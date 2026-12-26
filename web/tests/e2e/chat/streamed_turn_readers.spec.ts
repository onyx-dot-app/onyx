import { test, expect } from "@tests/e2e/chat/fixtures";
import {
  MOCK_LLM_MODELS,
  addMockLlmConversation,
  mockLlmNonce,
  releaseMockLlmGate,
  type MockLlmReply,
} from "@tests/e2e/utils/mockLlm";
import { ToolQuestionCard } from "@tests/e2e/pages/ToolQuestionCard";

const LONG_ANSWER = Array.from(
  { length: 60 },
  (_, index) => `Paragraph ${index + 1} of the answer.`
).join("\n\n");

/**
 * The composer, the page and the toolbars do not follow each packet of a
 * streamed answer. Each one reads a value from the messages, so each test
 * here checks that a reader gets its value after a stream changed it.
 */
const readerTest = test.extend<{ nonce: string }>({
  nonce: async ({ chatPage: _chatPage }, use) => {
    const nonce = mockLlmNonce();
    await use(nonce);
    await releaseMockLlmGate(nonce);
  },
});

function scriptReplies(nonce: string, replies: MockLlmReply[]): Promise<void> {
  return addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [nonce] },
    replies,
  });
}

readerTest(
  "ArrowUp recalls a question while its answer streams, after it, and per chat",
  async ({ chatPage, api, nonce }) => {
    await scriptReplies(nonce, [
      { text: "The other chat's answer." },
      {
        text: "Streams while the user types.\n\nThe end.",
        pause_after_first_chunk: nonce,
      },
    ]);
    const { inputBar } = chatPage;
    const other = await api.createChatSession("Recall: other");
    const main = await api.createChatSession("Recall: main");
    try {
      await chatPage.goto(other);
      await inputBar.fill(`Other question ${nonce}`);
      await inputBar.send();
      await chatPage.expectCompleteAnswers(1);

      await chatPage.goto(main);
      await inputBar.fill(`Main question ${nonce}`);
      await inputBar.send();
      await expect(chatPage.scrollContainer).toContainText("Streams");
      await inputBar.press("ArrowUp");
      await inputBar.expectText(`Main question ${nonce}`);
      await inputBar.clear();

      await chatPage.openSession(other);
      await expect(chatPage.scrollContainer).toContainText("The other chat");
      await inputBar.press("ArrowUp");
      await inputBar.expectText(`Other question ${nonce}`);
      await inputBar.clear();

      await chatPage.openSession(main);
      await releaseMockLlmGate(nonce);
      await chatPage.expectCompleteAnswers(1);
      await inputBar.press("ArrowUp");
      await inputBar.expectText(`Main question ${nonce}`);
    } finally {
      await api.deleteChatSession(other);
      await api.deleteChatSession(main);
    }
  }
);

readerTest(
  "the jump button names a new answer, then a waiting question",
  async ({ chatPage, page, nonce }) => {
    const call = `call-${nonce}`;
    await scriptReplies(nonce, [
      { text: LONG_ANSWER },
      { text: `Slow start.\n\n${LONG_ANSWER}`, pause_after_first_chunk: nonce },
      {
        tool_calls: [
          {
            id: call,
            name: "request_user_input",
            arguments: {
              questions: [
                {
                  id: "scope",
                  header: "Scope",
                  question: "Which files should I change?",
                  options: [
                    { label: "All files", description: "Every file." },
                    { label: "Docs only", description: "The docs." },
                  ],
                  multi_select: false,
                },
              ],
            },
          },
        ],
        conditions: { offers: ["request_user_input"] },
      },
      { text: "Done.", conditions: { has_results_for: [call] } },
    ]);
    const { inputBar } = chatPage;
    const newAnswer = chatPage.jumpToLatestButton("New answer");
    await chatPage.goto();
    await inputBar.fill(`First ${nonce}`);
    await inputBar.send();
    await chatPage.expectCompleteAnswers(1);

    await inputBar.fill(`Second ${nonce}`);
    await inputBar.send();
    await expect(chatPage.scrollContainer).toContainText("Slow");
    await chatPage.scrollTo("top");
    // Nothing is new until the run ends.
    await expect(chatPage.scrollToBottomButton).toBeVisible();
    await releaseMockLlmGate(nonce);
    await newAnswer.click();
    await expect(newAnswer).toBeHidden();
    await inputBar.expectIdle();
    // The user has read it.
    await chatPage.scrollTo("top");
    await expect(chatPage.scrollToBottomButton).toBeVisible();
    await expect(newAnswer).toHaveCount(0);

    await chatPage.scrollToBottomButton.click();
    await inputBar.fill(`Third ${nonce}`);
    await inputBar.send();
    const question = new ToolQuestionCard(page);
    await question.expectPending("Which files should I change?");
    await chatPage.scrollTo("top");
    await expect(chatPage.jumpToLatestButton("Question waiting")).toBeVisible();
    await question.choose("Docs only");
    await question.submit();
    await expect(chatPage.jumpToLatestButton("Question waiting")).toHaveCount(
      0
    );
  }
);

readerTest(
  "showing another version of a question ends the edit of its first version",
  async ({ chatPage, nonce }) => {
    await scriptReplies(nonce, [{ text: "Four." }, { text: "Six." }]);
    const { inputBar } = chatPage;
    await chatPage.goto();
    await inputBar.fill(`What is 2+2? ${nonce}`);
    await inputBar.send();
    await chatPage.expectCompleteAnswers(1);
    await chatPage.editHumanMessage(`What is 3+3? ${nonce}`);
    await chatPage.submitHumanMessageEdit();
    await expect(chatPage.aiMessage()).toContainText("Six.");
    await chatPage.expectCompleteAnswers(1);

    await inputBar.fill("My draft");
    await chatPage.startHumanMessageEdit();
    await inputBar.expectText(`What is 3+3? ${nonce}`);
    await chatPage.selectPreviousHumanMessage();
    await expect(chatPage.aiMessage()).toContainText("Four.");
    await expect(chatPage.editMessageBanner).toBeHidden();
    await inputBar.expectText("My draft");
  }
);

readerTest(
  "a chat continues from the preferred answer of two models",
  async ({ chatPage, page, nonce }) => {
    const answer = "Both models agree.";
    await scriptReplies(nonce, [
      { text: answer },
      { text: answer },
      { text: "Continued." },
      { text: "Continued." },
    ]);
    const { inputBar } = chatPage;
    await chatPage.goto();
    await chatPage.addModel(MOCK_LLM_MODELS[1].displayName);
    await inputBar.fill(`Compare ${nonce}`);
    await inputBar.send();
    await expect(
      chatPage.scrollContainer.getByText(answer, { exact: true })
    ).toHaveCount(2);
    await inputBar.expectIdle();

    const preferred = page.waitForResponse((response) =>
      response.url().includes("/api/chat/set-preferred-response")
    );
    // A send without a preference continues from the last answer.
    await chatPage.selectResponseButtons().first().click();
    const { preferred_response_id: preferredId } = (await preferred)
      .request()
      .postDataJSON();
    const sent = page.waitForRequest((request) =>
      request.url().includes("/api/chat/send-chat-message")
    );
    await inputBar.fill(`Continue ${nonce}`);
    await inputBar.send();
    expect((await sent).postDataJSON()).toMatchObject({
      parent_message_id: preferredId,
    });
    await expect(chatPage.scrollContainer).toContainText("Continued.");
  }
);

for (const path of ["/nrf", "/nrf/side-panel"]) {
  readerTest(
    `${path} keeps its composer in step with a streamed answer`,
    async ({ chatPage, page, nonce }) => {
      await scriptReplies(nonce, [
        { text: "First answer." },
        { text: "Second answer.\n\nThe end.", pause_after_first_chunk: nonce },
        { text: "Edited answer." },
      ]);
      const { inputBar } = chatPage;
      await page.goto(path);
      await inputBar.fill(`First ${nonce}`);
      await inputBar.send();
      await chatPage.expectCompleteAnswers(1);
      await inputBar.fill(`Second ${nonce}`);
      await inputBar.send();
      await expect(chatPage.scrollContainer).toContainText("Second");
      await releaseMockLlmGate(nonce);
      await chatPage.expectCompleteAnswers(2);
      await inputBar.press("ArrowUp");
      await inputBar.expectText(`Second ${nonce}`);
      await inputBar.clear();

      await chatPage.scrollTo("top");
      await chatPage.editHumanMessage(`First again ${nonce}`);
      await chatPage.submitHumanMessageEdit();
      await chatPage.expectCompleteAnswers(1);
      await expect(chatPage.aiMessage()).toContainText("Edited answer.");
    }
  );
}
