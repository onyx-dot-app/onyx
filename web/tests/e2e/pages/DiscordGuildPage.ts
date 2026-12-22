/**
 * Page Object Model for a Discord guild's detail page
 * (/admin/discord-bot/[guild-id]).
 *
 * Covers the Default Agent select and the channel table with its bulk and
 * save buttons. The select's trigger is Opal's read-only combobox input,
 * named by its placeholder.
 */

import { type Page, type Locator, expect } from "@playwright/test";

export class DiscordGuildPage {
  readonly page: Page;
  readonly channelConfigurationHeading: Locator;
  readonly channelRows: Locator;
  readonly enableAllButton: Locator;
  readonly disableAllButton: Locator;
  readonly updateButton: Locator;
  readonly cancelButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.channelConfigurationHeading = page.getByText("Channel Configuration", {
      exact: true,
    });
    this.channelRows = page.locator("tbody").getByRole("row");
    this.enableAllButton = page.getByRole("button", {
      name: "Enable All",
      exact: true,
    });
    this.disableAllButton = page.getByRole("button", {
      name: "Disable All",
      exact: true,
    });
    this.updateButton = page.getByRole("button", {
      name: "Update Configuration",
      exact: true,
    });
    this.cancelButton = page.getByRole("button", {
      name: "Cancel",
      exact: true,
    });
  }

  /** The Default Agent select trigger. */
  get defaultAgentSelect(): Locator {
    return this.page.getByRole("combobox", { name: "Select agent" });
  }

  /** Open the Default Agent select and assert it offers the default agent. */
  async expectDefaultAgentOptions(): Promise<void> {
    await this.defaultAgentSelect.click();
    await expect(
      this.page.getByRole("option", { name: "Default Agent", exact: true })
    ).toBeVisible();
  }

  channelRow(name: string): Locator {
    return this.channelRows.filter({ hasText: name });
  }

  /** The switches of a channel: Enabled, Require @mention, Thread Only Mode. */
  channelSwitches(name: string): Locator {
    return this.channelRow(name).getByRole("switch");
  }

  async expectChannelsEnabled(
    channelNames: string[],
    enabled: boolean
  ): Promise<void> {
    await expect(this.channelRows).toHaveCount(channelNames.length);
    for (const name of channelNames) {
      await expect(this.channelSwitches(name).first()).toHaveAttribute(
        "aria-checked",
        String(enabled)
      );
    }
  }
}
