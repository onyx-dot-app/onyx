import { test, expect } from "@tests/e2e/fixtures/base";
import { loginAsRandomUser, loginAs } from "@tests/e2e/utils/auth";
import {
  TEST_ADMIN2_CREDENTIALS,
  TEST_ADMIN_CREDENTIALS,
} from "@tests/e2e/constants";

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

test.use({ storageState: "admin2_auth.json" });

test.skip("Admin resets own password and logs in with new password", async ({
  page,
}) => {
  const { email: adminEmail, password: adminPassword } =
    TEST_ADMIN2_CREDENTIALS;
  await page.goto("/admin/indexing-status");

  if (page.url().includes("/auth/login")) {
    await loginAs(page, "admin2");
  }

  await page.goto("/admin/users");

  await page.waitForTimeout(500);
  console.log("Current URL:", page.url());
  const rows = await page.$$eval("tr", (rows) =>
    rows.map((row) => row.textContent)
  );
  console.log("Current rows:", rows);

  console.log("Admin email:", adminEmail);

  await page
    .getByRole("row", { name: adminEmail + " Active" })
    .getByRole("button")
    .click();

  await page.waitForTimeout(500);
  await page.getByRole("button", { name: "Reset Password" }).click();
  await page.getByRole("button", { name: "Reset Password" }).click();

  const newPasswordElement = page.getByTestId("new-password");
  const newPassword = await newPasswordElement.textContent();
  if (!newPassword) {
    throw new Error("New password not found");
  }

  await page.getByLabel("Close modal").click();

  await page.click("#onyx-user-dropdown");
  await page.getByText("Log out").click();

  await page.goto("/auth/login");
  await page.getByTestId("email").fill(adminEmail);
  await page.getByTestId("password").fill(newPassword);

  await page.getByRole("button", { name: "Log In" }).click();

  await expect(page).toHaveURL("http://localhost:3000/app");
  await expect(page.getByText("Explore Agents")).toBeVisible();
});
