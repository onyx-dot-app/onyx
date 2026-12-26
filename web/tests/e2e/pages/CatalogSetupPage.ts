import { type Locator, type Page, expect } from "@playwright/test";

/** The admin setup page of a catalog entry,
 * /admin/integrations/new?catalog=<key>. */
export class CatalogSetupPage {
  readonly page: Page;
  readonly form: Locator;

  constructor(page: Page) {
    this.page = page;
    this.form = page.locator("[data-main-container]");
  }

  async expectLoaded(entry: string): Promise<void> {
    await expect(this.page).toHaveURL(/\/admin\/integrations\/new\?catalog=/);
    await expect(
      this.form.getByText(`Set up ${entry}`, { exact: true })
    ).toBeVisible();
  }

  /** Fills the organization's own client, which is the only client when
   * Onyx has none of its own. */
  async fillClient(clientId: string, clientSecret: string): Promise<void> {
    await this.form
      .getByRole("textbox", { name: "Client ID", exact: true })
      .fill(clientId);
    await this.form
      .getByLabel("Client Secret", { exact: true })
      .fill(clientSecret);
  }

  /** Who can use the new integration. "Restricted" saves it Off, given
   * to the admin. */
  async chooseAccess(
    access: "Restricted" | "Available" | "Required"
  ): Promise<void> {
    const scope = this.form.getByRole("radiogroup", { name: /^Access/ });
    const card = scope.getByRole("radio", {
      name:
        access === "Restricted"
          ? "Only those invited"
          : "Anyone in your organization",
    });
    await card.click();
    await expect(card).toHaveAttribute("aria-checked", "true");
    if (access === "Restricted") return;
    const level = this.form.getByRole("combobox", { name: "For everyone" });
    // A pick of the selected option clears the select.
    if ((await level.inputValue()) !== access) {
      await level.click();
      await this.page
        .getByRole("option", { name: new RegExp(`^${access}`) })
        .click();
    }
    await expect(level).toHaveValue(access);
  }

  /** Sets up an integration from the entry and returns its id. */
  async submit(): Promise<number> {
    const response = this.page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === "/api/admin/integrations" &&
        candidate.request().method() === "POST"
    );
    await this.form
      .getByRole("button", { name: "Set up", exact: true })
      .click();
    const created = await response;
    expect(created.ok(), await created.text()).toBeTruthy();
    const body: { id: number } = await created.json();
    await expect(this.page).toHaveURL(
      new RegExp(`/admin/integrations/${body.id}(?:\\?.*)?$`)
    );
    return body.id;
  }
}
