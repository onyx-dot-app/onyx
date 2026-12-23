import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";

test("the delegation switch needs a description and keeps its value after save", async ({
  page,
}) => {
  await page.context().clearCookies();
  await loginAs(page, "admin");

  const editor = new AgentEditorPage(page);
  let agentId: number | null = null;
  try {
    await editor.goto();
    await editor.fill({ name: `PW Delegation Agent ${Date.now()}` });
    agentId = await editor.create();

    // Onyx picks an agent by its description, so the switch waits for one.
    await editor.editTab(agentId, "Settings");
    await expect(editor.allowDelegationSwitch).not.toBeChecked();
    await expect(editor.allowDelegationSwitch).toBeDisabled();

    await editor.editTab(agentId, "Overview");
    await editor.descriptionInput.fill("Checks facts in research drafts.");
    await editor.saveTab("Overview");

    await editor.editTab(agentId, "Settings");
    await expect(editor.allowDelegationSwitch).toBeEnabled();
    await editor.enableDelegation();
    await editor.saveTab("Settings");
    await editor.editTab(agentId, "Settings");
    await expect(editor.allowDelegationSwitch).toBeChecked();

    // A save that clears the description turns the switch off.
    await editor.editTab(agentId, "Overview");
    await editor.clearDescription();
    await editor.saveTab("Overview");
    await editor.editTab(agentId, "Settings");
    await expect(editor.allowDelegationSwitch).not.toBeChecked();
    await expect(editor.allowDelegationSwitch).toBeDisabled();
  } finally {
    if (agentId !== null)
      await new OnyxApiClient(page.request).deleteAgent(agentId);
  }
});
