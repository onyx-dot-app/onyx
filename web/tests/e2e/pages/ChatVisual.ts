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
  /** The placeholder while the visual has nothing to draw yet. */
  readonly placeholder: Locator;

  /** `scope` holds the card, such as one message row. */
  constructor(scope: Locator, index = 0) {
    this.page = scope.page();
    this.card = scope.getByTestId("widget-card").nth(index);
    this.iframe = this.card.locator("iframe");
    this.frame = this.card.frameLocator("iframe");
    this.notice = this.card.getByRole("status");
    this.placeholder = this.card.getByRole("status", { name: "Drawing" });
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

  /** A button that the visual drew. */
  frameButton(name: string): Locator {
    return this.frame.getByRole("button", { name });
  }

  async clickInFrame(name: string): Promise<void> {
    await expect(this.frameButton(name)).toBeVisible();
    await this.expectAnswerDone();
    await this.frameButton(name).click();
  }

  /** The transcript follows an answer that streams, so the frame moves in the
   * page. Playwright checks that a button is still in its own frame only, and
   * a click at such a moment lands beside the button. */
  private async expectAnswerDone(): Promise<void> {
    await expect(this.page.locator("#onyx-chat-input")).toHaveAttribute(
      "data-chat-state",
      "input"
    );
  }

  /** The visual's document element, to read its layout. */
  get documentRoot(): Locator {
    return this.frame.locator("html");
  }

  /** A visual that is one SVG drawing: its root element. */
  get drawing(): Locator {
    return this.frame.locator("body > svg");
  }

  /** The chart and table switch that the frame adds to a chart's card. */
  get viewToggle(): Locator {
    return this.frame.locator(".onyx-view-toggle");
  }

  /** The table view of a chart's values. */
  get chartTable(): Locator {
    return this.frame.locator(".onyx-chart-table");
  }

  /** The table view's rows of values. */
  get chartTableRows(): Locator {
    return this.chartTable.locator("tbody tr");
  }

  async showTable(): Promise<void> {
    await this.pressViewToggle("Table");
  }

  async showChart(): Promise<void> {
    await this.pressViewToggle("Chart");
  }

  /** Uses the keyboard: the table and the chart have different heights, so
   * the frame moves in the page at each switch, and a click can miss. */
  private async pressViewToggle(name: "Table" | "Chart"): Promise<void> {
    await this.viewToggle.getByRole("button", { name }).press("Enter");
  }

  /** The diagram node's texts, as one block, sit centered inside its box. */
  async expectNodeTextCentered(): Promise<void> {
    await expect
      .poll(() =>
        this.frame.locator(".node").evaluate((node) => {
          const box = node.querySelector("rect")!.getBoundingClientRect();
          const texts = Array.from(node.querySelectorAll("text"), (text) =>
            text.getBoundingClientRect()
          );
          const top = Math.min(...texts.map((text) => text.top));
          const bottom = Math.max(...texts.map((text) => text.bottom));
          return (
            top >= box.top &&
            bottom <= box.bottom &&
            Math.abs((top + bottom) / 2 - (box.top + box.bottom) / 2) < 3
          );
        })
      )
      .toBe(true);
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
