import { type Locator, type Page, expect } from "@playwright/test";

export class ToolsPopover {
  readonly page: Page;
  readonly toggle: Locator;
  readonly popover: Locator;
  readonly searchSources: Locator;
  readonly sourceSwitches: Locator;
  private readonly enabledSourceSwitches: Locator;

  constructor(page: Page) {
    this.page = page;
    this.toggle = page.getByTestId("action-management-toggle");
    this.popover = page.getByRole("menu", { name: "Manage Actions" });
    // The sources are a view of the same menu: it takes the place of the
    // first list.
    this.searchSources = this.popover.filter({
      has: page.getByRole("menuitem", { name: /All Sources$/ }),
    });
    this.sourceSwitches = this.searchSources.getByRole("menuitemcheckbox");
    this.enabledSourceSwitches = this.searchSources.getByRole(
      "menuitemcheckbox",
      { checked: true }
    );
  }

  async open(): Promise<void> {
    if (!(await this.popover.isVisible())) await this.toggle.click();
    await expect(this.popover).toBeVisible();
  }

  async close(): Promise<void> {
    if (await this.popover.isVisible())
      await this.page.keyboard.press("Escape");
    await expect(this.popover).toBeHidden();
  }

  toolRow(name: string): Locator {
    return this.popover.getByRole("menuitem", { name }).first();
  }

  async setToolEnabled(name: string, enabled: boolean): Promise<void> {
    await this.open();
    const row = this.toolRow(name);
    await row.hover();
    const desiredAction = enabled ? "Disable" : "Enable";
    const currentAction = row.getByRole("button", {
      name: enabled ? "Enable" : "Disable",
      exact: true,
    });
    if (await currentAction.isVisible()) await currentAction.click();
    await expect(
      row.getByRole("button", { name: desiredAction, exact: true })
    ).toBeVisible();
  }

  async openSearchSources(): Promise<void> {
    await this.open();
    await this.toolRow("Internal Search")
      .getByRole("button", { name: "Select Search Sources", exact: true })
      .click();
    await expect(this.searchSources).toBeVisible();
  }

  async closeSearchSources(): Promise<void> {
    // The Back button is in the view's search field, outside the menu.
    await this.page
      .locator(".opal-dropdown-card")
      .getByRole("button", { name: "Back", exact: true })
      .click();
    await expect(this.searchSources).toBeHidden();
  }

  sourceToggle(sourceName: string): Locator {
    return this.searchSources.getByRole("menuitemcheckbox", {
      name: sourceName,
      exact: true,
    });
  }

  async countEnabledSources(): Promise<number> {
    await expect(this.sourceSwitches.first()).toBeVisible();
    return this.enabledSourceSwitches.count();
  }

  async expectEnabledSourceCount(count: number): Promise<void> {
    await expect(this.enabledSourceSwitches).toHaveCount(count);
  }
}
