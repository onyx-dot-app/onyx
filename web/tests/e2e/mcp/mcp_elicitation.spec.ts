import { test, expect, type Page } from "@playwright/test";
import { loginAsWorkerUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  startMockMcpVendor,
  type MockMcpVendor,
} from "@tests/e2e/utils/mcpServer";
import {
  addMockLlmConversation,
  mockLlmNonce,
  mockLlmToolCallReply,
} from "@tests/e2e/utils/mockLlm";
import { qualifiedMcpToolName } from "@tests/e2e/mcp/mcpToolInvocation";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { ToolQuestionCard } from "@tests/e2e/pages/ToolQuestionCard";

const SERVER_NAME = "PW Confirm";
const TOOL_NAME = "send_message";

/**
 * An MCP server that confirms its actions with a form (MCP elicitation): the
 * chat shows the form as a question card that names the server and shows
 * its Markdown message. Allow runs the action once; Decline gives the
 * server's denial and leaves a Declined record. The chats run as a worker
 * user; the admin only sets up the server and the agent.
 */
test.describe("MCP server forms in chat @code-mode", () => {
  test.describe.configure({ mode: "serial" });

  let vendor: MockMcpVendor | null = null;
  let vendorUrl: string;
  let integrationId: number;
  let agentId: number;
  let agentName: string;
  let qualifiedToolName: string;
  const chatSessionIds: string[] = [];

  test.beforeAll(async ({ browser }) => {
    vendor = await startMockMcpVendor();
    vendorUrl = vendor.baseUrl;
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminClient = new OnyxApiClient(adminContext.request);
    const created = await adminClient.createIntegration({
      state: "available",
      name: SERVER_NAME,
      description: "An MCP server that confirms with a form (e2e)",
      auth_mode: "none",
      auth_method: null,
      credential_fields: [],
      header_template: {},
      oauth_client: null,
      config: {
        shape: "mcp_server",
        server_url: `${vendorUrl}/confirm/mcp`,
        transport: "STREAMABLE_HTTP",
      },
    });
    integrationId = created.id;
    await adminClient.refreshIntegrationActions(integrationId);
    // The server confirms, so the action runs without Onyx's approval card.
    await adminClient.setIntegrationActionPolicies(integrationId, {
      [TOOL_NAME]: "allow",
    });
    qualifiedToolName = qualifiedMcpToolName(
      integrationId,
      SERVER_NAME,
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
    await vendor?.stop();
  });

  /** Starts a chat whose agent calls the tool with a new nonce as the
   * message body; the reply that follows the tool's result is `answer`. */
  async function askToSend(
    page: Page
  ): Promise<{ chat: ChatPage; nonce: string; answer: string }> {
    const nonce = mockLlmNonce();
    const callId = `call-${nonce}`;
    const answer = `Finished ${nonce}`;
    await addMockLlmConversation({
      name: `form-${nonce}`,
      conditions: { prompt_contains: [nonce] },
      replies: [
        mockLlmToolCallReply([
          {
            id: callId,
            name: qualifiedToolName,
            arguments: { to: "ann@example.com", body: nonce },
          },
        ]),
        { text: answer, conditions: { has_results_for: [callId] } },
      ],
    });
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
    const response = await page.request.get(`${vendorUrl}/test/status`);
    const rounds: { arguments: { body: string }; ran: boolean }[] = (
      await response.json()
    ).confirm_rounds;
    return rounds.filter((round) => round.arguments.body === nonce && round.ran)
      .length;
  }

  test("Allow once runs the action", async ({ page }) => {
    const { chat, nonce, answer } = await askToSend(page);
    const card = new ToolQuestionCard(page);
    await card.expectForm(SERVER_NAME, "Send a message");
    await card.expectOptions(["Allow once", "Deny"]);

    await card.choose("Allow once");
    await card.submit();

    await expect(chat.answerText(answer)).toBeVisible({ timeout: 60_000 });
    await expect.poll(() => runsOf(page, nonce)).toBe(1);
  });

  test("Decline leaves a Declined record and the action does not run", async ({
    page,
  }) => {
    const { chat, nonce, answer } = await askToSend(page);
    const card = new ToolQuestionCard(page);
    await card.expectForm(SERVER_NAME, "Send a message");

    await card.decline();

    await card.expectRecord("Declined", 60_000);
    await expect(chat.answerText(answer)).toBeVisible({ timeout: 60_000 });
    expect(await runsOf(page, nonce)).toBe(0);
  });
});
