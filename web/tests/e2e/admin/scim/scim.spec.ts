/**
 * E2E Tests: SCIM Token Management
 *
 * Tests the full lifecycle of SCIM tokens — generation, clipboard copy,
 * file download, and regeneration with confirmation.
 */

import { test, expect, gotoScimPage } from "./fixtures";

test.describe("SCIM Token Management", () => {
  test("generate token, copy, and download", async ({
    adminPage,
    mockTokenEndpoint: _mockTokenEndpoint,
  }) => {
    await gotoScimPage(adminPage);

    await adminPage
      .getByRole("button", { name: "Generate SCIM Token" })
      .click();

    // Token modal opens (.first() to skip hidden Radix aria-describedby element)
    await expect(
      adminPage.getByText("Save this key before continuing").first()
    ).toBeVisible({ timeout: 10000 });

    const textarea = adminPage.locator("textarea");
    await textarea.waitFor({ state: "visible" });
    const tokenValue = await textarea.inputValue();
    expect(tokenValue).toContain("scim_test_token_");

    await adminPage
      .context()
      .grantPermissions(["clipboard-read", "clipboard-write"]);
    await adminPage.getByRole("button", { name: "Copy Token" }).click();
    await expect
      .poll(() => adminPage.evaluate(() => navigator.clipboard.readText()), {
        timeout: 5000,
      })
      .toBe(tokenValue);

    const downloadPromise = adminPage.waitForEvent("download");
    await adminPage.getByRole("button", { name: "Download" }).click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toMatch(/^onyx-scim-token-\d+\.txt$/);
  });

  test("regenerate token", async ({ adminPage, mockTokenEndpoint }) => {
    // Start with an existing token so the card shows "Regenerate"
    mockTokenEndpoint.seedToken();
    await gotoScimPage(adminPage);

    await adminPage.getByRole("button", { name: "Regenerate Token" }).click();

    await expect(adminPage.getByText("Regenerate SCIM Token")).toBeVisible();
    await expect(
      adminPage.getByText("Your current SCIM token will be revoked")
    ).toBeVisible();

    const dialog = adminPage.locator('[role="dialog"]');
    await dialog.getByRole("button", { name: "Regenerate Token" }).click();

    await expect(
      adminPage.getByText("Save this key before continuing").first()
    ).toBeVisible({ timeout: 10000 });

    const textarea = adminPage.locator("textarea");
    await textarea.waitFor({ state: "visible" });
    const tokenValue = await textarea.inputValue();
    expect(tokenValue).toContain("scim_test_token_");
  });
});
