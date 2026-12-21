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

  /** Picks an option of the confirm step's status filter, such as
   * "Cannot use (1)". */
  async filterByStatus(option: string): Promise<void> {
    await this.main
      .getByRole("combobox", { name: "Filter by status", exact: true })
      .click();
    await this.page.getByRole("option", { name: option, exact: true }).click();
  }

  /** Opens the details of one plugin of the confirm step, checks them and
   * closes the dialog. */
  async expectEntryDetails(name: string, texts: string[]): Promise<void> {
    await this.main
      .getByRole("row", { name: `Show the details of ${name}`, exact: true })
      .click();
    const dialog = this.page.getByRole("dialog");
    for (const text of texts)
      await expect(dialog.getByText(text, { exact: true })).toBeVisible();
    await dialog.getByRole("button", { name: "Close", exact: true }).click();
    await expect(dialog).toHaveCount(0);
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
