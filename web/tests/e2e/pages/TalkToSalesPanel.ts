import { type Locator, type Page, expect } from "@playwright/test";

/** The playground's days left and Talk to sales: the header button and the
 * side panel it opens. */
export class TalkToSalesPanel {
  readonly page: Page;
  readonly daysLeft: Locator;
  readonly openButton: Locator;
  readonly panel: Locator;
  readonly bookCall: Locator;
  readonly askByEmail: Locator;
  readonly question: Locator;
  readonly sendButton: Locator;
  readonly sentTitle: Locator;
  readonly calendar: Locator;

  constructor(page: Page) {
    this.page = page;
    this.daysLeft = page.getByText(/days? left/).first();
    this.openButton = page
      .getByRole("button", { name: "Talk to sales" })
      .first();
    this.panel = page.getByRole("dialog", { name: "Talk to sales" });
    this.bookCall = this.panel.getByRole("button", {
      name: "Book a 30-minute call",
    });
    this.askByEmail = this.panel.getByRole("button", { name: "Ask by email" });
    this.question = this.panel.getByRole("textbox", {
      name: /What Would You Like to Know/,
    });
    this.sendButton = this.panel.getByRole("button", { name: "Send" });
    this.sentTitle = this.panel.getByText("Thanks. We will reply by email.");
    this.calendar = this.panel.locator("iframe[src*='cal.com']");
  }

  async goto(path = "/app"): Promise<void> {
    await this.page.goto(path);
  }

  async open(): Promise<void> {
    await this.openButton.click();
    await expect(this.panel).toBeVisible();
  }

  async openBookingPage(): Promise<void> {
    await this.bookCall.click();
  }

  async askSales(question: string): Promise<void> {
    await this.askByEmail.click();
    await this.question.fill(question);
    await this.sendButton.click();
    await expect(this.sentTitle).toBeVisible();
  }
}
