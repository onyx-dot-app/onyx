import { test, expect } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  startMcpApiKeyServer,
  McpServerProcess,
} from "@tests/e2e/utils/mcpServer";
import { addMockLlmConversation, mockLlmNonce } from "@tests/e2e/utils/mockLlm";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { McpContextMenu } from "@tests/e2e/pages/McpContextMenu";

const API_KEY = process.env.MCP_API_KEY || "test-api-key-12345";
// A shared mock server gets a query string, so specs that clean up servers by
// URL never delete this spec's server.
const SHARED_SERVER_URL = process.env.MCP_API_KEY_TEST_URL
  ? `${process.env.MCP_API_KEY_TEST_URL}?spec=chat-context`
  : null;

/**
 * The attach menu reads an MCP server's resources, templates and prompts
 * with the user's credentials. A resource becomes an attached file, and a
 * prompt puts its text in the composer. The model gets both with the
 * message.
 */
test.describe("MCP resources and prompts in chat", () => {
  test.describe.configure({ mode: "serial" });

  let serverProcess: McpServerProcess | null = null;
  let integrationId: number;
  let agentId: number;
  let agentName: string;
  let serverName: string;

  test.beforeAll(async ({ browser }) => {
    let serverUrl = SHARED_SERVER_URL;
    if (!serverUrl) {
      serverProcess = await startMcpApiKeyServer({ apiKey: API_KEY });
      serverUrl = `http://${serverProcess.address.host}:${serverProcess.address.port}/mcp`;
    }
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminClient = new OnyxApiClient(adminContext.request);
    serverName = `PW Context Server ${Date.now()}`;
    const created = await adminClient.createIntegration({
      for_organization: true,
      name: serverName,
      description: "MCP server with resources and prompts (e2e)",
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
    agentName = `PW Context Agent ${Date.now()}`;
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
    await serverProcess?.stop();
  });

  /** Sends the composer and waits for the reply that the mock model gives
   * only when the request holds each of `expected`. */
  async function sendAndExpectContext(
    chat: ChatPage,
    expected: string[]
  ): Promise<void> {
    const nonce = mockLlmNonce();
    const answer = `Context seen ${nonce}`;
    await addMockLlmConversation({
      name: `chat-context-${nonce}`,
      conditions: { prompt_contains: [nonce, ...expected] },
      replies: [{ text: answer }],
    });
    await chat.inputBar.typeText(` ${nonce}`);
    await chat.inputBar.expectFileProcessing(false);
    await chat.inputBar.send();
    await expect(chat.answerText(answer)).toBeVisible();
  }

  test("a resource and a template become attached files", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const chat = new ChatPage(page);
    await chat.gotoAgent(agentId, agentName);
    const menu = new McpContextMenu(page);

    await menu.openServer(serverName);
    await menu.pick("Release Notes");
    await menu.expectAttached("release-notes.md");

    await menu.openServer(serverName);
    await menu.pick("Ticket");
    await menu.completeArgument("ticket_id", "al", "ticket-alpha");
    await menu.submit("Attach");
    await menu.expectAttached("ticket-alpha.txt");

    await chat.inputBar.fill("Read the attachments.");
    await sendAndExpectContext(chat, [
      "The printer works again.",
      "Ticket ticket-alpha: the printer is on fire.",
    ]);
  });

  test("a prompt puts its text in the composer", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const chat = new ChatPage(page);
    await chat.gotoAgent(agentId, agentName);
    const menu = new McpContextMenu(page);

    await menu.openServer(serverName);
    await menu.pick("Summarize Ticket");
    await menu.completeArgument("ticket_id", "be", "ticket-beta");
    await menu.submit("Use Prompt");
    await chat.inputBar.expectText(
      "Summarize the ticket ticket-beta in one line."
    );

    await sendAndExpectContext(chat, [
      "Summarize the ticket ticket-beta in one line.",
    ]);
  });
});
