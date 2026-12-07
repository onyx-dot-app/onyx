import { test, expect } from "./fixtures";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { Permission } from "@/lib/types";
import { apiLogin, loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { AdminAgentsPage } from "@tests/e2e/pages/AdminAgentsPage";
import { ConnectorSetupPage } from "@tests/e2e/admin/connector/ConnectorSetupPage";
import { IndexingStatusPage } from "@tests/e2e/admin/connector/IndexingStatusPage";
import { AdminIntegrationsPage } from "@tests/e2e/pages/AdminIntegrationsPage";
import { AdminLanguageModelsPage } from "@tests/e2e/pages/AdminLanguageModelsPage";
import { SettingsThirdPartyAccessPage } from "@tests/e2e/pages/SettingsThirdPartyAccessPage";

/** After a timeout the context is closed, so an unguarded cleanup throws and
 *  replaces the real error. */
async function cleanup(fn: () => Promise<void>): Promise<void> {
  try {
    await fn();
  } catch {}
}

test.describe("Permission gating: ADD_AGENTS", () => {
  test("New Agent button is disabled without ADD_AGENTS and enabled after granting it", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    await page.context().clearCookies();
    await apiLogin(page, email, password);
    await page.goto("/app/agents");
    await page.waitForLoadState("networkidle");

    const newAgentButton = page.getByLabel("AgentsPage/new-agent-button");
    await expect(newAgentButton).toBeVisible();
    await expect(newAgentButton).toBeDisabled();

    await page.context().clearCookies();
    await loginAs(page, "admin");
    await adminClient.setUserGroupPermissions(groupId, [Permission.ADD_AGENTS]);

    await page.context().clearCookies();
    await apiLogin(page, email, password);
    await page.goto("/app/agents");
    await page.waitForLoadState("networkidle");

    await expect(newAgentButton).toBeVisible();
    await expect(newAgentButton).toBeEnabled();

    await page.context().clearCookies();
    await loginAs(page, "admin");
    await adminClient.setUserGroupPermissions(groupId, []);

    await page.context().clearCookies();
    await apiLogin(page, email, password);
    await page.goto("/app/agents");
    await page.waitForLoadState("networkidle");

    await expect(newAgentButton).toBeVisible();
    await expect(newAgentButton).toBeDisabled();

    const createResp = await page.request.post("/api/persona", {
      data: {
        name: `perm-test-agent-${Date.now()}`,
        description: "",
        system_prompt: "",
        task_prompt: "",
        datetime_aware: false,
        document_set_ids: [],
        is_public: false,
        groups: [],
        tool_ids: [],
      },
    });
    expect(createResp.status()).toBe(403);
  });
});

test.describe("Permission gating: MANAGE_AGENTS", () => {
  test("Admin panel and /admin/agents are gated behind MANAGE_AGENTS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const agentName = `E2E Manage Agent ${Date.now()}`;
    const agentId = await adminClient.createAgent(agentName, "Test agent");

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.AGENTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_AGENTS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.AGENTS.path);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(ADMIN_ROUTES.AGENTS.path);
      await expect(page.getByRole("link", { name: "New Agent" })).toBeVisible({
        timeout: 10000,
      });
      const agentsPage = new AdminAgentsPage(page);
      await agentsPage.search(agentName);
      await expect(page.getByText(agentName)).toBeVisible();

      await expect(agentsPage.editButton(agentId)).toBeVisible({
        timeout: 10000,
      });
      await agentsPage.expectActions(agentId, {
        visible: ["Share", "Stats", "Delete"],
        hidden: [],
      });

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.AGENTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteAgent(agentId);
      });
    }
  });
});

test.describe("Permission gating: MANAGE_LLMS", () => {
  test("Admin panel and /admin/default-models are gated behind MANAGE_LLMS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const providerName = `E2E Manage LLM ${Date.now()}`;
    const providerId = await adminClient.createProvider(providerName);
    // The Cost Overrides panel sits on this page but reads its own endpoint, so
    // seed a row the holder must be able to see.
    const override = await adminClient.createCostOverride(providerId);

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.LLM_MODELS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_LLMS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.LLM_MODELS.path);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(ADMIN_ROUTES.LLM_MODELS.path);
      await expect(
        page.getByLabel("admin-page-title").getByText("Default Models")
      ).toBeVisible({
        timeout: 10000,
      });
      const languageModelsPage = new AdminLanguageModelsPage(page);

      await languageModelsPage.gotoAiProviders();
      await expect(languageModelsPage.providerCard(providerName)).toBeVisible({
        timeout: 10000,
      });
      await languageModelsPage.gotoDefaultModels();

      await expect(
        languageModelsPage.costOverrideCard(override.modelDisplayName)
      ).toBeVisible({ timeout: 10000 });
      await expect(languageModelsPage.costOverridesLoadError).toBeHidden();

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.LLM_MODELS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteProvider(providerId);
        await cleanupClient.deleteCostOverride(override.modelConfigurationId);
      });
    }
  });
});

