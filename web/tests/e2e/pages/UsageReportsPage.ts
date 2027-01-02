import { expect, type Page } from "@playwright/test";
import { AdminAgentsPage } from "@tests/e2e/pages/AdminAgentsPage";

export class UsageReportsPage {
  constructor(readonly page: Page) {}

  async goto(): Promise<void> {
    await this.page.goto("/admin/usage-and-analytics?tab=reports");
  }

  async reload(): Promise<void> {
    await this.page.reload();
  }

  // Client-side navigation keeps the SWR cache, unlike a reload.
  async leave(): Promise<void> {
    await this.page.locator("a[href='/admin/agents']").first().click();
    await this.page.waitForURL("**/admin/agents");
    await expect(
      this.page.getByRole("button", { name: "Generate Report", exact: true })
    ).toBeHidden();
    // The URL and the frame follow the click at once. The page that was left
    // is gone only when the new page shows. Its container, not its search
    // box: with no custom agents the page shows only its empty state.
    await expect(new AdminAgentsPage(this.page).container).toBeVisible();
  }

  async goBack(): Promise<void> {
    await this.page.goBack();
  }

  async expectPendingRow(): Promise<void> {
    await expect(this.page.getByTestId("pending-report-row")).toBeVisible();
  }

  async expectGenerating(): Promise<void> {
    await this.expectPendingRow();
    await expect(
      this.page.getByRole("button", { name: "Generate Report", exact: true })
    ).toBeDisabled();
  }

  async generateReport(): Promise<void> {
    await this.page
      .getByRole("button", { name: "Generate Report", exact: true })
      .click();
    await this.page.getByRole("menuitem", { name: "All time" }).click();
  }

  async expectCanGenerate(): Promise<void> {
    await expect(
      this.page.getByRole("button", { name: "Generate Report", exact: true })
    ).toBeEnabled();
  }

  async expectFailure(): Promise<void> {
    await expect(
      this.page.getByText("Report generation failed", { exact: true })
    ).toBeVisible();
    await expect(
      this.page.getByRole("button", { name: "Generate Report", exact: true })
    ).toBeEnabled();
  }

  async expectReport(period: string): Promise<void> {
    await expect(
      this.page.getByText(period, { exact: true }).first()
    ).toBeVisible();
  }
}
