import { test } from "@playwright/test";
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
  await shell.expectUrl(/\/app\/scheduled-tasks$/);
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

test("folded, hovering a rail tab shows its sidebar and clicking opens it", async ({
  page,
}) => {
  const shell = new AppShellPage(page);
  await shell.goto("/app/customize/skills");
  await shell.foldSidebar();
  await shell.expectCustomizeSidebar(false);

  await shell.hoverRailTab("agents");
  await shell.expectAgentsSidebar();
  // The peek does not navigate.
  await shell.expectUrl(/\/app\/customize\/skills$/);

  await shell.hoverExploreAgents();
  await shell.expectAgentsSidebar();

  await shell.hoverPage("Search");
  await shell.expectAgentsSidebar(false);

  // Clicking a rail tab opens its window with the sidebar in place.
  await shell.clickRailTab("agents");
  await shell.expectUrl(/\/app\/agents$/);
  await shell.hoverPage("Search agents");
  await shell.expectAgentsSidebar();
  await shell.expectSidebarOpen();
});

test("in Chat, the Chats tab keeps the open chat", async ({ page }) => {
  const api = new OnyxApiClient(page.request);
  const chatId = await api.createChatSession("Rail home keeps chat");
  const shell = new AppShellPage(page);
  try {
    await shell.goto(`/app?chatId=${chatId}`);
    await shell.expectUrl(new RegExp(`chatId=${chatId}`));

    await shell.clickRailTab("chat");
    await shell.expectUrl(new RegExp(`chatId=${chatId}`));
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
