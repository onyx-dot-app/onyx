import { type Locator, type Page, expect } from "@playwright/test";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { AdminIntegrationDetailPage } from "@tests/e2e/pages/AdminIntegrationDetailPage";

/** The rows of the Add menu on an integrations list. */
export type AddIntegrationKind =
  | "Browse the directory"
  | "MCP server"
  | "Custom API";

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
    await expect(
      this.page.getByRole("table", { name: "Integrations", exact: true })
    ).toBeVisible();
  }

  /** Opens the add form from a row of the Add menu. Each row's name is its
   * title, then its description. */
  async openAdd(kind: AddIntegrationKind): Promise<void> {
    await this.addButton.click();
    await this.page
      .getByRole("menuitem", { name: new RegExp(`^${kind}`) })
      .click();
    await expect(this.page).toHaveURL(/\/integrations\/new(?:\?.*)?$/);
  }

  async cancelAdd(): Promise<void> {
    await this.addForm
      .getByRole("button", { name: "Cancel", exact: true })
      .click();
    await expect(this.page).not.toHaveURL(/\/integrations\/new/);
  }

  /** Screen 1 to the review: Onyx checks the URL, then shows what it found,
   * the name and the sign-in. */
  async continueAdd(): Promise<void> {
    await this.addForm
      .getByRole("button", { name: "Continue", exact: true })
      .click();
    await expect(
      this.addForm.getByRole("button", { name: "Add", exact: true })
    ).toBeVisible();
  }

  /** Fills screen 1 of an MCP server, waits for the server check, then
   * names the server on the review. */
  async fillMcpServer(details: { name: string; url: string }): Promise<void> {
    await this.serverUrlInput.fill(details.url);
    await this.continueAdd();
    await this.nameInput.fill(details.name);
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

  /** Adds a custom REST API by a base URL that Onyx cannot reach, filling
   * structured endpoint rows. */
  async fillCustomApi(details: {
    name: string;
    baseUrl: string;
    endpoints: string[];
  }): Promise<void> {
    await this.apiUrlInput.fill(details.baseUrl);
    await this.addForm
      .getByRole("button", { name: "Continue", exact: true })
      .click();
    await expect(
      this.addForm.getByText("Onyx cannot reach this URL. Check it.", {
        exact: true,
      })
    ).toBeVisible();
    await this.addForm
      .getByRole("button", { name: "Add the endpoints by hand", exact: true })
      .click();
    await expect(
      this.addForm.getByText(/Add the endpoints below\.$/)
    ).toBeVisible();
    await this.nameInput.fill(details.name);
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
      if ((await methodSelect.inputValue()).trim() !== method) {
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
    // A custom API starts on one key for everyone.
    await this.selectSignIn("No sign-in");
  }

  /** Fills screen 1 of a custom API with a URL, a spec file or both, waits
   * for the kind of API that Onyx found, for example "REST API, 2
   * endpoints", and names the API on the review. */
  async fillDetectedApi(details: {
    name: string;
    url?: string;
    spec?: { fileName: string; text: string };
    detected: string;
  }): Promise<void> {
    if (details.url) await this.apiUrlInput.fill(details.url);
    if (details.spec)
      await this.uploadSpec(details.spec.fileName, details.spec.text);
    await this.continueAdd();
    await expect(
      this.addForm.getByText(details.detected, { exact: true }).first()
    ).toBeVisible();
    await this.nameInput.fill(details.name);
    // A custom API starts on one key for everyone.
    await this.selectSignIn("No sign-in");
  }

  /** Opens the setup page of a catalog entry from the Needs setup control
   * of its row. */
  async openCatalogSetup(name: string): Promise<void> {
    await (
      await this.find(name)
    )
      .getByRole("button", { name: "Needs setup", exact: true })
      .click();
    await expect(this.page).toHaveURL(/\/admin\/integrations\/new\?catalog=/);
  }

  /** Opens More options on the review when it is closed. */
  async openMoreOptions(): Promise<void> {
    const toggle = this.addForm.getByRole("button", {
      name: /^(Expand|Fold) More Options$/,
    });
    if ((await toggle.getAttribute("aria-expanded")) !== "true")
      await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
  }

  /** Picks a sign-in radio card on the review, or in `scope` when given.
   * The fields of the card show below it. */
  async selectSignIn(
    option: string,
    scope: Locator = this.addForm
  ): Promise<void> {
    const card = scope.getByRole("radio", { name: option, exact: true });
    await card.click();
    await expect(card).toHaveAttribute("aria-checked", "true");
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

  /** Fills the key of "API key, one key for everyone" on the review. Add
   * saves it with the integration. */
  async fillSharedKey(value: string): Promise<void> {
    await this.addForm.getByLabel("API Key", { exact: true }).fill(value);
  }

  /** Fills a manual OAuth client and keeps the discovered endpoint URLs.
   * Personal setup keeps the client fields under a closed Advanced section. */
  async fillOAuthClient(clientId: string, clientSecret: string): Promise<void> {
    const advanced = this.addForm.getByRole("button", {
      name: /^(Expand|Fold) Advanced$/,
    });
    if (
      (await advanced.count()) > 0 &&
      (await advanced.getAttribute("aria-expanded")) !== "true"
    )
      await advanced.click();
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

  /** Adds a custom REST API from an uploaded spec, with no sign-in, and
   * returns its integration id. */
  async addOpenApiApp(schema: string, name: string): Promise<number> {
    await this.goto();
    await this.openAdd("Custom API");
    await this.uploadSpec("openapi.json", schema);
    await this.continueAdd();
    await expect(
      this.addForm.getByText(/^REST API, \d+ endpoints?$/).first()
    ).toBeVisible();
    await this.nameInput.fill(name);
    await this.selectSignIn("No sign-in");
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

  /** The rows with the name: integrations and catalog entries. */
  async expectRowCount(name: string, count: number): Promise<void> {
    await expect(await this.find(name)).toHaveCount(count);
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

  /** A row that needs setup shows what the setup needs and only the Needs
   * setup control, which opens the setup, in its State cell. */
  async expectNeedsSetup(name: string, reason: string): Promise<void> {
    const row = await this.find(name);
    await expect(row.getByText("Needs setup", { exact: true })).toHaveCount(1);
    await expect(row.getByText(reason, { exact: true })).toBeVisible();
    await expect(
      row.getByRole("button", { name: "Needs setup", exact: true })
    ).toBeVisible();
  }

  /** The row's access: a button that opens Off, Available and Required. */
  accessSetting(name: string): Locator {
    return this.page.getByRole("button", {
      name: `Access of ${name}`,
      exact: true,
    });
  }

  /** Gives an integration to one user from the Access section of its
   * Configuration tab, and saves. */
  async giveToUser(name: string, email: string): Promise<void> {
    await this.openIntegration(name);
    await new AdminIntegrationDetailPage(this.page).openTab("Configuration");
    await this.page.getByPlaceholder("Add users", { exact: true }).fill(email);
    await this.page.getByRole("option", { name: email }).click();
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/admin\/integrations\/\d+\/availability$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await this.page.getByRole("button", { name: "Save", exact: true }).click();
    expect((await response).ok()).toBeTruthy();
    await expect(this.page.getByText(email, { exact: true })).toBeVisible();
  }

  /** Sets the access of an integration for everyone from the list. */
  async setAccess(
    name: string,
    access: "Restricted" | "Available" | "Required"
  ): Promise<void> {
    await this.find(name);
    const select = this.accessSetting(name);
    await expect(select).toBeEnabled();
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/admin\/integrations\/\d+\/availability$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await select.click();
    await this.page
      .getByRole("option", { name: new RegExp(`^${access}`) })
      .click();
    expect((await response).ok()).toBeTruthy();
    await expect(select).toHaveText(access);
  }
}
