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
  readonly saveActionsButton: Locator;
  readonly refreshActionsButton: Locator;

  constructor(page: Page) {
    this.page = page;
    this.activePanel = page.locator('[role="tabpanel"][data-state="active"]');
    this.saveActionsButton = page.getByRole("button", {
      name: "Save",
      exact: true,
    });
    this.refreshActionsButton = page.getByRole("button", {
      name: "Refresh",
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

  async setActionPolicy(action: string, policy: PolicyLabel): Promise<void> {
    await this.policyButton(action, policy).click();
    await expect(this.policyButton(action, policy)).toHaveAttribute(
      "aria-pressed",
      "true"
    );
  }

  async setDefaultPolicy(policy: PolicyLabel): Promise<void> {
    await this.setActionPolicy("Default for New Actions", policy);
  }

  async saveActions(): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/admin\/integrations\/\d+\/actions$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await this.saveActionsButton.click();
    expect((await response).ok()).toBeTruthy();
    await expect(this.saveActionsButton).toBeDisabled();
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

  /** Fills the credential fields of the organization connection by label and
   * connects. */
  async connectOrganization(fields: Record<string, string>): Promise<void> {
    await this.openTab("Configuration");
    for (const [label, value] of Object.entries(fields))
      await this.page.getByLabel(label, { exact: true }).fill(value);
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/admin\/integrations\/\d+\/organization-connection$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await this.page
      .getByRole("button", { name: "Connect", exact: true })
      .click();
    expect((await response).ok()).toBeTruthy();
    await expect(
      this.page.getByText("Connected", { exact: true })
    ).toBeVisible();
  }

  async expectSetByAdmin(action: string): Promise<void> {
    await expect(
      this.page
        .getByText(action, { exact: true })
        .locator("..")
        .getByText("Set by admin", { exact: true })
    ).toBeVisible();
  }

  field(label: string): Locator {
    return this.activePanel.getByLabel(label, { exact: true });
  }

  /** Saves the Configuration tab with the integration PATCH. */
  async saveConfiguration(): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /^\/api\/admin\/integrations\/\d+$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PATCH"
    );
    await this.activePanel
      .getByRole("button", { name: "Save", exact: true })
      .click();
    expect((await response).ok()).toBeTruthy();
  }

  /** Imports a JSON OpenAPI spec on the Configuration tab and saves it. */
  async replaceSchema(schema: string): Promise<void> {
    await this.openTab("Configuration");
    await this.activePanel.locator('input[type="file"]').setInputFiles({
      name: "openapi.json",
      mimeType: "application/json",
      buffer: Buffer.from(schema),
    });
    await expect(
      this.page.getByText(/^Imported \d+ endpoints?\.$/)
    ).toBeVisible();
    await this.saveConfiguration();
  }

  /** Replaces the endpoint rows on the Configuration tab and saves them. */
  async replaceEndpoints(endpoints: string[]): Promise<void> {
    await this.openTab("Configuration");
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
    await this.saveConfiguration();
  }

  /** Replaces the base URL of a REST app on the Configuration tab and saves
   * it. */
  async replaceBaseUrl(baseUrl: string): Promise<void> {
    await this.openTab("Configuration");
    await this.field("Base URL").fill(baseUrl);
    await this.saveConfiguration();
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
      "Each user signs in",
      "OAuth",
      this.activePanel
    );
    await this.field("Authorization URL").fill(settings.authorizationUrl);
    await this.field("Token URL").fill(settings.tokenUrl);
    await this.field("Client ID").fill(settings.clientId);
    await this.field("Client Secret").fill(settings.clientSecret);
    await this.field("Scopes").fill(settings.scopes);
    await this.saveConfiguration();
  }

  async expectOAuthPersisted(
    settings: Pick<OAuthSettings, "authorizationUrl" | "tokenUrl" | "scopes">
  ): Promise<void> {
    await this.page.reload();
    await this.openTab("Configuration");
    await expect(this.field("Authorization URL")).toHaveValue(
      settings.authorizationUrl
    );
    await expect(this.field("Token URL")).toHaveValue(settings.tokenUrl);
    await expect(this.field("Scopes")).toHaveValue(
      settings.scopes
        .split(/[\s,]+/)
        .filter(Boolean)
        .join(" ")
    );
    await expect(
      this.activePanel.getByPlaceholder(
        "Saved. Enter a new secret to replace it."
      )
    ).toBeVisible();
  }
}
