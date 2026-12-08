import { type Locator, type Page, expect } from "@playwright/test";

/** The admin page that makes a document set (/admin/documents/sets/new). */
export class AdminNewDocumentSetPage {
  readonly page: Page;
  readonly nameInput: Locator;
  readonly connectorSearch: Locator;
  readonly createButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.nameInput = page.getByPlaceholder("A name for the document set");
    this.connectorSearch = page.getByTestId("connector-search-input");
    this.createButton = page.getByRole("button", {
      name: "Create Document Set",
    });
  }

  async expectOpen(): Promise<void> {
    await expect(this.nameInput).toBeVisible();
  }

  async create(name: string, connectorName: string): Promise<void> {
    await this.nameInput.fill(name);
    await this.connectorSearch.click();
    await this.page.getByRole("menuitem", { name: connectorName }).click();
    await this.createButton.click();
  }
}
