import { test } from "@tests/e2e/fixtures/base";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

test.use({ storageState: "admin_auth.json" });

test("the rail switches windows and the sidebar follows", async ({ page }) => {
  const shell = new AppShellPage(page);
  await shell.goto("/app");
  await shell.expectChatSidebar();

  await shell.clickRailTab("customize");
  await shell.expectUrl(/\/app\/customize\/skills$/);
  await shell.expectCustomizeSidebar();
  await shell.expectChatSidebar(false);

  await shell.clickRailTab("agents");
  await shell.expectUrl(/\/app\/agents$/);
  await shell.expectAgentsSidebar();

  await shell.clickRailTab("scheduled");
  await shell.expectUrl(/\/app\/automations$/);
  await shell.expectScheduledSidebar();

  await shell.clickRailTab("admin");
  await shell.expectUrl(/\/admin\//);
  await shell.expectAdminSidebar();

  await shell.clickRailTab("chat");
  await shell.expectUrl(/\/app$/);
  await shell.expectChatSidebar();
});

test("folding hides the sidebar and keeps the rail", async ({ page }) => {
  const shell = new AppShellPage(page);
  await shell.goto("/app");
  await shell.expectChatSidebar();

  await shell.foldSidebar();
  await shell.expectSidebarFolded();
  await shell.expectChatSidebar(false);
  await shell.expectRailTabVisible("customize");

  await shell.unfoldSidebar();
  await shell.expectSidebarFolded(false);
  await shell.expectChatSidebar();
});

test("folded, hovering the rail shows the shown window's sidebar and clicking a tab opens its window", async ({
  page,
}) => {
  const shell = new AppShellPage(page);
  await shell.goto("/app/customize/skills");
  await shell.foldSidebar();
  await shell.expectCustomizeSidebar(false);

  await shell.hoverRailTab("customize");
  await shell.expectCustomizeSidebar();

  // Another window's tab does not switch the peek.
  await shell.hoverRailTab("agents");
  await shell.expectCustomizeSidebar();
  await shell.expectAgentsSidebar(false);
  // The peek does not navigate.
  await shell.expectUrl(/\/app\/customize\/skills$/);

  await shell.hoverPage("Search");
  await shell.expectCustomizeSidebar(false);

  await shell.clickRailTab("agents");
  await shell.expectUrl(/\/app\/agents$/);
  await shell.hoverPage("Search agents");
  await shell.expectAgentsSidebar();
  await shell.expectSidebarOpen();
});

test("a window's tab returns to its last page; the shown window's tab goes home", async ({
  page,
}) => {
  const api = new OnyxApiClient(page.request);
  const chatId = await api.createChatSession("Rail returns to chat");
  const shell = new AppShellPage(page);
  try {
    await shell.goto(`/app?chatId=${chatId}`);
    await shell.expectWindowPlace("chat", new RegExp(`chatId=${chatId}`));
    await shell.clickRailTab("customize");
    await shell.expectUrl(/\/app\/customize\/skills$/);
    await shell.goto("/app/customize/plugins");

    await shell.clickRailTab("chat");
    await shell.expectUrl(new RegExp(`chatId=${chatId}`));
    await shell.clickRailTab("customize");
    await shell.expectUrl(/\/app\/customize\/plugins$/);

    await shell.clickRailTab("customize");
    await shell.expectUrl(/\/app\/customize\/skills$/);
    await shell.clickRailTab("chat");
    await shell.expectUrl(new RegExp(`chatId=${chatId}`));
    await shell.clickRailTab("chat");
    await shell.expectUrl(/\/app$/);
  } finally {
    await api.deleteChatSession(chatId);
  }
});

test("the logo goes to the shown window's home", async ({ page }) => {
  const shell = new AppShellPage(page);
  await shell.goto("/app/customize/plugins");
  await shell.expectCustomizeSidebar();

  await shell.clickLogo();
  await shell.expectUrl(/\/app\/customize\/skills$/);
  await shell.expectCustomizeSidebar();

  // A peeked sidebar's logo also goes to the shown window's home.
  await shell.goto("/app/customize/plugins");
  await shell.foldSidebar();
  await shell.hoverRailTab("customize");
  await shell.expectCustomizeSidebar();
  await shell.clickLogo();
  await shell.expectUrl(/\/app\/customize\/skills$/);
});

test("in the admin panel, the logo returns to the open chat", async ({
  page,
}) => {
  const api = new OnyxApiClient(page.request);
  const chatId = await api.createChatSession("Admin logo returns to chat");
  const shell = new AppShellPage(page);
  try {
    await shell.goto(`/app?chatId=${chatId}`);
    await shell.expectWindowPlace("chat", new RegExp(`chatId=${chatId}`));
    await shell.clickRailTab("admin");
    await shell.expectAdminSidebar();

    await shell.clickLogo("Chats");
    await shell.expectUrl(new RegExp(`chatId=${chatId}`));
    await shell.expectChatSidebar();
  } finally {
    await api.deleteChatSession(chatId);
  }
});

test("an agent's page stays in the Agents window", async ({ page }) => {
  const api = new OnyxApiClient(page.request);
  // Private, so tests running as other users never see it.
  const agentId = await api.createAgent("Rail agent page", "Stays in Agents", {
    isPublic: false,
  });
  const shell = new AppShellPage(page);
  try {
    await shell.goto(`/app?agentId=${agentId}`);
    await shell.expectAgentsSidebar();
    await shell.expectChatSidebar(false);
  } finally {
    await api.deleteAgent(agentId);
  }
});
