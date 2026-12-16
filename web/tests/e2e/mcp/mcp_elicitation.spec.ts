import { test, expect, type Page } from "@tests/e2e/fixtures/base";
import { loginAsWorkerUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  MCP_CONFIRM_SERVER_NAME,
  startMcpConfirmServer,
  type McpServerProcess,
} from "@tests/e2e/utils/mcpServer";
import {
  addMockLlmConversation,
  mockLlmNonce,
  releaseMockLlmGate,
  getMockLlmConversationRequests,
  mockLlmToolCallReply,
} from "@tests/e2e/utils/mockLlm";
import {
  mcpToolAction,
  qualifiedMcpToolName,
} from "@tests/e2e/mcp/mcpToolInvocation";
import { startNewChat } from "@tests/e2e/utils/chatActions";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { ToolQuestionCard } from "@tests/e2e/pages/ToolQuestionCard";

const TOOL_NAME = "send_message";
const MCP_CONFIRM_TEST_URL = process.env.MCP_CONFIRM_TEST_URL;

/**
 * An MCP server that confirms its actions with a form (MCP elicitation): the
 * chat shows the form as a question card that names the server and shows
 * its Markdown message. Allow runs the action once; Decline gives the
 * server's denial, and the action does not run. The chats run as a worker
 * user; the admin only sets up the server and the agent.
 */
