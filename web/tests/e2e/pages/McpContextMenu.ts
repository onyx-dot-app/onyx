/**
 * Page Object Model for the MCP rows of the composer's attach menu: the
 * "Add from <server>" view and the argument dialog of a template or prompt.
 */

import { type Page, type Locator, expect } from "@playwright/test";

export class McpContextMenu {
  readonly page: Page;
  readonly attachButton: Locator;
  readonly dialog: Locator;

  constructor(page: Page) {
    this.page = page;
    this.attachButton = page
      .locator("#onyx-chat-input")
      .getByRole("button", { name: "Attach Files" });
    this.dialog = page.getByRole("dialog");
  }

  /** Opens the attach menu and the view of one server. */
  async openServer(serverName: string): Promise<void> {
    await this.attachButton.click();
    await this.page
      .getByRole("menuitem", { name: `Add from ${serverName}` })
      .click();
    await expect(
      this.page.getByRole("menuitem", { name: serverName, exact: true })
    ).toBeVisible();
  }

  /** Picks a resource, template or prompt of the open server view. */
  async pick(title: string): Promise<void> {
    await this.page
      .getByRole("menuitem", { name: new RegExp(`^${title}`) })
      .click();
  }

  /** Types into an argument of the open dialog and picks a suggestion. */
  async completeArgument(
    name: string,
    typed: string,
    suggestion: string
  ): Promise<void> {
    const field = this.dialog.getByRole("textbox", { name, exact: true });
    await field.fill(typed);
    await this.page
      .getByRole("menuitem", { name: suggestion, exact: true })
      .click();
    await expect(field).toHaveValue(suggestion);
  }

  async submit(label: "Attach" | "Use Prompt"): Promise<void> {
    await this.dialog.getByRole("button", { name: label }).click();
    await expect(this.dialog).toBeHidden();
  }

  async expectAttached(fileName: string): Promise<void> {
    await expect(
      this.page.locator("#onyx-chat-input").getByText(fileName, { exact: true })
    ).toBeVisible();
  }
}
