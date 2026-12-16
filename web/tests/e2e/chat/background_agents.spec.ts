import { test, expect } from "@tests/e2e/chat/fixtures";
import {
  addMockLlmConversation,
  getMockLlmConversationRequests,
  mockLlmNonce,
  MOCK_LLM_DEFAULT_RESPONSE,
  releaseMockLlmGate,
} from "@tests/e2e/utils/mockLlm";

test("separate background results reach an idle chat and survive reload @code-mode", async ({
  api,
  chatPage,
  page,
}) => {
  const nonce = mockLlmNonce();
  const gateId = mockLlmNonce();
  const secondGateId = mockLlmNonce();
  const firstReplyGateId = mockLlmNonce();
  const secondReplyGateId = mockLlmNonce();
  const question = `Research in the background. ${nonce}`;
  const childTask = `Find the answer. ${gateId}`;
  const secondChildTask = `Verify the answer. ${secondGateId}`;
  const initialAnswer = "Research is running in the background.";
  const firstAnswer = "The first researcher found forty-two.";
  const finalAnswer = "Verified research answer: forty-two.";
  await addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [question] },
    replies: [
      {
        tool_calls: [
          {
            id: "spawn-research",
            name: "spawn_agent",
            arguments: {
              task_name: "research",
              message: childTask,
            },
          },
          {
            id: "spawn-verification",
            name: "spawn_agent",
            arguments: {
              task_name: "verification",
              message: secondChildTask,
            },
          },
        ],
      },
      {
        text: initialAnswer,
        conditions: {
          has_results_for: ["spawn-research", "spawn-verification"],
        },
      },
      {
        text: firstAnswer,
        pause_after_first_chunk: firstReplyGateId,
        conditions: { prompt_contains: ["Private child result: forty-two."] },
      },
      {
        text: finalAnswer,
        pause_after_first_chunk: secondReplyGateId,
        conditions: { prompt_contains: ["Private child result: verified."] },
      },
    ],
  });
  await addMockLlmConversation({
    name: secondGateId,
    conditions: { prompt_contains: [secondChildTask] },
    replies: [
      {
        text: "Private child result: verified.",
        pause_after_first_chunk: secondGateId,
      },
    ],
  });
  await addMockLlmConversation({
    name: gateId,
    conditions: { prompt_contains: [childTask] },
    replies: [
      {
        text: "Private child result: forty-two.",
        pause_after_first_chunk: gateId,
      },
    ],
  });
  let sessionId: string | null = null;
  try {
    await chatPage.goto();
    await chatPage.inputBar.fill(question);
    const created = page.waitForResponse((response) =>
      response.url().endsWith("/chat/create-chat-session")
    );
    await chatPage.inputBar.send();
    const session: { chat_session_id: string } = await (await created).json();
    sessionId = session.chat_session_id;
    await expect(chatPage.scrollContainer).toContainText(initialAnswer);
    await expect(chatPage.stopAgentButtons.first()).toBeVisible();
    await chatPage.editHumanMessage("Use a separate branch without research.");
    await chatPage.submitHumanMessageEdit();
    await expect(chatPage.scrollContainer).toContainText(
      MOCK_LLM_DEFAULT_RESPONSE
    );
    await expect(chatPage.stopAgentButtons).toHaveCount(0);
    await chatPage.selectPreviousHumanMessage();
    await expect(chatPage.scrollContainer).toContainText(initialAnswer);
    await expect(chatPage.stopAgentButtons.first()).toBeVisible();
    await releaseMockLlmGate(gateId);
    await releaseMockLlmGate(firstReplyGateId);
    await chatPage.expectAnswerParagraph(firstAnswer);
    await expect(chatPage.stopAgentButtons.first()).toBeVisible();
    await releaseMockLlmGate(secondGateId);
    await releaseMockLlmGate(secondReplyGateId);
    await chatPage.expectAnswerParagraph(finalAnswer);
    await expect(chatPage.stopAgentButtons).toHaveCount(0);
    await expect(chatPage.agentResultsFollowUps).toHaveCount(2);
    await chatPage.reload();
    await chatPage.expectAnswerParagraph(initialAnswer);
    await chatPage.expectAnswerParagraph(firstAnswer);
    await chatPage.expectAnswerParagraph(finalAnswer);
    await expect(chatPage.agentResultsFollowUps).toHaveCount(2);
    await expect(chatPage.stopAgentButtons).toHaveCount(0);
    await expect(chatPage.scrollContainer).not.toContainText(
      "Private child result:"
    );
  } finally {
    await releaseMockLlmGate(gateId);
    await releaseMockLlmGate(secondGateId);
    await releaseMockLlmGate(firstReplyGateId);
    await releaseMockLlmGate(secondReplyGateId);
    if (sessionId) await api.deleteChatSession(sessionId);
  }
});

