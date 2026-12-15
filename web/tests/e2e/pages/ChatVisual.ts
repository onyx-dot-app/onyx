import {
  type FrameLocator,
  type Locator,
  type Page,
  expect,
} from "@playwright/test";

/**
 * A visual that the model drew in an answer (`show_widget`): its card and
 * the sandboxed frame that runs it.
 */
export class ChatVisual {
  readonly page: Page;
  readonly card: Locator;
  readonly iframe: Locator;
  readonly frame: FrameLocator;
  readonly notice: Locator;

  /** `scope` holds the card, such as one message row. */
  constructor(scope: Locator, index = 0) {
    this.page = scope.page();
    this.card = scope.getByTestId("widget-card").nth(index);
    this.iframe = this.card.locator("iframe");
    this.frame = this.card.frameLocator("iframe");
    this.notice = this.card.getByRole("status");
  }

  /** Makes the chat follow the system theme, before the page loads. */
  static async followSystemTheme(page: Page): Promise<void> {
    await page.addInitScript(() => localStorage.setItem("theme", "system"));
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

  /** The frame is gone and a quiet notice says so. */
  async expectRemoved(): Promise<void> {
    await expect(this.iframe).toHaveCount(0);
    await expect(this.notice).toContainText("This visual could not be shown");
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
