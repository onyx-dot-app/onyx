import { onScreen } from "@tests/e2e/utils/locators";
import { type Locator, type Page, expect } from "@playwright/test";

/** An option's accessible name, which also holds its description. */
function optionName(option: string): RegExp {
  return new RegExp(`^${option.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}( |$)`);
}

/**
 * The agent's questions in a chat. A card whose questions wait for the
 * user's answers shows in the requests dock above the input bar; the
 * question call's step in the reply says that it waits, then how the
 * questions ended.
 */
export class ToolQuestionCard {
  readonly page: Page;
  readonly dock: Locator;
  /** The card that the dock shows. */
  readonly card: Locator;
  readonly transcript: Locator;

  constructor(page: Page) {
    this.page = page;
    this.dock = page.getByTestId("tool-requests-dock");
    this.card = this.dock.getByTestId("tool-question-card");
    this.transcript = page.getByTestId("chat-scroll-container");
  }

  /** The waiting card of an MCP server's form, which names the server and
   * shows the form's message. */
  async expectForm(serverName: string, message: string): Promise<void> {
    await expect(
      this.card.getByText(`${serverName} asks for your input`, { exact: true })
    ).toBeVisible({ timeout: 30_000 });
    await expect(
      this.card.getByTestId("tool-question-form-message")
    ).toContainText(message);
  }

  async decline(): Promise<void> {
    await this.card.getByRole("button", { name: "Decline" }).click();
  }

  /** The dock asks the question, and the question's step waits for the
   * answer. The transcript shows no card. */
  async expectPending(question: string): Promise<void> {
    await expect(
      onScreen(this.card.getByText(question, { exact: true }))
    ).toBeVisible({
      timeout: 30_000,
    });
    await expect(
      this.transcript.getByText("Waiting for your answer", { exact: true })
    ).toBeVisible();
    await expect(this.transcript.getByTestId("tool-question-card")).toHaveCount(
      0
    );
  }

  /** The question's step waits for the answer, whichever request the dock
   * shows. */
  async expectStepWaits(): Promise<void> {
    await expect(
      this.transcript.getByText("Waiting for your answer", { exact: true })
    ).toBeVisible({ timeout: 30_000 });
  }

  /** The activity card's row of the waiting question opens it in the dock. */
  async openFromActivity(): Promise<void> {
    await this.page
      .getByRole("region", { name: "Activity" })
      .getByText("Answer a question", { exact: true })
      .click();
  }

  /** The options, in the order the card shows them. */
  async expectOptions(options: string[]): Promise<void> {
    await expect(this.card.getByRole("radio")).toHaveCount(options.length);
    for (const [index, option] of options.entries())
      await expect(
        this.card.getByRole("radio").nth(index)
      ).toHaveAccessibleName(optionName(option));
  }

  async choose(option: string): Promise<void> {
    await this.card
      .getByRole("radio")
      .filter({ has: this.page.getByText(option, { exact: true }) })
      .click();
  }

  /** The hint that a multi-select question shows. */
  async expectMultiSelectHint(): Promise<void> {
    await expect(
      this.card.getByText("Choose all that apply.", { exact: true })
    ).toBeVisible();
  }

  /** Toggles an option of a multi-select question. */
  async toggle(option: string): Promise<void> {
    await this.card
      .getByRole("checkbox")
      .filter({ has: this.page.getByText(option, { exact: true }) })
      .click();
  }

  /** The options of a multi-select question that are chosen. */
  async expectChecked(options: string[]): Promise<void> {
    const checked = this.card.getByRole("checkbox", { checked: true });
    await expect(checked).toHaveCount(options.length);
    for (const [index, option] of options.entries())
      await expect(checked.nth(index)).toHaveAccessibleName(optionName(option));
  }

  /** Types the question's "Other" answer. */
  async typeOther(header: string, value: string): Promise<void> {
    await this.other(header).fill(value);
  }

  async expectOther(header: string, value: string): Promise<void> {
    await expect(this.other(header)).toHaveValue(value);
  }

  private other(header: string): Locator {
    return this.card.getByRole("textbox", {
      name: `Other answer to ${header}`,
      exact: true,
    });
  }

  /** The page indicator of a card with more than one question. */
  async expectPage(current: number, total: number): Promise<void> {
    await expect(
      this.card.getByText(`Question ${current} of ${total}`, { exact: true })
    ).toBeVisible();
  }

  async next(): Promise<void> {
    await this.card.getByRole("button", { name: "Next", exact: true }).click();
  }

  async back(): Promise<void> {
    await this.card.getByRole("button", { name: "Back", exact: true }).click();
  }

  /** Submit shows on the last page only. */
  async submit(): Promise<void> {
    await this.card
      .getByRole("button", { name: "Submit", exact: true })
      .click();
  }

  /**
   * The question's step in the reply, titled with the answer count or else
   * with how the questions ended. Nothing waits after it.
   */
  async expectStep(outcome: string, timeout = 30_000): Promise<void> {
    await expect(
      this.transcript.getByText(outcome, { exact: true }).first()
    ).toBeVisible({ timeout });
    await expect(this.card).toHaveCount(0);
    await expect(
      this.transcript.getByText("Waiting for your answer", { exact: true })
    ).toHaveCount(0);
  }
}
