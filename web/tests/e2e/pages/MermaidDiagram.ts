import { type Locator, type Page, expect } from "@playwright/test";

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
  readonly viewer: Locator;
  readonly viewerCanvas: Locator;
  readonly zoomInButton: Locator;
  readonly downloadLink: Locator;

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
    this.viewer = this.page.getByRole("dialog");
    this.viewerCanvas = this.viewer
      .getByTestId("mermaid-viewer")
      .getByRole("img");
    this.zoomInButton = this.viewer.getByRole("button", { name: "Zoom in" });
    this.downloadLink = this.viewer.getByRole("link", { name: "Download SVG" });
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

  async expectRenderError(source: string): Promise<void> {
    await expect(
      this.panel.getByText("Couldn't render this diagram")
    ).toBeVisible();
    await expect(this.panel.locator("pre")).toContainText(source);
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

  /** Opens the large view from the keyboard, as focus return applies to it. */
  async expand(): Promise<void> {
    await this.expandButton.focus();
    await this.page.keyboard.press("Enter");
    await expect(this.viewer).toBeVisible();
  }

  /** Zooms in with the button and checks that the scale grew. */
  async zoomIn(): Promise<void> {
    const before = await this.viewerCanvas.evaluate(
      (element) => getComputedStyle(element).transform
    );
    await this.zoomInButton.click();
    await expect
      .poll(() =>
        this.viewerCanvas.evaluate(
          (element) => getComputedStyle(element).transform
        )
      )
      .not.toBe(before);
  }

  async closeViewer(): Promise<void> {
    await this.page.keyboard.press("Escape");
    await expect(this.viewer).toBeHidden();
    await expect(this.expandButton).toBeFocused();
  }
}
