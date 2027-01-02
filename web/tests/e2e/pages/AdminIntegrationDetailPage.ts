import { type Locator, type Page, expect } from "@playwright/test";
import { AdminIntegrationsPage } from "@tests/e2e/pages/AdminIntegrationsPage";

export type PolicyLabel = "Allow" | "Ask" | "Blocked";
export type IntegrationTab = "Overview" | "Configuration" | "Actions";

export interface OAuthSettings {
  authorizationUrl: string;
  tokenUrl: string;
  clientId: string;
  clientSecret: string;
  scopes: string;
}

/** One integration at /admin/integrations/[id]: Overview, Configuration and
 * Actions. */
export class AdminIntegrationDetailPage {
  readonly page: Page;
  readonly activePanel: Locator;
  readonly refreshActionsButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.activePanel = page.locator('[role="tabpanel"][data-state="active"]');
    this.refreshActionsButton = page.getByRole("button", {
      name: "Reload actions from the server",
      exact: true,
    });
  }

  async goto(id: number, tab?: IntegrationTab): Promise<void> {
    const query = tab && tab !== "Overview" ? `?tab=${tab.toLowerCase()}` : "";
    await this.page.goto(`/admin/integrations/${id}${query}`);
  }

  /** Reload the page, e.g. to check that a saved change persists. */
  async reload(): Promise<void> {
    await this.page.reload();
  }

  async expectLoaded(name: string): Promise<void> {
    await expect(
      this.page.getByLabel("admin-page-title").getByText(name, { exact: true })
    ).toBeVisible();
  }

  async openTab(tab: IntegrationTab): Promise<void> {
    await this.page.getByRole("tab", { name: tab, exact: true }).click();
    await expect(
      this.page.getByRole("tab", { name: tab, exact: true })
    ).toHaveAttribute("aria-selected", "true");
  }

  policyButton(action: string, policy: PolicyLabel): Locator {
    return this.page
      .getByRole("group", { name: action, exact: true })
      .getByRole("button", { name: policy, exact: true });
  }

  async expectActionAbsent(action: string): Promise<void> {
    await expect(
      this.page.getByRole("group", { name: action, exact: true })
    ).toHaveCount(0);
  }

  /** Finds the action with the table's search, which pages ten rows at a
   * time, and picks its policy. The Actions tab saves it at once. */
  async setActionPolicy(action: string, policy: PolicyLabel): Promise<void> {
    await this.activePanel
      .getByRole("searchbox", { name: /^Search \d+ actions?$/ })
      .fill(action);
    const button = this.policyButton(action, policy);
    // A click on the current policy changes nothing, so nothing saves.
    if ((await button.getAttribute("aria-pressed")) !== "true") {
      const response = this.page.waitForResponse(
        (candidate) =>
          /\/api\/admin\/integrations\/\d+\/actions$/.test(
            new URL(candidate.url()).pathname
          ) && candidate.request().method() === "PUT"
      );
      await button.click();
      expect((await response).ok()).toBeTruthy();
    }
    await expect(button).toHaveAttribute("aria-pressed", "true");
  }

  async refreshActions(): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/admin\/integrations\/\d+\/actions\/refresh$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "POST"
    );
    await this.refreshActionsButton.click();
    expect((await response).ok()).toBeTruthy();
  }

  /** A field of the open tab, found by its label. */
  field(label: string): Locator {
    return this.activePanel.getByLabel(label, { exact: true });
  }

  /** Saves one section of the open tab with the integration PATCH. A
   * change that makes each user connect again asks first: `confirm` accepts
   * it. */
  async saveSection(
    card: "endpoints" | "sign-in" | "advanced settings",
    confirm = false
  ): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /^\/api\/admin\/integrations\/\d+$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PATCH"
    );
    await this.activePanel
      .getByRole("button", { name: `Save the ${card}`, exact: true })
      .click();
    if (confirm)
      await this.page
        .getByRole("button", { name: "Change sign-in", exact: true })
        .click();
    expect((await response).ok()).toBeTruthy();
  }

  /** Imports a JSON OpenAPI spec on the Overview and saves it. */
  async replaceSchema(schema: string): Promise<void> {
    await this.openTab("Overview");
    await this.activePanel.locator('input[type="file"]').setInputFiles({
      name: "openapi.json",
      mimeType: "application/json",
      buffer: Buffer.from(schema),
    });
    await expect(
      this.page.getByText(/^Imported \d+ endpoints?\.$/)
    ).toBeVisible();
    await this.saveSection("endpoints");
  }

  /** Replaces the endpoint rows on the Overview and saves them. */
  async replaceEndpoints(endpoints: string[]): Promise<void> {
    await this.openTab("Overview");
    for (let i = 0; i < endpoints.length; i++) {
      const line = endpoints[i];
      const match = line?.match(/^(\S+)\s+(\S+)\s+(.+)$/);
      const method = match?.[1];
      const path = match?.[2];
      const name = match?.[3];
      if (!method || !path || !name) {
        throw new Error(`Invalid endpoint line: ${line ?? ""}`);
      }
      const n = i + 1;
      const pathInput = this.activePanel.getByRole("textbox", {
        name: `Path for endpoint ${n}`,
        exact: true,
      });
      if ((await pathInput.count()) === 0) {
        await this.activePanel
          .getByRole("button", { name: "Add endpoint", exact: true })
          .click();
      }
      const methodSelect = this.activePanel.getByRole("combobox", {
        name: `Method for endpoint ${n}`,
        exact: true,
      });
      if ((await methodSelect.inputValue()).trim() !== method) {
        await methodSelect.click();
        await this.page
          .getByRole("option", { name: method, exact: true })
          .click();
      }
      await pathInput.fill(path);
      await this.activePanel
        .getByRole("textbox", { name: `Name for endpoint ${n}`, exact: true })
        .fill(name);
    }
    const extraRemove = this.activePanel.getByRole("button", {
      name: `Remove endpoint ${endpoints.length + 1}`,
      exact: true,
    });
    while ((await extraRemove.count()) > 0) {
      await extraRemove.click();
    }
    await this.saveSection("endpoints");
  }

  /** Replaces the base URL of a REST app on the Overview and saves it. */
  async replaceBaseUrl(baseUrl: string): Promise<void> {
    await this.openTab("Overview");
    await this.field("Base URL").fill(baseUrl);
    await this.saveSection("endpoints");
  }

  async expectBaseUrl(baseUrl: string): Promise<void> {
    await expect(this.field("Base URL")).toHaveValue(baseUrl);
  }

  async expectEndpoints(endpoints: string[]): Promise<void> {
    await expect(
      this.activePanel.getByRole("textbox", { name: /^Path for endpoint \d+$/ })
    ).toHaveCount(endpoints.length);
    for (let i = 0; i < endpoints.length; i++) {
      const line = endpoints[i];
      const match = line?.match(/^(\S+)\s+(\S+)\s+(.+)$/);
      const method = match?.[1];
      const path = match?.[2];
      const name = match?.[3];
      if (!method || !path || !name) {
        throw new Error(`Invalid endpoint line: ${line ?? ""}`);
      }
      const n = i + 1;
      await expect(
        this.activePanel.getByRole("combobox", {
          name: `Method for endpoint ${n}`,
          exact: true,
        })
      ).toHaveValue(method);
      await expect(
        this.activePanel.getByRole("textbox", {
          name: `Path for endpoint ${n}`,
          exact: true,
        })
      ).toHaveValue(path);
      await expect(
        this.activePanel.getByRole("textbox", {
          name: `Name for endpoint ${n}`,
          exact: true,
        })
      ).toHaveValue(name);
    }
  }

  async configureOAuth(settings: OAuthSettings): Promise<void> {
    await this.openTab("Configuration");
    await new AdminIntegrationsPage(this.page).selectSignIn(
      "OAuth",
      "Each User",
      this.activePanel
    );
    await this.field("Authorization URL").fill(settings.authorizationUrl);
    await this.field("Token URL").fill(settings.tokenUrl);
    await this.field("Client ID").fill(settings.clientId);
    await this.field("Client Secret").fill(settings.clientSecret);
    await this.saveSection("sign-in");
    // The scopes are in the folded Advanced section, with its own Save. The
    // saved sign-in signs in each user, so a scope change asks first.
    await this.openAdvanced();
    await this.field("Scopes").fill(settings.scopes);
    await this.saveSection("advanced settings", true);
  }

  /** Opens the Advanced section of Configuration when it is folded. */
  async openAdvanced(): Promise<void> {
    const toggle = this.activePanel.getByRole("button", {
      name: /^(Expand|Fold) Advanced$/,
    });
    if ((await toggle.getAttribute("aria-expanded")) !== "true")
      await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
  }

  async expectOAuthPersisted(
    settings: Pick<
      OAuthSettings,
      "authorizationUrl" | "tokenUrl" | "clientSecret" | "scopes"
    >
  ): Promise<void> {
    await this.page.reload();
    await this.openTab("Configuration");
    await expect(this.field("Authorization URL")).toHaveValue(
      settings.authorizationUrl
    );
    await expect(this.field("Token URL")).toHaveValue(settings.tokenUrl);
    await this.openAdvanced();
    await expect(this.field("Scopes")).toHaveValue(
      settings.scopes
        .split(/[\s,]+/)
        .filter(Boolean)
        .join(" ")
    );
    // The page gets the stored secret masked: its first and last four
    // characters.
    const { clientSecret } = settings;
    await expect(
      this.activePanel.getByText(
        `${clientSecret.slice(0, 4)}...${clientSecret.slice(-4)}`,
        { exact: true }
      )
    ).toBeVisible();
  }
}
