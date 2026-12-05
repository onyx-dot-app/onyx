import { type Locator, type Page, expect } from "@playwright/test";

/**
 * The card of an MCP server's request for input during a tool call: a form
 * or a link. Once the request ends, a record stays in the reply.
 */
export class ToolElicitationCard {
  readonly page: Page;
  /** The newest card that waits for an answer. */
  readonly card: Locator;

  constructor(page: Page) {
    this.page = page;
    this.card = page.getByTestId("tool-elicitation-card").last();
  }

  async expectPending(server: string, message: string): Promise<void> {
    await expect(
      this.card.getByText(`${server} asks for input`, { exact: true })
    ).toBeVisible({ timeout: 30_000 });
    await expect(this.card.getByText(message, { exact: true })).toBeVisible();
  }

  /** Fills a text or number field by its title, which starts its name. */
  async fill(field: string, value: string): Promise<void> {
    const title = field.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    await this.card
      .getByRole("textbox", { name: new RegExp(`^${title}( |$)`) })
      .fill(value);
  }

  async submit(): Promise<void> {
    await this.card.getByRole("button", { name: "Submit" }).click();
  }

  async decline(): Promise<void> {
    await this.card.getByRole("button", { name: "Decline" }).click();
  }

  /** The message under each required field that is still empty. */
  async expectRequired(count: number): Promise<void> {
    await expect(
      this.card.getByText("Fill in this field.", { exact: true })
    ).toHaveCount(count);
  }

  /** The step that records how the request ended: its visible title, not
   * the screen-reader status that repeats it. A step with no values to show
   * is a static row, not a button. */
  async expectRecord(title: string): Promise<void> {
    await expect(this.card).toHaveCount(0);
    await expect(
      this.page
        .getByTestId("chat-scroll-container")
        .getByText(title, { exact: true })
        // The record repeats its title in a screen-reader status.
        .and(this.page.locator(':not([role="status"] *)'))
        .first()
    ).toBeVisible();
  }
}