test("Stop on an agent in the activity menu ends its work @code-mode", async ({
  api,
  chatPage,
  page,
}) => {
  const nonce = mockLlmNonce();
  const gateId = mockLlmNonce();
  const question = `Research in the background. ${nonce}`;
  const childTask = `Find the answer. ${gateId}`;
  await addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [question] },
    replies: [
      {
        tool_calls: [
          {
            id: "spawn-research",
            name: "spawn_agent",
            arguments: { task_name: "research", message: childTask },
          },
        ],
      },
      {
        text: "Research is running in the background.",
        conditions: { has_results_for: ["spawn-research"] },
      },
    ],
  });
  await addMockLlmConversation({
    name: gateId,
    conditions: { prompt_contains: [childTask] },
    replies: [
      {
        text: "Private child result: forty-two.",
        pause_after_first_chunk: gateId,
      },
    ],
  });
  let sessionId: string | null = null;
  try {
    await chatPage.goto();
    await chatPage.inputBar.fill(question);
    const created = page.waitForResponse((response) =>
      response.url().endsWith("/chat/create-chat-session")
    );
    await chatPage.inputBar.send();
    const session: { chat_session_id: string } = await (await created).json();
    sessionId = session.chat_session_id;
    await expect(chatPage.stopAgentButtons.first()).toBeVisible();
    // Stop only after the child reaches the model, so its late result is real.
    await expect
      .poll(async () => (await getMockLlmConversationRequests(gateId)).length)
      .toBeGreaterThan(0);
    const stopped = page.waitForResponse((response) =>
      response.url().endsWith(`/chat-session/${sessionId}/stop-subagents`)
    );
    await chatPage.stopAgent("research");
    expect((await stopped).ok()).toBe(true);
    // The released child can finish its reply; Stop must still drop its result.
    await releaseMockLlmGate(gateId);
    await expect(chatPage.stopAgentButtons).toHaveCount(0);
    await chatPage.reload();
    await expect(chatPage.stopAgentButtons).toHaveCount(0);
    await expect(chatPage.agentResultsFollowUps).toHaveCount(0);
    await expect(chatPage.scrollContainer).not.toContainText(
      "Private child result:"
    );
  } finally {
    await releaseMockLlmGate(gateId);
    if (sessionId) await api.deleteChatSession(sessionId);
  }
});

