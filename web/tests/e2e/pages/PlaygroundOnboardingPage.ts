import { type Locator, type Page, expect } from "@playwright/test";

/** The playground onboarding over the app, for the workspace creator. */
export class PlaygroundOnboardingPage {
  readonly page: Page;
  readonly dialog: Locator;
  readonly companyConfirm: Locator;
  readonly industryList: Locator;
  readonly uploadPicker: Locator;
  readonly startIndexingButton: Locator;
  readonly indexingTitle: Locator;
  readonly goToChatButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.dialog = page.getByRole("dialog");
    this.companyConfirm = page.getByRole("button", {
      name: "Yes, that's right",
    });
    this.industryList = page.getByRole("heading", {
      name: "What industry is your company in?",
    });
    this.uploadPicker = page
      .getByTestId("onboarding-upload")
      .locator('input[type="file"]');
    this.startIndexingButton = page.getByRole("button", {
      name: "Start indexing",
    });
    this.indexingTitle = page.getByRole("heading", {
      name: "Indexing started",
    });
    this.goToChatButton = page.getByRole("button", { name: "Go to chat" });
  }

  async goto(): Promise<void> {
    await this.page.goto("/app");
  }

  /** Waits for a step's question, then picks a choice. */
  async answer(question: string, choice: string): Promise<void> {
    await expect(
      this.page.getByRole("heading", { name: question })
    ).toBeVisible();
    await this.dialog.getByText(choice, { exact: true }).click();
  }

  /** Confirms the company the lookup found, or picks an industry when the
   * lookup found none. */
  async answerIndustry(industry: string): Promise<void> {
    await expect(this.companyConfirm.or(this.industryList)).toBeVisible();
    if (await this.companyConfirm.isVisible()) {
      await this.companyConfirm.click();
    } else {
      await this.dialog.getByText(industry, { exact: true }).click();
    }
  }

  async uploadFirstSource(name: string, text: string): Promise<void> {
    await expect(
      this.page.getByRole("heading", { name: "Connect your first source" })
    ).toBeVisible();
    await this.dialog.getByText("Upload from local files").click();
    await this.uploadPicker.setInputFiles({
      name,
      mimeType: "text/plain",
      buffer: Buffer.from(text),
    });
    await this.startIndexingButton.click();
  }

  async expectIndexing(): Promise<void> {
    await expect(this.indexingTitle).toBeVisible();
  }

  async goToChat(): Promise<void> {
    await this.goToChatButton.click();
  }

  async expectClosed(): Promise<void> {
    await expect(this.dialog).toBeHidden();
  }
}
