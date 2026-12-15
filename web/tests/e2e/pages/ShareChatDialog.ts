import { expect, type Locator, type Page } from "@playwright/test";

export class ShareChatDialog {
  readonly dialog: Locator;
  readonly submit: Locator;
  readonly cancel: Locator;
  readonly close: Locator;
  readonly privateOption: Locator;
  readonly publicOption: Locator;
  readonly link: Locator;
  readonly copyLinkButton: Locator;

  constructor(private readonly page: Page) {
    this.dialog = page.getByRole("dialog");
    this.submit = this.dialog.getByLabel("share-modal-submit");
    this.cancel = this.dialog.getByLabel("share-modal-cancel");
    this.close = this.dialog.getByRole("button", {
      name: "Close",
      exact: true,
    });
    this.privateOption = this.dialog.getByLabel("share-modal-option-private");
    this.publicOption = this.dialog.getByLabel("share-modal-option-public");
    this.link = this.dialog.getByLabel("share-modal-link-input");
    this.copyLinkButton = this.dialog.getByLabel("share-modal-copy-link");
  }

  async copyLink(): Promise<void> {
    await this.copyLinkButton.click();
  }

  /** The privacy change and the reload after it are done: a dialog opened
   * again now starts from the chat's new status. */
  async expectSettled(): Promise<void> {
    await expect(this.submit).toHaveAttribute("aria-busy", "false");
  }

  async dismiss(): Promise<void> {
    await this.page.keyboard.press("Escape");
    await expect(this.dialog).toBeHidden();
  }

  async expectToast(message: string): Promise<void> {
    await expect(
      this.page
        .getByTestId("toast-container")
        .getByText(message, { exact: true })
        .first()
    ).toBeVisible();
  }

  async submitPrivacyChange(): Promise<unknown> {
    const [response] = await Promise.all([
      this.page.waitForResponse(
        (response) =>
          response.url().includes("/api/chat/chat-session/") &&
          response.request().method() === "PATCH"
      ),
      this.submit.click(),
    ]);
    expect(response.ok()).toBe(true);
    return response.request().postDataJSON();
  }
}
