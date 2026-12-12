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
import { CatalogSetupPage } from "@tests/e2e/pages/CatalogSetupPage";
import { PluginInstallModal } from "@tests/e2e/pages/PluginInstallModal";
import { CustomizePluginPage } from "@tests/e2e/pages/CustomizePluginPage";
import type { AdminIntegration } from "@/lib/integrations/types";

const ENTRY = "Google Workspace";
// A catalog entry that needs an OAuth client that no admin enters here.
const NOT_SET_UP = "Slack";
// A catalog entry whose sign-in registers its own client.
const SELF_SERVE = "Linear";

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

/** Deletes each integration from the catalog entries, so a run starts from
 * entries that no one set up. */
async function deleteCatalogIntegrations(
  browser: Browser,
  keys: string[]
): Promise<void> {
  await withAdmin(browser, async (client, request) => {
    const integrations: AdminIntegration[] = await (
      await request.get("/api/admin/integrations")
    ).json();
    for (const integration of integrations)
      if (integration.catalog_key && keys.includes(integration.catalog_key))
        await client.deleteIntegration(integration.id);
  });
}

/** The sign-in tab of the mock vendor redirects back at once; the callback
 * page reports to the waiting tab. */
async function finishSignIn(tab: Page): Promise<void> {
  if (!tab.isClosed()) await tab.waitForEvent("close");
}

// The spec deletes each integration from its catalog entries, so it runs
// alone.
test.describe("Integration catalog @exclusive", () => {
  test.describe.configure({ mode: "serial" });

  let vendor: MockMcpVendor;
  let integrationId: number | null = null;
  const pluginIds: string[] = [];

  test.beforeAll(async ({ browser }) => {
    vendor = await startMockMcpVendor();
    // Only this spec sets up Google Workspace; a stopped run can leave one.
    await deleteCatalogIntegrations(browser, ["google_workspace"]);
  });

  test.afterAll(async ({ browser }) => {
    try {
      await withAdmin(browser, async (client, request) => {
        if (integrationId !== null)
          await client.deleteIntegration(integrationId);
        for (const id of pluginIds) await deleteSkill(request, id);
      });
    } finally {
      await vendor?.stop();
    }
  });

  test("an admin sets up a catalog entry from its Needs setup row", async ({
    page,
  }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin2");
    const integrations = new AdminIntegrationsPage(page);
    await integrations.goto();
    await expectScreenshot(page, {
      name: "integration-catalog-admin-integrations",
      fullPage: true,
    });
    await integrations.expectNeedsSetup(
      ENTRY,
      "Gmail, Drive, Docs, Sheets, Slides, Calendar, Tasks and Chat."
    );

    await integrations.openCatalogSetup(ENTRY);
    const setup = new CatalogSetupPage(page);
    await setup.expectLoaded(ENTRY);
    // Each product is on by default.
    await expect(setup.product("Gmail")).toBeChecked();
    await expect(setup.product("Calendar")).toBeChecked();
    await expectScreenshot(page, {
      name: "integration-catalog-admin-setup-page",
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
    await setup.chooseAccess("Everyone in the organization");
    integrationId = await setup.submit();

    await integrations.goto();
    // The entry stays beside its integration: an admin can set it up again.
    await integrations.expectRowCount(ENTRY, 2);
    await expect(integrations.accessSetting(ENTRY)).toHaveText("Available");
    await expectScreenshot(page, {
      name: "integration-catalog-admin-state-available",
      fullPage: true,
    });
    for (const access of ["Required", "Off"] as const) {
      await integrations.setAccess(ENTRY, access);
      await expectScreenshot(page, {
        name: `integration-catalog-admin-state-${access.toLowerCase()}`,
        fullPage: true,
      });
    }
    await integrations.setAccess(ENTRY, "Available");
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
        name: "integration-catalog-admin-state-needs-setup",
        fullPage: true,
      });
    } finally {
      await withAdmin(browser, (client) =>
        client.deleteIntegration(created.id)
      );
    }
  });

  test("an admin on Customize sets up only what a member can, as their own", async ({
    page,
  }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    const customize = new CustomizePage(page);
    await customize.goto("Integrations");
    await customize.expectIntegrationState(SELF_SERVE, "set_up");
    // An entry that needs the organization's OAuth app is set up only in
    // Admin, so Customize shows it to nobody.
    await customize.expectIntegrationState(NOT_SET_UP, "absent");
    await expectScreenshot(page, {
      name: "integration-catalog-manager-set-up-on-customize",
      fullPage: true,
    });
  });

  test("a member sees the integrations and sets up catalog entries in Customize", async ({
    page,
  }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const customize = new CustomizePage(page);
    await customize.goto("Integrations");

    await customize.expectIntegrationState(ENTRY, "not_connected");
    // A member sets up an entry that needs no OAuth app of the organization.
    await customize.expectIntegrationState(SELF_SERVE, "set_up");
    // An entry that needs the organization's OAuth app is for an admin to
    // set up, so the member gets no card that leads nowhere.
    await customize.expectIntegrationState(NOT_SET_UP, "absent");
    await expectScreenshot(page, {
      name: "integration-catalog-member-not-connected",
      fullPage: true,
    });

    await customize.setUpLink(SELF_SERVE).click();
    await expect(page).toHaveURL(
      /\/app\/customize\/integrations\/new\?catalog=linear$/
    );
    await expect(
      page.getByRole("button", {
        name: `Sign in with ${SELF_SERVE}`,
        exact: true,
      })
    ).toBeVisible();
    await customize.goto("Integrations");

    await finishSignIn(await customize.startOAuthConnect(ENTRY));
    await customize.expectIntegrationState(ENTRY, "connected");
    await expectScreenshot(page, {
      name: "integration-catalog-member-connected",
      fullPage: true,
    });

    await customize.disconnectIntegration(ENTRY);
    await customize.expectIntegrationState(ENTRY, "not_connected");
  });

  test("Install of a plugin lists its integration once and connects it", async ({
    page,
  }, testInfo) => {
    await page.context().clearCookies();
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const plugin = uniqueSkillName("pw-catalog");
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
    // Two servers of one integration are one row with one Connect.
    await expect(modal.rows()).toHaveCount(1);
    await modal.expectApp(ENTRY, "Not connected");
    await expectScreenshot(page, {
      name: "integration-catalog-plugin-install-not-connected",
      fullPage: true,
    });

    await finishSignIn(await modal.startConnect(ENTRY));
    await modal.expectApp(ENTRY, "Connected");
    await expectScreenshot(page, {
      name: "integration-catalog-plugin-install-connected",
      fullPage: true,
    });
    await modal.close();
  });

  test("a needed product that is off is a reason on the integration's one row", async ({
    page,
    browser,
  }, testInfo) => {
    const setProduct = (enabled: boolean) =>
      withAdmin(browser, async (_client, request) => {
        const response = await request.patch(
          `/api/admin/integrations/${integrationId}`,
          {
            data: {
              config: {
                shape: "mcp_server",
                catalog_key: "google_workspace",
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
        ENTRY,
        "Connected",
        "A product that this plugin uses is off."
      );
      await expect(plugins.needRow(ENTRY)).toHaveCount(1);
      await expectScreenshot(page, {
        name: "integration-catalog-plugin-needs-product-off",
        fullPage: true,
      });
    } finally {
      await setProduct(true);
    }
  });
});
