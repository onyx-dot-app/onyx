/**
 * Personal access tokens on the 3rd Party Access settings tab: create, copy,
 * use against the API, and revoke.
 */
import { request } from "@playwright/test";
import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";
import { SettingsThirdPartyAccessPage } from "@tests/e2e/pages/SettingsThirdPartyAccessPage";

/** GET `path` with the token only: no session cookie. */
async function getWithToken(
  baseURL: string | undefined,
  token: string,
  path: string
): Promise<{ status: number; body: string }> {
  const context = await request.newContext({
    baseURL,
    storageState: { cookies: [], origins: [] },
    extraHTTPHeaders: { Authorization: `Bearer ${token}` },
  });
  try {
    const response = await context.get(path);
    return { status: response.status(), body: await response.text() };
  } finally {
    await context.dispose();
  }
}

test.describe("Personal access tokens", () => {
  let email: string;

  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
    ({ email } = await loginAsRandomUser(page));
  });

  test("a created token can be copied and used until it is revoked", async ({
    page,
    baseURL,
  }) => {
    await page
      .context()
      .grantPermissions(["clipboard-read", "clipboard-write"]);
    const tokens = new SettingsThirdPartyAccessPage(page);
    await tokens.load();

    await tokens.openCreateModal();
    await tokens.fillName("Workflow token");
    await tokens.selectExpiration("7 days");
    const token = await tokens.submit();
    expect(token).toMatch(/^onyx_pat_/);
    await tokens.copyCreatedToken(token);
    await tokens.closeCreatedToken();
    await expect(tokens.tokenRow("Workflow token")).toContainText(
      "Full access"
    );

    const me = await getWithToken(baseURL, token, "/api/me");
    expect(me.status).toBe(200);
    expect(JSON.parse(me.body).email).toBe(email);

    await tokens.revokeToken("Workflow token");
    await expect(tokens.tokenRow("Workflow token")).toHaveCount(0);

    const revoked = await getWithToken(baseURL, token, "/api/me");
    expect(revoked.status).toBe(403);
  });

  test("revoking one of several tokens keeps the others", async ({ page }) => {
    const tokens = new SettingsThirdPartyAccessPage(page);
    await tokens.load();

    for (const { name, expiration } of [
      { name: "Token 1", expiration: "7 days" },
      { name: "Token 2", expiration: "365 days" },
      { name: "Token 3", expiration: "No expiration" },
    ]) {
      await tokens.openCreateModal();
      await tokens.fillName(name);
      await tokens.selectExpiration(expiration);
      await tokens.submit();
      await tokens.closeCreatedToken();
      await expect(tokens.tokenRow(name)).toBeVisible();
    }
    await expect(tokens.tokenRow("Token 1")).toContainText("Expires in");
    await expect(tokens.tokenRow("Token 3")).toContainText("Never expires");

    await tokens.revokeToken("Token 2");

    await expect(tokens.tokenRow("Token 2")).toHaveCount(0);
    await expect(tokens.tokenRow("Token 1")).toBeVisible();
    await expect(tokens.tokenRow("Token 3")).toBeVisible();
  });

  test("a limited token reaches only what its scope allows", async ({
    page,
    baseURL,
  }) => {
    const tokens = new SettingsThirdPartyAccessPage(page);
    await tokens.load();

    await tokens.openCreateModal();
    await tokens.fillName("Search token");
    await tokens.chooseLimitedAccess();
    await tokens.toggleScope("Search Read");
    const token = await tokens.submit();
    await tokens.closeCreatedToken();
    await expect(tokens.tokenRow("Search token")).toContainText("Read search");

    const me = await getWithToken(baseURL, token, "/api/me");
    expect(me.status).toBe(200);
    const pats = await getWithToken(baseURL, token, "/api/user/pats");
    expect(pats.status).toBe(403);
  });
});
