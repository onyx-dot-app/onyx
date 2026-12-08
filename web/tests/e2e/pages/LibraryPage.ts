import { expect, type Locator, type Page } from "@playwright/test";

/**
 * The Library: `/app/library` with its folder and file cards, and a file's
 * page, `/app/library/files/<id>`.
 */
export class LibraryPage {
  readonly page: Page;
  private readonly container: Locator;
  private readonly filePage: Locator;

  constructor(page: Page) {
    this.page = page;
    this.container = page.getByTestId("LibraryPage");
    this.filePage = page.getByTestId("LibraryFilePage");
  }

  async goto(path = "/app/library"): Promise<void> {
    await this.page.goto(path);
  }

  fileCard(name: string): Locator {
    return this.container.getByRole("button", { name: `Open ${name}` });
  }

  folderCard(name: string): Locator {
    return this.container.getByRole("button", { name: `Open ${name}` });
  }

  starter(kind: string): Locator {
    return this.page.getByTestId(`LibraryStarter/${kind}`);
  }

  async expectShown(): Promise<void> {
    await expect(
      this.container.getByRole("tab", { name: "My Library" })
    ).toHaveAttribute("aria-selected", "true");
  }

  async expectEmpty(): Promise<void> {
    await expect(
      this.container.getByText("Files Onyx makes in your chats appear here")
    ).toBeVisible();
  }

  async openFile(name: string): Promise<void> {
    await this.fileCard(name).click();
  }

  async startFrom(kind: string): Promise<void> {
    await this.starter(kind).click();
  }

  /** The file's page shows its name and its preview. */
  async expectFilePage(name: string, text: string): Promise<void> {
    await expect(this.filePage.getByRole("heading", { name })).toBeVisible();
    await expect(
      this.filePage.getByRole("region", { name: `Preview of ${name}` })
    ).toContainText(text);
  }
}