test.describe("Permission gating: MANAGE_CONNECTORS", () => {
  test("Admin panel and /admin/indexing-status are gated behind MANAGE_CONNECTORS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const connectorName = `E2E Manage Connector ${Date.now()}`;
    const ccPairId = await adminClient.createFileConnector(connectorName);

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.INDEXING_STATUS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.goto(ADMIN_ROUTES.CONNECTORS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_CONNECTORS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.INDEXING_STATUS.path);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(ADMIN_ROUTES.INDEXING_STATUS.path);
      await expect(
        page.getByLabel("admin-page-title").getByText("Indexing Status")
      ).toBeVisible({ timeout: 10000 });
      const indexingStatusPage = new IndexingStatusPage(page);
      await indexingStatusPage.search(connectorName);
      await expect(
        indexingStatusPage.connectorRow(connectorName)
      ).toBeVisible();

      await page.goto(ADMIN_ROUTES.CONNECTORS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain(ADMIN_ROUTES.CONNECTORS.path);
      await expect(
        page.getByLabel("admin-page-title").getByText("Connectors")
      ).toBeVisible({ timeout: 10000 });

      const setupPage = new ConnectorSetupPage(page, "web");
      await page.goto("/admin/connectors/web");
      await page.waitForLoadState("networkidle");
      await expect(setupPage.accessTypeSelect).toBeVisible({ timeout: 10000 });

      // a global holder defaults to public, which has no groups to scope
      // must be the picker, not "assigned to group X" — the old code auto-assigned
      await expect(setupPage.accessTypeSelect).toHaveValue(
        "Everyone in Your Organization"
      );
      await setupPage.pickAccessType("Specific Groups");
      await expect(setupPage.groupAccessPrompt).toBeVisible({ timeout: 10000 });

      await page.goto("/admin/connectors/google-drive");
      await page.waitForLoadState("networkidle");
      const newAccountCard = page.getByRole("button", {
        name: "New Google Drive Account",
      });
      await expect(async () => {
        if ((await newAccountCard.getAttribute("aria-expanded")) !== "true") {
          await newAccountCard.click();
        }
        await expect(newAccountCard).toHaveAttribute("aria-expanded", "true", {
          timeout: 1_000,
        });
      }).toPass({ timeout: 10000 });
      await page.getByRole("tab", { name: "OAuth", exact: true }).click();
      await expect(
        page.getByText("Authenticate with Google Drive")
      ).toBeVisible({ timeout: 10000 });

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.INDEXING_STATUS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteCCPair(ccPairId);
      });
    }
  });
});

