import { test, expect } from "@tests/e2e/fixtures/base";
import { AdminAgentsPage } from "@tests/e2e/pages/AdminAgentsPage";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import {
  deleteGrantGroups,
  grantAddAgents,
} from "@tests/e2e/utils/grantPermissions";

test.use({ storageState: "admin_auth.json" });

test("an admin edits another user's agent without leaving the admin panel", async ({
  page,
  browser,
}) => {
  const ownerContext = await browser.newContext({ storageState: undefined });
  const ownerPage = await ownerContext.newPage();
  const grantGroupIds: number[] = [];
  const api = new OnyxApiClient(page.request);
  const name = `Admin edit agent ${Date.now()}`;
  let agentId: number | null = null;
  try {
    const { email } = await loginAsRandomUser(ownerPage);
    grantGroupIds.push(await grantAddAgents(browser, email));
    agentId = await new OnyxApiClient(ownerPage.request).createAgent(
      name,
      "Before the admin edit",
      { isPublic: false }
    );

    const visited: string[] = [];
    page.on("framenavigated", (frame) => {
      if (frame === page.mainFrame())
        visited.push(new URL(frame.url()).pathname);
    });

    const agents = new AdminAgentsPage(page);
    await agents.goto();
    await agents.openAgent(name, agentId);
    await agents.editAgentButton.click();
    await expect(page).toHaveURL(
      new RegExp(`/admin/agents/${agentId}\\?tab=overview&edit=1$`)
    );

    const editor = new AgentEditorPage(page);
    await expect(editor.descriptionInput).toHaveValue("Before the admin edit");
    await editor.descriptionInput.fill("After the admin edit");
    await editor.saveTab("Overview");

    await expect(page).toHaveURL(new RegExp(`/admin/agents/${agentId}$`));
    await agents.expectDescription("After the admin edit");
    expect((await api.getAssistant(agentId)).description).toBe(
      "After the admin edit"
    );
    expect(visited.filter((path) => path.startsWith("/app/customize"))).toEqual(
      []
    );
  } finally {
    if (agentId !== null) await api.deleteAgent(agentId);
    await deleteGrantGroups(browser, grantGroupIds);
    await ownerContext.close();
  }
});

test("the old stats URL opens the agent's Activity tab", async ({ page }) => {
  const api = new OnyxApiClient(page.request);
  const agentId = await api.createAgent(`Stats agent ${Date.now()}`);
  try {
    await page.goto(`/ee/agents/stats/${agentId}`);
    await expect(page).toHaveURL(
      new RegExp(`/app/customize/agents/${agentId}\\?tab=activity$`)
    );
    await expect(new AdminAgentsPage(page).activityTab).toHaveAttribute(
      "aria-selected",
      "true"
    );
  } finally {
    await api.deleteAgent(agentId);
  }
});
