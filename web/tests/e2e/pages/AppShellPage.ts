/**
 * Page Object Model for the app shell: the window rail and the sidebar beside
 * it, on `/app` and `/admin` pages.
 */

import { expect, type Locator, type Page } from "@playwright/test";

export type RailWindow =
  | "chat"
  | "agents"
  | "library"
  | "scheduled"
  | "customize";

export class AppShellPage {
  readonly page: Page;

  private readonly newSession: Locator;
  private readonly exploreScheduledTasks: Locator;
  private readonly integrationsLink: Locator;
  private readonly exploreAgentsLink: Locator;
  private readonly adminSearch: Locator;
  private readonly openSidebarButton: Locator;
  private readonly closeSidebarButton: Locator;
  private readonly sidebarColumn: Locator;

  constructor(page: Page) {
    this.page = page;
    this.newSession = page.getByTestId("AppSidebar/new-session");
    this.exploreScheduledTasks = page.getByRole("link", {
      name: "Explore Automations",
      exact: true,
    });
    this.integrationsLink = page.getByRole("link", {
      name: "Integrations",
      exact: true,
    });
    this.exploreAgentsLink = page.getByRole("link", {
      name: "Explore Agents",
      exact: true,
    });
    this.adminSearch = page.getByPlaceholder("Search...");
    this.openSidebarButton = page.getByRole("button", { name: "Open Sidebar" });
    this.closeSidebarButton = page.getByRole("button", {
      name: "Close Sidebar",
    });
    // Holds the fold state; under a rail the panel itself never folds.
    this.sidebarColumn = page.locator(".opal-sidebar-root__column");
  }

  async goto(path: string): Promise<void> {
    await this.page.goto(path);
  }

  private railTab(window: RailWindow | "admin"): Locator {
    return this.page.getByTestId(`AppRail/${window}`);
  }

  /** Clicks the tab and waits until its window is the one shown, so the
   * next click sees the rail of that window. */
  async clickRailTab(window: RailWindow | "admin"): Promise<void> {
    await this.railTab(window).click();
    await this.expectRailTabCurrent(window);
  }

  /** Clicks the logo in the sidebar header. It goes to the shown window's
   * home, named "Home"; in the admin panel it goes to Chats. */
  async clickLogo(name: "Home" | "Chats" = "Home"): Promise<void> {
    await this.page
      .locator(".opal-sidebar-header")
      .getByRole("link", { name, exact: true })
      .click();
  }

  /** Waits until the window's rail tab is the current one. */
  async expectRailTabCurrent(window: RailWindow | "admin"): Promise<void> {
    await expect(
      this.railTab(window).locator('[aria-current="true"]')
    ).toBeVisible();
  }

  async hoverRailTab(window: RailWindow): Promise<void> {
    await this.railTab(window).hover();
  }

  /** Moves the pointer onto the page, away from the rail and the sidebar. */
  async hoverPage(searchboxName: string): Promise<void> {
    await this.page.getByRole("searchbox", { name: searchboxName }).hover();
  }

  async hoverExploreAgents(): Promise<void> {
    await this.exploreAgentsLink.hover();
  }

  async foldSidebar(): Promise<void> {
    await this.closeSidebarButton.click();
  }

  async unfoldSidebar(): Promise<void> {
    await this.openSidebarButton.click();
  }

  async expectUrl(pattern: RegExp): Promise<void> {
    await expect(this.page).toHaveURL(pattern);
  }

  /** Waits until the window's tab returns to a page that matches `pattern`.
   * A chat becomes a place once it loads. */
  async expectWindowPlace(
    windowName: RailWindow,
    pattern: RegExp
  ): Promise<void> {
    await expect
      .poll(() =>
        this.page.evaluate(
          (key) => window.sessionStorage.getItem(key),
          `onyx:sidebarWindowPlace:${windowName}`
        )
      )
      .toMatch(pattern);
  }

  /** A link in the sidebar beside the rail, by its exact name. */
  sidebarLink(name: string): Locator {
    return this.sidebarColumn.getByRole("link", { name, exact: true });
  }

  async expectRailTabVisible(window: RailWindow): Promise<void> {
    await expect(this.railTab(window)).toBeVisible();
  }

  async expectSidebarFolded(folded = true): Promise<void> {
    await expect(this.sidebarColumn).toHaveAttribute(
      "data-folded",
      String(folded)
    );
  }

  async expectSidebarOpen(): Promise<void> {
    await expect(this.closeSidebarButton).toBeVisible();
  }

  async expectChatSidebar(visible = true): Promise<void> {
    if (visible) await expect(this.newSession).toBeVisible();
    else await expect(this.newSession).toBeHidden();
  }

  async expectCustomizeSidebar(visible = true): Promise<void> {
    if (visible) await expect(this.integrationsLink).toBeVisible();
    else await expect(this.integrationsLink).toBeHidden();
  }

  async expectAgentsSidebar(visible = true): Promise<void> {
    if (visible) await expect(this.exploreAgentsLink).toBeVisible();
    else await expect(this.exploreAgentsLink).toBeHidden();
  }

  async expectScheduledSidebar(): Promise<void> {
    await expect(this.exploreScheduledTasks).toBeVisible();
  }

  async expectAdminSidebar(): Promise<void> {
    await expect(this.adminSearch).toBeVisible();
  }
}
