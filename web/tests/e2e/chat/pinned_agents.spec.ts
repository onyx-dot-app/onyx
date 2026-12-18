import { test } from "@tests/e2e/fixtures/base";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { loginAs, loginAsRandomUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

test.use({ storageState: "admin_auth.json" });

test("Chat sidebar lists pinned agents and keeps a dragged order", async ({
  page,
}) => {
  const stamp = Date.now();
  const first = `Pinned agent A ${stamp}`;
  const second = `Pinned agent B ${stamp}`;
  const adminClient = new OnyxApiClient(page.request);
  const firstId = await adminClient.createAgent(first);
  const secondId = await adminClient.createAgent(second);
  try {
    // A new user, so the pins and their order belong to this test alone.
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    await new OnyxApiClient(page.request).setPinnedAgents([firstId, secondId]);

    const shell = new AppShellPage(page);
    await shell.goto("/app");
    await shell.expectPinnedAgents([first, second]);

    await shell.dragPinnedAgentAbove(second, first);
    await shell.expectPinnedAgents([second, first]);

    await page.reload();
    await shell.expectPinnedAgents([second, first]);
  } finally {
    await page.context().clearCookies();
    await loginAs(page, "admin");
    await adminClient.deleteAgent(firstId);
    await adminClient.deleteAgent(secondId);
  }
});
