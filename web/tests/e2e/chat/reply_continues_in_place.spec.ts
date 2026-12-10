import { test, expect, type Page } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  startMcpApiKeyServer,
  type McpServerProcess,
} from "@tests/e2e/utils/mcpServer";
import {
  addMockLlmConversation,
  mockLlmNonce,
  mockLlmToolCallReply,
  type MockLlmReply,
} from "@tests/e2e/utils/mockLlm";
import { qualifiedMcpToolName } from "@tests/e2e/mcp/mcpToolInvocation";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { ToolApprovalCard } from "@tests/e2e/pages/ToolApprovalCard";
import { ToolQuestionCard } from "@tests/e2e/pages/ToolQuestionCard";

const API_KEY = process.env.MCP_API_KEY || "test-api-key-12345";
// A shared mock server gets a query string, so specs that clean up servers by
// URL never delete this spec's server.
const SHARED_SERVER_URL = process.env.MCP_API_KEY_TEST_URL
  ? `${process.env.MCP_API_KEY_TEST_URL}?spec=reply-continues-in-place`
  : null;
const QUESTION_TOOL = "request_user_input";

/**
 * A reply that waits for the user parks, and its stream ends. After the
 * user's decision or answers, the reply continues in a new stream, which
 * first replays the saved reply. The steps that the reply shows stay the same
 * elements, so they keep their state and do not show again, and the replay
 * shows nothing twice.
 */
test.describe("A reply continues in place after the user answers @code-mode", () => {
  let approvalServer: McpServerProcess | null = null;
  const integrationIds: number[] = [];
  let agentId: number;
  let agentName: string;
  let approvalTool: string;
  let approvalHeadline: string;

  test.beforeAll(async ({ browser }) => {
    let serverUrl = SHARED_SERVER_URL;
    if (!serverUrl) {
      approvalServer = await startMcpApiKeyServer({ apiKey: API_KEY });
      serverUrl = `http://${approvalServer.address.host}:${approvalServer.address.port}/mcp`;
    }
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const admin = new OnyxApiClient(adminContext.request);
    const stamp = Date.now();

    const approvalName = `PW Resume Approval ${stamp}`;
    const approval = await admin.createIntegration({
      state: "available",
      name: approvalName,
      description: "MCP server whose tools ask for approval (e2e)",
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
    integrationIds.push(approval.id);
    const connect = await adminContext.request.put(
      `/api/admin/integrations/${approval.id}/organization-connection`,
      { data: { fields: { api_key: API_KEY } } }
    );
    expect(connect.ok(), await connect.text()).toBeTruthy();
    // An Available integration is on for a user who turns it on.
    await admin.setIntegrationEnabled(approval.id, true);
    const { actions } = await admin.refreshIntegrationActions(approval.id);
    const tool = actions.find((action) => action.key === "tool_0");
    if (!tool) throw new Error("The approval server has no tool_0");
    approvalHeadline = `${tool.display_name} in ${approvalName}`;
    approvalTool = qualifiedMcpToolName(approval.id, approvalName, "tool_0");

    agentName = `PW Resume Agent ${stamp}`;
    agentId = await admin.createAgentWithIntegrations(
      agentName,
      integrationIds
    );
    await adminContext.close();
  });

  test.afterAll(async ({ browser }) => {
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const admin = new OnyxApiClient(adminContext.request);
    if (agentId) await admin.deleteAgent(agentId);
    for (const id of integrationIds) await admin.deleteIntegration(id);
    await adminContext.close();
    await approvalServer?.stop();
  });

  /**
   * Sends a message whose reply thinks, makes `call`, and answers once the
   * call has a result. Returns the chat and the answer.
   */
  async function send(
    page: Page,
    call: (callId: string) => MockLlmReply
  ): Promise<{ chat: ChatPage; answer: string }> {
    const nonce = mockLlmNonce();
    const callId = `call-${nonce}`;
    const answer = `Finished ${nonce}`;
    await addMockLlmConversation({
      name: `resume-${nonce}`,
      conditions: { prompt_contains: [nonce] },
      replies: [
        { ...call(callId), reasoning: `Thinking about ${nonce}` },
        { text: answer, conditions: { has_results_for: [callId] } },
      ],
    });
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const chat = new ChatPage(page);
    await chat.gotoAgent(agentId, agentName);
    await chat.inputBar.fill(`Go ${nonce}`);
    await chat.inputBar.send();
    return { chat, answer };
  }

  test("after an approval", async ({ page }) => {
    const { chat, answer } = await send(page, (id) =>
      mockLlmToolCallReply([
        { id, name: approvalTool, arguments: { name: "Ann" } },
      ])
    );
    const card = new ToolApprovalCard(page);
    await expect(card.approveButton).toBeVisible({ timeout: 30_000 });
    // The reply parks: its stream ends and the chat takes input.
    await chat.inputBar.expectIdle();
    await chat.markFirstRunStep();

    await card.approve();

    await chat.expectAnswerParagraph(answer);
    await chat.expectFirstRunStepKept();
    await chat.expectRunStepsShownOnce();
    await card.expectApproved(approvalHeadline);
    await expect(card.cards).toHaveCount(1);
  });

  test("after a question", async ({ page }) => {
    const { chat, answer } = await send(page, (id) => ({
      tool_calls: [
        {
          id,
          name: QUESTION_TOOL,
          arguments: {
            questions: [
              {
                id: "scope",
                header: "Scope",
                question: "Which files should I change?",
                options: [
                  { label: "All files", description: "Choose All files." },
                  { label: "Docs only", description: "Choose Docs only." },
                ],
                multi_select: false,
              },
            ],
          },
        },
      ],
      conditions: { offers: [QUESTION_TOOL] },
    }));
    const card = new ToolQuestionCard(page);
    await card.expectPending("Which files should I change?");
    await chat.inputBar.expectIdle();
    await chat.markFirstRunStep();

    await card.choose("Docs only");
    await card.submit();

    await chat.expectAnswerParagraph(answer);
    await chat.expectFirstRunStepKept();
    await chat.expectRunStepsShownOnce();
    await card.expectRecord("Answered 1 question");
    await expect(card.records).toHaveCount(1);
  });
});
