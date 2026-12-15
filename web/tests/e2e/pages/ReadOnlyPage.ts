import { type Locator, type Page, expect } from "@playwright/test";

/** The playground's read-only week: the first-visit explainer, the card in
 * the Chats panel and the locked composer. */
export class ReadOnlyPage {
  readonly page: Page;
  readonly explainer: Locator;
  readonly continueButton: Locator;
  readonly card: Locator;
  readonly composer: Locator;

  constructor(page: Page) {
    this.page = page;
    this.explainer = page.getByRole("dialog", { name: "Read-only" });
    this.continueButton = this.explainer.getByRole("button", {
      name: "Continue read-only",
    });
    this.card = page.getByTestId("playground-read-only-card");
    this.composer = page.getByRole("textbox", { name: "Message input" });
  }

  async goto(path = "/app"): Promise<void> {
    await this.page.goto(path);
  }

  async dismissExplainer(): Promise<void> {
    await expect(this.explainer).toBeVisible();
    await this.continueButton.click();
    await expect(this.explainer).toBeHidden();
  }
}