test.describe("Permission gating: MANAGE_DOCUMENT_SETS", () => {
  test("Admin panel and /admin/documents/sets are gated behind MANAGE_DOCUMENT_SETS, with implied READ_CONNECTORS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const connectorName = `E2E DocSet Connector ${Date.now()}`;
    const ccPairId = await adminClient.createFileConnector(
      connectorName,
      "public"
    );
    const privateConnectorName = `E2E DocSet Private ${Date.now()}`;
    const privateCcPairId = await adminClient.createFileConnector(
      privateConnectorName,
      "private"
    );

    const extraGroupName = `E2E DocSet Group ${Date.now()}`;
    const extraGroupId = await adminClient.createUserGroup(extraGroupName, [
      testUserContext.userId,
    ]);

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.DOCUMENT_SETS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.goto(`${ADMIN_ROUTES.DOCUMENT_SETS.path}/new`);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_DOCUMENT_SETS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.DOCUMENT_SETS.path);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(ADMIN_ROUTES.DOCUMENT_SETS.path);
      await expect(
        page.getByLabel("admin-page-title").getByText("Document Sets")
      ).toBeVisible({ timeout: 10000 });
      await expect(page.getByText("New Document Set")).toBeVisible();

      await page.goto(`${ADMIN_ROUTES.DOCUMENT_SETS.path}/new`);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(`${ADMIN_ROUTES.DOCUMENT_SETS.path}/new`);
      await expect(
        page.getByLabel("admin-page-title").getByText("New Document Set")
      ).toBeVisible({ timeout: 10000 });

      const connectorSearchInput = page.getByTestId("connector-search-input");
      await expect(connectorSearchInput).toBeVisible({ timeout: 10000 });
      await connectorSearchInput.click();

      await expect(page.getByText(connectorName)).toBeVisible({
        timeout: 10000,
      });

      await expect(page.getByText(privateConnectorName)).toBeVisible({
        timeout: 10000,
      });
      await expect(
        page.getByText("Connectors not available", { exact: false })
      ).toBeHidden();

      await expect(
        page.getByText("Assign group access for this document set")
      ).toBeVisible({ timeout: 10000 });
      await expect(
        page.getByText(
          "Failed to load assign group access for this document set"
        )
      ).not.toBeVisible();

      const publicToggle = page.locator("#checkbox-is_public");
      await expect(publicToggle).toBeAttached({ timeout: 10000 });
      const publicToggleLabel = page
        .getByText("Make this document set available to your organization?", {
          exact: false,
        })
        .first();
      await expect(publicToggleLabel).toBeVisible({ timeout: 10000 });

      await publicToggleLabel.click();

      const groupSearchInput = page.getByTestId("groups-search-input");
      await expect(groupSearchInput).toBeVisible({ timeout: 10000 });
      await groupSearchInput.click();
      await expect(
        page.getByRole("option", { name: extraGroupName })
      ).toBeVisible({
        timeout: 10000,
      });

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.DOCUMENT_SETS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteCCPair(ccPairId);
        await cleanupClient.deleteCCPair(privateCcPairId);
        await cleanupClient.deleteUserGroup(extraGroupId);
      });
    }
  });
});

test.describe("Permission gating: MANAGE_ACTIONS", () => {
  test("Admin panel /admin/integrations is gated behind MANAGE_ACTIONS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const toolName = `E2E Manage Tool ${Date.now()}`;
    const toolId = await adminClient.createCustomTool(toolName);

    const mcpName = `E2E Manage MCP ${Date.now()}`;
    const { id: mcpIntegrationId } = await adminClient.createIntegration({
      for_organization: true,
      name: mcpName,
      description: "E2E test MCP server",
      auth_mode: "individual",
      auth_method: "api_key",
      credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
      header_template: { Authorization: "Bearer {api_key}" },
      oauth_client: null,
      config: {
        shape: "mcp_server",
        server_url: "https://example.com/mcp",
        transport: "STREAMABLE_HTTP",
      },
    });

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.INTEGRATIONS.path);
      await page.waitForLoadState("networkidle");
      await expect(page).toHaveURL(/\/app(?:\?.*)?$/);

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_ACTIONS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);

      const integrations = new AdminIntegrationsPage(page);
      await integrations.goto();
      await integrations.expectIntegrationVisible(toolName);
      await integrations.expectIntegrationVisible(mcpName);
      await integrations.openAdd("MCP server");
      await expect(integrations.serverUrlInput).toBeVisible();
      await integrations.cancelAdd();

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.INTEGRATIONS.path);
      await page.waitForLoadState("networkidle");
      await expect(page).toHaveURL(/\/app(?:\?.*)?$/);
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteCustomTool(toolId);
        await cleanupClient.deleteIntegration(mcpIntegrationId);
      });
    }
  });
});

test.describe("Permission gating: MANAGE_SERVICE_ACCOUNT_API_KEYS", () => {
  test("Admin panel /admin/service-accounts is gated behind MANAGE_SERVICE_ACCOUNT_API_KEYS, with implied READ_USER_GROUPS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const accountName = `E2E Service Account ${Date.now()}`;
    const apiKeyId = await adminClient.createServiceAccount(accountName);

    const extraGroupName = `E2E SvcAcct Group ${Date.now()}`;
    const extraGroupId = await adminClient.createUserGroup(extraGroupName);

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.API_KEYS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.API_KEYS.path);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(ADMIN_ROUTES.API_KEYS.path);
      await expect(
        page
          .getByLabel("admin-page-title")
          .getByText("Service Accounts", { exact: true })
      ).toBeVisible({ timeout: 10000 });
      await expect(page.getByText(accountName)).toBeVisible();

      await page.getByText("New Service Account").click();
      await expect(
        page.getByText("Create Service Account", { exact: true })
      ).toBeVisible({ timeout: 10000 });

      const groupsSearchInput = page.getByTestId("groups-search-input");
      await expect(groupsSearchInput).toBeVisible({ timeout: 10000 });
      await groupsSearchInput.click();
      await expect(page.getByText(extraGroupName).first()).toBeVisible({
        timeout: 10000,
      });

      await expect(
        page.getByText("Admin", { exact: true }).first()
      ).toBeVisible({
        timeout: 10000,
      });
      await expect(
        page.getByText("Basic", { exact: true }).first()
      ).toBeVisible({
        timeout: 10000,
      });

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.API_KEYS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteServiceAccount(apiKeyId);
        await cleanupClient.deleteUserGroup(extraGroupId);
      });
    }
  });
});

