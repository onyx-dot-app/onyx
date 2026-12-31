/** Page Object Model for creating an agent on its short create page, and
 * editing it on its page: edit mode makes every tab editable, with one Save
 * and one Cancel in the header. */

import { type Page, type Locator, expect } from "@playwright/test";
import { CustomizePage } from "@tests/e2e/pages/CustomizePage";
import { AppShellPage } from "@tests/e2e/pages/AppShellPage";

export type ActionSettingLabel =
  | "Use the agent default"
  | "Use the integration setting"
  | "Allow"
  | "Ask"
  | "Blocked";

/** An agent's page under Customize → Agents, where Create lands. */
export const AGENT_PAGE_URL = /\/app\/customize\/agents\/\d+(?:\?|$)/;

/** The tabs of an agent's page that edit mode changes. */
export type AgentEditorTab =
  | "Overview"
  | "Instructions"
  | "Knowledge"
  | "Tools"
  | "Settings";

const TAB_QUERY: Record<AgentEditorTab, string> = {
  Overview: "overview",
  Instructions: "instructions",
  Knowledge: "knowledge",
  Tools: "tools",
  Settings: "settings",
};

export class AgentEditorPage {
  readonly page: Page;
  readonly nameInput: Locator;
  readonly instructionsInput: Locator;
  readonly descriptionInput: Locator;
  readonly createButton: Locator;
  readonly saveButton: Locator;
  readonly defaultModelTrigger: Locator;
  readonly defaultModelListbox: Locator;
  readonly allowDelegationSwitch: Locator;
  readonly remindersInput: Locator;
  readonly knowledgeToggle: Locator;
  readonly addFileButton: Locator;
  /** The main area of the app, under the sidebar. */
  readonly mainContainer: Locator;

  constructor(page: Page) {
    this.page = page;
    this.nameInput = page.locator('input[name="name"]');
    this.instructionsInput = page.locator('textarea[name="instructions"]');
    this.descriptionInput = page.locator('textarea[name="description"]');
    this.remindersInput = page.locator('textarea[name="reminders"]');
    this.knowledgeToggle = page.locator(
      'button[role="switch"][name="enable_knowledge"]'
    );
    this.addFileButton = page.getByRole("button", { name: /add file/i });
    this.mainContainer = page.locator("[data-main-container]");
    this.createButton = page.getByRole("button", { name: "Create" });
    this.saveButton = page.getByRole("button", { name: "Save", exact: true });
    // The Default Model picker is a select inside its labelled row; its
    // list is portalled, so the listbox is found from the page.
    this.defaultModelTrigger = page
      .locator("label")
      .filter({ hasText: "Default Model" })
      .first()
      .getByRole("combobox", { name: "Select model" });
    this.defaultModelListbox = page.getByRole("listbox", {
      name: "Select model",
    });
    this.allowDelegationSwitch = page.locator(
      'button[role="switch"][name="allow_delegation"]'
    );
  }

  /** A tab of the page. A tab's label can end in a count or an unsaved
   * changes dot. */
  tab(tab: AgentEditorTab): Locator {
    return this.page.getByRole("tab", { name: new RegExp(`^${tab}`) });
  }

  /** The agent's page shows `text`, such as the agent's name. */
  async expectPageShows(text: string): Promise<void> {
    await expect(this.mainContainer.getByText(text).first()).toBeVisible();
  }

  /** What a screenshot of the agent's page hides or masks: the model picker,
   * and the agent ID and chat link, which change from run to run. */
  readonly screenshotVolatile = {
    hide: ["[data-testid='model-selector']"],
    mask: ["[data-main-container] .font-main-ui-mono"],
  };

  /** The page is in edit mode on `tab`. */
  async expectEditing(tab: AgentEditorTab): Promise<void> {
    await expect(this.saveButton).toBeVisible();
    await expect(this.tab(tab)).toHaveAttribute("aria-selected", "true");
  }

