import { test, expect } from "@tests/e2e/fixtures/base";
import { expectScreenshot } from "@tests/e2e/utils/visualRegression";

test.describe("Signup flow", () => {
  test.beforeEach(async ({ page }) => {
    await page.context().clearCookies();
  });

  test("Signup page renders correctly", async ({ page }) => {
    await page.goto("/auth/signup");
    await page.waitForLoadState("networkidle");

    await expect(page.getByTestId("email")).toBeVisible();
    await expect(page.getByTestId("password")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Create account" })
    ).toBeVisible();

    await expectScreenshot(page, { name: "signup-page-initial" });
  });

  test("User can create a new account", async ({ page }) => {
    const uniqueEmail = `testuser_${Date.now()}@example.com`;
    const password = "NewUserPassword123!";

    await page.goto("/auth/signup");
    await page.waitForLoadState("networkidle");

    await page.getByTestId("email").fill(uniqueEmail);
    await page.getByTestId("password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();

    // Should redirect to the app page after successful signup
    await expect(page).toHaveURL(/\/app/, { timeout: 10000 });

    const me = await page.request.get("/api/me");
    expect(me.ok()).toBe(true);
    const body = await me.json();
    expect(body.email).toBe(uniqueEmail);
  });

  test("Signup fails with weak password", async ({ page }) => {
    await page.goto("/auth/signup");
    await page.waitForLoadState("networkidle");

    await page.getByTestId("email").fill("newuser@example.com");
    await page.getByTestId("password").fill("weak"); // Too short

    await page.getByTestId("password").blur();

    await expect(page.getByText(/must be between \d/i)).toBeVisible();

    await expect(
      page.getByRole("button", { name: "Create account" })
    ).toBeDisabled();

    await expectScreenshot(page, { name: "signup-weak-password-error" });

    await expect(page).toHaveURL(/\/auth\/signup/);
  });

  test("Signup fails with existing email", async ({ page }) => {
    const existingEmail = "admin_user@example.com";

    await page.goto("/auth/signup");
    await page.waitForLoadState("networkidle");

    await page.getByTestId("email").fill(existingEmail);
    await page.getByTestId("password").fill("SomePassword123!");
    await page.getByRole("button", { name: "Create account" }).click();

    await expect(
      page.getByText("An account already exists with the specified email.", {
        exact: true,
      })
    ).toBeVisible();

    await expectScreenshot(page, { name: "signup-existing-email-error" });

    await expect(page).toHaveURL(/\/auth\/signup/);

    const me = await page.request.get("/api/me");
    expect(me.ok()).toBe(false);
  });

  test("Signup fails with invalid email format", async ({ page }) => {
    await page.goto("/auth/signup");
    await page.waitForLoadState("networkidle");

    await page.getByTestId("email").fill("notavalidemail");
    await page.getByTestId("password").fill("ValidPassword123!");

    await page.getByTestId("email").blur();

    await expect(
      page.getByRole("button", { name: "Create account" })
    ).toBeDisabled();

    await expectScreenshot(page, { name: "signup-invalid-email-error" });

    await expect(page).toHaveURL(/\/auth\/signup/);
  });

  test("Signup fails with disposable email address", async ({ page }) => {
    const disposableEmail = `testuser_${Date.now()}@mailinator.com`;

    await page.goto("/auth/signup");
    await page.waitForLoadState("networkidle");

    await page.getByTestId("email").fill(disposableEmail);
    await page.getByTestId("password").fill("ValidPassword123!");
    await page.getByRole("button", { name: "Create account" }).click();

    await expect(
      page.getByText("Disposable email addresses are not allowed").first()
    ).toBeVisible();

    // Capture the error state with hidden email to avoid non-deterministic diffs
    await expectScreenshot(page, {
      name: "signup-disposable-email-error",
      mask: ["[data-testid='email']"],
    });

    await expect(page).toHaveURL(/\/auth\/signup/);

    const me = await page.request.get("/api/me");
    expect(me.ok()).toBe(false);
  });

  test("Login link navigates to login page", async ({ page }) => {
    await page.goto("/auth/signup");
    await page.waitForLoadState("networkidle");

    const loginLink = page.getByRole("link", { name: /sign in/i });
    await expect(loginLink).toBeVisible();
    await loginLink.click();

    await expect(page).toHaveURL(/\/auth\/login/);
  });
});
