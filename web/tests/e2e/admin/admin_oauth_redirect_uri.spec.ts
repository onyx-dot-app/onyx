import { test, expect } from "@tests/e2e/fixtures/base";

test.use({ storageState: "admin_auth.json" });

test("Admin - OAuth Redirect - Missing Code", async ({ page }) => {
  await page.goto("/admin/connectors/slack/oauth/callback?state=xyz");

  await expect(
    page.getByText("Missing authorization code.", { exact: true })
  ).toBeVisible();
});

test("Admin - OAuth Redirect - Missing State", async ({ page }) => {
  await page.goto("/admin/connectors/slack/oauth/callback?code=123");

  await expect(
    page.getByText("Missing state parameter.", { exact: true })
  ).toBeVisible();
});

test("Admin - OAuth Redirect - Invalid Connector", async ({ page }) => {
  await page.goto(
    "/admin/connectors/invalid-connector/oauth/callback?code=123&state=xyz"
  );

  await expect(
    page.getByText("invalid_connector is not a valid source type.", {
      exact: true,
    })
  ).toBeVisible();
});