  /** Opens an agent's page in edit mode on `tab`. */
  async editTab(
    agentId: number,
    tab: AgentEditorTab,
    panel: "customize" | "admin" = "customize"
  ): Promise<void> {
    const base =
      panel === "admin"
        ? `/admin/agents/${agentId}`
        : `/app/customize/agents/${agentId}`;
    await this.page.goto(`${base}?tab=${TAB_QUERY[tab]}&edit=1`);
    await this.expectEditing(tab);
  }

  /** Shows another tab; edit mode and its changes stay. */
  async showTab(tab: AgentEditorTab): Promise<void> {
    await this.tab(tab).click();
    await expect(this.tab(tab)).toHaveAttribute("aria-selected", "true");
  }

  /** The dialog that asks before unsaved changes go. */
  get unsavedDialog(): Locator {
    return this.page.getByRole("dialog");
  }

  /** Answers the unsaved-changes dialog with Cancel: the changes stay. */
  async keepEditing(): Promise<void> {
    await this.unsavedDialog.getByRole("button", { name: "Cancel" }).click();
    await expect(this.unsavedDialog).toBeHidden();
  }

  /** Answers the unsaved-changes dialog with Discard changes. */
  async discardChanges(): Promise<void> {
    await this.unsavedDialog
      .getByRole("button", { name: "Discard changes" })
      .click();
  }

  /** Saves the changes of every tab; edit mode closes. */
  async save(): Promise<void> {
    // Save is busy while files upload.
    await expect(this.saveButton).not.toHaveAttribute("aria-busy", "true");
    await this.saveButton.click();
    await expect(this.saveButton).toBeHidden();
  }

  /** Renames the agent in the title of its page. */
  async rename(name: string): Promise<void> {
    await this.page.getByRole("button", { name: "Edit", exact: true }).click();
    const field = this.page.getByRole("textbox", { name: "Edit", exact: true });
    await field.fill(name);
    // The title shows the new name at once; the save lands after.
    const saved = this.page.waitForResponse(
      (response) =>
        /\/api\/persona\/\d+\/fields$/.test(new URL(response.url()).pathname) &&
        response.request().method() === "PATCH"
    );
    await field.press("Enter");
    expect((await saved).ok()).toBe(true);
    await expect(this.page.getByLabel("admin-page-title")).toContainText(name);
  }

  async goto(): Promise<void> {
    await this.page.goto("/app/customize/agents/new");
    await this.page.waitForURL("**/app/customize/agents/new**");
    await expect(this.nameInput).toBeVisible();
  }

  /** Navigate from the chat sidebar (the path a basic user takes). */
  async openFromSidebar(): Promise<void> {
    await new AppShellPage(this.page).openAgents();
    await new CustomizePage(this.page).newAgentButton.click();
    await this.page.waitForURL("**/app/customize/agents/new");
    await expect(this.nameInput).toBeVisible();
  }

  async fill(details: {
    name: string;
    description?: string;
    instructions?: string;
  }): Promise<void> {
    await this.nameInput.fill(details.name);
    if (details.description) {
      await this.descriptionInput.fill(details.description);
    }
    if (details.instructions) {
      await this.instructionsInput.fill(details.instructions);
    }
  }

  starterMessageInput(index = 0): Locator {
    return this.page.locator(`input[name="starter_messages.${index}"]`);
  }

  /** Sets the Knowledge Cutoff Date of the Settings tab to today. */
  async setKnowledgeCutoffToday(): Promise<void> {
    const date = this.page
      .locator('label:has-text("Knowledge Cutoff Date")')
      .locator("..")
      .locator('[role="group"][aria-label="Date"]');
    const today = new Date();
    const month = String(today.getMonth() + 1);
    const day = String(today.getDate());
    const year = String(today.getFullYear());
    await date.getByLabel("Month").fill(month);
    await date.getByLabel("Day").fill(day);
    await date.getByLabel("Year").fill(year);
    await date.getByLabel("Year").press("Enter");
    // The commit is async; the zero-padded values show that it landed.
    await expect(date.getByLabel("Month")).toHaveValue(month.padStart(2, "0"));
    await expect(date.getByLabel("Day")).toHaveValue(day.padStart(2, "0"));
    await expect(date.getByLabel("Year")).toHaveValue(year);
  }

