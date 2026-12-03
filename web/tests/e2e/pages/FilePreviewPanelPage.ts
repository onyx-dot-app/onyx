import {
  expect,
  type Download,
  type Locator,
  type Page,
} from "@playwright/test";
import { expectElementScreenshot } from "@tests/e2e/utils/visualRegression";

/**
 * The chat's right panel on the tab that previews a chat file, such as one
 * that an answer links or a question attaches. The panel takes the name of
 * its active tab, here the file's name.
 */
export class FilePreviewPanelPage {
  private readonly panel: Locator;
  private readonly preview: Locator;
  private readonly downloadLink: Locator;
  private readonly pdfControls: Locator;

  constructor(
    private readonly page: Page,
    private readonly fileName: string
  ) {
    this.panel = page.getByRole("complementary", { name: fileName });
    this.preview = this.panel.getByRole("region", {
      name: `Preview of ${fileName}`,
    });
    this.downloadLink = this.panel.locator("a[download]").last();
    this.pdfControls = this.panel.getByRole("toolbar", {
      name: "PDF controls",
      exact: true,
    });
  }

  /**
   * Clicks the file's link in the last AI message, and checks that its
   * preview opens in its own selected panel tab, not in a dialog.
   */
  async openFromLastAnswer(): Promise<void> {
    const link = this.page
      .getByTestId("onyx-ai-message")
      .last()
      .getByRole("button", { name: this.fileName, exact: true });
    await expect(link).toBeVisible({ timeout: 5000 });
    await link.click();
    await this.expectOpen();
  }

  /**
   * Checks that the file's preview shows in its own selected panel tab, not
   * in a dialog.
   */
  async expectOpen(): Promise<void> {
    await expect(
      this.panel.getByRole("tab", { name: this.fileName, exact: true })
    ).toHaveAttribute("aria-selected", "true");
    await expect(this.preview).toBeVisible();
    await expect(this.page.getByRole("dialog")).toHaveCount(0);
  }

  /**
   * Checks that the preview's text holds `text`, also across the tokens that
   * highlighted code splits it into.
   */
  async expectText(text: string): Promise<void> {
    await expect(this.preview).toContainText(text);
  }

  /** Captures the panel for visual review. */
  async screenshot(name: string): Promise<void> {
    await expectElementScreenshot(this.panel, { name });
  }

  /** Checks the icon-only download link and the tooltip that names it. */
  async expectDownloadLinkWithTooltip(): Promise<void> {
    const link = this.panel.getByRole("link", { name: "Download" });
    await expect(link).toBeVisible();
    await link.hover();
    await expect(
      this.page.getByText("Download", { exact: true }).first()
    ).toBeVisible({ timeout: 3000 });
  }

  /** Checks the file's download link. */
  async expectDownloadLink(): Promise<void> {
    await expect(this.downloadLink).toBeVisible();
  }

  /** Clicks the download link and returns the download that it starts. */
  async download(): Promise<Download> {
    const download = this.page.waitForEvent("download");
    await this.downloadLink.click();
    return download;
  }

  /** Checks the message for a file type that has no preview. */
  async expectUnsupported(): Promise<void> {
    await expect(
      this.panel.getByText(
        "Preview for this file type is not currently supported"
      )
    ).toBeVisible();
  }

  /** Checks the card for a file that the server cannot preview. */
  async expectNoPreview(): Promise<void> {
    await expect(this.panel.getByText("No preview for this file")).toBeVisible({
      timeout: 10000,
    });
  }

  /** Checks that the PDF shows `page` of `pageCount` and draws that page. */
  async expectPdfPage(page: number, pageCount: number): Promise<void> {
    await expect(this.pdfControls).toContainText(`${page} / ${pageCount}`, {
      timeout: 10000,
    });
    await expect(
      this.panel
        .getByRole("region", { name: `Page ${page} preview`, exact: true })
        .locator("canvas")
    ).toBeVisible();
  }

  async nextPdfPage(): Promise<void> {
    await this.pdfControls
      .getByRole("button", { name: "Next page", exact: true })
      .click();
  }

  async expectLastPdfPage(): Promise<void> {
    await expect(
      this.pdfControls.getByRole("button", { name: "Next page", exact: true })
    ).toBeDisabled();
  }
}