test("a root that waits for its agents answers their results once @code-mode", async ({
  api,
  chatPage,
  page,
}) => {
  const nonce = mockLlmNonce();
  const gateId = mockLlmNonce();
  const secondGateId = mockLlmNonce();
  const question = `Research and verify, then answer once. ${nonce}`;
  const childTask = `Find the answer. ${gateId}`;
  const secondChildTask = `Verify the answer. ${secondGateId}`;
  const status = "Both agents are working; I will answer when they finish.";
  const finalAnswer = "Combined answer: forty-two, verified.";
  await addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [question] },
    replies: [
      {
        tool_calls: [
          {
            id: "spawn-research",
            name: "spawn_agent",
            arguments: { task_name: "research", message: childTask },
          },
          {
            id: "spawn-verification",
            name: "spawn_agent",
            arguments: { task_name: "verification", message: secondChildTask },
          },
        ],
      },
      {
        text: status,
        tool_calls: [{ id: "wait", name: "wait_agent", arguments: {} }],
        conditions: {
          has_results_for: ["spawn-research", "spawn-verification"],
        },
      },
      {
        text: finalAnswer,
        conditions: {
          prompt_contains: [
            "Private child result: forty-two.",
            "Private child result: verified.",
          ],
        },
      },
    ],
  });
  // The researcher lists agents before it answers, so the test can see it
  // reach its last step.
  await addMockLlmConversation({
    name: gateId,
    conditions: { prompt_contains: [childTask] },
    replies: [
      {
        text: "Checking the team.",
        tool_calls: [
          { id: "research-list", name: "list_agents", arguments: {} },
        ],
        pause_after_first_chunk: gateId,
      },
      {
        text: "Private child result: forty-two.",
        conditions: { has_results_for: ["research-list"] },
      },
    ],
  });
  await addMockLlmConversation({
    name: secondGateId,
    conditions: { prompt_contains: [secondChildTask] },
    replies: [
      {
        text: "Private child result: verified.",
        pause_after_first_chunk: secondGateId,
      },
    ],
  });
  let sessionId: string | null = null;
  try {
    await chatPage.goto();
    await chatPage.inputBar.fill(question);
    const created = page.waitForResponse((response) =>
      response.url().endsWith("/chat/create-chat-session")
    );
    await chatPage.inputBar.send();
    const session: { chat_session_id: string } = await (await created).json();
    sessionId = session.chat_session_id;
    // The wait ends the turn with the status; the agents keep working.
    await chatPage.expectAnswerParagraph(status);
    await expect(chatPage.stopAgentButtons.first()).toBeVisible();
    await releaseMockLlmGate(gateId);
    await expect
      .poll(async () => (await getMockLlmConversationRequests(gateId)).length)
      .toBe(2);
    // The researcher has answered; the wait holds its result for verification.
    await expect(chatPage.stopAgentButtons.first()).toBeVisible();
    await expect(chatPage.agentResultsFollowUps).toHaveCount(0);
    await releaseMockLlmGate(secondGateId);
    await chatPage.expectAnswerParagraph(finalAnswer);
    await expect(chatPage.stopAgentButtons).toHaveCount(0);
    await expect(chatPage.agentResultsFollowUps).toHaveCount(1);
    await chatPage.reload();
    await chatPage.expectAnswerParagraph(status);
    await chatPage.expectAnswerParagraph(finalAnswer);
    await expect(chatPage.agentResultsFollowUps).toHaveCount(1);
    expect((await getMockLlmConversationRequests(nonce)).length).toBe(3);
  } finally {
    await releaseMockLlmGate(gateId);
    await releaseMockLlmGate(secondGateId);
    if (sessionId) await api.deleteChatSession(sessionId);
  }
});

test("subagent cards with long tasks stay inside their group @code-mode", async ({
  api,
  chatPage,
  page,
}) => {
  const nonce = mockLlmNonce();
  const question = `Research in the background. ${nonce}`;
  const longTask = (topic: string) =>
    `Find what Onyx shipped in calendar 2025 for ${topic}, from primary GitHub release notes, tags and official changelogs, with each version and its date. ${nonce}`;
  const answer = "Research is running in the background.";
  const tasks = [
    { id: "spawn-timeline", name: "release timeline", topic: "releases" },
    { id: "spawn-chat", name: "chat enhancements", topic: "chat and search" },
  ];
  await addMockLlmConversation({
    name: nonce,
    conditions: { prompt_contains: [question] },
    replies: [
      {
        tool_calls: tasks.map(({ id, name, topic }) => ({
          id,
          name: "spawn_agent",
          arguments: { task_name: name, message: longTask(topic) },
        })),
      },
      {
        text: answer,
        conditions: { has_results_for: tasks.map(({ id }) => id) },
      },
    ],
  });
  for (const { topic } of tasks)
    await addMockLlmConversation({
      name: `${nonce}-${topic}`,
      conditions: { prompt_contains: [longTask(topic)] },
      replies: [{ text: "Private child result." }],
    });
  let sessionId: string | null = null;
  try {
    await chatPage.goto();
    await chatPage.inputBar.fill(question);
    const created = page.waitForResponse((response) =>
      response.url().endsWith("/chat/create-chat-session")
    );
    await chatPage.inputBar.send();
    const session: { chat_session_id: string } = await (await created).json();
    sessionId = session.chat_session_id;
    await chatPage.expectAnswerParagraph(answer);
    await chatPage.scrollContainer
      .getByRole("button", { name: `Expand ${tasks.length} subagents` })
      .click();
    const cards = chatPage.scrollContainer.locator("[data-subagent-card]");
    await expect(cards).toHaveCount(tasks.length);
    const messageBox = await chatPage.aiMessages
      .filter({ has: page.locator("[data-subagent-card]") })
      .boundingBox();
    expect(messageBox).not.toBeNull();
    for (const card of await cards.all()) {
      const cardBox = await card.boundingBox();
      expect(cardBox).not.toBeNull();
      expect(cardBox!.x + cardBox!.width).toBeLessThanOrEqual(
        messageBox!.x + messageBox!.width
      );
    }
  } finally {
    if (sessionId) await api.deleteChatSession(sessionId);
  }
});
