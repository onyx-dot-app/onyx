/**
 * Page Object Model for the Spending Limits admin page (/admin/spending-limits).
 * Each card (workspace pool, workspace per-user, a group's pool or per-member)
 * is addressed by its API path, e.g. `workspace/per-user`.
 */

import { type Locator, type Page, expect } from "@playwright/test";

export class AdminSpendingLimitsPage {
  readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  async goto(): Promise<void> {
    await this.page.goto("/admin/spending-limits");
    await expect(this.addButton()).toBeVisible();
  }

  async reload(): Promise<void> {
    await this.page.reload();
    await expect(this.addButton()).toBeVisible();
  }

  addButton(): Locator {
    return this.page.getByRole("button", { name: "Add Limit" });
  }

  card(path: string): Locator {
    return this.page.getByTestId(`spending-limit-card-${path}`);
  }

  /** Selects the tab that holds a workspace card. */
  async openTab(path: "workspace/pool" | "workspace/per-user"): Promise<void> {
    await this.page
      .getByRole("button", {
        name: path === "workspace/pool" ? "Workspace Limits" : "User Limits",
      })
      .click();
  }

  /** Opens the card's all-models limit in the edit modal. */
  async openAllModelsLimit(path: string): Promise<void> {
    await this.card(path)
      .getByRole("button", { name: "Edit limit: All Models" })
      .click();
  }

  /** Creates an all-models limit with this token budget, in thousands of
   *  tokens, through the Add Limit menu and modal. */
  async createTokenLimit(
    path: "workspace/pool" | "workspace/per-user",
    thousands: number
  ): Promise<void> {
    await this.addButton().click();
    await this.page
      .getByRole("menuitem", {
        name: path === "workspace/pool" ? /Workspace Limit/ : /User Limit/,
      })
      .click();
    const dialog = this.page.getByRole("dialog");
    await dialog.getByPlaceholder("No token limit").fill(String(thousands));
    await dialog.getByRole("button", { name: "Create Limit" }).click();
    await expect(this.page.getByText("Spending limits saved")).toBeVisible();
  }

  async expectTokenLimit(
    path: "workspace/pool" | "workspace/per-user",
    thousands: number
  ): Promise<void> {
    await this.openTab(path);
    await this.openAllModelsLimit(path);
    await expect(
      this.page.getByRole("dialog").getByPlaceholder("No token limit")
    ).toHaveValue(String(thousands));
  }
}
