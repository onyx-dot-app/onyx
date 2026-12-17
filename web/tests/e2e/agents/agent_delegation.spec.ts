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
    await expect(editor.allowDelegationSwitch).not.toBeChecked();
    await expect(editor.allowDelegationSwitch).toBeDisabled();

    await editor.fill({
      name: `PW Delegation Agent ${Date.now()}`,
      description: "Checks facts in research drafts.",
    });
    await expect(editor.allowDelegationSwitch).toBeEnabled();
    await editor.allowDelegationSwitch.click();

    agentId = await editor.create();

    await editor.gotoEdit(agentId);
    await expect(editor.allowDelegationSwitch).toBeChecked();
    // Save turns it off without a description, so the switch shows off.
    await editor.clearDescription();
    await expect(editor.allowDelegationSwitch).not.toBeChecked();
  } finally {
    if (agentId !== null)
      await new OnyxApiClient(page.request).deleteAgent(agentId);
  }
});
