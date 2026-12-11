import { type Locator, type Page, expect } from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

/** The rows of the Add menu on an integrations list. */
export type AddIntegrationKind = "MCP server" | "Custom API";

/** The integrations at /admin/integrations and the add form, a page of its
 * own. */
export class AdminIntegrationsPage {
  readonly page: Page;
  readonly addButton: Locator;
  readonly addForm: Locator;
  readonly nameInput: Locator;
  readonly serverUrlInput: Locator;
  readonly apiUrlInput: Locator;
  readonly searchInput: Locator;

  constructor(page: Page) {
    this.page = page;
    this.addButton = page.getByRole("button", { name: "Add", exact: true });
    this.addForm = page.locator("[data-main-container]");
    this.nameInput = this.addForm.getByRole("textbox", {
      name: "Name",
      exact: true,
    });
    this.serverUrlInput = this.addForm.getByRole("textbox", {
      name: "Server URL",
      exact: true,
    });
    this.apiUrlInput = this.addForm.getByRole("textbox", {
      name: "URL",
      exact: true,
    });
    this.searchInput = page.getByRole("searchbox", {
      name: "Search integrations",
    });
  }

  async goto(): Promise<void> {
    await this.page.goto(ADMIN_ROUTES.INTEGRATIONS.path);
    await expect(this.page).toHaveURL(/\/admin\/integrations(?:\?.*)?$/);
    await expect(
      this.page
        .getByLabel("admin-page-title")
        .getByText("Integrations", { exact: true })
    ).toBeVisible();
    await expect(this.page.getByRole("table")).toBeVisible();
  }

  /** Opens the add form from a row of the Add menu. */
  async openAdd(kind: AddIntegrationKind): Promise<void> {
    await this.addButton.click();
    await this.page.getByRole("menuitem", { name: kind, exact: true }).click();
    await expect(this.page).toHaveURL(/\/integrations\/new(?:\?.*)?$/);
  }

  async cancelAdd(): Promise<void> {
    await this.addForm
      .getByRole("button", { name: "Cancel", exact: true })
      .click();
    await expect(this.page).not.toHaveURL(/\/integrations\/new/);
  }

  /** Step 1 to step 2: Onyx checks the URL, then shows the sign-in. */
  async continueAdd(): Promise<void> {
    await this.addForm
      .getByRole("button", { name: "Continue", exact: true })
      .click();
    await expect(
      this.addForm.getByRole("button", { name: "Add", exact: true })
    ).toBeVisible();
  }

  /** Fills step 1 of an MCP server and waits for the server check. */
  async fillMcpServer(details: { name: string; url: string }): Promise<void> {
    await this.nameInput.fill(details.name);
    await this.serverUrlInput.fill(details.url);
    await this.continueAdd();
  }

  /** Uploads a spec file in step 1 of a custom API. */
  async uploadSpec(fileName: string, spec: string): Promise<void> {
    await this.addForm
      .getByLabel("Upload a spec file", {
        exact: true,
      })
      .setInputFiles({
        name: fileName,
        mimeType: fileName.endsWith(".json")
          ? "application/json"
          : "text/plain",
        buffer: Buffer.from(spec),
      });
    await expect(this.addForm.getByText(`Spec: ${fileName}`)).toBeVisible();
  }

  /** Adds a custom REST API by its base URL, filling structured endpoint rows. */
  async fillCustomApi(details: {
    name: string;
    baseUrl: string;
    endpoints: string[];
  }): Promise<void> {
    await this.nameInput.fill(details.name);
    await this.apiUrlInput.fill(details.baseUrl);
    await this.continueAdd();
    await expect(
      this.addForm.getByText("REST API with no spec.", { exact: false })
    ).toBeVisible();
    for (let i = 0; i < details.endpoints.length; i++) {
      const line = details.endpoints[i];
      const match = line?.match(/^(\S+)\s+(\S+)\s+(.+)$/);
      const method = match?.[1];
      const path = match?.[2];
      const name = match?.[3];
      if (!method || !path || !name) {
        throw new Error(`Invalid endpoint line: ${line ?? ""}`);
      }
      const n = i + 1;
      if (i > 0) {
        await this.addForm
          .getByRole("button", { name: "Add endpoint", exact: true })
          .click();
      }
      const methodSelect = this.addForm.getByRole("combobox", {
        name: `Method for endpoint ${n}`,
        exact: true,
      });
      if ((await methodSelect.textContent())?.trim() !== method) {
        await methodSelect.click();
        await this.page
          .getByRole("option", { name: method, exact: true })
          .click();
      }
      await this.addForm
        .getByRole("textbox", { name: `Path for endpoint ${n}`, exact: true })
        .fill(path);
      await this.addForm
        .getByRole("textbox", { name: `Name for endpoint ${n}`, exact: true })
        .fill(name);
    }
  }

  /** Fills step 1 of a custom API with a URL, a spec file or both, and
   * waits for the kind of API that Onyx found, for example
   * "REST API, 2 endpoints". */
  async fillDetectedApi(details: {
    name: string;
    url?: string;
    spec?: { fileName: string; text: string };
    detected: string;
  }): Promise<void> {
    await this.nameInput.fill(details.name);
    if (details.url) await this.apiUrlInput.fill(details.url);
    if (details.spec)
      await this.uploadSpec(details.spec.fileName, details.spec.text);
    await this.continueAdd();
    await expect(
      this.addForm.getByText(details.detected, { exact: true })
    ).toBeVisible();
  }

