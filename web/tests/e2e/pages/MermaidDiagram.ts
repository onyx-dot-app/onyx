import { type Locator, type Page, expect } from "@playwright/test";

/** Set on the panel to tell later whether React kept it. */
const KEPT_PANEL_MARK = "data-e2e-kept";

/**
 * A ```` ```mermaid ```` block in answer text: the diagram panel and its
 * large view.
 */
export class MermaidDiagram {
  readonly page: Page;
  readonly panel: Locator;
  readonly showCodeButton: Locator;
  readonly showDiagramButton: Locator;
  readonly expandButton: Locator;
  readonly renderError: Locator;
  readonly viewer: Locator;
  readonly viewerCanvas: Locator;
  readonly zoomInButton: Locator;
  readonly zoomOutButton: Locator;
  readonly downloadButton: Locator;

  /** `answer` holds the block as its only code block, such as one AI message. */
  constructor(answer: Locator) {
    this.page = answer.page();
    this.panel = answer.getByTestId("answer-code-block");
    this.showCodeButton = this.panel.getByRole("button", { name: "Show code" });
    this.showDiagramButton = this.panel.getByRole("button", {
      name: "Show diagram",
    });
    this.expandButton = this.panel.getByRole("button", {
      name: "Expand diagram",
    });
    this.renderError = this.panel.getByRole("status");
    this.viewer = this.page.getByRole("dialog");
    this.viewerCanvas = this.viewer
      .getByTestId("mermaid-viewer")
      .getByRole("img");
    this.zoomInButton = this.viewer.getByRole("button", { name: "Zoom in" });
    this.zoomOutButton = this.viewer.getByRole("button", { name: "Zoom out" });
    this.downloadButton = this.viewer.getByRole("button", {
      name: "Download SVG",
    });
  }

  diagram(label: string): Locator {
    return this.panel.getByRole("img", { name: label });
  }

  /** The diagram is an SVG that shows `text` among its labels. */
  async expectDiagram(label: string, text: string): Promise<void> {
    const diagram = this.diagram(label);
    await expect(diagram).toBeVisible();
    await expect(
      diagram.locator("svg text").filter({ hasText: text })
    ).not.toHaveCount(0);
  }

  /** The block shows its source as code and no diagram. */
  async expectCode(source: string, label = "Diagram"): Promise<void> {
    await expect(this.panel.locator("pre")).toContainText(source);
    await expect(this.diagram(label)).toHaveCount(0);
  }

  async expectRenderError(message: string, source: string): Promise<void> {
    await expect(this.renderError).toContainText("Could not show this diagram");
    await expect(this.renderError).toContainText(message);
    await this.expectCode(source);
  }

  /** The diagram's SVG holds no script, handler or HTML. */
  async expectInert(label: string): Promise<void> {
    const svg = this.diagram(label).locator("svg");
    await expect(svg).toHaveCount(1);
    await expect(
      svg.locator(
        'script, foreignObject, [href^="javascript"], [*|href^="javascript"]'
      )
    ).toHaveCount(0);
    const handlers = await svg.evaluate((element) =>
      [element, ...Array.from(element.querySelectorAll("*"))].flatMap((node) =>
        node.getAttributeNames().filter((name) => name.startsWith("on"))
      )
    );
    expect(handlers).toEqual([]);
  }

  /** The diagram's box contains its layout and paint, inline and in the large view. */
  async expectContained(label: string): Promise<void> {
    await expect(this.diagram(label).locator("xpath=..")).toHaveCSS(
      "contain",
      "layout paint"
    );
    await this.openByClick();
    await expect(this.viewerCanvas).toHaveCSS("contain", "layout paint");
    await this.dismissViewer();
  }

