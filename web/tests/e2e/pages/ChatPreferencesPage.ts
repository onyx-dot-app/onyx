/**
 * Page Object Model for the admin "Chat Preferences" page
 * (/admin/chat-preferences).
 *
 * Covers the default system prompt, the default agent's tools, and Advanced
 * Options.
 */

import {
  type Page,
  type Locator,
  type Response,
  expect,
} from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

export class ChatPreferencesPage {
  readonly page: Page;
  readonly title: Locator;
  readonly modifyPromptButton: Locator;
  readonly alwaysStartWithAgentSwitch: Locator;

  constructor(page: Page) {
    this.page = page;
    this.title = page.locator('[aria-label="admin-page-title"]');
    this.modifyPromptButton = page.getByText("Modify Prompt");
    this.alwaysStartWithAgentSwitch = page.getByRole("switch", {
      name: /^Always Start with an Agent /,
    });
  }

  async goto(): Promise<void> {
    await this.page.goto(ADMIN_ROUTES.CHAT_PREFERENCES.path);
    await this.page.waitForURL(`**${ADMIN_ROUTES.CHAT_PREFERENCES.path}**`);
    await expect(this.title).toBeVisible();
  }

  private get promptDialog(): Locator {
    return this.page.getByRole("dialog");
  }

  private get promptTextarea(): Locator {
    return this.promptDialog.getByRole("textbox", {
      name: "Enter your system prompt...",
    });
  }

  async openModifyPrompt(): Promise<void> {
    await expect(this.modifyPromptButton).toBeVisible();
    await this.modifyPromptButton.click();
    await expect(this.promptDialog).toBeVisible();
  }

  async fillSystemPrompt(text: string): Promise<void> {
    await this.promptTextarea.fill(text);
  }

  async saveSystemPrompt(): Promise<void> {
    const saved = this.waitForPatch("/api/admin/default-assistant");
    await this.promptDialog.getByRole("button", { name: "Save" }).click();
    expect((await saved).ok()).toBeTruthy();
    await expect(this.promptDialog).not.toBeVisible();
  }

  async cancelModifyPrompt(): Promise<void> {
    await this.promptDialog.getByRole("button", { name: "Cancel" }).click();
  }

  async expectSystemPromptValue(text: string): Promise<void> {
    await expect(this.promptTextarea).toHaveText(text);
  }

  /** Resolves with the next PATCH to `pathname`; start it before the action. */
  waitForPatch(pathname: string): Promise<Response> {
    return this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === pathname &&
        response.request().method() === "PATCH"
    );
  }

  /** The switch is named by its row: the title, then the description. */
  toolSwitch(toolName: string): Locator {
    return this.page.getByRole("switch", { name: new RegExp(`^${toolName} `) });
  }

  async expectToolEnabled(toolName: string, enabled: boolean): Promise<void> {
    await expect(this.toolSwitch(toolName)).toBeChecked({ checked: enabled });
  }

  /** Flips a tool to `enabled` and waits until the server saved it. */
  async setTool(toolName: string, enabled: boolean): Promise<void> {
    await this.expectToolEnabled(toolName, !enabled);
    const saved = this.waitForPatch("/api/admin/default-assistant/tools");
    await this.toolSwitch(toolName).click();
    expect((await saved).ok()).toBeTruthy();
    await this.expectToolEnabled(toolName, enabled);
  }

  async openAdvancedOptions(): Promise<void> {
    await this.page.getByText("Advanced Options", { exact: true }).click();
    await expect(this.alwaysStartWithAgentSwitch).toBeVisible();
  }

  /** Flips the setting to `enabled` and waits until the server saved it. */
  async setAlwaysStartWithAgent(enabled: boolean): Promise<void> {
    await expect(this.alwaysStartWithAgentSwitch).toBeChecked({
      checked: !enabled,
    });
    const saved = this.waitForPatch("/api/admin/settings");
    await this.alwaysStartWithAgentSwitch.click();
    expect((await saved).ok()).toBeTruthy();
    await expect(this.alwaysStartWithAgentSwitch).toBeChecked({
      checked: enabled,
    });
  }

  private get advancedOptions(): Locator {
    return this.page.locator(".opal-collapsible", {
      has: this.page.getByText("Advanced Options", { exact: true }),
    });
  }

  /** Opens Advanced Options with every animation frozen at its start, so
   * the fold stays shorter than its content. */
  async openAdvancedOptionsFrozen(): Promise<void> {
    // Reduced motion turns the fold's transition off, so it would open at
    // once.
    await this.page.emulateMedia({ reducedMotion: "no-preference" });
    const cdp = await this.page.context().newCDPSession(this.page);
    await cdp.send("Animation.enable");
    await cdp.send("Animation.setPlaybackRate", { playbackRate: 0 });
    await this.page.getByText("Advanced Options", { exact: true }).click();
    await expect(this.advancedOptions).toHaveAttribute("data-state", "open");
    const inner = this.advancedOptions.locator(".opal-fold-inner").first();
    const switchEl = this.page.locator("#disable_default_assistant");
    await expect(switchEl).toBeAttached();
    await expect
      .poll(async () => {
        const [innerBox, switchBox] = await Promise.all([
          inner.boundingBox(),
          switchEl.boundingBox(),
        ]);
        return (
          !!innerBox &&
          !!switchBox &&
          switchBox.y + switchBox.height > innerBox.y + innerBox.height
        );
      })
      .toBe(true);
  }

  /** Scrolls a setting inside Advanced Options into view, as focus or a
   * script does. */
  async scrollToDisableDefaultChatSwitch(): Promise<void> {
    await this.page
      .locator("#disable_default_assistant")
      .evaluate((element) => element.scrollIntoView({ block: "end" }));
  }

  /** The fold's content sits at its top, unscrolled. */
  async expectAdvancedOptionsUnscrolled(): Promise<void> {
    await expect(
      this.advancedOptions.locator(".opal-fold-inner").first()
    ).toHaveJSProperty("scrollTop", 0);
  }

  async expectToast(message: string | RegExp): Promise<void> {
    await expect(this.page.getByText(message).first()).toBeVisible();
  }
}
