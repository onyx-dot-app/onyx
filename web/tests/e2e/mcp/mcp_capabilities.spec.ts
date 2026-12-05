import { test, expect } from "@playwright/test";
import { loginAs, loginAsRandomUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  startMcpApiKeyServer,
  McpServerProcess,
} from "@tests/e2e/utils/mcpServer";
import { AdminIntegrationDetailPage } from "@tests/e2e/pages/AdminIntegrationDetailPage";
import { CustomizeIntegrationPage } from "@tests/e2e/pages/CustomizeIntegrationPage";
import type { McpCapabilitiesPanel } from "@tests/e2e/pages/McpCapabilitiesPanel";

const API_KEY = process.env.MCP_API_KEY || "test-api-key-12345";
// A query string keeps this spec's server apart from the specs that clean up
// servers by URL.
const SHARED_SERVER_URL = process.env.MCP_API_KEY_TEST_URL
  ? `${process.env.MCP_API_KEY_TEST_URL}?spec=capabilities`
  : null;

/**
 * The integration page of an MCP server shows what the server offers: the
 * tool count, its resources, resource templates and prompts, and the
 * protocol version. The admin page has a Capabilities tab; a member sees the
 * same list in the integration's panel, read with their own access.
 */
test.describe("MCP server capabilities on the integration page", () => {
  test.describe.configure({ mode: "serial" });

  let serverProcess: McpServerProcess | null = null;
  let integrationId: number;
  let privateIntegrationId: number;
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
    try {
      const adminClient = new OnyxApiClient(adminContext.request);
      serverName = `PW Capabilities ${Date.now()}`;
      const integration = {
        description: "MCP server with resources and prompts (e2e)",
        auth_mode: "shared" as const,
        auth_method: "api_key" as const,
        credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
        header_template: { Authorization: "Bearer {api_key}" },
        oauth_client: null,
        config: {
          shape: "mcp_server" as const,
          server_url: serverUrl,
          transport: "STREAMABLE_HTTP" as const,
        },
      };
      integrationId = (
        await adminClient.createIntegration({
          ...integration,
          for_organization: true,
          name: serverName,
        })
      ).id;
      privateIntegrationId = (
        await adminClient.createIntegration({
          ...integration,
          for_organization: false,
          name: `${serverName} Private`,
        })
      ).id;
      for (const id of [integrationId, privateIntegrationId]) {
        const connect = await adminContext.request.put(
          `/api/admin/integrations/${id}/organization-connection`,
          { data: { fields: { api_key: API_KEY } } }
        );
        expect(connect.ok(), await connect.text()).toBeTruthy();
      }
    } finally {
      await adminContext.close();
    }
  });

  test.afterAll(async ({ browser }) => {
    const adminContext = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const adminClient = new OnyxApiClient(adminContext.request);
    // Each step runs even when an earlier one fails.
    let deletions: PromiseSettledResult<boolean>[] = [];
    try {
      deletions = await Promise.allSettled(
        [integrationId, privateIntegrationId]
          .filter((id): id is number => Boolean(id))
          .map((id) => adminClient.deleteIntegration(id))
      );
    } finally {
      await adminContext.close();
      await serverProcess?.stop();
    }
    const failed = deletions.filter(
      (result) => result.status === "rejected" || !result.value
    );
    expect(failed, "every test integration is deleted").toEqual([]);
  });

  async function expectServerContent(
    panel: McpCapabilitiesPanel
  ): Promise<void> {
    await panel.expectVisible(
      panel.badge("1 resource"),
      panel.badge("1 resource template"),
      panel.badge("1 prompt"),
      panel.protocolBadge(),
      panel.item("Release Notes"),
      panel.item("notes://release-notes"),
      panel.item("tickets://{ticket_id}"),
      panel.item("Summarize Ticket")
    );
  }

  test("an admin sees the server's capabilities in their own tab", async ({
    page,
  }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const detail = new AdminIntegrationDetailPage(page);
    await detail.goto(integrationId);
    await detail.expectLoaded(serverName);
    await detail.openTab("Capabilities");

    const capabilities = detail.capabilities();
    await expectServerContent(capabilities);
    // The tools come from the saved actions.
    await expect(capabilities.toolCountBadge()).toBeVisible();
    // The admin page is not about the admin's own chat.
    await expect(capabilities.chatHint(serverName)).toHaveCount(0);
  });

  test("a member sees the same list in the integration's panel", async ({
    page,
  }) => {
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    const panel = new CustomizeIntegrationPage(page);
    await panel.openApp();
    await panel.goto(integrationId);

    const capabilities = panel.capabilities();
    await expectServerContent(capabilities);
    // The paperclip menu lists the server only after the member installs it.
    await expect(capabilities.chatHint(serverName)).toHaveCount(0);
    await panel.setEnabled(serverName, true);
    await expect(capabilities.chatHint(serverName)).toBeVisible();
  });

  test("a member without access cannot read a private server", async ({
    page,
  }) => {
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    const response = await page.request.get(
      `/api/integrations/${privateIntegrationId}/mcp-capabilities`
    );
    expect(response.status()).toBe(404);
    const admin = await page.request.get(
      `/api/admin/integrations/${privateIntegrationId}/mcp-capabilities`
    );
    expect(admin.ok()).toBeFalsy();
  });
});
