import { Page, test, expect } from "@tests/e2e/fixtures/base";
import { loginAs } from "@tests/e2e/utils/auth";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";

// Regression coverage for the self-hosted "anonymous chat enabled but can't chat
// as anonymous user" bug: when an admin enables anonymous chat, a logged-out
// visitor should reach the chat surface (/app) instead of being redirected to
// the login page.

// Patch global settings via the admin PATCH endpoint, which merges only the
// fields sent. `page` must be authenticated as an admin.
async function patchAdminSettings(
  page: Page,
  patch: Record<string, unknown>
): Promise<void> {
  const patchRes = await page.request.patch("/api/admin/settings", {
    data: patch,
  });
  expect(patchRes.ok()).toBe(true);
}

// @exclusive: mutates the global `anonymous_user_enabled` setting, which is
// shared across the single-tenant backend, so it must run serially in isolation.
test.describe("Anonymous chat access @exclusive", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    await loginAs(page, "admin");
  });

  test.afterEach(async ({ page }) => {
    // Restore the defaults so other suites start from a clean state.
    await loginAs(page, "admin");
    await patchAdminSettings(page, {
      anonymous_user_enabled: false,
      disable_default_assistant: false,
    });
  });

  test("logged-out visitor is redirected to login when anonymous chat is disabled", async ({
    page,
  }) => {
    await patchAdminSettings(page, { anonymous_user_enabled: false });
    await page.context().clearCookies();

    await page.goto("/app");
    await page.waitForLoadState("networkidle");

    await expect(page).toHaveURL(/\/auth\/login/);

    const me = await page.request.get("/api/me");
    expect(me.ok()).toBe(false);
  });

  test("logged-out visitor reaches chat as anonymous user when enabled", async ({
    page,
  }) => {
    await patchAdminSettings(page, { anonymous_user_enabled: true });
    await page.context().clearCookies();

    await page.goto("/app");
    await page.waitForLoadState("networkidle");

    // The cookie-less visitor stays on the chat surface instead of being bounced
    // to login.
    await expect(page).toHaveURL(/\/app(\/|\?|$)/);
    await expect(page).not.toHaveURL(/\/auth\/login/);

    const me = await page.request.get("/api/me");
    expect(me.ok()).toBe(true);
    const body = await me.json();
    expect(body.is_anonymous_user).toBe(true);
  });

  test("'continue as guest' on the login page leads to chat when enabled", async ({
    page,
  }) => {
    await patchAdminSettings(page, { anonymous_user_enabled: true });
    await page.context().clearCookies();

    await page.goto("/auth/login");
    await page.waitForLoadState("networkidle");

    const guestLink = page.getByRole("link", { name: /continue as guest/i });
    await expect(guestLink).toBeVisible();
    await guestLink.click();

    await expect(page).toHaveURL(/\/app(\/|\?|$)/);
  });

  test("anonymous visitor receives the disable_default_assistant setting when enabled", async ({
    page,
  }) => {
    await patchAdminSettings(page, {
      anonymous_user_enabled: true,
      disable_default_assistant: true,
    });
    await page.context().clearCookies();

    await page.goto("/app");
    await page.waitForLoadState("networkidle");
    await expect(page).toHaveURL(/\/app(\/|\?|$)/);

    // Regression: /api/settings used to 403 for the anonymous user, so the FE
    // silently fell back to defaults (disable_default_assistant=false) and the
    // "Always Start with an Agent" admin setting never took effect. It must now
    // be readable as the anonymous user and reflect the admin's value.
    const settings = await page.request.get("/api/settings");
    expect(settings.ok()).toBe(true);
    const body = await settings.json();
    expect(body.disable_default_assistant).toBe(true);
  });

  test("anonymous visitor browses the agent catalog but not other Customize pages", async ({
    page,
  }) => {
    await patchAdminSettings(page, { anonymous_user_enabled: true });
    await page.context().clearCookies();

    const shell = new AppShellPage(page);
    await shell.goto("/app");
    await shell.clickRailTab("customize");
    await expect(new CustomizePage(page).title("Agents")).toBeVisible();

    await shell.goto("/app/agents");
    await expect(page).toHaveURL(/\/app\/customize\/agents$/);
    await shell.goto("/app/customize/skills");
    await expect(page).toHaveURL(/\/auth\/login/);
  });
});
