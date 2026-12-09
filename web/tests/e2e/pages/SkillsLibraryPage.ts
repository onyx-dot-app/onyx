/**
 * Page Object Model for the Skills tab of Customize (/app/customize/skills)
 * and the page of one skill.
 */

import { type Locator, type Page, expect } from "@playwright/test";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";

const SKILLS_PATH = "/app/customize/skills";

export class SkillsLibraryPage {
  readonly page: Page;

  constructor(page: Page) {
    this.page = page;
  }

  /** Created by you: the user's own skills, which Discover leaves out. */
  async goto(): Promise<void> {
    await new CustomizePage(this.page).goto("Skills", "mine");
  }

  /** The link of a catalog card's name, which opens the skill's page. The
   * sidebar's Installed list has links with the same names, so look only in
   * the cards. */
  cardLink(name: string): Locator {
    return this.cards().getByRole("link", { name, exact: true });
  }

  /** The catalog's cards. The page has no landmark that holds only the
   * catalog, and a card has no role of its own. */
  private cards(): Locator {
    return this.page.locator(".opal-select-card");
  }

  /** A catalog card, with its badge and controls: the card has no role of
   * its own, so find it by the link of its name. */
  card(name: string): Locator {
    return this.cards().filter({
      has: this.page.getByRole("link", { name, exact: true }),
    });
  }

  async openSkill(name: string): Promise<void> {
    await this.cardLink(name).click();
    await expect(this.page).toHaveURL(
      /\/app\/customize\/skills\/[0-9a-f-]{36}/
    );
  }

  /** Opens the Contents tab of a skill in edit mode. */
  async openContentsEditor(skillId: string): Promise<void> {
    await this.page.goto(`${SKILLS_PATH}/${skillId}?edit=1`);
    await expect(this.skillMdEditor).toBeVisible();
  }

  get skillMdEditor(): Locator {
    return this.page.getByRole("textbox", { name: "SKILL.md", exact: true });
  }

  /** Opens the create page, where SKILL.md is the editor's text. */
  async openCreatePage(): Promise<void> {
    await this.page.goto(`${SKILLS_PATH}/new`);
    await expect(this.skillMdEditor).toBeVisible();
  }

  /** Adds files through the editor's Add File picker. */
  async addSkillFiles(
    files: Parameters<Locator["setInputFiles"]>[0]
  ): Promise<void> {
    await this.page.getByLabel("Add skill files").setInputFiles(files);
  }

  /** Confirms the dialog that replaces the editor with a SKILL.md bundle. */
  async confirmSkillImport(): Promise<void> {
    const dialog = this.page
      .getByRole("dialog")
      .filter({ hasText: "Import this skill?" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Import skill" }).click();
    await expect(dialog).toBeHidden();
  }

  /** Replaces the text of SKILL.md and saves a version. */
  async saveSkillMd(text: string): Promise<void> {
    await this.skillMdEditor.fill(text);
    await this.page
      .getByRole("button", { name: "Save Version", exact: true })
      .click();
    await expect(this.page).toHaveURL(/\?tab=contents$/);
    await expect(this.skillMdEditor).toHaveCount(0);
  }

  /** Opens the Contents tab, where the version picker and Publish update are. */
  async openContentsTab(): Promise<void> {
    await this.page.getByRole("tab", { name: /^Contents/ }).click();
    await expect(this.versionPicker).toBeVisible();
  }

  get versionPicker(): Locator {
    return this.page.getByRole("button", { name: "Version", exact: true });
  }

  /** The skill page names the live version when it is not the current one. */
  async expectLiveVersion(version: number | null): Promise<void> {
    const live = this.page.getByText(/is live for your organization/);
    if (version === null) await expect(live).toHaveCount(0);
    else
      await expect(
        this.page.getByText(`v${version} is live for your organization`, {
          exact: false,
        })
      ).toBeVisible();
  }

  get publishUpdateButton(): Locator {
    return this.page.getByRole("button", { name: "Publish update" });
  }

  /** Publish update is as tall as the version picker beside it. */
  async expectPublishUpdateMatchesPicker(): Promise<void> {
    const [picker, publish] = await Promise.all([
      this.versionPicker.boundingBox(),
      this.publishUpdateButton.boundingBox(),
    ]);
    expect(publish?.height).toBe(picker?.height);
  }

  async publishUpdate(): Promise<void> {
    await this.publishUpdateButton.click();
  }

  /** Opens the version picker and checks the status of one version. */
  async expectVersionStatus(
    versionNumber: number,
    status: string
  ): Promise<void> {
    await this.versionPicker.click();
    await expect(
      this.page
        .getByRole("option", { name: new RegExp(`^v${versionNumber}\\b`) })
        .getByText(status, { exact: true })
    ).toBeVisible();
    await this.page.keyboard.press("Escape");
  }

  async expectToast(text: string): Promise<void> {
    await expect(this.page.getByText(text, { exact: true })).toBeVisible();
  }
}
