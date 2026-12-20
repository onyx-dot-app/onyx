import { type Locator, type Page, expect } from "@playwright/test";
import { ToolsPopover } from "@tests/e2e/pages/ToolsPopover";

/** The Integrations view of the chat tools menu: the agent's
 * integrations. It takes the place of the menu's first list. */
export class ChatIntegrationsPopover {
  readonly page: Page;
  readonly toggle: Locator;
  readonly popover: Locator;
  readonly actions: ToolsPopover;

  constructor(page: Page) {
    this.page = page;
    this.actions = new ToolsPopover(page);
    this.toggle = page.getByRole("menuitem", {
      name: "Integrations",
      exact: true,
    });
    this.popover = this.actions.popover.filter({
      has: page.getByRole("menuitem", {
        name: "Browse integrations",
        exact: true,
      }),
    });
  }

  async open(): Promise<void> {
    if (!(await this.popover.isVisible())) {
      await this.actions.open();
      await this.toggle.click();
    }
    await expect(this.popover).toBeVisible();
  }

  async close(): Promise<void> {
    if (await this.popover.isVisible())
      await this.page.keyboard.press("Escape");
    await expect(this.popover).toBeHidden();
    await this.actions.close();
  }

  /** A row mentions the integration in the message. */
  integrationRow(name: string): Locator {
    return this.popover.getByRole("menuitem", { name, exact: true });
  }

  async expectIntegrationVisible(name: string): Promise<void> {
    await this.open();
    await expect(this.integrationRow(name)).toBeVisible();
  }

  /** The menu lists only connected integrations. */
  async expectConnected(name: string): Promise<void> {
    await this.expectIntegrationVisible(name);
  }
}
