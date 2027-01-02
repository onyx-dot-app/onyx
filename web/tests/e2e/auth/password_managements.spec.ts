import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser } from "@tests/e2e/utils/auth";

test.skip("User changes password and logs in with new password", async ({
  page,
}) => {
  // Clear browser context before starting the test
  await page.context().clearCookies();
  await page.context().clearPermissions();

  const { email: uniqueEmail, password: initialPassword } =
    await loginAsRandomUser(page);
  const newPassword = "newPassword456!";

  await page.click("#onyx-user-dropdown");
  await page.getByText("Settings").click();
  await page.getByRole("button", { name: "Password" }).click();

  await page.getByLabel("Current Password").fill(initialPassword);
  await page.getByLabel("New Password", { exact: true }).fill(newPassword);
  await page.getByLabel("Confirm New Password").fill(newPassword);
  await page.getByRole("button", { name: "Change Password" }).click();

  await expect(page.getByText("Password changed successfully")).toBeVisible();

  await page.getByRole("button", { name: "Close modal", exact: true }).click();
  await page.click("#onyx-user-dropdown");
  await page.getByText("Log out").click();

  await page.goto("/auth/login");
  await page.getByTestId("email").fill(uniqueEmail);
  await page.getByTestId("password").fill(newPassword);
  await page.getByRole("button", { name: "Log In" }).click();

  await expect(page).toHaveURL("http://localhost:3000/app");
  await expect(page.getByText("Explore Agents")).toBeVisible();
});
