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

  product(name: string): Locator {
    return this.form.getByRole("checkbox", { name, exact: true });
  }

  async setProduct(name: string, on: boolean): Promise<void> {
    await this.product(name).setChecked(on);
  }

  async fillClient(clientId: string, clientSecret: string): Promise<void> {
    await this.form
      .getByRole("textbox", { name: "Client ID", exact: true })
      .fill(clientId);
    await this.form
      .getByLabel("Client Secret", { exact: true })
      .fill(clientSecret);
  }

  async openMoreOptions(): Promise<void> {
    const toggle = this.form.getByRole("button", {
      name: /^(Expand|Fold) More Options$/,
    });
    if ((await toggle.getAttribute("aria-expanded")) !== "true")
      await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
  }

  /** Points a product at another server, under More options. */
  async setProductUrl(name: string, url: string): Promise<void> {
    await this.openMoreOptions();
    await this.form
      .getByRole("textbox", { name: `Server URL of ${name}`, exact: true })
      .fill(url);
  }

  /** Who can use the new integration. "Only me" saves it Off, given to
   * the admin. */
  async chooseAccess(
    access: "Only me" | "Everyone in the organization"
  ): Promise<void> {
    const choice = this.form.getByRole("button", { name: access, exact: true });
    await choice.click();
    await expect(choice).toHaveAttribute("aria-pressed", "true");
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
