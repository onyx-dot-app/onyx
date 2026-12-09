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
    this.popover = page.getByTestId("tool-options");
    this.searchSources = page.getByRole("dialog", {
      name: "Select Search Sources",
    });
    this.sourceSwitches = this.searchSources.getByRole("switch");
    this.enabledSourceSwitches = this.searchSources.getByRole("switch", {
      checked: true,
    });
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
    return this.popover.getByRole("button", { name }).first();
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

  async hoverSearchSources(): Promise<void> {
    await this.open();
    await this.toolRow("Internal Search").hover();
    await expect(this.searchSources).toBeVisible();
  }

  async closeSearchSources(): Promise<void> {
    await this.searchSources
      .getByRole("button", { name: "Back", exact: true })
      .click();
    await expect(this.searchSources).toBeHidden();
  }

  sourceToggle(sourceName: string): Locator {
    return this.searchSources.getByRole("switch", {
      name: `Toggle ${sourceName}`,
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