  /** Turns on the Knowledge switch of the Knowledge tab. */
  async enableKnowledge(): Promise<void> {
    await this.knowledgeToggle.scrollIntoViewIfNeeded();
    await this.knowledgeToggle.click();
    await expect(this.knowledgeToggle).toHaveAttribute("aria-checked", "true");
  }

  /** Opens a section of the knowledge panel. With no knowledge selected, the
   * panel shows the add view; else it shows the sidebar. */
  private async openKnowledgeSection(
    section: "document-sets" | "files"
  ): Promise<void> {
    const open = this.page
      .getByLabel("knowledge-view-edit")
      .or(this.page.getByLabel("knowledge-add-button"));
    await open.first().click();
    const entry = this.page
      .getByLabel(`knowledge-add-${section}`)
      .or(this.page.getByLabel(`knowledge-sidebar-${section}`));
    await entry.first().click();
  }

  async openDocumentSets(): Promise<void> {
    await this.openKnowledgeSection("document-sets");
  }

  async openFiles(): Promise<void> {
    await this.openKnowledgeSection("files");
    await expect(this.addFileButton).toBeVisible();
  }

  documentSetRow(documentSetId: number): Locator {
    return this.page.getByLabel(`document-set-row-${documentSetId}`);
  }

  async selectDocumentSet(documentSetId: number): Promise<void> {
    const row = this.documentSetRow(documentSetId);
    await expect(row).toBeVisible();
    await row.click();
  }

  /** Text of a file in the knowledge panel. */
  fileText(name: string): Locator {
    return this.page.getByText(name).first();
  }

  /** The selected row of a file in the knowledge panel. */
  selectedFileRow(name: string): Locator {
    return this.page.locator("[data-selected='true']", {
      has: this.page.getByText(name),
    });
  }

  /** Uploads a text file from the files view. The upload also attaches the
   * file to the agent. */
  async uploadFile(name: string, content: string): Promise<void> {
    await expect(this.addFileButton).toBeEnabled();
    const fileChooser = this.page.waitForEvent("filechooser");
    await this.addFileButton.click();
    const uploaded = this.page.waitForResponse(
      (response) =>
        response.url().includes("/api/user/projects/file/upload") &&
        response.request().method() === "POST"
    );
    await (
      await fileChooser
    ).setFiles({
      name,
      mimeType: "text/plain",
      buffer: Buffer.from(content, "utf-8"),
    });
    expect((await uploaded).ok()).toBe(true);
    await expect(
      this.page
        .locator('[aria-label^="user-file-row-"]')
        .filter({ hasText: name })
        .first()
    ).toBeVisible();
  }

  async enableDelegation(): Promise<void> {
    await this.allowDelegationSwitch.click();
  }

  async clearDescription(): Promise<void> {
    await this.descriptionInput.fill("");
  }

  async expectDefaultModelOptions(expected: {
    visible: Array<string | RegExp>;
    hidden?: Array<string | RegExp>;
  }): Promise<void> {
    await this.defaultModelTrigger.scrollIntoViewIfNeeded();
    await this.defaultModelTrigger.click();
    await expect(this.defaultModelListbox).toBeVisible();

    // Providers are foldable groups; a folded group still shows its title.
    for (const option of expected.visible) {
      await expect(this.defaultModelListbox).toContainText(option);
    }
    for (const option of expected.hidden ?? []) {
      await expect(this.defaultModelListbox).not.toContainText(option);
    }

    await this.page.keyboard.press("Escape");
    await expect(this.defaultModelListbox).toBeHidden();
  }

