import { test, expect, type Page } from "@playwright/test";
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
 * server's denial and leaves a Declined record.
 */
test.describe("MCP server forms in chat @code-mode", () => {
  test.describe.configure({ mode: "serial" });

  let vendor: MockMcpVendor | null = null;
  let vendorUrl: string;
  let integrationId: number;
  let agentId: number;
  let agentName: string;
  let qualifiedToolName: string;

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
    agentId = await adminClient.createAgentWithIntegrations(agentName, [
      integrationId,
    ]);
    await adminContext.close();
  });

  test.afterAll(async ({ browser }) => {
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminClient = new OnyxApiClient(adminContext.request);
    if (agentId) await adminClient.deleteAgent(agentId);
    if (integrationId) await adminClient.deleteIntegration(integrationId);
    await adminContext.close();
    await vendor?.stop();
  });

  async function askToSend(page: Page): Promise<string> {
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
    return answer;
  }

  async function confirmRounds(page: Page): Promise<{ ran: boolean }[]> {
    const response = await page.request.get(`${vendorUrl}/test/status`);
    return (await response.json()).confirm_rounds;
  }

  test("Allow once runs the action", async ({ page }) => {
    const answer = await askToSend(page);
    const card = new ToolQuestionCard(page);
    await card.expectForm(SERVER_NAME, "Send a message");
    await card.expectOptions(["Allow once", "Deny"]);

    await card.choose("Allow once");
    await card.submit();

    await expect(page.getByText(answer, { exact: true })).toBeVisible({
      timeout: 60_000,
    });
    await expect
      .poll(async () => (await confirmRounds(page)).some((round) => round.ran))
      .toBe(true);
  });

  test("Decline leaves a Declined record and the action does not run", async ({
    page,
  }) => {
    const before = (await confirmRounds(page)).filter(
      (round) => round.ran
    ).length;
    const answer = await askToSend(page);
    const card = new ToolQuestionCard(page);
    await card.expectForm(SERVER_NAME, "Send a message");

    await card.decline();

    await card.expectRecord("Declined", 60_000);
    await expect(page.getByText(answer, { exact: true })).toBeVisible({
      timeout: 60_000,
    });
    expect(
      (await confirmRounds(page)).filter((round) => round.ran)
    ).toHaveLength(before);
  });
});
