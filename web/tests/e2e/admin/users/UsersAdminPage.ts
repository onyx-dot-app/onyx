/**
 * Page Object Model for the Admin Users page (/admin/users).
 *
 * Encapsulates all locators and interactions so specs remain declarative.
 */

import { type Page, type Locator, expect } from "@playwright/test";

/** URL pattern that matches the users data fetch. */
const USERS_API = /\/api\/manage\/users\/(accepted\/all|invited)/;

export class UsersAdminPage {
  readonly page: Page;

  readonly inviteButton: Locator;
  readonly searchInput: Locator;

  readonly accountTypesFilter: Locator;
  readonly groupsFilter: Locator;
  readonly statusFilter: Locator;

  readonly table: Locator;
  readonly tableRows: Locator;

  readonly paginationSummary: Locator;
  readonly downloadCsvButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.inviteButton = page.getByRole("button", { name: "Invite Users" });
    this.searchInput = page.getByPlaceholder("Search users...");

    this.accountTypesFilter = page.getByRole("button", {
      name: "Filter by account type",
    });
    this.groupsFilter = page.getByRole("button", { name: "Filter by group" });
    this.statusFilter = page.getByRole("button", { name: "Filter by status" });

    this.table = page.getByRole("table");
    this.tableRows = page.getByRole("table").locator("tbody tr");

    this.paginationSummary = page.getByText(/Showing \d/);
    this.downloadCsvButton = page.getByRole("button", {
      name: "Download CSV",
    });
  }

  /**
   * The open filter list or row-action menu. A filter is a listbox and a
   * row's actions a menu; only one is open at a time during these flows.
   */
  get popover(): Locator {
    return this.page.getByRole("listbox").or(this.page.getByRole("menu"));
  }

  async goto() {
    await this.page.goto("/admin/users");
    await expect(this.page.getByText("Users & Requests")).toBeVisible({
      timeout: 15000,
    });
    await expect(this.paginationSummary).toBeVisible({ timeout: 15000 });
  }

  /** Wait for the users API response that follows a table-refreshing action. */
  private async waitForTableRefresh(): Promise<void> {
    await this.page.waitForResponse(USERS_API);
  }

  async search(term: string) {
    await this.searchInput.fill(term);
  }

  async clearSearch() {
    await this.searchInput.fill("");
  }

  async openAccountTypesFilter() {
    await this.accountTypesFilter.click();
    await expect(this.popover).toBeVisible();
  }

  async selectAccountType(label: string) {
    await this.popover.getByText(label, { exact: false }).first().click();
  }

  async openStatusFilter() {
    await this.statusFilter.click();
    await expect(this.popover).toBeVisible();
  }

  async selectStatus(label: string) {
    await this.popover.getByText(label, { exact: false }).first().click();
  }

  async openGroupsFilter() {
    await this.groupsFilter.click();
    await expect(this.popover).toBeVisible();
  }

  async selectGroup(label: string) {
    await this.popover.getByText(label, { exact: false }).first().click();
  }

  async closePopover() {
    await this.page.keyboard.press("Escape");
    await expect(this.popover).not.toBeVisible();
  }

  async getVisibleRowCount(): Promise<number> {
    return await this.tableRows.count();
  }

  /**
   * Returns the text content of a specific column across all visible rows.
   * Column indices: 0=Name, 1=Groups, 2=Account Type, 3=Status, 4=Last Active.
   */
  async getColumnTexts(columnIndex: number): Promise<string[]> {
    const cells = this.tableRows.locator(`td:nth-child(${columnIndex + 2})`);
    const count = await cells.count();
    const texts: string[] = [];
    for (let i = 0; i < count; i++) {
      const text = await cells.nth(i).textContent();
      if (text) texts.push(text.trim());
    }
    return texts;
  }

  getRowByEmail(email: string): Locator {
    return this.table.getByRole("row").filter({ hasText: email });
  }

  /** The profile photo in a user's row, once the user has one. */
  getRowAvatarPhoto(email: string): Locator {
    return this.getRowByEmail(email).locator("img[src*='/profile-image']");
  }

  /** Click the sort button on a column header. */
  async sortByColumn(columnName: string) {
    const header = this.table.locator("th").filter({ hasText: columnName });
    await header.hover();
    await header.locator("button").first().click();
  }

  /** Click a numbered page button in the table footer. */
  async goToPage(pageNumber: number) {
    const footer = this.page.locator(".table-footer");
    await footer
      .getByRole("button")
      .filter({ hasText: String(pageNumber) })
      .click();
  }

  async openRowActions(email: string) {
    const row = this.getRowByEmail(email);
    const actionsButton = row.getByRole("button").last();
    await actionsButton.click();
    await expect(this.popover).toBeVisible();
  }

  async clickRowAction(actionName: string) {
    await this.popover.getByText(actionName).first().click();
  }

  /**
   * Returns the most recently opened dialog (modal).
   * Uses `.last()` because confirmation modals are portaled after row-action
   * popovers, and a closing popover (role="dialog") may briefly remain in the
   * DOM during its exit animation.
   */
  get dialog(): Locator {
    return this.page.getByRole("dialog").last();
  }

  async confirmModalAction(buttonName: string) {
    await this.dialog.getByRole("button", { name: buttonName }).first().click();
  }

  async cancelModal() {
    await this.dialog.getByRole("button", { name: "Cancel" }).first().click();
  }

  async expectToast(message: string | RegExp) {
    await expect(this.page.getByText(message)).toBeVisible();
  }

  /** The email input inside the invite modal. */
  get inviteEmailInput(): Locator {
    return this.dialog.getByRole("textbox");
  }

  async openInviteModal() {
    await this.inviteButton.click();
    await expect(this.dialog.getByText("Invite Users")).toBeVisible();
  }

  async addInviteEmail(email: string) {
    await this.inviteEmailInput.pressSequentially(email, { delay: 20 });
    await this.inviteEmailInput.press("Enter");
    await expect(this.dialog.getByText(email)).toBeVisible();
  }

  async submitInvite() {
    await this.dialog
      .getByRole("button", { name: "Invite", exact: true })
      .click();
  }

  /** Stable locator for the edit-groups modal, pinned by accessible name. */
  get editGroupsDialog(): Locator {
    return this.page.getByRole("dialog", { name: /Edit User/ });
  }

  /** The search input inside the edit groups modal. */
  get groupSearchInput(): Locator {
    return this.editGroupsDialog.getByPlaceholder("Search groups to join...");
  }

  async openEditGroupsModal(email: string) {
    await this.openRowActions(email);
    await this.clickRowAction("Groups");
    await expect(
      this.editGroupsDialog.getByText("Edit User's Groups")
    ).toBeVisible();
  }

  async searchGroupsInModal(term: string) {
    await this.groupSearchInput.click();
    await this.groupSearchInput.fill(term);
    await expect(this.page.getByText(term).first()).toBeVisible();
  }

  async toggleGroupInModal(groupName: string) {
    await this.page
      .getByRole("dialog")
      .last()
      .getByText(groupName)
      .first()
      .click();
  }

  async expectJoinedGroup(groupName: string) {
    await expect(
      this.editGroupsDialog.getByRole("button", { name: groupName })
    ).toBeVisible();
  }

  async saveGroupsModal() {
    await this.editGroupsDialog
      .getByRole("button", { name: "Save Changes" })
      .click();
  }
}