  /** Every style rule in the diagram's SVG applies only inside it. */
  async expectScopedCss(label: string): Promise<void> {
    const unscoped = await this.diagram(label)
      .locator("svg")
      .evaluate((element) =>
        Array.from(element.querySelectorAll("style"))
          .flatMap((style) => Array.from(style.sheet?.cssRules ?? []))
          .flatMap((rule) =>
            rule instanceof CSSGroupingRule ? Array.from(rule.cssRules) : [rule]
          )
          .filter(
            (rule) =>
              !(rule instanceof CSSKeyframesRule) &&
              !(
                rule instanceof CSSStyleRule &&
                rule.selectorText
                  .split(",")
                  .every((selector) =>
                    selector.trim().startsWith(`#${element.id}`)
                  )
              )
          )
          .map((rule) => rule.cssText)
      );
    expect(unscoped).toEqual([]);
  }

  /** Whether the page has a `@keyframes` rule of this name anywhere. */
  async hasKeyframes(name: string): Promise<boolean> {
    return this.page.evaluate(
      (keyframes) =>
        Array.from(document.styleSheets).some((sheet) =>
          Array.from(sheet.cssRules).some(
            (rule) =>
              rule instanceof CSSKeyframesRule && rule.name === keyframes
          )
        ),
      name
    );
  }

  async markPanel(): Promise<void> {
    await this.panel.evaluate(
      (element, mark) => element.setAttribute(mark, ""),
      KEPT_PANEL_MARK
    );
  }

  /** The panel is the element `markPanel` marked: React did not remount it. */
  async expectPanelKept(): Promise<void> {
    await expect(this.panel).toHaveAttribute(KEPT_PANEL_MARK, "");
  }

  /** Mermaid leaves no scratch element in the page body. */
  async expectNoScratchNodes(): Promise<void> {
    await expect(
      this.page.locator(
        "body > [id^='donyx-mermaid'], body > [id^='onyx-mermaid']"
      )
    ).toHaveCount(0);
  }

  async showCode(): Promise<void> {
    await this.showCodeButton.click();
  }

  async showDiagram(): Promise<void> {
    await this.showDiagramButton.click();
  }

  /** Opens the large view with a click on the diagram. */
  async openByClick(): Promise<void> {
    await this.panel.getByTestId("mermaid-open").click();
    await expect(this.viewer).toBeVisible();
  }

  /** Opens the large view from the keyboard, as focus return applies to it. */
  async expand(): Promise<void> {
    await this.expandButton.focus();
    await this.page.keyboard.press("Enter");
    await expect(this.viewer).toBeVisible();
  }

  /** Zooms in with the button and checks that the zoom level grew. */
  async zoomIn(): Promise<void> {
    const level = this.viewer.getByTestId("mermaid-zoom-level");
    // The first zoom stops the view from fitting itself again while the
    // card settles, so the level it shows changes only on the next zoom.
    await this.zoomInButton.click();
    const before = Number.parseInt((await level.textContent()) ?? "0", 10);
    await this.zoomInButton.click();
    await expect
      .poll(async () => Number.parseInt((await level.textContent()) ?? "0", 10))
      .toBeGreaterThan(before);
  }

  /** Shows the tooltip of the zoom out button, then moves the pointer off
   * the button. The tooltip can still fade out when this returns. Radix
   * closes it on the second move, so one move is not enough. */
  async leaveZoomTooltip(): Promise<void> {
    await this.zoomOutButton.hover();
    await expect(this.page.getByRole("tooltip")).toBeAttached();
    await this.page.mouse.move(1, 1, { steps: 3 });
    await expect(
      this.page.locator('.opal-tooltip:not([data-state="closed"])')
    ).toHaveCount(0);
  }

  async clickInViewer(text: string): Promise<void> {
    await this.viewerCanvas.getByText(text).click();
  }

  /** Closes the large view with Escape. */
  async dismissViewer(): Promise<void> {
    await this.page.keyboard.press("Escape");
    await expect(this.viewer).toBeHidden();
  }

  async expectPageBackgroundWithout(pattern: RegExp): Promise<void> {
    await expect(this.page.locator("body")).not.toHaveCSS(
      "background-image",
      pattern
    );
  }

  async download(): Promise<string> {
    const download = this.page.waitForEvent("download");
    await this.downloadButton.click();
    return (await download).suggestedFilename();
  }

  async closeViewer(): Promise<void> {
    await this.dismissViewer();
    await expect(this.expandButton).toBeFocused();
  }
}
