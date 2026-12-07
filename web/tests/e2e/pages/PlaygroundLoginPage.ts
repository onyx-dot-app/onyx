import { type Locator, type Page, expect } from "@playwright/test";

/** The playground sign-in card at `/auth/login`. */
export class PlaygroundLoginPage {
  readonly page: Page;
  readonly heading: Locator;
  readonly emailInput: Locator;
  readonly sendLinkButton: Locator;
  readonly termsLine: Locator;
  readonly sentTitle: Locator;

  constructor(page: Page) {
    this.page = page;
    this.heading = page.getByRole("heading", { name: "Onyx Playground" });
    this.emailInput = page.getByTestId("magic-link-email");
    this.sendLinkButton = page.getByRole("button", {
      name: "Get a link by email",
    });
    this.termsLine = page.getByText(/you agree to the playground terms/);
    this.sentTitle = page.getByText("Check your email");
  }

  async goto(): Promise<void> {
    await this.page.goto("/auth/login");
  }

  async expectCard(): Promise<void> {
    await expect(this.heading).toBeVisible();
    await expect(this.emailInput).toBeVisible();
    await expect(this.termsLine).toBeVisible();
  }

  async requestLink(email: string): Promise<void> {
    await this.emailInput.fill(email);
    await this.sendLinkButton.click();
  }

  async expectLinkSent(): Promise<void> {
    await expect(this.sentTitle).toBeVisible();
  }
}