  /** The policy toggle of an action: Allow, Ask and Blocked. */
  actionSetting(actionName: string): Locator {
    return this.page.getByRole("group", {
      name: `Setting for ${actionName}`,
    });
  }

  /** The menu of an action with the choices that follow another setting. */
  private followMenu(actionName: string): Locator {
    return this.page.getByRole("button", {
      name: `Other settings for ${actionName}`,
    });
  }

  private isPolicy(setting: ActionSettingLabel): boolean {
    return setting === "Allow" || setting === "Ask" || setting === "Blocked";
  }

  async addIntegration(integrationName: string): Promise<void> {
    const add = this.page.getByRole("combobox", { name: "Add Integration" });
    await add.scrollIntoViewIfNeeded();
    await add.click();
    await this.page.getByRole("option", { name: integrationName }).click();
    await expect(
      this.page.getByRole("button", { name: `Remove ${integrationName}` })
    ).toBeVisible();
  }

  /** Opens the card of an integration that the agent had when the editor
   * opened. Those cards start folded. */
  async openIntegration(integrationName: string): Promise<void> {
    const card = this.page.getByRole("region", { name: integrationName });
    await card.scrollIntoViewIfNeeded();
    const fold = card.locator("[aria-expanded]").first();
    if ((await fold.getAttribute("aria-expanded")) !== "true")
      await fold.click();
    await expect(fold).toHaveAttribute("aria-expanded", "true");
  }

  async setActionSetting(
    actionName: string,
    setting: ActionSettingLabel
  ): Promise<void> {
    const toggle = this.actionSetting(actionName);
    await toggle.scrollIntoViewIfNeeded();
    if (this.isPolicy(setting)) {
      const button = toggle.getByRole("button", { name: setting, exact: true });
      await button.click();
      await expect(button).toHaveAttribute("aria-pressed", "true");
      return;
    }
    await this.followMenu(actionName).click();
    await this.page.getByRole("option", { name: setting, exact: true }).click();
    await expect(toggle.locator('button[aria-pressed="true"]')).toHaveCount(0);
  }

  async expectActionSetting(
    actionName: string,
    setting: ActionSettingLabel,
    applies: string
  ): Promise<void> {
    const toggle = this.actionSetting(actionName);
    await toggle.scrollIntoViewIfNeeded();
    if (this.isPolicy(setting)) {
      await expect(
        toggle.getByRole("button", { name: setting, exact: true })
      ).toHaveAttribute("aria-pressed", "true");
    } else {
      await expect(toggle.locator('button[aria-pressed="true"]')).toHaveCount(
        0
      );
      await this.followMenu(actionName).click();
      await expect(
        this.page.getByRole("option", { name: setting, exact: true })
      ).toHaveAttribute("aria-selected", "true");
      await this.page.keyboard.press("Escape");
    }
    await expect(
      this.page
        .getByRole("row", { name: new RegExp(actionName) })
        .getByText(applies, { exact: true })
    ).toBeVisible();
  }

  /** Checks that a policy of an action cannot be picked. */
  async expectSettingNotOffered(
    actionName: string,
    setting: "Allow" | "Ask" | "Blocked"
  ): Promise<void> {
    const toggle = this.actionSetting(actionName);
    await toggle.scrollIntoViewIfNeeded();
    await expect(toggle.getByRole("button", { name: "Ask" })).toBeEnabled();
    await expect(
      toggle.getByRole("button", { name: setting, exact: true })
    ).toBeDisabled();
  }

  /** Submit the form and return the new agent's id (from the agent page's URL). */
  async create(): Promise<number> {
    await this.createButton.click();
    await this.page.waitForURL(AGENT_PAGE_URL);
    const match = this.page.url().match(/\/agents\/(\d+)/);
    expect(match).toBeTruthy();
    return Number(match![1]);
  }
}