  /** Opens the add form of a catalog app from its card in the Customize
   * catalog, where a manager adds one. */
  async openPreset(app: string): Promise<void> {
    await this.page.goto("/app/customize/integrations");
    await this.page
      .getByRole("searchbox", { name: "Search integrations" })
      .fill(app);
    await this.page
      .getByRole("region", { name: "From Onyx", exact: true })
      .getByRole("button", { name: `Set up ${app}`, exact: true })
      .first()
      .click();
    await expect(this.page).toHaveURL(/\/integrations\/new\?preset=/);
    await expect(
      this.addForm.getByRole("button", { name: "Add", exact: true })
    ).toBeVisible();
  }

  /** Fills the organization settings of a catalog app by field label. */
  async fillPresetCredentials(fields: Record<string, string>): Promise<void> {
    for (const [label, value] of Object.entries(fields))
      await this.addForm.getByLabel(label, { exact: true }).fill(value);
  }

  /** Opens the Advanced section of step 2 when it is closed. */
  async openAdvanced(): Promise<void> {
    const toggle = this.addForm.getByRole("button", {
      name: /^(Expand|Fold) Advanced$/,
    });
    if ((await toggle.getAttribute("aria-expanded")) !== "true")
      await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
  }

  /** Picks the sign-in in the add modal, or in `scope` when given. In the
   * modal, the method is under Advanced. */
  async selectSignIn(
    mode: string,
    method?: string,
    scope: Locator = this.addForm
  ): Promise<void> {
    await scope
      .getByRole("combobox", { name: "Sign-in Mode", exact: true })
      .click();
    await this.page.getByRole("option", { name: mode, exact: true }).click();
    if (!method) return;
    if (scope === this.addForm) await this.openAdvanced();
    await scope
      .getByRole("combobox", { name: "Sign-in Method", exact: true })
      .click();
    await this.page.getByRole("option", { name: method, exact: true }).click();
  }

  /**
   * Checks that the server check found OAuth sign-in. The check runs on
   * Continue, before step 2 shows.
   */
  async expectOAuthProbe(): Promise<void> {
    await expect(
      this.addForm.getByText("The server uses OAuth sign-in.", {
        exact: true,
      })
    ).toBeVisible();
  }

  /** Fills a manual OAuth client and keeps the discovered endpoint URLs. */
  async fillOAuthClient(clientId: string, clientSecret: string): Promise<void> {
    await this.openAdvanced();
    await this.addForm
      .getByRole("combobox", { name: "OAuth Client", exact: true })
      .click();
    await this.page
      .getByRole("option", { name: "Enter the client details", exact: true })
      .click();
    await this.addForm
      .getByRole("textbox", { name: "Client ID", exact: true })
      .fill(clientId);
    await this.addForm
      .getByLabel("Client Secret", { exact: true })
      .fill(clientSecret);
  }

  async chooseOwner(owner: "For me" | "For the organization"): Promise<void> {
    await this.openAdvanced();
    await this.addForm
      .getByRole("combobox", { name: "Owner", exact: true })
      .click();
    await this.page.getByRole("option", { name: owner, exact: true }).click();
  }

  /** Adds a custom REST API from an uploaded spec, with no sign-in, and
   * returns its integration id. */
  async addOpenApiApp(schema: string, name: string): Promise<number> {
    await this.goto();
    await this.openAdd("Custom API");
    await this.nameInput.fill(name);
    await this.uploadSpec("openapi.json", schema);
    await this.continueAdd();
    await expect(
      this.addForm.getByText(/^REST API, \d+ endpoints?$/)
    ).toBeVisible();
    return this.submit();
  }

  /** Submits the add modal and returns the new integration id. */
  async submit(): Promise<number> {
    const response = this.page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === "/api/admin/integrations" &&
        candidate.request().method() === "POST"
    );
    await this.addForm
      .getByRole("button", { name: "Add", exact: true })
      .click();
    const created = await response;
    expect(created.ok(), await created.text()).toBeTruthy();
    await expect(this.page).toHaveURL(/\/integrations\/\d+(?:\?.*)?$/);
    const match = new URL(this.page.url()).pathname.match(/\/(\d+)$/);
    if (!match?.[1]) throw new Error("Integration detail URL has no id");
    return Number(match[1]);
  }

  row(name: string): Locator {
    return this.page
      .getByRole("row")
      .filter({ has: this.page.getByText(name, { exact: true }) });
  }

  /** The list shows ten rows a page, so a row is found by search. */
  private async find(name: string): Promise<Locator> {
    await this.searchInput.fill(name);
    return this.row(name);
  }

  async expectIntegrationVisible(name: string): Promise<void> {
    await expect(await this.find(name)).toBeVisible();
  }

  async expectIntegrationAbsent(name: string | RegExp): Promise<void> {
    await expect(
      this.page.getByRole("row").filter({ hasText: name })
    ).toHaveCount(0);
  }

  async openIntegration(name: string): Promise<void> {
    await (await this.find(name)).click();
    await expect(this.page).toHaveURL(/\/admin\/integrations\/\d+(?:\?.*)?$/);
  }

  /** A manager with no access of their own sees the reason on the row. */
  async expectNoAccess(name: string): Promise<void> {
    await expect(
      (await this.find(name)).getByText(/^No access:/)
    ).toBeVisible();
  }

  /** The row's install setting: a button that opens the choices. */
  installSetting(name: string): Locator {
    return this.page.getByRole("button", {
      name: `Install setting of ${name}`,
      exact: true,
    });
  }

  /** Sets the company install setting from the list, for example
   * "Required" or "Available to install". */
  async setInstallSetting(name: string, label: string): Promise<void> {
    await this.find(name);
    const select = this.installSetting(name);
    await expect(select).toBeEnabled();
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/admin\/integrations\/\d+\/installation-policy$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await select.click();
    await this.page
      .getByRole("option", { name: new RegExp(`^${label}`) })
      .click();
    expect((await response).ok()).toBeTruthy();
    await expect(select).toHaveText(new RegExp(`^${label}`));
  }
}
