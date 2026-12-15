/**
 * E2E Test: Email Verification Success Flow
 * Tests that the login page displays verification success message when redirected from email verification
 */
import { test, expect } from "@tests/e2e/fixtures/base";

test("Login page shows verification success message after email verification", async ({
  page,
}) => {
  // Clear cookies so we hit the login page as an unauthenticated user
  await page.context().clearCookies();

  await page.goto("/auth/login?verified=true");
  await page.waitForLoadState("networkidle");

  await expect(
    page.getByText("Your email has been verified! Please sign in to continue.")
  ).toBeVisible();

  await expect(page.getByTestId("email")).toBeVisible();
  await expect(page.getByTestId("password")).toBeVisible();
});
