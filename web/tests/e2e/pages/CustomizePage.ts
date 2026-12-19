import { type Locator, type Page, expect } from "@playwright/test";
import { AdminIntegrationsPage } from "@tests/e2e/pages/AdminIntegrationsPage";

export type CustomizeTab = "Plugins" | "Skills" | "Integrations" | "Agents";

/** The sections of a tab, in order, by their `?section=` value. */
const SECTIONS = {
  yours: /^Your (skills|integrations|plugins|agents)$/,
  organization: /^From your organization$/,
  marketplaces: /^From your marketplaces$/,
  onyx: /^From Onyx$/,
} as const;

/** The member Customize page: /app/customize/plugins, /skills,
 * /integrations and /agents. */
export class CustomizePage {
  readonly page: Page;
  readonly searchInput: Locator;

  constructor(page: Page) {
    this.page = page;
    // Each tab names its search: "Search skills", "Search plugins", ….
    this.searchInput = page.getByRole("searchbox", {
      name: /^Search (skills|plugins|integrations|agents)$/,
    });
  }

  /** The tab's page title. The labelled title block also holds the
   * description, so match the heading. */
  title(tab: CustomizeTab): Locator {
    return this.page.getByRole("heading", { level: 1, name: tab, exact: true });
  }

  async goto(tab: CustomizeTab = "Plugins"): Promise<void> {
    await this.page.goto(`/app/customize/${tab.toLowerCase()}`);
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

  /** The card is in a section of the current tab, such as "Your skills" or
   * "From Onyx": the section's own page (Show all), searched for the name,
   * lists it. A section's preview on the tab shows only its first rows, and
   * a search on the tab lists every section's matches together. Ends on the
   * section's page. */
  async expectInSection(name: string, sectionTitle: string): Promise<void> {
    const tab = /\/app\/customize\/(skills|plugins|integrations|agents)\b/.exec(
      new URL(this.page.url()).pathname
    )?.[1];
    expect(tab, "a Customize tab or item is open").toBeDefined();
    const section = Object.entries(SECTIONS).find(([, title]) =>
      title.test(sectionTitle)
    )?.[0];
    expect(section, `"${sectionTitle}" is a section`).toBeDefined();
    await this.page.goto(`/app/customize/${tab}?section=${section}`);
    await expect(
      this.page.getByRole("heading", {
        level: 1,
        name: sectionTitle,
        exact: true,
      })
    ).toBeVisible();
    await this.search(name);
    await expect(this.card(name)).toBeVisible();
  }

  /** The trash on the page of the user's own skill deletes it, after a
   * confirmation, and returns to the skills. */
  async deleteOwnSkill(name: string): Promise<void> {
    await this.cardLink(name).click();
    await expect(this.page).toHaveURL(
      /\/app\/customize\/skills\/[0-9a-f-]{36}/
    );
    await this.page
      .getByRole("button", { name: "Delete skill", exact: true })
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

  /** The link of a catalog card's name, which opens the item's page. */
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

  /** The "+" of a card: Connect of an integration, which turns it on and
   * signs in when the integration needs the user's account. */
  connectButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `Connect ${name}`,
      exact: true,
    });
  }

  /** The "+" of a skill or plugin card. */
  enableButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `Enable ${name}`,
      exact: true,
    });
  }

  /** The "…" of a card, with Disable, Disconnect, Delete and the links. */
  moreButton(name: string): Locator {
    return this.page.getByRole("button", {
      name: `More actions for ${name}`,
      exact: true,
    });
  }

  private menuItem(name: "Disable" | "Disconnect"): Locator {
    return this.page.getByRole("menuitem", { name, exact: true });
  }

  /** Clicks the "+" of a card. In the From sections it shows only while the
   * pointer is on the card. */
  private async clickPlus(name: string, plus: Locator): Promise<void> {
    await this.card(name).hover();
    await plus.click();
  }

  /** The "…" of an integration card has Disconnect: enabled, or disabled
   * with the reason (Required). */
  private async expectDisconnectInMenu(
    name: string,
    enabled: boolean
  ): Promise<void> {
    await this.moreButton(name).click();
    const item = this.menuItem("Disconnect");
    if (enabled) await expect(item).toBeEnabled();
    else await expect(item).toBeDisabled();
    await this.page.keyboard.press("Escape");
    await expect(item).toHaveCount(0);
  }

  /** Waits for a member's state of an integration on the tab. Connected
   * has no Connect and has Disconnect in the card's "…" menu. Not connected
   * has the Connect "+". Required has the state in its card's line, and a
   * disabled Disconnect that says why. An integration the user cannot see
   * is absent. */
  async expectIntegrationState(
    name: string,
    state: "connected" | "required" | "not_connected" | "absent"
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
      await row.hover();
      await expect(this.connectButton(name)).toBeVisible();
      return;
    }
    if (state === "connected") {
      await expect(row).toBeVisible();
      await expect(this.connectButton(name)).toHaveCount(0);
      await this.expectDisconnectInMenu(name, true);
      return;
    }
    // The card's line joins its source and states with " · ".
    await expect(row.getByText(/(^|· )Required( ·|$)/)).toBeVisible();
    await this.expectDisconnectInMenu(name, false);
  }

  /** Connects an integration that needs no sign-in from its card's "+". */
  async connectIntegration(name: string): Promise<void> {
    const response = this.page.waitForResponse(
      (candidate) =>
        /\/api\/integrations\/\d+\/enabled$/.test(
          new URL(candidate.url()).pathname
        ) && candidate.request().method() === "PUT"
    );
    await this.clickPlus(name, this.connectButton(name));
    expect((await response).ok()).toBeTruthy();
    await this.expectIntegrationState(name, "connected");
  }

  /** Clicks Connect on a card whose sign-in runs in a new tab, and returns
   * that tab. */
  async startOAuthConnect(name: string): Promise<Page> {
    const tab = this.page.context().waitForEvent("page");
    await this.clickPlus(name, this.connectButton(name));
    return tab;
  }

  /** Disconnects an integration from the "…" menu of its card. When plugins
   * use it, a dialog asks to confirm first. */
  async disconnectIntegration(name: string): Promise<void> {
    await this.moreButton(name).click();
    await this.menuItem("Disconnect").click();
    const confirm = this.page
      .getByRole("dialog")
      .getByRole("button", { name: "Disconnect", exact: true });
    await expect(confirm.or(this.connectButton(name)).first()).toBeVisible();
    if ((await confirm.count()) > 0) await confirm.click();
    await this.expectIntegrationState(name, "not_connected");
  }

  /** Enables a skill or plugin from the "+" of its card. */
  async enable(name: string): Promise<void> {
    await this.clickPlus(name, this.enableButton(name));
  }

  /** Disables a skill or plugin from the "…" menu of its card. */
  async disable(name: string): Promise<void> {
    await this.moreButton(name).click();
    await this.menuItem("Disable").click();
    await expect(this.enableButton(name)).toHaveCount(1);
  }

  async openMenuItem(name: string, item: string): Promise<void> {
    await this.moreButton(name).click();
    await this.page.getByRole("menuitem", { name: item }).click();
  }

  /** Opens an agent's page from its card. */
  async openAgent(name: string): Promise<number> {
    await this.cardLink(name).click();
    await expect(this.page).toHaveURL(/\/app\/customize\/agents\/\d+$/);
    await expect(this.page.getByRole("heading", { name })).toBeVisible();
    return Number(new URL(this.page.url()).pathname.split("/").pop());
  }

  /** The "+" of an agent's row pins it; then the row has its "…". */
  async pin(name: string): Promise<void> {
    // The saved pins, then the user that carries them, render the row again
    // and would close a menu opened before them.
    const saved = this.page.waitForResponse(
      (response) =>
        response.url().endsWith("/api/user/pinned-assistants") &&
        response.request().method() === "PATCH"
    );
    const reloaded = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/me" &&
        response.request().method() === "GET"
    );
    await this.clickPlus(
      name,
      this.page.getByRole("button", { name: `Pin ${name}`, exact: true })
    );
    expect((await saved).ok()).toBe(true);
    await reloaded;
    await expect(this.moreButton(name)).toBeVisible();
  }

  /** The gear of an agent's page opens its editor. */
  async editAgent(): Promise<void> {
    await this.page
      .getByRole("link", { name: "Edit Agent", exact: true })
      .click();
  }

  async chatWithAgent(): Promise<void> {
    await this.page.getByRole("button", { name: "Chat", exact: true }).click();
  }

  /** A fact's copy button shows while the pointer is on the fact's value. */
  async copyAgentFact(
    action: "Copy link" | "Copy agent ID",
    agentId: number
  ): Promise<void> {
    const value =
      action === "Copy link" ? `/app?agentId=${agentId}` : String(agentId);
    await this.page.getByText(value, { exact: true }).hover();
    await this.page.getByRole("button", { name: action, exact: true }).click();
  }

  async expectAgentApiExample(agentId: number): Promise<void> {
    await this.page.getByRole("tab", { name: "Use with the API" }).click();
    const api = this.page.getByRole("region", { name: "Use with the API" });
    await expect(api.locator("code")).toContainText(`"persona_id":${agentId}`);
    await expect(api.getByRole("link", { name: "API docs" })).toHaveAttribute(
      "href",
      /\/developers\/guides\/chat_new_guide$/
    );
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
   * ("For me" only) on the member route and returns the new integration id.
   * The page then shows the integration on its Overview tab. */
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
    await addPage.openAdvanced();
    await expect(
      form.getByRole("combobox", { name: "Owner", exact: true })
    ).toHaveCount(0);
    const response = this.page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === "/api/integrations" &&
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
