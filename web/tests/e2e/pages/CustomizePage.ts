import { type Locator, type Page, expect } from "@playwright/test";
import { AdminIntegrationsPage } from "@tests/e2e/pages/AdminIntegrationsPage";

export type CustomizeTab = "Plugins" | "Skills" | "Integrations";

/** The filter row of a tab: Discover, or only what the user created. */
export type CatalogFilter = "discover" | "mine";

/** The member Customize page: /app/customize/plugins, /skills and
 * /integrations. */
export class CustomizePage {
  readonly page: Page;
  readonly searchInput: Locator;

  constructor(page: Page) {
    this.page = page;
    // Each tab names its search: "Search skills", "Search plugins", ….
    this.searchInput = page.getByRole("searchbox", {
      name: /^Search (skills|plugins|integrations)$/,
    });
  }

  /** The tab's page title. The labelled title block also holds the
   * description, so match the heading. */
  title(tab: CustomizeTab): Locator {
    return this.page.getByRole("heading", { level: 1, name: tab, exact: true });
  }

  /** Opens a tab on a filter. Discover leaves out what the user created;
   * "mine" (Created by you) shows only that. */
  async goto(
    tab: CustomizeTab = "Plugins",
    filter: CatalogFilter = "discover"
  ): Promise<void> {
    await this.page.goto(
      `/app/customize/${tab.toLowerCase()}${filter === "mine" ? "?filter=mine" : ""}`
    );
    await expect(this.title(tab)).toBeVisible();
  }

