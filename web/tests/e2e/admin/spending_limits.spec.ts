import type { SpendingLimitsResponse } from "@onyx-ai/shared/api";
import { test, type Page } from "@tests/e2e/fixtures/base";
import { ChatPage } from "@tests/e2e/chat/ChatPage";
import { AdminSpendingLimitsPage } from "@tests/e2e/pages/AdminSpendingLimitsPage";

/**
 * Spending limits are a server-side gate, so this is a real e2e: it sets a tiny
 * per-user token budget on the admin page, checks it persists, then sends real
 * chats until usage passes it and the usage-limit banner shows.
 *
 * Requires a working LLM provider in the e2e environment. The same admin user
 * sets the limit and chats, so the per-user default applies to them. The limit
 * applies to every user, so the spec runs @exclusive, apart from other chats.
 */
test.use({ storageState: "admin_auth.json" });

const PER_USER_CARD = "workspace/per-user";

async function clearPerUserCard(page: Page): Promise<void> {
  const response = await page.request.get("/api/admin/spending-limits");
  const { workspace_per_user }: SpendingLimitsResponse = await response.json();
  for (const { id } of workspace_per_user.limits) {
    await page.request.delete(`/api/admin/spending-limits/limits/${id}`);
  }
  await page.request.patch(`/api/admin/spending-limits/${PER_USER_CARD}`, {
    data: { enabled: true },
  });
}

test.describe("spending limits block chat @exclusive", () => {
  // The test starts from an empty card, whatever an earlier run left.
  test.beforeEach(async ({ page }) => clearPerUserCard(page));
  test.afterEach(async ({ page }) => clearPerUserCard(page));

  test("a per-user token limit saved on the page surfaces the usage-limit banner", async ({
    page,
  }) => {
    const limits = new AdminSpendingLimitsPage(page);
    await limits.goto();
    await limits.createTokenLimit(PER_USER_CARD, 1);
    await limits.reload();
    await limits.expectTokenLimit(PER_USER_CARD, 1);

    const chat = new ChatPage(page);
    await chat.goto();
    await chat.sendUntilUsageLimit(8);
    await chat.expectAccountUsageLimit();
  });
});
