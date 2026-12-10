import { AdminIntegrationsPage } from "@tests/e2e/pages/AdminIntegrationsPage";
import { type Locator, type Page, expect } from "@playwright/test";
import type { UploadFile } from "@tests/e2e/utils/plugins";

export class CustomizePluginPage {
  readonly page: Page;
  /** The upload form, a page of its own. */
  readonly uploadDialog: Locator;

  constructor(page: Page) {
    this.page = page;
    this.uploadDialog = page.locator("[data-main-container]");
  }

  async openUploadDialog(): Promise<void> {
    await this.page.goto("/app/customize/plugins");
    await this.page.getByRole("button", { name: "Add", exact: true }).click();
    await this.page
      .getByRole("menuitem", { name: "Upload plugin", exact: true })
      .click();
    await expect(this.page).toHaveURL(/\/app\/customize\/plugins\?create=/);
    await expect(
      this.uploadDialog.getByTestId("skill-bundle-dropzone")
    ).toBeVisible();
  }

  async chooseZip(file: UploadFile): Promise<void> {
    await this.uploadDialog
      .getByTestId("skill-bundle-dropzone")
      .locator('input[type="file"]')
      .setInputFiles(file);
  }

  async expectSaveLine(text: string): Promise<void> {
    await expect(
      this.uploadDialog.getByText(text, { exact: true })
    ).toBeVisible();
  }

  async expectPreviewText(text: string): Promise<void> {
    await expect(
      this.uploadDialog.getByText(text, { exact: true }).first()
    ).toBeVisible();
  }

  async expectUploadError(text: string | RegExp): Promise<void> {
    await expect(this.uploadDialog.getByRole("alert")).toContainText(text);
  }

  async setSaveAsNew(checked: boolean): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === "/api/plugins/upload/inspect"
    );
    await this.uploadDialog
      .getByRole("checkbox", { name: "Save as a New Plugin" })
      .setChecked(checked);
    expect((await response).ok()).toBeTruthy();
  }

  async expectSaveDisabled(): Promise<void> {
    await expect(
      this.uploadDialog.getByRole("button", { name: "Save", exact: true })
    ).toBeDisabled();
  }

  async saveUpload(): Promise<string> {
    const response = this.page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === "/api/plugins/upload" &&
        candidate.request().method() === "POST"
    );
    await this.uploadDialog
      .getByRole("button", { name: "Save", exact: true })
      .click();
    const saved = await response;
    expect(saved.ok(), await saved.text()).toBeTruthy();
    const body: { plugin: { id: string } } = await saved.json();
    await expect(this.page).toHaveURL(
      new RegExp(`/app/customize/plugins/${body.plugin.id}`)
    );
    return body.plugin.id;
  }

  async goto(pluginId: string, tab?: "integrations" | "skills"): Promise<void> {
    await this.page.goto(
      `/app/customize/plugins/${pluginId}${tab ? `?tab=${tab}` : ""}`
    );
  }

  async openTab(prefix: "Skills" | "Integrations"): Promise<void> {
    const tab = this.page.getByRole("tab", { name: new RegExp(`^${prefix}`) });
    await tab.click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
  }

  async expectTab(name: string): Promise<void> {
    await expect(
      this.page.getByRole("tab", { name, exact: true })
    ).toBeVisible();
  }

  /** The row of the plugin's Integrations table whose name is `name`. */
  needRow(name: string): Locator {
    return this.page
      .getByRole("row")
      .filter({ has: this.page.getByText(name, { exact: true }) });
  }

  async expectNeed(name: string, state: string, note?: string): Promise<void> {
    const row = this.needRow(name);
    await expect(row.getByText(state, { exact: true })).toBeVisible();
    if (note) await expect(row.getByText(note, { exact: true })).toBeVisible();
  }

  async expectNeedButton(name: string, button: RegExp): Promise<void> {
    await expect(
      this.needRow(name).getByRole("button", { name: button })
    ).toBeVisible();
  }

  /** Connects an app that needs no sign-in of the user from its row. */
  async connectNeed(name: string): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/integrations\/\d+\/enabled$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await this.needRow(name)
      .getByRole("button", { name: `Connect ${name}`, exact: true })
      .click();
    expect((await response).ok()).toBeTruthy();
  }

  /** An admin's Add integration opens the admin page with the organization
   * as the owner and the plugin as the page to return to. */
  async addNeedIntegration(name: string): Promise<void> {
    await this.needRow(name)
      .getByRole("button", { name: `Set up ${name}`, exact: true })
      .click();
    await expect(this.page).toHaveURL(
      /\/admin\/integrations\/new\?.*owner=organization.*return_to=/
    );
  }

  /** The add form, a page, checks the prefilled server at once; Back shows
   * the prefilled name and URL. */
  async expectIntegrationPrefill(
    name: string,
    serverUrl: string
  ): Promise<void> {
    const integrations = new AdminIntegrationsPage(this.page);
    const form = integrations.addForm;
    await expect(this.page).toHaveURL(/\/integrations\/new\?/);
    await expect(form.getByText(name, { exact: true }).first()).toBeVisible();
    await integrations.openAdvanced();
    await expect(
      form.getByRole("combobox", { name: "Owner", exact: true })
    ).toHaveValue("For the organization");
    await form.getByRole("button", { name: "Back", exact: true }).click();
    await expect(integrations.nameInput).toHaveValue(name);
    await expect(integrations.serverUrlInput).toHaveValue(serverUrl);
  }
}