test.describe("Permission gating: MANAGE_BOTS", () => {
  test("Admin panel /admin/bots and /admin/discord-bot are gated behind MANAGE_BOTS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const guild = await adminClient.createDiscordGuild();

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.SLACK_BOTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.goto(ADMIN_ROUTES.DISCORD_BOTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_BOTS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);

      await page.goto(ADMIN_ROUTES.SLACK_BOTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain(ADMIN_ROUTES.SLACK_BOTS.path);
      await expect(
        page.getByLabel("admin-page-title").getByText("Slack Bot")
      ).toBeVisible({ timeout: 10000 });
      await expect(
        page.getByRole("link", { name: "New Slack Bot" })
      ).toBeVisible();

      await page.goto(ADMIN_ROUTES.DISCORD_BOTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain(ADMIN_ROUTES.DISCORD_BOTS.path);
      await expect(
        page.getByLabel("admin-page-title").getByText("Discord Bot")
      ).toBeVisible({ timeout: 10000 });
      await expect(page.getByText("Add Server")).toBeVisible();

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.SLACK_BOTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.goto(ADMIN_ROUTES.DISCORD_BOTS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteDiscordGuild(guild.id);
      });
    }
  });
});

test.describe("Permission gating: READ_QUERY_HISTORY", () => {
  test("Admin panel /admin/performance/query-history is gated behind READ_QUERY_HISTORY", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const sessionDescription = `E2E Query History ${Date.now()}`;
    const chatSessionId =
      await adminClient.createChatSession(sessionDescription);

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.QUERY_HISTORY.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.READ_QUERY_HISTORY,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.QUERY_HISTORY.path);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(ADMIN_ROUTES.QUERY_HISTORY.path);
      await expect(
        page.getByLabel("admin-page-title").getByText("Query History")
      ).toBeVisible({ timeout: 10000 });

      await expect(page.getByText("Error fetching query history")).toBeHidden();

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.QUERY_HISTORY.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteChatSession(chatSessionId);
      });
    }
  });
});

