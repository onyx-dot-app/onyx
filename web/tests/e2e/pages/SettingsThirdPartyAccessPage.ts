/**
 * Page Object Model for the Personal Access Token (PAT) management UI on the
 * 3rd Party Access settings tab (/app/settings/third-party-access).
 *
 * Encapsulates the "Create Access Token" modal (name, expiration, the Full /
 * Limited permissions selector and its scope checkboxes), the token list
 * (viewing, copying, and revoking tokens) and the federated connectors so
 * specs stay declarative.
 */

import { type Page, type Locator, expect } from "@playwright/test";

const TOKEN_PREFIX = "onyx_pat_";
const THIRD_PARTY_ACCESS_PATH = "/app/settings/third-party-access";

export class SettingsThirdPartyAccessPage {
  readonly page: Page;
  readonly newTokenButton: Locator;
  readonly nameInput: Locator;
  readonly createButton: Locator;
  readonly tokenDisplay: Locator;
  readonly accessTokensTitle: Locator;
  readonly connectorsTitle: Locator;
  readonly connectButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.newTokenButton = page.getByRole("button", {
      name: "New Access Token",
    });
    this.nameInput = page.getByPlaceholder("Name your token");
    this.createButton = page.getByRole("button", {
      name: "Create Token",
      exact: true,
    });
    this.tokenDisplay = page.locator("code").filter({ hasText: TOKEN_PREFIX });
    this.accessTokensTitle = page.getByText("Access Tokens", { exact: true });
    this.connectorsTitle = page
      .locator(".opal-content-title-row")
      .getByText("Connectors", { exact: true });
    this.connectButton = page.getByRole("button", {
      name: "Connect",
      exact: true,
    });
  }

  /**
   * Load `path` with a page load and wait until it shows this tab with its
   * Access Tokens section. Pass an old settings path to follow its redirect.
   */
  async load(path: string = THIRD_PARTY_ACCESS_PATH): Promise<void> {
    await this.page.goto(path);
    await expect(this.page).toHaveURL(
      new RegExp(`${THIRD_PARTY_ACCESS_PATH}$`)
    );
    await expect(this.accessTokensTitle).toBeVisible({ timeout: 10000 });
  }

  async openCreateModal(): Promise<void> {
    await this.newTokenButton.click();
    await expect(this.nameInput).toBeVisible();
  }

  async fillName(name: string): Promise<void> {
    await this.nameInput.fill(name);
  }

  /** Pick an expiration; the select defaults to "30 days". */
  async selectExpiration(optionLabel: string): Promise<void> {
    await this.page
      .getByRole("combobox", { name: "Select expiration" })
      .click();
    await this.page
      .getByRole("option", { name: optionLabel, exact: true })
      .click();
  }

  /** Switch the permissions select from its "Full access" default to Limited. */
  async chooseLimitedAccess(): Promise<void> {
    await this.page
      .getByRole("combobox", { name: "Select permissions" })
      .click();
    await this.page
      .getByRole("option", { name: "Limited access", exact: true })
      .click();
  }

  /** Toggle a scope checkbox by its accessible name, e.g. "Search Read". */
  async toggleScope(name: string): Promise<void> {
    await this.page.getByRole("checkbox", { name, exact: true }).click();
  }

  /** Create the token and return its value, which the modal shows once. */
  async submit(): Promise<string> {
    await this.createButton.click();
    await expect(this.tokenDisplay).toBeVisible();
    return (await this.tokenDisplay.textContent()) ?? "";
  }

  /** Needs the clipboard-read permission. */
  async copyCreatedToken(expected: string): Promise<void> {
    await this.page.getByRole("button", { name: "Copy Token" }).click();
    await expect
      .poll(() => this.page.evaluate(() => navigator.clipboard.readText()))
      .toBe(expected);
  }

  async closeCreatedToken(): Promise<void> {
    await this.page.keyboard.press("Escape");
    await expect(this.tokenDisplay).toBeHidden();
  }

  private revokeButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `Delete token ${name}`,
      exact: true,
    });
  }

  /** The list row of a token. */
  tokenRow(name: string): Locator {
    return this.page
      .locator(".opal-attachment-item-button")
      .filter({ has: this.revokeButton(name) });
  }

  async revokeToken(name: string): Promise<void> {
    await this.revokeButton(name).click();
    const dialog = this.page.getByRole("dialog", {
      name: "Revoke Access Token",
    });
    await expect(dialog).toContainText(name);
    await dialog.getByRole("button", { name: "Revoke", exact: true }).click();
    await expect(dialog).toBeHidden();
  }

  async expectFederatedConnector(
    name: string,
    status: "Connected" | "Not connected"
  ): Promise<void> {
    await expect(this.connectorsTitle).toBeVisible();
    await expect(this.page.getByText(name)).toBeVisible();
    await expect(this.page.getByText(status, { exact: true })).toBeVisible();
  }
}