  /** Opens a tab and waits for its list, so a next click does not race the
   * route that is still loading. */
  async openTab(tab: CustomizeTab): Promise<void> {
    await this.page.getByRole("link", { name: tab, exact: true }).click();
    await expect(this.page).toHaveURL(
      new RegExp(`/app/customize/${tab.toLowerCase()}$`)
    );
    // The URL changes before the page renders; the title shows the new tab.
    await expect(this.title(tab)).toBeVisible();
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

  /** The user's own item is under Created by you, and not on Discover.
   * Ends on Created by you. */
  async expectCreatedByYou(tab: CustomizeTab, name: string): Promise<void> {
    await this.goto(tab);
    await this.search(name);
    // The loaded list has no match; the loader would pass the count check.
    await expect(
      this.page.getByRole("button", { name: "Clear search", exact: true })
    ).toBeVisible();
    await expect(this.skillRow(name)).toHaveCount(0);
    await this.goto(tab, "mine");
    await this.search(name);
    await expect(this.skillRow(name)).toBeVisible();
  }

  /** Uninstall on the page of the user's own skill deletes it, after a
   * confirmation, and returns to the skills. */
  async deleteOwnSkillWithUninstall(name: string): Promise<void> {
    await this.cardLink(name).click();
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

  /** The link of a catalog card's name, which opens the item's page. The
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
   * its own, so find it by its name, a link when the item has a page. */
  private card(name: string): Locator {
    return this.cards().filter({
      has: this.page.getByText(name, { exact: true }),
    });
  }

  skillRow(name: string): Locator {
    return this.card(name);
  }

  /** An integration's card in the catalog. */
  integrationRow(name: string): Locator {
    return this.card(name);
  }

  /** Connect on a catalog card: it turns the integration on and signs in
   * when the integration needs the user's account. */
  connectButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `Connect ${name}`,
      exact: true,
    });
  }

  /** The "…" of an installed skill or plugin card, with Uninstall. */
  moreButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `More for ${name}`,
      exact: true,
    });
  }

  /** The "…" of an integration card, with Disconnect and Delete. */
  integrationMenuButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `More actions for ${name}`,
      exact: true,
    });
  }

  private disconnectMenuItem(): Locator {
    return this.page.getByRole("menuitem", { name: "Disconnect", exact: true });
  }

  /** Whether the "…" menu of an integration card has Disconnect. A card
   * with no Disconnect and no Delete has no menu. */
  private async expectDisconnectInMenu(
    name: string,
    present: boolean
  ): Promise<void> {
    const menu = this.integrationMenuButton(name);
    if (!present && (await menu.count()) === 0) return;
    await menu.click();
    await expect(this.disconnectMenuItem()).toHaveCount(present ? 1 : 0);
    await this.page.keyboard.press("Escape");
    await expect(this.disconnectMenuItem()).toHaveCount(0);
  }

  /** The plus of a catalog entry card: a link to the personal setup page,
   * as is the whole card. */
  setUpLink(name: string): Locator {
    return this.integrationRow(name).getByRole("link", {
      name: `Set up ${name}`,
      exact: true,
    });
  }

  /** Opens the personal setup of a catalog entry and waits for its one
   * sign-in button. */
  async openPersonalSetup(name: string, catalogKey: string): Promise<void> {
    await this.setUpLink(name).click();
    await expect(this.page).toHaveURL(
      new RegExp(`/app/customize/integrations/new\\?catalog=${catalogKey}$`)
    );
    await expect(
      this.page.getByRole("button", {
        name: `Sign in with ${name}`,
        exact: true,
      })
    ).toBeVisible();
  }

  /** Waits for a member's state of an integration on the catalog, with the
   * same words as every surface: Connected has the badge and Disconnect in
   * the card's "…" menu; Required has the badge and its state and no
   * Disconnect; Not connected has Connect; Not available has its reason
   * and no action; a catalog entry that the user can set up as their own
   * has the Set up plus; an integration the user cannot see is absent.
   * `reason` is the card's line of a Not available card. */
  async expectIntegrationState(
    name: string,
    state:
      | "connected"
      | "required"
      | "not_connected"
      | "not_available"
      | "set_up"
      | "absent",
    reason?: string
  ): Promise<void> {
    const row = this.integrationRow(name);
    if (state === "absent") {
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
      await expect(row).toHaveCount(0);
      return;
    }
    if (state === "not_connected") {
      await expect(this.connectButton(name)).toBeVisible();
      return;
    }
    await expect(this.connectButton(name)).toHaveCount(0);
    if (state === "set_up") {
      // A user who can set it up sees only Set up, not the member state.
      await expect(this.setUpLink(name)).toBeVisible();
      await expect(row.getByText("Not available", { exact: true })).toHaveCount(
        0
      );
      return;
    }
    if (state === "not_available") {
      await expect(
        row.getByText("Not available", { exact: true })
      ).toBeVisible();
      await expect(
        row.getByRole("button", { name: `Set up ${name}`, exact: true })
      ).toHaveCount(0);
      if (reason !== undefined)
        await expect(row.getByText(reason, { exact: true })).toBeVisible();
      return;
    }
    if (state === "connected") {
      await expect(row.getByText("Connected", { exact: true })).toBeVisible();
      await this.expectDisconnectInMenu(name, true);
      return;
    }
    await expect(row.getByText("Required", { exact: true })).toBeVisible();
    await this.expectDisconnectInMenu(name, false);
  }

  /** The card is in a section of the catalog, such as "From Onyx". */
  async expectInSection(name: string, section: string): Promise<void> {
    await expect(
      this.page
        .getByRole("region", { name: section, exact: true })
        .locator(".opal-select-card")
        .filter({ has: this.page.getByText(name, { exact: true }) })
    ).toBeVisible();
  }

  /** Connects an integration that needs no sign-in from its catalog card. */
  async connectIntegration(name: string): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/integrations\/\d+\/enabled$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await this.connectButton(name).click();
    expect((await response).ok()).toBeTruthy();
    await this.expectIntegrationState(name, "connected");
  }

  /** Clicks Connect on a card whose sign-in runs in a new tab, and returns
   * that tab. */
  async startOAuthConnect(name: string): Promise<Page> {
    const tab = this.page.context().waitForEvent("page");
    await this.connectButton(name).click();
    return tab;
  }

  /** Disconnects an integration from the "…" menu of its card. */
  async disconnectIntegration(name: string): Promise<void> {
    await this.integrationMenuButton(name).click();
    await this.disconnectMenuItem().click();
    await this.expectIntegrationState(name, "not_connected");
  }

  /** Install from a plugin's catalog card. */
  async installPlugin(name: string): Promise<void> {
    await this.page
      .getByRole("button", { name: `Install ${name}`, exact: true })
      .click();
  }

  /** Uninstall from the "…" menu of a plugin's catalog card. */
  async uninstallPlugin(name: string): Promise<void> {
    await this.moreButton(name).click();
    await this.page
      .getByRole("menuitem", { name: "Uninstall", exact: true })
      .click();
    await expect(
      this.page.getByRole("button", { name: `Install ${name}`, exact: true })
    ).toBeVisible();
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
    await this.page.getByRole("menuitem", { name: /^MCP server/ }).click();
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
    await addPage.openMoreOptions();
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
    await this.cardLink(name).click();
    await expect(this.page).toHaveURL(/\/app\/customize\/integrations\/\d+/);
  }
}
