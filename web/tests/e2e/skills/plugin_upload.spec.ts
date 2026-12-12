import {
  expect,
  test,
  type APIRequestContext,
  type Browser,
} from "@tests/e2e/fixtures/base";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { CustomizePluginPage } from "@tests/e2e/pages/CustomizePluginPage";
import { pluginZip, zipFile } from "@tests/e2e/utils/plugins";
import { deleteSkill, uniqueSkillName } from "@tests/e2e/utils/skills";
import type {
  IntegrationAuthMode,
  IntegrationAvailability,
  IntegrationCreate,
} from "@/lib/integrations/types";

test.describe("Plugin upload", () => {
  test.describe.configure({ mode: "serial" });

  const suffix = uniqueSkillName("pw-plugin");
  const base = `https://example.com/${suffix}`;
  const integrationIds: Record<string, number> = {};
  const pluginIds: string[] = [];

  function mcpIntegration(
    name: string,
    serverUrl: string,
    authMode: IntegrationAuthMode
  ): IntegrationCreate {
    return {
      name,
      description: "Plugin upload e2e",
      auth_mode: authMode,
      auth_method: "api_key",
      credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
      header_template: { Authorization: "Bearer {api_key}" },
      oauth_client: null,
      config: {
        shape: "mcp_server",
        server_url: serverUrl,
        transport: "STREAMABLE_HTTP",
      },
    };
  }

  async function withAdmin<T>(
    browser: Browser,
    run: (client: OnyxApiClient, request: APIRequestContext) => Promise<T>
  ): Promise<T> {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    try {
      return await run(new OnyxApiClient(context.request), context.request);
    } finally {
      await context.close();
    }
  }

  function servers(): Record<string, Record<string, string>> {
    return {
      "pw-on": { type: "http", url: `${base}/on` },
      "pw-off": {
        type: "http",
        url: `${base.replace("example", "EXAMPLE")}/off/`,
      },
      "pw-sign-in": { type: "http", url: `${base}/sign-in` },
      "pw-missing": { type: "sse", url: `${base}/missing` },
      "pw-local": { command: "npx", args: "pw-local-server" },
    };
  }

  test.beforeAll(async ({ browser }) => {
    await withAdmin(browser, async (admin, request) => {
      const shared: [
        string,
        string,
        IntegrationAuthMode,
        IntegrationAvailability,
      ][] = [
        ["pw-on", `${base}/on`, "shared", "available"],
        ["pw-off", `${base}/off`, "shared", "available"],
        ["pw-sign-in", `${base}/sign-in`, "individual", "available"],
      ];
      for (const [need, url, authMode, policy] of shared) {
        const created = await admin.createIntegration(
          mcpIntegration(`PW Plugin ${need} ${suffix}`, url, authMode)
        );
        integrationIds[need] = created.id;
        // The install setting waits until the organization key is set.
        if (authMode === "shared") {
          const connect = await request.put(
            `/api/admin/integrations/${created.id}/organization-connection`,
            { data: { fields: { api_key: "pw-key" } } }
          );
          expect(connect.ok(), await connect.text()).toBeTruthy();
        }
        await admin.setIntegrationAvailability(created.id, policy);
      }
    });
  });

  test.afterAll(async ({ browser }) => {
    await withAdmin(browser, async (admin, request) => {
      for (const id of pluginIds) await deleteSkill(request, id);
      for (const id of Object.values(integrationIds))
        await admin.deleteIntegration(id);
    });
  });

  test("a plugin zip previews, saves, and a second upload adds a version", async ({
    page,
  }) => {
    const name = uniqueSkillName("pw-plugin");
    const review = uniqueSkillName("review");
    const zip = await pluginZip({
      name,
      skills: [review, uniqueSkillName("summarize")],
      mcpServers: servers(),
      extra: { "commands/deploy.md": "Deploy." },
    });
    const plugins = new CustomizePluginPage(page);

    await plugins.openUploadDialog();
    await plugins.chooseZip(zip);
    await plugins.expectSaveLine(`New plugin: ${name}`);
    // The command loads as a third skill.
    await plugins.expectPreviewText("Skills · 3");
    await plugins.expectPreviewText("Integrations · 5");
    const firstId = await plugins.saveUpload();
    pluginIds.push(firstId);
    await expect(page).toHaveURL(/\?tab=integrations$/);

    await plugins.openUploadDialog();
    await plugins.chooseZip(
      await pluginZip({
        name,
        version: "1.1.0",
        skills: [review],
        mcpServers: servers(),
      })
    );
    await plugins.expectSaveLine(`Updates ${name} to Onyx version 2`);
    await plugins.setSaveAsNew(true);
    await plugins.expectSaveLine(`New plugin: ${name}`);
    await plugins.expectPreviewText(
      `${name} is already in use. Pick a different name.`
    );
    await plugins.expectSaveDisabled();
    await plugins.setSaveAsNew(false);
    await plugins.expectSaveLine(`Updates ${name} to Onyx version 2`);
    expect(await plugins.saveUpload()).toBe(firstId);
    await plugins.expectTab("Skills · 1");
  });

  test("a bad zip shows the reason, and a skill zip keeps the skill flow", async ({
    page,
  }) => {
    const plugins = new CustomizePluginPage(page);
    await plugins.openUploadDialog();
    await plugins.chooseZip(
      await zipFile("bad.zip", {
        ".claude-plugin/plugin.json": JSON.stringify({ name: "Bad Name" }),
        "skills/review/SKILL.md": "---\nname: review\ndescription: x\n---\n",
      })
    );
    await plugins.expectUploadError(
      "The plugin name 'Bad Name' in .claude-plugin/plugin.json must use only lowercase letters"
    );

    await plugins.chooseZip(
      await zipFile("empty.zip", {
        ".claude-plugin/plugin.json": JSON.stringify({ name: "pw-empty" }),
      })
    );
    await plugins.expectUploadError(
      "This plugin has no skill, command, hook or MCP server that Onyx uses."
    );

    await plugins.chooseZip(
      await zipFile("skill.zip", {
        "SKILL.md": "---\nname: pw-skill-only\ndescription: x\n---\n\nDo it.\n",
      })
    );
    await plugins.expectPreviewText("This upload is a skill");
  });

  test("the Integrations tab shows each need state with its action", async ({
    page,
  }) => {
    const plugins = new CustomizePluginPage(page);
    // A need that an integration serves shows as that integration.
    const app = (need: string) => `PW Plugin ${need} ${suffix}`;
    await plugins.goto(pluginIds[0]!, "integrations");
    await plugins.expectNeed(app("pw-on"), "Connected");
    await plugins.expectNeed(app("pw-sign-in"), "Not connected");
    await plugins.expectNeedButton(
      app("pw-sign-in"),
      /^Connect PW Plugin pw-sign-in/
    );
    await plugins.expectNeed("pw-local", "Not available");
    await plugins.expectNeed("pw-missing", "Not available");

    await plugins.expectNeed(app("pw-off"), "Connected");
    await new OnyxApiClient(page.request).setIntegrationEnabled(
      integrationIds["pw-off"]!,
      false
    );
    await page.reload();
    await plugins.expectNeed(app("pw-off"), "Not connected");
    await plugins.connectNeed(app("pw-off"));
    await plugins.expectNeed(app("pw-off"), "Connected");

    await plugins.addNeedIntegration("pw-missing");
    await plugins.expectIntegrationPrefill("pw-missing", `${base}/missing`);
  });
});
