import { expect, type Locator, type Page } from "@playwright/test";

/**
 * The Library: `/app/library` with its folder and file cards. A file opens
 * in the panel of a new chat, `/app?libraryFile=<id>`.
 */
export class LibraryPage {
  readonly page: Page;
  private readonly container: Locator;

  constructor(page: Page) {
    this.page = page;
    this.container = page.getByTestId("LibraryPage");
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

  /** The card of a file or folder, for its menu. */
  card(kind: "file" | "folder", name: string): Locator {
    return this.container
      .getByTestId(kind === "file" ? "LibraryFileCard" : "LibraryFolderCard")
      .filter({ hasText: name });
  }

  starter(kind: string): Locator {
    return this.page.getByTestId(`LibraryStarter/${kind}`);
  }

  async expectShown(): Promise<void> {
    await expect(
      this.container.getByRole("heading", { name: "Library", exact: true })
    ).toBeVisible();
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

  /** The new chat's panel shows the file's tab and its preview. */
  async expectFilePage(name: string, text: string): Promise<void> {
    await expect(this.page.getByRole("tab", { name })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await expect(
      this.page.getByRole("region", { name: `Preview of ${name}` })
    ).toContainText(text);
  }

  /** Chooses Delete in a card's menu; the confirm dialog opens. */
  async chooseDelete(kind: "file" | "folder", name: string): Promise<Locator> {
    const card = this.card(kind, name);
    await card.hover();
    await card.getByRole("button", { name: "More actions" }).click();
    await this.page.getByRole("menuitem", { name: "Delete" }).click();
    const dialog = this.page.getByRole("dialog");
    await expect(dialog).toContainText(`Delete “${name}”?`);
    return dialog;
  }

  /** Edit in chat on the open file: its chat, or a new one with the
   * question started in the composer. */
  async editInChat(): Promise<void> {
    await this.editInChatButton().click();
  }

  /** A link once the file has a chat, a button before. */
  editInChatButton(): Locator {
    const name = { name: "Edit in chat", exact: true };
    return this.page
      .getByRole("button", name)
      .or(this.page.getByRole("link", name));
  }
}
