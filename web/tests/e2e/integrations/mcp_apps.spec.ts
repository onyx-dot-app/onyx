import {
  expect,
  test,
  type APIRequestContext,
  type Browser,
  type Page,
} from "@playwright/test";
import { loginAs, loginAsWorkerUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import {
  startMockMcpVendor,
  type MockMcpVendor,
} from "@tests/e2e/utils/mcpServer";
import { pluginZip, uploadPlugin } from "@tests/e2e/utils/plugins";
import { expectScreenshot } from "@tests/e2e/utils/visualRegression";
import { deleteSkill, uniqueSkillName } from "@tests/e2e/utils/skills";
import { AdminIntegrationsPage } from "@tests/e2e/pages/AdminIntegrationsPage";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";
import { McpAppSetupPage } from "@tests/e2e/pages/McpAppSetupPage";
import { PluginInstallModal } from "@tests/e2e/pages/PluginInstallModal";
import { CustomizePluginPage } from "@tests/e2e/pages/CustomizePluginPage";
import type { McpApp } from "@/lib/integrations/types";

const APP = "Google Workspace";
// An app that needs an OAuth client that no admin enters here.
const NOT_SET_UP = "Slack";

async function withAdmin<T>(
  browser: Browser,
  run: (client: OnyxApiClient, request: APIRequestContext) => Promise<T>
): Promise<T> {
  const context = await browser.newContext({ storageState: "admin_auth.json" });
  try {
    return await run(new OnyxApiClient(context.request), context.request);
  } finally {
    await context.close();
  }
}

/** The integration of each app of the catalog, so a run starts from apps
 * that no one set up. */
async function deleteAppIntegrations(
  browser: Browser,
  keys: string[]
): Promise<void> {
  await withAdmin(browser, async (client, request) => {
    const apps: McpApp[] = await (
      await request.get("/api/admin/integrations/mcp-apps")
    ).json();
    for (const app of apps)
      if (keys.includes(app.key) && app.integration_id !== null)
        await client.deleteIntegration(app.integration_id);
  });
}

/** The sign-in tab of the mock vendor redirects back at once; the callback
 * page reports to the waiting tab. */
async function finishSignIn(tab: Page): Promise<void> {
  if (!tab.isClosed()) await tab.waitForEvent("close");
}

// An organization has one integration of an app, so the spec runs alone.
test.describe("MCP apps @exclusive", () => {
  test.describe.configure({ mode: "serial" });

  let vendor: MockMcpVendor;
  let appId: number | null = null;
  const pluginIds: string[] = [];

  test.beforeAll(async ({ browser }) => {
    vendor = await startMockMcpVendor();
    // Only this spec sets up Google Workspace; a stopped run can leave one.
    await deleteAppIntegrations(browser, ["google_workspace"]);
  });

  test.afterAll(async ({ browser }) => {
    try {
      await withAdmin(browser, async (client, request) => {
        if (appId !== null) await client.deleteIntegration(appId);
        for (const id of pluginIds) await deleteSkill(request, id);
      });
    } finally {
      await vendor?.stop();
    }
  });

  test("an admin sets up an app from its Needs setup row", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin2");
    const integrations = new AdminIntegrationsPage(page);
    await integrations.goto();
    await expectScreenshot(page, {
      name: "mcp-apps-admin-integrations",
      fullPage: true,
    });
    await integrations.expectNeedsSetup(
      APP,
      "Gmail, Drive, Docs, Sheets, Slides, Calendar, Tasks and Chat."
    );

    await integrations.openAppSetup(APP);
    const setup = new McpAppSetupPage(page);
    await setup.expectLoaded(APP);
    // Each product is on by default.
    await expect(setup.product("Gmail")).toBeChecked();
    await expect(setup.product("Calendar")).toBeChecked();
    await expectScreenshot(page, {
      name: "mcp-apps-admin-setup-page",
      fullPage: true,
    });

    for (const product of [
      "Docs",
      "Sheets",
      "Slides",
      "Calendar",
      "Tasks",
      "Chat",
    ])
      await setup.setProduct(product, false);
    await setup.fillClient(vendor.clientId, vendor.clientSecret);
    await setup.setProductUrl("Gmail", vendor.url("mail"));
    await setup.setProductUrl("Drive", vendor.url("files"));
    await setup.chooseAccess("Available");
    appId = await setup.submit();

    await integrations.goto();
    await integrations.expectIntegrationVisible(APP);
    await expect(integrations.accessSetting(APP)).toHaveText("Available");
    await expectScreenshot(page, {
      name: "mcp-apps-admin-state-available",
      fullPage: true,
    });
    for (const access of ["Required", "Off"] as const) {
      await integrations.setAccess(APP, access);
      await expectScreenshot(page, {
        name: `mcp-apps-admin-state-${access.toLowerCase()}`,
        fullPage: true,
      });
    }
    await integrations.setAccess(APP, "Available");
  });

  test("an integration whose organization account is not connected needs setup", async ({
    page,
    browser,
  }) => {
    const name = uniqueSkillName("pw-needs-setup");
    const created = await withAdmin(browser, (client) =>
      client.createIntegration({
        state: "available",
        name,
        description: null,
        auth_mode: "shared",
        auth_method: "api_key",
        credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
        header_template: { Authorization: "Bearer {api_key}" },
        oauth_client: null,
        config: {
          shape: "mcp_server",
          server_url: vendor.url("files"),
          transport: "STREAMABLE_HTTP",
        },
      })
    );
    try {
      await page.context().clearCookies();
      await loginAs(page, "admin");
      const integrations = new AdminIntegrationsPage(page);
      await integrations.goto();
      await integrations.expectNeedsSetup(
        name,
        "Connect the organization account."
      );
      await expectScreenshot(page, {
        name: "mcp-apps-admin-state-needs-setup",
        fullPage: true,
      });
    } finally {
      await withAdmin(browser, (client) =>
        client.deleteIntegration(created.id)
      );
    }
  });

  test("a user who can set up an app gets Set up where a member asks an admin", async ({
    page,
  }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const customize = new CustomizePage(page);
    await customize.goto("Integrations");
    await customize.expectIntegrationState(NOT_SET_UP, "set_up");
    await expectScreenshot(page, {
      name: "mcp-apps-manager-set-up-on-customize",
      fullPage: true,
    });
  });

  test("a member sees Not available, Not connected and Connected", async ({
    page,
  }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const customize = new CustomizePage(page);
    await customize.goto("Integrations");

    await customize.expectIntegrationState(
      NOT_SET_UP,
      "not_available",
      "Ask your admin to set this up."
    );
    await customize.expectIntegrationState(APP, "not_connected");
    await expectScreenshot(page, {
      name: "mcp-apps-member-not-available-and-not-connected",
      fullPage: true,
    });

    await finishSignIn(await customize.startOAuthConnect(APP));
    await customize.expectIntegrationState(APP, "connected");
    await expectScreenshot(page, {
      name: "mcp-apps-member-connected",
      fullPage: true,
    });

    await customize.disconnectIntegration(APP);
    await customize.expectIntegrationState(APP, "not_connected");
  });

  test("Install of a plugin lists its app once and connects it", async ({
    page,
  }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const plugin = uniqueSkillName("pw-mcp-app");
    pluginIds.push(
      await uploadPlugin(
        page.request,
        await pluginZip({
          name: plugin,
          skills: [uniqueSkillName("mail")],
          mcpServers: {
            mail: { type: "http", url: vendor.url("mail") },
            files: { type: "http", url: vendor.url("files") },
          },
        })
      )
    );
    const customize = new CustomizePage(page);
    // The user's own plugin is under Created by you.
    await customize.goto("Plugins", "mine");
    await customize.search(plugin);
    await customize.uninstallPlugin(plugin);
    await customize.installPlugin(plugin);

    const modal = new PluginInstallModal(page, plugin);
    // Two servers of one app are one row with one Connect.
    await expect(modal.rows()).toHaveCount(1);
    await modal.expectApp(APP, "Not connected");
    await expectScreenshot(page, {
      name: "mcp-apps-plugin-install-not-connected",
      fullPage: true,
    });

    await finishSignIn(await modal.startConnect(APP));
    await modal.expectApp(APP, "Connected");
    await expectScreenshot(page, {
      name: "mcp-apps-plugin-install-connected",
      fullPage: true,
    });
    await modal.close();
  });

  test("a needed product that is off is a reason on the app's one row", async ({
    page,
    browser,
  }, testInfo) => {
    const setProduct = (enabled: boolean) =>
      withAdmin(browser, async (_client, request) => {
        const response = await request.patch(
          `/api/admin/integrations/${appId}`,
          {
            data: {
              config: {
                shape: "mcp_server",
                mcp_app: "google_workspace",
                products: [{ key: "drive", enabled }],
              },
            },
          }
        );
        expect(response.ok(), await response.text()).toBeTruthy();
      });
    await setProduct(false);
    try {
      await page.context().clearCookies();
      await loginAsWorkerUser(page, testInfo.workerIndex);
      const plugins = new CustomizePluginPage(page);
      await plugins.goto(pluginIds[0] ?? "", "integrations");
      await plugins.expectNeed(
        APP,
        "Connected",
        "A product that this plugin uses is off."
      );
      await expect(plugins.needRow(APP)).toHaveCount(1);
      await expectScreenshot(page, {
        name: "mcp-apps-plugin-needs-product-off",
        fullPage: true,
      });
    } finally {
      await setProduct(true);
    }
  });
});
