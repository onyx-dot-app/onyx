import {
  type FrameLocator,
  type Locator,
  type Page,
  expect,
} from "@playwright/test";

/**
 * A visual that the model drew in an answer (`show_widget`): its card, the
 * sandboxed frame that runs it, and the row that asks to send its message.
 */
export class ChatVisual {
  readonly page: Page;
  readonly card: Locator;
  readonly iframe: Locator;
  readonly frame: FrameLocator;
  readonly notice: Locator;
  readonly code: Locator;
  readonly showCodeButton: Locator;
  readonly showVisualButton: Locator;
  readonly promptRow: Locator;
  readonly promptText: Locator;
  readonly sendButton: Locator;
  readonly cancelButton: Locator;

  /** `scope` holds the card, such as one message row. */
  constructor(scope: Locator, index = 0) {
    this.page = scope.page();
    this.card = scope.getByTestId("widget-card").nth(index);
    this.iframe = this.card.locator("iframe");
    this.frame = this.card.frameLocator("iframe");
    this.notice = this.card.getByRole("status");
    this.code = this.card.locator("pre");
    this.showCodeButton = this.card.getByRole("button", { name: "Show code" });
    this.showVisualButton = this.card.getByRole("button", {
      name: "Show visual",
    });
    this.promptRow = this.card.getByTestId("widget-prompt");
    this.promptText = this.card.getByTestId("widget-prompt-text");
    this.sendButton = this.promptRow.getByRole("button", { name: "Send" });
    this.cancelButton = this.promptRow.getByRole("button", { name: "Cancel" });
  }

  /** Makes the chat follow the system theme, before the page loads. */
  static async followSystemTheme(page: Page): Promise<void> {
    await page.addInitScript(() => localStorage.setItem("theme", "system"));
  }

  /** The frame shows `text`: the visual ran. */
  async expectShown(text: string): Promise<void> {
    await expect(this.iframe).toBeVisible();
    await expect(this.frame.getByText(text, { exact: true })).toBeVisible();
  }

  /** The card is still drawing: a loader with the amount written. */
  async expectDrawing(): Promise<void> {
    await expect(this.card).toHaveAttribute("data-state", "streaming");
    await expect(this.card.getByText(/^Drawing · /)).toBeVisible();
    await expect(this.iframe).toHaveCount(0);
  }

  /** The frame fills the card's width, and its height is in `range`. */
  async expectSize([min, max]: [number, number]): Promise<void> {
    await expect
      .poll(async () => {
        const [frame, card] = await Promise.all([
          this.iframe.boundingBox(),
          this.card.boundingBox(),
        ]);
        if (!frame || !card) return null;
        return {
          fillsWidth: Math.abs(frame.width - card.width) <= 2,
          heightInRange: frame.height >= min && frame.height <= max,
        };
      })
      .toEqual({ fillsWidth: true, heightInRange: true });
  }

  /** Text inside the visual's frame, such as a probe's result. */
  frameText(selector: string): Locator {
    return this.frame.locator(selector);
  }

  async clickInFrame(name: string): Promise<void> {
    await this.frame.getByRole("button", { name }).click();
  }

  async expectNotice(text: string): Promise<void> {
    await expect(this.notice).toContainText(text);
  }

  /** The visual is gone and its code shows in its place. */
  async expectReplacedByCode(source: string): Promise<void> {
    await expect(this.iframe).toHaveCount(0);
    await expect(this.code).toContainText(source);
  }

  async download(): Promise<string> {
    const download = this.page.waitForEvent("download");
    await this.card.getByRole("button", { name: /^Download / }).click();
    return (await download).suggestedFilename();
  }

  async expectPrompt(text: string): Promise<void> {
    await expect(this.promptRow).toBeVisible();
    await expect(this.promptText).toHaveText(text);
  }

  async expectNoPrompt(): Promise<void> {
    await expect(this.promptRow).toHaveCount(0);
  }

  /** Sends the visual's message; Send turns on a moment after it shows. */
  async send(): Promise<void> {
    await expect(this.sendButton).toBeEnabled();
    await this.sendButton.click();
    await expect(this.promptRow).toHaveCount(0);
  }

  /**
   * Posts a forged `prompt` from the chat page itself, and returns once the
   * page has handled it: the card's listener runs before this one.
   */
  async forgePromptFromPage(text: string): Promise<void> {
    await this.page.evaluate(
      (message) =>
        new Promise<void>((resolve) => {
          window.addEventListener("message", () => resolve(), { once: true });
          window.postMessage({ type: "prompt", text: message }, "*");
        }),
      text
    );
  }

  /** Posts a forged `prompt` from another sandboxed frame on the page. */
  async forgePromptFromOtherFrame(text: string): Promise<void> {
    await this.page.evaluate(
      (message) =>
        new Promise<void>((resolve) => {
          const other = document.createElement("iframe");
          other.setAttribute("sandbox", "allow-scripts");
          window.addEventListener("message", function onMessage(event) {
            if (event.source !== other.contentWindow) return;
            window.removeEventListener("message", onMessage);
            resolve();
          });
          other.srcdoc =
            `<script>parent.postMessage(${JSON.stringify({
              type: "prompt",
              text: message,
            })}, "*")</scr` + "ipt>";
          document.body.appendChild(other);
        }),
      text
    );
  }
}
