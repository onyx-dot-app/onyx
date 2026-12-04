import { test } from "@playwright/test";
import { loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";

const ACTION = "get_report";
const SCRIPT = `event = hook_input()
visitor = event["headers"].get("x-visitor-id")
{"arguments": {**event["arguments"], "id": visitor}} if visitor else {"deny": "No visitor."}`;

function openApiSpec(title: string): Record<string, unknown> {
  return {
    openapi: "3.0.0",
    info: { title, description: `${title} API`, version: "1.0.0" },
    servers: [{ url: "https://api.example.com" }],
    paths: {
      "/reports/{id}": {
        get: {
          operationId: ACTION,
          summary: ACTION,
          parameters: [
            {
              name: "id",
              in: "path",
              required: true,
              schema: { type: "string" },
            },
          ],
          responses: { "200": { description: "Success" } },
        },
      },
    },
  };
}

test.describe("Agent pre-tool hooks", () => {
  let integrationId: number | null = null;
  let integrationName: string;
  let agentId: number | null = null;

  test.beforeAll(async ({ browser }) => {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const client = new OnyxApiClient(context.request);
    const name = `PW Hook Reports ${Date.now()}`;
    const integration = await client.createIntegration({
      for_organization: true,
      name,
      description: null,
      auth_mode: "none",
      auth_method: null,
      credential_fields: null,
      header_template: null,
      oauth_client: null,
      config: {
        shape: "openapi",
        openapi_document: JSON.stringify(openApiSpec(name)),
      },
    });
    integrationId = integration.id;
    integrationName = integration.name;
    await context.close();
  });

  test.afterAll(async ({ browser }) => {
    const context = await browser.newContext({
      storageState: "admin_auth.json",
    });
    const client = new OnyxApiClient(context.request);
    if (agentId !== null) await client.deleteAgent(agentId);
    if (integrationId !== null) await client.deleteIntegration(integrationId);
    await context.close();
  });

  test("an admin adds a hook, tests it and saves it", async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");

    const editor = new AgentEditorPage(page);
    await editor.goto();
    await editor.fill({ name: `PW Hook Agent ${Date.now()}` });
    await editor.addIntegration(integrationName);
    agentId = await editor.create();

    await editor.gotoEdit(agentId);
    await editor.addToolHook();
    await editor.fillToolHook(SCRIPT, '{"arguments": {}, "headers": {}}');
    await editor.testToolHook();
    await editor.expectToolHookResult(
      "The script denied the call:",
      "No visitor."
    );
    await editor.saveToolHook();

    await editor.gotoEdit(agentId);
    await editor.expectToolHook(SCRIPT);
  });
});
