import { expect, type Locator, type Page } from "@playwright/test";

export class AdminUsagePage {
  readonly page: Page;
  readonly usageRows: Locator;
  readonly nextPageButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.usageRows = page.locator('tr[aria-label^="View usage details for "]');
    // The user table is the first table of the page.
    this.nextPageButton = page
      .getByRole("button", { name: "Next page", exact: true })
      .first();
  }

  async goto(): Promise<void> {
    await this.page.goto("/admin/usage-and-analytics");
    await expect(this.usageRows.first()).toBeVisible({ timeout: 15_000 });
  }

  async expectUser(email: string): Promise<void> {
    const row = this.page.getByRole("row", {
      name: `View usage details for ${email}`,
    });
    // The table shows ten users a page, highest spend first, so the user's
    // row can be on a later page.
    await expect(async () => {
      if (await row.isVisible()) return;
      if ((await this.nextPageButton.count()) > 0) {
        await this.nextPageButton.click({ timeout: 1_000 });
      }
      await expect(row).toBeVisible({ timeout: 1_000 });
    }).toPass();
  }
}