test.describe("Permission gating: CREATE_USER_API_KEYS", () => {
  test("The Basic group grants Access Tokens by default and an admin can switch it off", async ({
    page,
    browser,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { email, password } = testUserContext;
    const basicGroup = (await adminClient.getUserGroups()).find(
      (g) => g.is_default && g.name === "Basic"
    );
    expect(basicGroup).toBeDefined();
    const basicGroupId = basicGroup!.id;
    let createdPatId: number | undefined;

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      const thirdPartyAccessPage = new SettingsThirdPartyAccessPage(page);
      await thirdPartyAccessPage.load();
      await expect(thirdPartyAccessPage.newTokenButton).toBeVisible({
        timeout: 10000,
      });
      await expect(thirdPartyAccessPage.newTokenButton).toBeEnabled();

      const createResponse = await page.request.post("/api/user/pats", {
        data: {
          name: `E2E PAT ${Date.now()}`,
          expiration_days: 30,
        },
      });
      expect(createResponse.ok()).toBeTruthy();
      const patData = await createResponse.json();
      createdPatId = patData.id;

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(basicGroupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await thirdPartyAccessPage.load();
      await expect(thirdPartyAccessPage.newTokenButton).toBeVisible({
        timeout: 10000,
      });
      await expect(thirdPartyAccessPage.newTokenButton).toBeDisabled();

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(basicGroupId, [
        Permission.CREATE_USER_API_KEYS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await thirdPartyAccessPage.load();
      await expect(thirdPartyAccessPage.newTokenButton).toBeVisible({
        timeout: 10000,
      });
      await expect(thirdPartyAccessPage.newTokenButton).toBeEnabled();
    } finally {
      await cleanup(async () => {
        const restoreContext = await browser.newContext({
          storageState: "admin_auth.json",
        });
        try {
          await new OnyxApiClient(
            restoreContext.request
          ).setUserGroupPermissions(basicGroupId, [
            Permission.CREATE_USER_API_KEYS,
          ]);
        } finally {
          await restoreContext.close();
        }
      });
      await cleanup(async () => {
        if (createdPatId !== undefined) {
          await page.context().clearCookies();
          await apiLogin(page, email, password);
          await page.request
            .delete(`/api/user/pats/${createdPatId}`)
            .catch(() => {});
        }
      });
    }
  });
});

test.describe("Permission gating: MANAGE_USER_GROUPS", () => {
  test("Admin panel /admin/groups and /admin/groups/create are gated behind MANAGE_USER_GROUPS, with implied READ_CONNECTORS, READ_DOCUMENT_SETS, and READ_AGENTS", async ({
    page,
    adminClient,
    testUserContext,
  }) => {
    const registryResponse = await page.request.get(
      "/api/manage/admin/permissions/registry"
    );
    test.skip(
      registryResponse.status() === 404,
      "Permission registry unavailable (CE environment)"
    );

    const { groupId, email, password } = testUserContext;

    const connectorName = `E2E ManageGroups Connector ${Date.now()}`;
    const ccPairId = await adminClient.createFileConnector(
      connectorName,
      "public"
    );

    const agentName = `E2E ManageGroups Agent ${Date.now()}`;
    const agentId = await adminClient.createAgent(agentName, "Test agent");

    const docSetName = `E2E ManageGroups DocSet ${Date.now()}`;
    const docSetId = await adminClient.createDocumentSet(docSetName, [
      ccPairId,
    ]);

    const extraGroupName = `E2E ManageGroups Group ${Date.now()}`;
    const extraGroupId = await adminClient.createUserGroup(extraGroupName, [
      testUserContext.userId,
    ]);

    try {
      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.GROUPS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.goto(`${ADMIN_ROUTES.GROUPS.path}/create`);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, [
        Permission.MANAGE_USER_GROUPS,
      ]);

      await page.context().clearCookies();
      await apiLogin(page, email, password);

      await page.goto(ADMIN_ROUTES.GROUPS.path);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(ADMIN_ROUTES.GROUPS.path);
      await expect(page.getByTestId("groups-page-heading")).toBeVisible({
        timeout: 10000,
      });
      await expect(
        page.getByRole("button", { name: "New Group" })
      ).toBeVisible();
      await expect(page.getByText(extraGroupName)).toBeVisible();

      await page.goto(`${ADMIN_ROUTES.GROUPS.path}/create`);
      await page.waitForLoadState("networkidle");

      expect(page.url()).toContain(`${ADMIN_ROUTES.GROUPS.path}/create`);
      await expect(
        page.getByLabel("admin-page-title").getByText("Create Group")
      ).toBeVisible({ timeout: 10000 });

      const connectorDocSetInput = page.getByPlaceholder(
        "Add connectors, document sets"
      );
      await expect(connectorDocSetInput).toBeVisible({ timeout: 10000 });
      await connectorDocSetInput.click();
      await expect(page.getByText(connectorName).first()).toBeVisible({
        timeout: 10000,
      });
      await expect(page.getByText(docSetName).first()).toBeVisible({
        timeout: 10000,
      });

      await page.keyboard.press("Escape");

      const agentsInput = page.getByPlaceholder("Add agents");
      await expect(agentsInput).toBeVisible({ timeout: 10000 });
      await agentsInput.click();
      await expect(page.getByText(agentName).first()).toBeVisible({
        timeout: 10000,
      });

      await page.context().clearCookies();
      await loginAs(page, "admin");
      await adminClient.setUserGroupPermissions(groupId, []);

      await page.context().clearCookies();
      await apiLogin(page, email, password);
      await page.goto(ADMIN_ROUTES.GROUPS.path);
      await page.waitForLoadState("networkidle");
      expect(page.url()).toContain("/app");
    } finally {
      await cleanup(async () => {
        await page.context().clearCookies();
        await loginAs(page, "admin");
        const cleanupClient = new OnyxApiClient(page.request);
        await cleanupClient.deleteDocumentSet(docSetId);
        await cleanupClient.deleteCCPair(ccPairId);
        await cleanupClient.deleteAgent(agentId);
        await cleanupClient.deleteUserGroup(extraGroupId);
      });
    }
  });
});
