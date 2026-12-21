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

  async goto(pluginId: string, tab?: "integrations"): Promise<void> {
    await this.page.goto(
      `/app/customize/plugins/${pluginId}${tab ? `?tab=${tab}` : ""}`
    );
  }

  async openTab(prefix: "Overview" | "Integrations"): Promise<void> {
    const tab = this.page.getByRole("tab", { name: new RegExp(`^${prefix}`) });
    await tab.click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
  }

  /** The Overview lists every skill of the plugin. */
  async expectSkills(names: readonly string[]): Promise<void> {
    await this.openTab("Overview");
    await expect(
      this.page.getByRole("button", { name: /^Read the .+ skill$/ })
    ).toHaveCount(names.length);
    for (const name of names)
      await expect(
        this.page.getByRole("button", {
          name: `Read the ${name} skill`,
          exact: true,
        })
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

  /** A manager's Set up opens the admin add page with the plugin as the
   * page to return to. */
  async addNeedIntegration(name: string): Promise<void> {
    await this.needRow(name)
      .getByRole("button", { name: `Set up ${name}`, exact: true })
      .click();
    await expect(this.page).toHaveURL(
      /\/admin\/integrations\/new\?.*return_to=/
    );
  }

  /** The add form, a page, checks the prefilled server at once. The name
   * step shows the prefilled name only after the server passes the check;
   * a server that Onyx cannot reach keeps the form on the URL. */
  async expectIntegrationPrefill(
    name: string,
    serverUrl: string
  ): Promise<void> {
    const integrations = new AdminIntegrationsPage(this.page);
    await expect(this.page).toHaveURL(/\/integrations\/new\?/);
    await expect(integrations.serverUrlInput).toHaveValue(serverUrl);
    const unreachable = integrations.addForm.getByRole("alert").filter({
      hasText: "Onyx cannot reach this server. Check the URL.",
    });
    await expect(integrations.nameInput.or(unreachable)).toBeVisible();
    if (await integrations.nameInput.isVisible())
      await expect(integrations.nameInput).toHaveValue(name);
  }
}
