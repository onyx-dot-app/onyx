import { test } from "@tests/e2e/fixtures/base";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { loginAs, loginAsRandomUser } from "@tests/e2e/utils/auth";
import { OnyxApiClient } from "@tests/e2e/utils/onyxApiClient";

test.use({ storageState: "admin_auth.json" });

test("Chat sidebar lists pinned agents and keeps a dragged order", async ({
  page,
}) => {
  const first = `Pinned A ${Date.now()}`;
  const second = `Pinned B ${Date.now()}`;
  const admin = new OnyxApiClient(page.request);
  const ids = [await admin.createAgent(first), await admin.createAgent(second)];
  try {
    // A new user owns these pins alone.
    await page.context().clearCookies();
    await loginAsRandomUser(page);
    await new OnyxApiClient(page.request).setPinnedAgents(ids);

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
    for (const id of ids) await admin.deleteAgent(id);
  }
});
