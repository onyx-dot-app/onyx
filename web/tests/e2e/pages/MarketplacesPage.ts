import { type Locator, type Page, expect } from "@playwright/test";

export interface MarketplaceSourceInput {
  repository: string;
  folder?: string;
  ref?: string;
}

/** Plugins > Marketplaces: the add form and one marketplace's page, both
 * subpages of the Plugins tab of Customize. */
export class MarketplacesPage {
  readonly page: Page;
  /** The page's main area; the add form and the detail page are pages. */
  readonly main: Locator;

  constructor(page: Page) {
    this.page = page;
    this.main = page.locator("[data-main-container]");
  }

  private heading(name: string): Locator {
    return this.main.getByRole("heading", { level: 1, name, exact: true });
  }

  async openAddForm(): Promise<void> {
    await this.page.goto("/app/customize/plugins");
    await this.main.getByRole("button", { name: "Add", exact: true }).click();
    await this.page
      .getByRole("menuitem", { name: "Add marketplace", exact: true })
      .click();
    await expect(this.heading("Add Marketplace")).toBeVisible();
  }

  async enterSource(source: MarketplaceSourceInput): Promise<void> {
    await this.main.getByLabel("Repository").fill(source.repository);
    if (source.folder || source.ref)
      await this.main.getByRole("button", { name: "Expand Advanced" }).click();
    if (source.folder) await this.main.getByLabel("Folder").fill(source.folder);
    if (source.ref)
      await this.main.getByLabel("Branch, Tag or Commit").fill(source.ref);
    await this.main
      .getByRole("button", { name: "Continue", exact: true })
      .click();
    await expect(this.heading("Confirm Marketplace")).toBeVisible();
  }

  async expectResolved(texts: string[]): Promise<void> {
    for (const text of texts)
      await expect(
        this.main.getByText(text, { exact: true }).first()
      ).toBeVisible();
  }

  async showUnusable(count: number): Promise<void> {
    await this.main
      .getByRole("button", {
        name: `Show ${count} ${count === 1 ? "entry" : "entries"} that Onyx cannot use`,
        exact: true,
      })
      .click();
  }

  /** Adds the marketplace; its page opens. */
  async add(): Promise<void> {
    await this.main
      .getByRole("button", { name: "Add marketplace", exact: true })
      .click();
    await expect(this.page).toHaveURL(
      /\/app\/customize\/plugins\?marketplaces=/
    );
    await expect(this.heading("Confirm Marketplace")).toHaveCount(0);
  }

  /** The facts and the sync state of the open marketplace's page. */
  async expectDetail(texts: string[]): Promise<void> {
    for (const text of texts)
      await expect(
        this.main.getByText(text, { exact: true }).first()
      ).toBeVisible();
  }

  async syncNow(): Promise<void> {
    await this.main
      .getByRole("button", { name: "Sync now", exact: true })
      .click();
  }
}
