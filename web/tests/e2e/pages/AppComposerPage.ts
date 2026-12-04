/**
 * Page Object Model for the composer row on /app: the chat input and the
 * placeholder that holds its place while the welcome screen loads.
 */

import { type Page, type Locator, expect } from "@playwright/test";

export class AppComposerPage {
  readonly page: Page;
  readonly input: Locator;
  readonly loader: Locator;

  constructor(page: Page) {
    this.page = page;
    this.input = page.locator("#onyx-chat-input");
    this.loader = page.getByTestId("app-composer-row").getByRole("status");
  }

  /** The placeholder's box, or NaNs while it has none. */
  async loaderBox(): Promise<{ top: number; height: number }> {
    const box = await this.loader.boundingBox();
    return { top: box?.y ?? Number.NaN, height: box?.height ?? Number.NaN };
  }

  /** The input's top edge, or NaN while it has no box. */
  async inputTop(): Promise<number> {
    return (await this.input.boundingBox())?.y ?? Number.NaN;
  }

  /** The input's top edge once two readings in a row match. */
  async settledInputTop(): Promise<number> {
    let top = Number.NaN;
    await expect
      .poll(async () => {
        const next = await this.inputTop();
        const settled = next === top;
        top = next;
        return settled;
      })
      .toBe(true);
    return top;
  }
}
