import { expect, type Locator, type Page } from "@playwright/test";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";

/** Items in an agent row's "…" menu, keyed by the affordance that renders them. */
export type AgentRowAction = "View details" | "Edit Agent" | "Share" | "Delete";

/** Admin → Agents (/admin/agents): the agents table, its bulk actions and
 * each row's "…" menu. */
export class AdminAgentsPage {
  readonly page: Page;
  readonly container: Locator;
  /** The header's Add link, which opens the admin agent editor. */
  readonly addAgentLink: Locator;
  readonly searchInput: Locator;

  constructor(page: Page) {
    this.page = page;
    this.container = page.getByTestId("AdminAgentsPage/container");
    this.addAgentLink = page.getByRole("link", { name: "Add", exact: true });
    this.searchInput = page.getByRole("searchbox", {
      name: "Search agents...",
    });
  }

  async goto(): Promise<void> {
    await this.page.goto("/admin/agents");
    await expect(this.searchInput).toBeVisible();
  }

  /** The table pages its rows, so find an agent by name first. */
  async search(name: string): Promise<void> {
    await this.searchInput.fill(name);
  }

  /** A row that drags (the user can reorder) is a button; others are rows. */
  row(name: string): Locator {
    const label = { name: `Open ${name}`, exact: true };
    return this.page
      .getByRole("row", label)
      .or(this.page.getByRole("button", label));
  }

  /** Opens an agent's admin page from its row. */
  async openAgent(name: string, agentId: number): Promise<void> {
    await this.search(name);
    await this.row(name).click();
    await expect(this.page).toHaveURL(new RegExp(`/admin/agents/${agentId}$`));
    await expect(
      this.page.getByRole("heading", { level: 1, name })
    ).toBeVisible();
  }

  /** The gear of an agent's admin page: opens the editor of the tab on show. */
  get editAgentButton(): Locator {
    return new CustomizePage(this.page).editAgentButton;
  }

  /** An agent page's description, in its Overview. */
  async expectDescription(text: string): Promise<void> {
    await expect(
      this.page.getByRole("region", { name: "Description" }).getByText(text)
    ).toBeVisible();
  }

  rowMenuTrigger(name: string): Locator {
    return this.page.getByRole("button", {
      name: `More actions for ${name}`,
      exact: true,
    });
  }

  async select(name: string): Promise<void> {
    await this.page.getByRole("checkbox", { name: `Select ${name}` }).check();
  }

  async expectSelectedCount(count: number): Promise<void> {
    await expect(this.page.getByText(`${count} selected`)).toBeVisible();
  }

  /** Sets Availability on the selected agents from the bulk menu. */
  async setBulkAvailabilityFromMenu(
    availability: "Required" | "On by default" | "Available"
  ): Promise<void> {
    await this.page
      .getByRole("button", { name: "More actions", exact: true })
      .click();
    await this.page.getByRole("menuitem", { name: /^Availability/ }).click();
    const saved = this.page.waitForResponse(
      (response) =>
        response.url().endsWith("/api/admin/agents/bulk") &&
        response.request().method() === "POST"
    );
    await this.page
      .getByRole("menuitem", { name: new RegExp(`^${availability}`) })
      .click();
    expect((await saved).ok()).toBe(true);
  }

  async openRowMenu(name: string): Promise<Locator> {
    const trigger = this.rowMenuTrigger(name);
    await expect(trigger).toBeVisible();
    await trigger.click();
    return this.page.getByRole("menu", { name: `More actions for ${name}` });
  }

  async expectActions(
    name: string,
    expected: { visible: AgentRowAction[]; hidden: AgentRowAction[] }
  ): Promise<void> {
    // a closing menu stays mounted for its exit animation; settle first
    await expect(this.page.getByRole("menu")).toHaveCount(0);
    const menu = await this.openRowMenu(name);
    for (const action of expected.visible) {
      await expect(
        menu.getByRole("menuitem", { name: action, exact: true })
      ).toBeVisible();
    }
    for (const action of expected.hidden) {
      await expect(
        menu.getByRole("menuitem", { name: action, exact: true })
      ).toHaveCount(0);
    }
    // Close so the next row's menu isn't shadowed.
    await this.page.keyboard.press("Escape");
    await expect(this.page.getByRole("menu")).toHaveCount(0);
  }
}
