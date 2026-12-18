/**
 * Page Object Model for the app shell: the window rail and the sidebar beside
 * it, on `/app` and `/admin` pages.
 */

import { expect, type Locator, type Page } from "@playwright/test";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";

export type RailWindow = "chat" | "scheduled" | "customize";

export class AppShellPage {
  readonly page: Page;

  private readonly newSession: Locator;
  private readonly exploreScheduledTasks: Locator;
  private readonly integrationsLink: Locator;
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
    await expect(
      this.railTab(window).locator('[aria-current="true"]')
    ).toBeVisible();
  }

  /** Clicks the logo in the sidebar header. It goes to the shown window's
   * home, named "Home"; in the admin panel it goes to Chats. */
  async clickLogo(name: "Home" | "Chats" = "Home"): Promise<void> {
    await this.page
      .locator(".opal-sidebar-header")
      .getByRole("link", { name, exact: true })
      .click();
  }

  async hoverRailTab(window: RailWindow): Promise<void> {
    await this.railTab(window).hover();
  }

  /** Moves the pointer onto the page, away from the rail and the sidebar. */
  async hoverPage(searchboxName: string): Promise<void> {
    await this.page.getByRole("searchbox", { name: searchboxName }).hover();
  }

  async openAgents(): Promise<void> {
    await this.clickRailTab("customize");
    await new CustomizePage(this.page).openTab("Agents");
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

  async expectScheduledSidebar(visible = true): Promise<void> {
    if (visible) await expect(this.exploreScheduledTasks).toBeVisible();
    else await expect(this.exploreScheduledTasks).toBeHidden();
  }

  async expectNoAgentsRailTab(): Promise<void> {
    await expect(this.railTab("customize")).toBeVisible();
    await expect(this.page.getByTestId("AppRail/agents")).toHaveCount(0);
  }

  private get pinnedAgentRows(): Locator {
    return this.page
      .getByTestId("AppSidebar/pinned-agents")
      .getByTestId("PinnedAgentRow");
  }

  private pinnedAgentRow(name: string): Locator {
    return this.pinnedAgentRows.filter({ hasText: name });
  }

  /** The Chat sidebar's "Pinned Agents" section shows exactly these agents,
   * in this order. */
  async expectPinnedAgents(names: string[]): Promise<void> {
    await expect(
      this.page
        .getByTestId("AppSidebar/pinned-agents")
        .getByText("Pinned Agents", { exact: true })
    ).toBeVisible();
    await expect(this.pinnedAgentRows).toHaveCount(names.length);
    await expect(this.pinnedAgentRows).toContainText(names);
  }

  /** Drags a pinned agent's row above another's and waits for the new order
   * to save. */
  async dragPinnedAgentAbove(source: string, target: string): Promise<void> {
    const sourceBox = await this.pinnedAgentRow(source).boundingBox();
    const targetBox = await this.pinnedAgentRow(target).boundingBox();
    if (!sourceBox || !targetBox) {
      throw new Error("The pinned agent rows have no bounding box.");
    }
    const x = sourceBox.x + sourceBox.width / 2;
    const saved = this.page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/user/pinned-assistants" &&
        response.request().method() === "PATCH"
    );
    await this.page.mouse.move(x, sourceBox.y + sourceBox.height / 2);
    await this.page.mouse.down();
    // The sidebar's pointer sensor starts a drag after 8px of movement.
    await this.page.mouse.move(x, sourceBox.y + sourceBox.height / 2 - 10, {
      steps: 5,
    });
    await this.page.mouse.move(x, targetBox.y + targetBox.height * 0.1, {
      steps: 20,
    });
    await this.page.mouse.up();
    expect((await saved).ok()).toBe(true);
  }

  async expectAdminSidebar(): Promise<void> {
    await expect(this.adminSearch).toBeVisible();
  }
}
