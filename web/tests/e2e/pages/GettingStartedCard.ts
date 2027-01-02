import { type Locator, type Page, expect } from "@playwright/test";

/** The playground creator's getting-started card in the Chats panel, and the
 * ring that stands in for it in the rail. */
export class GettingStartedCard {
  readonly page: Page;
  readonly card: Locator;
  readonly railTab: Locator;

  constructor(page: Page) {
    this.page = page;
    this.card = page.getByTestId("GettingStarted");
    this.railTab = page.getByTestId("AppRail/getting-started");
  }

  async goto(): Promise<void> {
    await this.page.goto("/app");
    await expect(this.card).toBeVisible();
  }

  private stepLink(title: string): Locator {
    return this.card.getByRole("link", { name: new RegExp(`^${title}`) });
  }

  /** A done step shows its title with no link; an open one is a link. */
  async expectDone(title: string): Promise<void> {
    await expect(this.card.getByText(title, { exact: true })).toBeVisible();
    await expect(this.stepLink(title)).toHaveCount(0);
  }

  async expectOpen(title: string): Promise<void> {
    await expect(this.stepLink(title)).toBeVisible();
  }

  /** On the Agents page the rail ring stands in for the card, and opens
   * Chats with it. */
  async openFromRail(): Promise<void> {
    await this.page.goto("/app/customize/agents");
    await expect(this.railTab).toBeVisible();
    await this.railTab.getByRole("link").click();
    await expect(this.card).toBeVisible();
    await expect(this.railTab).toBeHidden();
  }
}
