import { test, type Browser, type Page } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser, loginAs } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import {
  deleteGrantGroups,
  grantAddAgents,
} from "@tests/e2e/utils/grantPermissions";

/** Signs in a new user who may add agents, creates their agent and opens
 * its Settings tab, which holds the Default Model selector. Returns the ID of
 * the grant group, for cleanup. */
async function openNewAgentSettings(
  page: Page,
  browser: Browser
): Promise<number> {
  const { email } = await loginAsRandomUser(page);
  const grantGroupId = await grantAddAgents(browser, email);
  const editor = new AgentEditorPage(page);
  await editor.goto();
  await editor.fill({ name: `Model picker agent ${Date.now()}` });
  const agentId = await editor.create();
  await editor.editTab(agentId, "Settings");
  return grantGroupId;
}

/**
 * This test verifies that LLM Provider RBAC works correctly in the assistant editor.
 *
 * Test scenario:
 * 1. Create a restricted LLM provider (not public, assigned to specific group)
 * 2. Create a user who doesn't have access to the restricted provider
 * 3. Open the Settings tab of the user's agent
 * 4. Verify the restricted provider doesn't appear in the LLM selector
 */

test("Restricted LLM Provider should not appear for unauthorized users", async ({
  page,
  browser,
}) => {
  await page.context().clearCookies();

  await loginAs(page, "admin");
  await page.waitForLoadState("networkidle");

  const restrictedGroupName = `Restricted Group ${Date.now()}`;
  let groupId: number | null = null;
  let providerId: number | null = null;
  const grantGroupIds: number[] = [];

  const client = new OnyxApiClient(page.request);

  try {
    groupId = await client.createUserGroup(restrictedGroupName);
    console.log(`Created user group with ID: ${groupId}`);

    const restrictedProviderName = `Restricted Provider ${Date.now()}`;
    providerId = await client.createRestrictedProvider(
      restrictedProviderName,
      groupId
    );
    console.log(
      `Created restricted provider "${restrictedProviderName}" with ID: ${providerId}`
    );

    // Step 4: Logout and login as a random user (who won't be in the restricted group)
    await page.context().clearCookies();
    grantGroupIds.push(await openNewAgentSettings(page, browser));

    const agentEditor = new AgentEditorPage(page);
    await agentEditor.expectDefaultModelOptions({
      visible: [/Default|GPT|Claude/i],
      hidden: [restrictedProviderName],
    });

    console.log(
      `✓ Verified restricted provider "${restrictedProviderName}" does not appear for unauthorized user`
    );
  } finally {
    // Cleanup: Login as admin again to delete test fixtures
    await page.context().clearCookies();
    await loginAs(page, "admin");
    await page.waitForLoadState("networkidle");

    if (providerId) {
      await client.deleteProvider(providerId);
      console.log(`Deleted provider with ID: ${providerId}`);
    }

    if (groupId) {
      await client.deleteUserGroup(groupId);
      console.log(`Deleted user group with ID: ${groupId}`);
    }
    await deleteGrantGroups(browser, grantGroupIds);
  }
});

test("Agent-restricted provider appears in its default model selector", async ({
  page,
}) => {
  await page.context().clearCookies();
  await loginAs(page, "admin");

  const client = new OnyxApiClient(page.request);
  const suffix = Date.now();
  let agentId: number | null = null;
  let providerId: number | null = null;

  try {
    agentId = await client.createAgent(`Restricted Model Agent ${suffix}`);
    const providerName = `Agent Provider ${suffix}`;
    providerId = await client.createAgentRestrictedProvider(providerName, [
      agentId,
    ]);

    const agentEditor = new AgentEditorPage(page);
    await agentEditor.editTab(agentId, "Settings");
    await agentEditor.expectDefaultModelOptions({
      visible: [providerName],
    });
  } finally {
    if (providerId) {
      await client.deleteProvider(providerId);
    }
    if (agentId) {
      await client.deleteAgent(agentId);
    }
  }
});

test("Default Model selector shows available models", async ({
  page,
  browser,
}) => {
  await page.context().clearCookies();
  const grantGroupId = await openNewAgentSettings(page, browser);
  try {
    await new AgentEditorPage(page).expectDefaultModelOptions({
      visible: [/default/i],
    });
  } finally {
    await deleteGrantGroups(browser, [grantGroupId]);
  }
});
