import type { Locator } from "@playwright/test";

/** A `dil` answer card, which the app draws in the answer itself. */
export class AnswerCard {
  readonly card: Locator;

  /** `scope` holds the card, such as one message row. */
  constructor(scope: Locator, title: string) {
    this.card = scope.getByRole("group", { name: title });
  }

  async fillField(label: string, value: string): Promise<void> {
    await this.card.getByRole("textbox", { name: label }).fill(value);
  }

  async clickButton(name: string): Promise<void> {
    await this.card.getByRole("button", { name }).click();
  }
}
