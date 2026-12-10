import { type Locator, type Page, expect } from "@playwright/test";

/** The modal that Install of a plugin opens: one row for each app that the
 * plugin needs, with the app's state and its Connect. */
export class PluginInstallModal {
  readonly page: Page;
  readonly dialog: Locator;

  constructor(page: Page, plugin: string) {
    this.page = page;
    this.dialog = page.getByRole("dialog", {
      name: `Connect apps for ${plugin}`,
    });
  }

  rows(): Locator {
    return this.dialog
      .getByRole("row")
      .filter({ hasNot: this.page.getByRole("columnheader") });
  }

  row(app: string): Locator {
    return this.rows().filter({
      has: this.page.getByText(app, { exact: true }),
    });
  }

  async expectApp(
    app: string,
    state: "Connected" | "Not connected" | "Not available"
  ): Promise<void> {
    await expect(this.row(app).getByText(state, { exact: true })).toBeVisible();
  }

  /** Clicks Connect in an app's row and returns the sign-in tab. */
  async startConnect(app: string): Promise<Page> {
    const tab = this.page.context().waitForEvent("page");
    await this.row(app)
      .getByRole("button", { name: `Connect ${app}`, exact: true })
      .click();
    return tab;
  }

  async close(): Promise<void> {
    await this.dialog
      .getByRole("button", { name: "Done", exact: true })
      .click();
    await expect(this.dialog).toBeHidden();
  }
}
