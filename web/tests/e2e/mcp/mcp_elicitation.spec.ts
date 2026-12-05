import { test, expect, type Page } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  startMcpApiKeyServer,
  McpServerProcess,
} from "@tests/e2e/utils/mcpServer";
import {
  addMockLlmConversation,
  getMockLlmConversationRequests,
  CODE_MODE_ENABLED,
  mockLlmNonce,
  mockLlmToolCallReply,
} from "@tests/e2e/utils/mockLlm";
import { qualifiedMcpToolName } from "@tests/e2e/mcp/mcpToolInvocation";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { ToolElicitationCard } from "@tests/e2e/pages/ToolElicitationCard";

const API_KEY = process.env.MCP_API_KEY || "test-api-key-12345";
// A shared mock server gets a query string, so specs that clean up servers by
// URL never delete this spec's server.
const SHARED_SERVER_URL = process.env.MCP_API_KEY_TEST_URL
  ? `${process.env.MCP_API_KEY_TEST_URL}?spec=elicitation`
  : null;
// Asks for the party size and date (mcp_test_server/elicitation_tools.py).
const TOOL_NAME = "book_table";
const QUESTION = "How many people, and when, at Nopa?";

/**
 * An MCP server asks the user for input during a chat tool call. The turn
 * waits on a card that names the server and shows its form. The answer
 * continues the same call, and the reply keeps a record of the answer.
 * Elicitation needs a direct call, so this spec does not run in code mode.
 */
test.describe("MCP elicitation in chat", () => {
  test.describe.configure({ mode: "serial" });
  test.skip(CODE_MODE_ENABLED, "Code mode offers no elicitation");

  let serverProcess: McpServerProcess | null = null;
  let integrationId: number;
  let agentId: number;
  let agentName: string;
  let serverName: string;
  let qualifiedToolName: string;

  test.beforeAll(async ({ browser }) => {
    let serverUrl = SHARED_SERVER_URL;
    if (!serverUrl) {
      serverProcess = await startMcpApiKeyServer({ apiKey: API_KEY });
      serverUrl = `http://${serverProcess.address.host}:${serverProcess.address.port}/mcp`;
    }
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    // afterAll cleans up the IDs set so far; this context closes either way.
    try {
      const adminClient = new OnyxApiClient(adminContext.request);
      serverName = `PW Elicitation Server ${Date.now()}`;
      const created = await adminClient.createIntegration({
        for_organization: true,
        name: serverName,
        description: "MCP server whose tools ask the user for input (e2e)",
        auth_mode: "shared",
        auth_method: "api_key",
        credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
        header_template: { Authorization: "Bearer {api_key}" },
        oauth_client: null,
        config: {
          shape: "mcp_server",
          server_url: serverUrl,
          transport: "STREAMABLE_HTTP",
        },
      });
      integrationId = created.id;
      const connect = await adminContext.request.put(
        `/api/admin/integrations/${integrationId}/organization-connection`,
        { data: { fields: { api_key: API_KEY } } }
      );
      expect(connect.ok(), await connect.text()).toBeTruthy();
      const { actions } =
        await adminClient.refreshIntegrationActions(integrationId);
      if (!actions.some((action) => action.key === TOOL_NAME)) {
        throw new Error(
          `Missing ${TOOL_NAME}. Saw: ${actions.map((a) => a.key).join(", ")}`
        );
      }
      // The call runs with no approval card, so only the server's form asks.
      await adminClient.setIntegrationActionPolicies(integrationId, {
        [TOOL_NAME]: "allow",
      });
      qualifiedToolName = qualifiedMcpToolName(
        integrationId,
        serverName,
        TOOL_NAME
      );
      agentName = `PW Elicitation Agent ${Date.now()}`;
      agentId = await adminClient.createAgentWithIntegrations(agentName, [
        integrationId,
      ]);
    } finally {
      await adminContext.close();
    }
  });

  test.afterAll(async ({ browser }) => {
    // Each step runs even when an earlier one fails.
    try {
      const adminContext = await browser.newContext({
        storageState: "admin_auth.json",
      });
      try {
        const adminClient = new OnyxApiClient(adminContext.request);
        await Promise.allSettled([
          agentId ? adminClient.deleteAgent(agentId) : undefined,
          integrationId
            ? adminClient.deleteIntegration(integrationId)
            : undefined,
        ]);
      } finally {
        await adminContext.close();
      }
    } finally {
      await serverProcess?.stop();
    }
  });

  /** Script a turn that calls the tool, then answers once it has a result. */
  async function askToBook(
    page: Page
  ): Promise<{ answer: string; conversation: string; callId: string }> {
    const nonce = mockLlmNonce();
    const callId = `call-${nonce}`;
    const answer = `Done ${nonce}`;
    const conversation = `elicitation-${nonce}`;
    await addMockLlmConversation({
      name: conversation,
      conditions: { prompt_contains: [nonce] },
      replies: [
        mockLlmToolCallReply([
          {
            id: callId,
            name: qualifiedToolName,
            arguments: { restaurant: "Nopa" },
          },
        ]),
        { text: answer, conditions: { has_results_for: [callId] } },
      ],
    });
    const chat = new ChatPage(page);
    await chat.gotoAgent(agentId, agentName);
    await chat.inputBar.fill(`Book Nopa ${nonce}`);
    await chat.inputBar.send();
    return { answer, conversation, callId };
  }

  async function toolResult(
    conversation: string,
    callId: string
  ): Promise<string | undefined> {
    const requests = await getMockLlmConversationRequests(conversation);
    return requests
      .flatMap((request) => request.messages)
      .find(
        (message) => message.role === "tool" && message.tool_call_id === callId
      )?.content;
  }

  test("A filled form continues the call", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const { answer, conversation, callId } = await askToBook(page);

    const card = new ToolElicitationCard(page);
    await card.expectPending(serverName, QUESTION);

    await test.step("an empty required field stops the submit", async () => {
      await card.submit();
      await card.expectRequired(2);
    });

    await card.fill("Date", "2026-12-24");
    await card.fill("Party size", "2");
    await card.submit();

    await card.expectRecord(`Sent the form to ${serverName}`);
    const chat = new ChatPage(page);
    await chat.expectLatestReplyComplete();
    await expect(chat.answerText(answer)).toBeVisible();
    expect(await toolResult(conversation, callId)).toContain(
      "Booked Nopa for 2 on 2026-12-24"
    );

    await chat.reload();
    await card.expectRecord(`Sent the form to ${serverName}`);
  });

  test("Decline tells the server no", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const { answer, conversation, callId } = await askToBook(page);

    const card = new ToolElicitationCard(page);
    await card.expectPending(serverName, QUESTION);
    await card.decline();

    await card.expectRecord(`Declined the request of ${serverName}`);
    const chat = new ChatPage(page);
    await chat.expectLatestReplyComplete();
    await expect(chat.answerText(answer)).toBeVisible();
    expect(await toolResult(conversation, callId)).toContain(
      "The user chose decline; nothing was booked."
    );
  });
});
