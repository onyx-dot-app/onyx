import { test, expect } from "@tests/e2e/fixtures/base";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { AgentEditorPage } from "@tests/e2e/pages/AgentEditorPage";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";
import { loginAs, loginAsRandomUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

test.use({ storageState: "admin_auth.json" });

test("Customize → Agents creates, lists, edits and shares an agent", async ({
  page,
}) => {
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  const name = `Customize agent ${Date.now()}`;
  const customize = new CustomizePage(page);
  const editor = new AgentEditorPage(page);
  await customize.goto("Agents");
  await editor.openFromSidebar();
  await editor.fill({ name, instructions: "Answer briefly." });
  const agentId = await editor.create();
  try {
    await customize.goto("Agents");
    // A new agent is on for its creator.
    await customize.expectInSection(name, "Your agents");
    await customize.openMenuItem(name, "Pin to Sidebar");
    await customize.openMenuItem(name, "Unpin from Sidebar");
    await customize.openAgent(name);
    // The gear opens the tab's editor in place.
    await customize.editAgent();
    await page.waitForURL(
      `**/app/customize/agents/${agentId}?tab=overview&edit=1`
    );
    await editor.expectEditing("Overview");
    await editor.rename(`${name} edited`);

    await customize.goto("Agents");
    await customize.search(name);
    expect(await customize.openAgent(`${name} edited`)).toBe(agentId);
    const chat = new ChatPage(page);
    await customize.copyAgentFact("Copy agent ID", agentId);
    await chat.expectClipboardText(String(agentId));
    await customize.copyAgentFact("Copy link", agentId);
    const origin = new URL(page.url()).origin;
    await chat.expectClipboardText(`${origin}/app?agentId=${agentId}`);
    // The page has no API tab; an editor changes the avatar in its header.
    await customize.expectNoApiTab();
    const saved = page.waitForResponse(
      (response) =>
        response.url().endsWith(`/api/persona/${agentId}/avatar`) &&
        response.request().method() === "PATCH"
    );
    await customize.pickAgentAvatarIcon("Info");
    expect((await saved).ok()).toBe(true);
    expect(
      (await new OnyxApiClient(page.request).getAssistant(agentId)).icon_name
    ).toBe("Info");
    await customize.chatWithAgent();
    await expect(page).toHaveURL(new RegExp(`/app\\?agentId=${agentId}$`));
  } finally {
    await new OnyxApiClient(page.request).deleteAgent(agentId);
  }
});

test("Customize → Agents adds and disables agents as it does plugins", async ({
  page,
}) => {
  const stamp = Date.now();
  const available = `Available agent ${stamp}`;
  const required = `Required agent ${stamp}`;
  const adminClient = new OnyxApiClient(page.request);
  const availableId = await adminClient.createAgent(available);
  const requiredId = await adminClient.createAgent(required);
  await adminClient.setAgentInstallationPolicy(requiredId, "REQUIRED");
  try {
    // A new user, so the choices belong to this test alone.
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    const customize = new CustomizePage(page);
    await customize.goto("Agents");

    await customize.expectInSection(available, "From your organization");
    await customize.enable(available);
    await customize.expectInSection(available, "Your agents");
    // The page shows only Your agents, so the disabled card leaves it.
    await customize.openMenuItem(available, "Disable");
    await expect(customize.agentRow(available)).toHaveCount(0);
    await customize.expectInSection(available, "From your organization");

    await customize.expectInSection(required, "Your agents");
    await customize.expectDisableLocked(required);
  } finally {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    await adminClient.deleteAgent(availableId);
    await adminClient.deleteAgent(requiredId);
  }
});

test("old /app/agents URLs redirect to Customize → Agents", async ({
  page,
}) => {
  const shell = new AppShellPage(page);
  await shell.goto("/app/agents");
  await expect(page).toHaveURL(/\/app\/customize\/agents$/);
  await shell.goto("/app/agents/create");
  await expect(page).toHaveURL(/\/app\/customize\/agents\/new$/);
  const client = new OnyxApiClient(page.request);
  const agentId = await client.createAgent(`Redirect agent ${Date.now()}`);
  try {
    await shell.goto(`/app/agents/edit/${agentId}`);
    await expect(page).toHaveURL(
      new RegExp(`/app/customize/agents/${agentId}\\?tab=overview&edit=1$`)
    );
    // An editor page's link from before the tabs opens the same editor.
    await shell.goto(`/app/customize/agents/${agentId}/edit`);
    await expect(page).toHaveURL(
      new RegExp(`/app/customize/agents/${agentId}\\?tab=overview&edit=1$`)
    );
    await new AgentEditorPage(page).expectEditing("Overview");
  } finally {
    await client.deleteAgent(agentId);
  }
});

test("browser Back with unsaved changes asks, and Cancel keeps the history", async ({
  page,
}) => {
  const client = new OnyxApiClient(page.request);
  const name = `Back guard agent ${Date.now()}`;
  const agentId = await client.createAgent(name);
  try {
    const customize = new CustomizePage(page);
    const editor = new AgentEditorPage(page);
    // A full page load: its history entry has no navigation depth.
    await customize.goto("Agents");
    await customize.search(name);
    await customize.openAgent(name);
    await customize.editAgent();
    await editor.expectEditing("Overview");
    await editor.descriptionInput.fill("Changed but not saved");
    const entries = await page.evaluate(() => window.history.length);

    await page.goBack();
    await expect(editor.unsavedDialog).toBeVisible();
    await editor.keepEditing();
    await expect(page).toHaveURL(
      new RegExp(`/app/customize/agents/${agentId}\\?tab=overview&edit=1$`)
    );
    // The guard's undo lands a moment after the dialog shows.
    await expect
      .poll(() => page.evaluate(() => window.history.length))
      .toBe(entries);
    await expect(editor.descriptionInput).toHaveValue("Changed but not saved");

    await page.goBack();
    await editor.discardChanges();
    await expect(page).toHaveURL(/\/app\/customize\/agents(\?|$)/);
    // The page's entry is still in history.
    await page.goForward();
    await expect(page).toHaveURL(
      new RegExp(`/app/customize/agents/${agentId}`)
    );
  } finally {
    await client.deleteAgent(agentId);
  }
});
