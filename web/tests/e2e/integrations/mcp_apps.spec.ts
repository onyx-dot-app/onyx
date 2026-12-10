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
// An app that registers its own client at sign-in.
const DCR_APP = "Linear";
const SCREENSHOTS = "output/mcp-apps";

async function screenshot(page: Page, name: string): Promise<void> {
  await page.screenshot({
    path: `${SCREENSHOTS}/${name}.png`,
    fullPage: true,
    animations: "disabled",
  });
}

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
  // The integrations that a member adds for their own use.
  const memberIntegrationIds: number[] = [];

  test.beforeAll(async ({ browser }) => {
    vendor = await startMockMcpVendor();
    // Only this spec sets up Google Workspace; a stopped run can leave one.
    await deleteAppIntegrations(browser, ["google_workspace"]);
  });

  test.afterAll(async ({ browser }) => {
    await withAdmin(browser, async (client, request) => {
      for (const id of [appId, ...memberIntegrationIds])
        if (id !== null) await client.deleteIntegration(id);
      for (const id of pluginIds) await deleteSkill(request, id);
    });
    await vendor?.stop();
  });

  test("an admin sets up an app from its Needs setup row", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const integrations = new AdminIntegrationsPage(page);
    await integrations.goto();
    await screenshot(page, "admin-integrations");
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
    await screenshot(page, "admin-setup-page");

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
    await screenshot(page, "admin-state-available");
    for (const access of ["Required", "Off"] as const) {
      await integrations.setAccess(APP, access);
      await screenshot(page, `admin-state-${access.toLowerCase()}`);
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
        for_organization: true,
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
      await screenshot(page, "admin-state-needs-setup");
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
    await screenshot(page, "manager-set-up-on-customize");
  });

  test("a member sees Not available, Not connected and Connected", async ({
    page,
  }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const customize = new CustomizePage(page);
    await customize.goto("Integrations");

    await customize.expectIntegrationState(NOT_SET_UP, "not_available");
    await expect(
      customize
        .integrationRow(NOT_SET_UP)
        .getByText("Ask your admin to set this up.", { exact: true })
    ).toBeVisible();
    await customize.expectIntegrationState(APP, "not_connected");
    await screenshot(page, "member-not-available-and-not-connected");

    await finishSignIn(await customize.startOAuthConnect(APP));
    await customize.expectIntegrationState(APP, "connected");
    await screenshot(page, "member-connected");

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
    await screenshot(page, "plugin-install-not-connected");

    await finishSignIn(await modal.startConnect(APP));
    await modal.expectApp(APP, "Connected");
    await screenshot(page, "plugin-install-connected");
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
      await screenshot(page, "plugin-needs-product-off");
    } finally {
      await setProduct(true);
    }
  });

  test("a member adds and connects an app that needs no setup", async ({
    page,
  }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
    // The vendor's sign-in page is outside the test; the add is the step
    // under test.
    await page
      .context()
      .route("https://*.linear.app/**", (route) =>
        route.fulfill({ contentType: "text/html", body: "Linear sign-in" })
      );
    const customize = new CustomizePage(page);
    await customize.goto("Integrations");
    await customize.search(DCR_APP);
    const added = page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname ===
          "/api/integrations/mcp-apps/linear" &&
        candidate.request().method() === "POST"
    );
    const signIn = page.context().waitForEvent("page");
    await customize.connectButton(DCR_APP).click();
    const response = await added;
    expect(response.ok()).toBeTruthy();
    memberIntegrationIds.push(((await response.json()) as { id: number }).id);
    await (await signIn).close();
    // The user's own integration stays added, ready to connect, and stays
    // an app From Onyx.
    await customize.expectIntegrationState(DCR_APP, "not_connected");
    await customize.expectInSection(DCR_APP, "From Onyx");
    await expect(customize.connectButton(DCR_APP)).toBeEnabled();
    await screenshot(page, "member-added-dcr-app");
  });
});
