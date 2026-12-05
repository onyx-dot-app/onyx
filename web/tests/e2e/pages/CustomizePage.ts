import { type Locator, type Page, expect } from "@playwright/test";
import { AdminIntegrationsPage } from "@tests/e2e/pages/AdminIntegrationsPage";

export type CustomizeTab = "Plugins" | "Skills" | "Integrations";

/** The member Customize page: /app/customize/plugins, /skills and
 * /integrations. */
export class CustomizePage {
  readonly page: Page;
  readonly searchInput: Locator;

  constructor(page: Page) {
    this.page = page;
    this.searchInput = page.getByLabel("Search", { exact: true });
  }

  async goto(tab: CustomizeTab = "Plugins"): Promise<void> {
    await this.page.goto(`/app/customize/${tab.toLowerCase()}`);
    await expect(this.page.getByLabel("admin-page-title")).toHaveText(tab);
  }

  /** Opens a tab and waits for its list, so a next click does not race the
   * route that is still loading. */
  async openTab(tab: CustomizeTab): Promise<void> {
    await this.page.getByRole("link", { name: tab, exact: true }).click();
    await expect(this.page).toHaveURL(
      new RegExp(`/app/customize/${tab.toLowerCase()}$`)
    );
    // The URL changes before the page renders; the title shows the new tab.
    await expect(this.page.getByLabel("admin-page-title")).toHaveText(tab);
    await expect(this.searchInput).toBeVisible();
  }

  /** Opens Customize from the app sidebar; it lands on the Skills tab. */
  async openFromSidebar(): Promise<void> {
    await this.page.goto("/app");
    await this.page
      .getByRole("link", { name: "Customize", exact: true })
      .click();
    await expect(this.page).toHaveURL(/\/app\/customize\/skills$/);
  }

  /** The installed items of a tab, by group; the sidebar's View all. */
  async openInstalled(tab: CustomizeTab): Promise<void> {
    await this.page.goto(`/app/customize/${tab.toLowerCase()}/installed`);
    await expect(this.page.getByLabel("admin-page-title")).toHaveText(tab);
  }

  async expectSkillInGroup(name: string, group: string): Promise<void> {
    await expect(
      this.page
        .getByRole("region", { name: group })
        .getByText(name, { exact: true })
    ).toBeVisible();
  }

  /** Uninstall on the page of the user's own skill deletes it, after a
   * confirmation, and returns to the skills. */
  async deleteOwnSkillWithUninstall(name: string): Promise<void> {
    await this.skillRow(name).click();
    await expect(this.page).toHaveURL(
      /\/app\/customize\/skills\/[0-9a-f-]{36}/
    );
    await this.page
      .getByRole("button", { name: "Uninstall", exact: true })
      .click();
    const dialog = this.page.getByRole("dialog", { name: "Delete skill" });
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/plugins\/[0-9a-f-]{36}$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "DELETE"
    );
    await dialog.getByRole("button", { name: "Delete", exact: true }).click();
    expect((await response).ok()).toBeTruthy();
    await expect(this.page).not.toHaveURL(/[0-9a-f-]{36}/);
  }

  skillRow(name: string): Locator {
    return this.page.getByRole("button", { name: `Open ${name}`, exact: true });
  }

  /** An integration's card in the catalog or the Installed view. */
  integrationRow(name: string): Locator {
    return this.page.getByRole("button", { name: `Open ${name}`, exact: true });
  }

  /** The + of a catalog card: it installs, or opens the page to sign in. */
  integrationAddButton(name: string): Locator {
    return this.integrationRow(name).getByRole("button", {
      name: `Add ${name}`,
      exact: true,
    });
  }

  /** Waits for a member's state of an integration: installed ones are in
   * the Installed view; ones to install or sign in to are catalog cards with
   * a +; ones the user cannot use are not shown. Ends on the catalog with
   * the same search. */
  async expectIntegrationState(
    name: string,
    state: "on" | "turn_on" | "sign_in" | "no_access"
  ): Promise<void> {
    if (state === "on") {
      const query = await this.searchInput.inputValue();
      await this.openInstalled("Integrations");
      await this.search(query);
      await expect(this.integrationRow(name)).toBeVisible();
      await this.goto("Integrations");
      await this.search(query);
      await expect(this.integrationRow(name)).toHaveCount(0);
      return;
    }
    if (state === "no_access") {
      // The catalog loads after the search field shows; a failed load shows
      // no cards either, so it must not count as absent.
      await expect(
        this.page.getByText("Loading …", { exact: true })
      ).toHaveCount(0);
      await expect(
        this.page.getByText("Could not load your integrations.", {
          exact: true,
        })
      ).toHaveCount(0);
      await expect(this.integrationRow(name)).toHaveCount(0);
      return;
    }
    await expect(this.integrationAddButton(name)).toBeVisible();
  }

  /** Installs an integration that needs no sign-in from its catalog card. */
  async installIntegration(name: string): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/integrations\/\d+\/enabled$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await this.integrationAddButton(name).click();
    expect((await response).ok()).toBeTruthy();
    await expect(this.integrationRow(name)).toHaveCount(0);
  }

  async search(query: string): Promise<void> {
    await this.searchInput.fill(query);
  }

  async expectIntegrationVisible(name: string): Promise<void> {
    await expect(this.integrationRow(name)).toBeVisible();
  }

  async expectIntegrationAbsent(name: string): Promise<void> {
    await expect(this.integrationRow(name)).toHaveCount(0);
  }

  async openAddMenu(): Promise<void> {
    await this.page.getByRole("button", { name: "Add", exact: true }).click();
  }

  /** Adds a personal MCP server from the Add menu of the Integrations tab
   * ("For me" only) and returns the new integration id. The page then shows
   * the integration on its Overview tab. */
  async addMcpServer(details: {
    name: string;
    url: string;
    /** For a server that signs in with OAuth; without a client, Onyx registers one. */
    oauth?: { client: { clientId: string; clientSecret: string } | null };
  }): Promise<number> {
    await this.openAddMenu();
    await this.page
      .getByRole("menuitem", { name: "MCP server", exact: true })
      .click();
    const addPage = new AdminIntegrationsPage(this.page);
    const form = addPage.addForm;
    await expect(form).toBeVisible();
    await addPage.fillMcpServer(details);
    if (details.oauth) {
      await addPage.expectOAuthProbe();
      if (details.oauth.client) {
        await addPage.fillOAuthClient(
          details.oauth.client.clientId,
          details.oauth.client.clientSecret
        );
      }
    }
    await addPage.openAdvanced();
    await expect(
      form.getByRole("combobox", { name: "Owner", exact: true })
    ).toHaveCount(0);
    const response = this.page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === "/api/admin/integrations" &&
        candidate.request().method() === "POST"
    );
    await form.getByRole("button", { name: "Add", exact: true }).click();
    const created = await response;
    expect(created.ok(), await created.text()).toBeTruthy();
    const body: { id: number } = await created.json();
    await expect(this.page).toHaveURL(
      new RegExp(`/app/customize/integrations/${body.id}$`)
    );
    return body.id;
  }

  async openIntegration(name: string): Promise<void> {
    await this.integrationRow(name).click();
    await expect(this.page).toHaveURL(/\/app\/customize\/integrations\/\d+/);
  }
}
