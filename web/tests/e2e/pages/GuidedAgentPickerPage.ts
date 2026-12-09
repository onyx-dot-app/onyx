import { type Locator, type Page, expect } from "@playwright/test";

/** The guided agent picker on the Agents page, for the playground creator. */
export class GuidedAgentPickerPage {
  readonly page: Page;
  readonly dialog: Locator;

  constructor(page: Page) {
    this.page = page;
    this.dialog = page.getByTestId("GuidedAgentPicker");
  }

  async goto(): Promise<void> {
    await this.page.goto("/app/agents");
    await expect(this.dialog).toBeVisible();
  }

  async expectTemplates(names: string[]): Promise<void> {
    for (const name of names) {
      await expect(this.dialog.getByRole("button", { name })).toBeVisible();
    }
  }

  /** Picks a template, which opens the agent editor filled in with it. */
  async pick(name: string): Promise<void> {
    await this.dialog.getByRole("button", { name }).click();
    await this.page.waitForURL("**/app/agents/create?guided=**");
  }

  /** Opens the Agents page and checks the picker stays closed once
   * `agentName` shows. */
  async expectClosedBeside(agentName: string): Promise<void> {
    await this.page.goto("/app/agents");
    await expect(this.page.getByText(agentName).first()).toBeVisible();
    await expect(this.dialog).toBeHidden();
  }
}
