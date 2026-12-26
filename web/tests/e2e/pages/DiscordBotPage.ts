/**
 * Page Object Model for the Discord bot admin page (/admin/discord-bot).
 *
 * Covers the bot token card, the server list with its delete confirmation, and
 * the registration key dialog that Add Server opens.
 */

import { type Page, type Locator, expect } from "@playwright/test";

export class DiscordBotPage {
  readonly page: Page;
  readonly configuredBadge: Locator;
  readonly notConfiguredBadge: Locator;
  readonly tokenInput: Locator;
  readonly saveTokenButton: Locator;
  readonly deleteTokenButton: Locator;
  readonly deleteTokenDialog: Locator;
  readonly serverConfigurationsHeading: Locator;
  readonly addServerButton: Locator;
  readonly serverTable: Locator;
  readonly emptyState: Locator;
  readonly registrationKeyDialog: Locator;
  readonly deleteServerDialog: Locator;

  constructor(page: Page) {
    this.page = page;
    this.configuredBadge = page.getByText("Configured", { exact: true });
    this.notConfiguredBadge = page.getByText("Not Configured", {
      exact: true,
    });
    this.tokenInput = page.getByPlaceholder("Enter bot token...");
    this.saveTokenButton = page.getByRole("button", {
      name: "Save Token",
      exact: true,
    });
    this.deleteTokenButton = page.getByRole("button", {
      name: "Delete Discord Token",
      exact: true,
    });
    this.deleteTokenDialog = page.getByRole("dialog", {
      name: /Discord bot token/,
    });
    this.serverConfigurationsHeading = page.getByText("Server Configurations", {
      exact: true,
    });
    this.addServerButton = page.getByRole("button", {
      name: "Add Server",
      exact: true,
    });
    this.serverTable = page.getByRole("table");
    this.emptyState = page.getByText("No Discord servers configured yet");
    this.registrationKeyDialog = page.getByRole("dialog", {
      name: "Registration Key",
    });
    this.deleteServerDialog = page.getByRole("dialog", {
      name: /Discord server configuration/,
    });
  }

  /** Load the page and wait for the server list. */
  async goto(): Promise<void> {
    await this.page.goto("/admin/discord-bot");
    await expect(this.serverConfigurationsHeading).toBeVisible();
  }

  /**
   * The page body's loader (OnyxLoader, role="status"). Scoped to the body:
   * the admin sidebar's loader can show at the same time.
   */
  get loader(): Locator {
    return this.page
      .locator("#page-wrapper-scroll-container")
      .getByRole("status");
  }

  /** The "Discord Bot" page title. */
  get title(): Locator {
    return this.page
      .locator('[aria-label="admin-page-title"]')
      .getByText("Discord Bot");
  }

  /** The error page: its title and the detail that the server sent. */
  async expectLoadError(detail: string): Promise<void> {
    await expect(
      this.page.getByText("Failed to load Discord servers")
    ).toBeVisible();
    await expect(this.page.getByText(detail)).toBeVisible();
  }

  serverEnabledSwitch(name: string): Locator {
    return this.serverRow(name).getByRole("switch").first();
  }

  /** The server's name in the list. It opens the server's page. */
  serverLink(name: string): Locator {
    return this.serverRow(name).getByRole("button", { name });
  }

  serverRow(name: string): Locator {
    return this.page.getByRole("row").filter({ hasText: name });
  }

  /** Copy the registration command. Needs the clipboard-read permission. */
  async copyRegistrationCommand(expected: string): Promise<void> {
    await this.registrationKeyDialog
      .getByRole("button", { name: "Copy", exact: true })
      .click();
    await expect
      .poll(() => this.page.evaluate(() => navigator.clipboard.readText()))
      .toBe(expected);
  }

  /** The dialog closes only from its Close button, not with Escape. */
  async closeRegistrationKey(): Promise<void> {
    await this.registrationKeyDialog
      .getByRole("button", { name: "Close", exact: true })
      .click();
    await expect(this.registrationKeyDialog).toBeHidden();
  }

  async startDeletingServer(name: string): Promise<void> {
    await this.serverRow(name)
      .getByRole("button", { name: "Delete", exact: true })
      .click();
    await expect(this.deleteServerDialog).toContainText(name);
  }

  /** Answer an open delete confirmation and wait until it closes. */
  async answerDelete(
    dialog: Locator,
    answer: "Cancel" | "Delete"
  ): Promise<void> {
    await dialog.getByRole("button", { name: answer, exact: true }).click();
    await expect(dialog).toBeHidden();
  }
}