test.describe("MCP server forms in chat @code-mode", () => {
  test.describe.configure({ mode: "serial" });

  let serverProcess: McpServerProcess | null = null;
  let serverUrl: string;
  let integrationId: number;
  const integrationName = `PW Confirm ${Date.now()}`;
  let agentId: number;
  let agentName: string;
  let qualifiedToolName: string;
  const chatSessionIds: string[] = [];

  test.beforeAll(async ({ browser }) => {
    if (MCP_CONFIRM_TEST_URL) {
      serverUrl = MCP_CONFIRM_TEST_URL.replace(/\/$/, "");
    } else {
      serverProcess = await startMcpConfirmServer();
      serverUrl = `http://${serverProcess.address.host}:${serverProcess.address.port}`;
    }
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminClient = new OnyxApiClient(adminContext.request);
    const created = await adminClient.createIntegration({
      name: integrationName,
      description: "An MCP server that confirms with a form (e2e)",
      auth_mode: "none",
      auth_method: null,
      credential_fields: [],
      header_template: {},
      oauth_client: null,
      config: {
        shape: "mcp_server",
        server_url: `${serverUrl}/mcp`,
        transport: "STREAMABLE_HTTP",
      },
    });
    integrationId = created.id;
    await adminClient.setIntegrationAvailability(integrationId, "available");
    const { actions } =
      await adminClient.refreshIntegrationActions(integrationId);
    // The server confirms, so the action runs without Onyx's approval card.
    await adminClient.setIntegrationActionPolicies(integrationId, {
      [mcpToolAction(actions, TOOL_NAME).id]: "allow",
    });
    qualifiedToolName = qualifiedMcpToolName(
      MCP_CONFIRM_SERVER_NAME,
      TOOL_NAME
    );
    agentName = `PW Form Agent ${Date.now()}`;
    agentId = await adminClient.createAgentWithIntegrations(
      agentName,
      [integrationId],
      { isPublic: true }
    );
    await adminContext.close();
  });

  test.beforeEach(async ({ page }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
  });

  test.afterAll(async ({ browser }, workerInfo) => {
    const workerContext = await browser.newContext();
    const workerPage = await workerContext.newPage();
    await loginAsWorkerUser(workerPage, workerInfo.workerIndex);
    const workerClient = new OnyxApiClient(workerPage.request);
    for (const id of chatSessionIds) await workerClient.deleteChatSession(id);
    await workerContext.close();

    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminClient = new OnyxApiClient(adminContext.request);
    if (agentId) await adminClient.deleteAgent(agentId);
    if (integrationId) await adminClient.deleteIntegration(integrationId);
    await adminContext.close();
    await serverProcess?.stop();
  });

  /** Scripts a tool call with a new nonce as the
   * message body; the reply that follows the tool's result is `answer`. */
  async function scriptForm(gate?: string) {
    const nonce = mockLlmNonce();
    const callId = `call-${nonce}`;
    const answer = `Finished ${nonce}`;
    await addMockLlmConversation({
      name: `form-${nonce}`,
      conditions: { prompt_contains: [nonce] },
      replies: [
        {
          ...mockLlmToolCallReply([
            {
              id: callId,
              name: qualifiedToolName,
              arguments: { to: "ann@example.com", body: nonce },
            },
          ]),
          ...(gate && {
            text: "Preparing the message for Ann.",
            pause_after_first_chunk: gate,
          }),
        },
        { text: answer, conditions: { has_results_for: [callId] } },
      ],
    });
    return { nonce, answer };
  }

  async function askToSend(page: Page) {
    const { nonce, answer } = await scriptForm();
    const chat = new ChatPage(page);
    await chat.gotoAgent(agentId, agentName);
    await chat.inputBar.fill(`Email Ann ${nonce}`);
    await chat.inputBar.send();
    await page.waitForURL(/chatId=/);
    chatSessionIds.push(chat.currentSessionId());
    return { chat, nonce, answer };
  }

  /** How many requests of this test's tool call ran the action. */
  async function runsOf(page: Page, nonce: string): Promise<number> {
    const response = await page.request.get(`${serverUrl}/test/status`);
    const rounds: { arguments: { body: string }; ran: boolean }[] = (
      await response.json()
    ).confirm_rounds;
    return rounds.filter((round) => round.arguments.body === nonce && round.ran)
      .length;
  }

  // Headless Chromium keeps background pages visible after bringToFront().
  async function setTabHidden(page: Page, hidden: boolean) {
    await page.evaluate((hidden) => {
      Object.defineProperties(document, {
        hidden: { configurable: true, value: hidden },
        visibilityState: {
          configurable: true,
          value: hidden ? "hidden" : "visible",
        },
      });
      document.dispatchEvent(new Event("visibilitychange"));
    }, hidden);
  }

  test("first message stays visible when the form arrives", async ({
    page,
  }) => {
    await new OnyxApiClient(page.request).setIntegrationEnabled(
      integrationId,
      true
    );
    const chat = new ChatPage(page);
    await chat.goto();
    // Re-render the route after navigation, before the server saves the first
    // turn. An unused preload here would hold the empty chat until the form.
    await page.route(
      "**/api/chat/send-chat-message",
      async (route) => {
        const { chat_session_id } = route.request().postDataJSON();
        const navigation = page.waitForResponse(
          (response) =>
            new URL(response.url()).searchParams.get("chatId") ===
              chat_session_id &&
            response.headers()["content-type"]?.includes("text/x-component") ===
              true
        );
        await page.evaluate(() => {
          const { next } = window as typeof window & {
            next: { router: { refresh: () => void } };
          };
          next.router.refresh();
        });
        await (await navigation).finished();
        await route.continue();
      },
      { times: 1 }
    );
    const gate = mockLlmNonce();
    const { nonce } = await scriptForm(gate);
    try {
      await chat.inputBar.fill(`Email Ann ${nonce}`);
      await chat.inputBar.send();
      await page.waitForURL(/chatId=/);
      const id = chat.currentSessionId();
      chatSessionIds.push(id);
      await expect
        .poll(() => getMockLlmConversationRequests(`form-${nonce}`))
        .toHaveLength(1);
      await expect(chat.humanMessage()).toContainText(nonce);
      await setTabHidden(page, true);
    } finally {
      await releaseMockLlmGate(gate);
    }
    const card = new ToolQuestionCard(page);
    await card.expectForm(integrationName, "Send a message");
    await setTabHidden(page, false);
    await chat.inputBar.expectIdle();
    await expect(chat.humanMessage()).toBeInViewport();
    await expect(chat.humanMessage()).toContainText(nonce);
    await card.expectForm(integrationName, "Send a message");
  });

  test("a send during a history refresh picks up a form answered in another tab", async ({
    page,
  }) => {
    const chat = new ChatPage(page);
    await chat.gotoAgent(agentId, agentName);
    await chat.inputBar.fill("Hello");
    await chat.inputBar.send();
    await chat.expectCompleteAnswers(1);
    const id = chat.currentSessionId();
    chatSessionIds.push(id);

    // Reopen the cached conversation and hold its old page until the send starts.
    await startNewChat(page);
    const history = Promise.withResolvers<void>();
    const url = `**/api/chat/get-chat-session/${id}*`;
    await page.route(
      url,
      async (route) => {
        const response = await route.fetch();
        await history.promise;
        await route.fulfill({ response });
      },
      { times: 1 }
    );
    const loading = page.waitForRequest(url);
    await chat.goBackToSession(id);
    await loading;
    const gate = mockLlmNonce();
    const { nonce, answer } = await scriptForm(gate);
    try {
      await chat.inputBar.fill(`Email Ann ${nonce}`);
      await chat.inputBar.send();
      await expect
        .poll(() => getMockLlmConversationRequests(`form-${nonce}`))
        .toHaveLength(1);
      const other = await page.context().newPage();
      await setTabHidden(page, true);
      history.resolve();
      await releaseMockLlmGate(gate);
      const card = new ToolQuestionCard(page);
      await card.expectForm(integrationName, "Send a message");
      const otherChat = new ChatPage(other);
      await otherChat.goto(id);
      const otherCard = new ToolQuestionCard(other);
      await otherCard.expectForm(integrationName, "Send a message");
      await otherCard.decline();
      await expect(otherChat.answerText(answer, 1)).toBeVisible({
        timeout: 60000,
      });
      await setTabHidden(page, false);
      await expect(card.card).toBeHidden({ timeout: 30000 });
      await expect(chat.answerText(answer, 1)).toBeVisible();
    } finally {
      history.resolve();
      await releaseMockLlmGate(gate);
    }
  });

  test("Allow once runs the action", async ({ page }) => {
    const { chat, nonce, answer } = await askToSend(page);
    const card = new ToolQuestionCard(page);
    await card.expectForm(integrationName, "Send a message");
    await card.expectOptions(["Allow once", "Deny"]);

    await card.choose("Allow once");
    await card.submit();

    await expect(chat.answerText(answer)).toBeVisible({ timeout: 60_000 });
    await expect.poll(() => runsOf(page, nonce)).toBe(1);
  });

  test("Decline does not run the action", async ({ page }) => {
    const { chat, nonce, answer } = await askToSend(page);
    const card = new ToolQuestionCard(page);
    await card.expectForm(integrationName, "Send a message");

    await card.decline();

    await expect(chat.answerText(answer)).toBeVisible({ timeout: 60_000 });
    expect(await runsOf(page, nonce)).toBe(0);
  });
});
