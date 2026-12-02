import { expect, type Locator, type Page } from "@playwright/test";

const LIST_PATH = "/app/scheduled-tasks";
const DETAIL_PATH = /\/app\/scheduled-tasks\/(?!new(?:$|\?))[^/?]+(?:\?.*)?$/;
const RUN_TIMEOUT_MS = 120_000;
/** The rail's unviewed count refresh (`UNVIEWED_COUNT_REFRESH_INTERVAL_MS`). */
const RAIL_COUNT_REFRESH_MS = 30_000;

/** The scheduled tasks pages under /app and the run banner in chat. */
export class AppScheduledTasksPage {
  readonly page: Page;
  /** The task that `createAndRun` made, for `deleteCreatedTask`. */
  private createdTaskId: string | null = null;

  constructor(page: Page) {
    this.page = page;
  }

  /** The Scheduled tab of the app rail. */
  get railTab(): Locator {
    return this.page.getByTestId("AppRail/scheduled");
  }

  get railUnseenMarker(): Locator {
    return this.railTab.getByRole("img", { name: "New results" });
  }

  get runBanner(): Locator {
    return this.page.getByTestId("scheduled-run-banner");
  }

  async gotoList(): Promise<void> {
    await this.page.goto(LIST_PATH);
    await expect(
      this.page.getByTestId("new-scheduled-task").first()
    ).toBeVisible();
  }

  /** From the new-task form, the sidebar's All Tasks entry returns to the
   * task list and shows as selected. */
  async openListFromNewTaskForm(): Promise<void> {
    await this.page.getByTestId("new-scheduled-task").first().click();
    await expect(this.page).toHaveURL(/\/app\/scheduled-tasks\/new$/);
    const allTasks = this.page.getByTestId("AppSidebar/all-scheduled-tasks");
    await allTasks.click();
    await expect(this.page).toHaveURL(new RegExp(`${LIST_PATH}$`));
    await expect(allTasks.locator('[aria-current="true"]')).toBeVisible();
  }

  /** Open a suggestion on the list page; it fills the new-task form. */
  async openSuggestion(templateId: string): Promise<void> {
    await this.page
      .getByTestId(`scheduled-task-template-${templateId}`)
      .click();
    await this.page.waitForURL(/\/app\/scheduled-tasks\/new\?template=/);
  }

  async expectForm(name: string, prompt: RegExp): Promise<void> {
    await expect(this.page.getByTestId("scheduled-task-name")).toHaveValue(
      name
    );
    await expect(this.page.getByTestId("scheduled-task-prompt")).toHaveValue(
      prompt
    );
  }

  async createAndRun(name: string, prompt: string): Promise<void> {
    await this.page.getByTestId("new-scheduled-task").first().click();
    await this.page.getByTestId("scheduled-task-name").fill(name);
    await this.page.getByTestId("scheduled-task-prompt").fill(prompt);
    const runButton = this.page.getByTestId("save-and-run-scheduled-task");
    await expect(runButton).toBeEnabled();
    await runButton.click();
    await this.page.waitForURL(DETAIL_PATH);
    this.createdTaskId =
      new URL(this.page.url()).pathname.split("/").pop() ?? null;
  }

  /** Delete the task that `createAndRun` made, so its hourly runs do not
   * leave unseen results on the worker account. */
  async deleteCreatedTask(): Promise<void> {
    if (!this.createdTaskId) return;
    const response = await this.page.request.delete(
      `/api/scheduled-tasks/${this.createdTaskId}`
    );
    expect(response.ok()).toBe(true);
    this.createdTaskId = null;
  }

  /** The newest run row once its chat can open. */
  private get finishedRun(): Locator {
    return this.page
      .getByRole("row")
      .filter({ has: this.page.locator('[data-run-status="SUCCEEDED"]') })
      .first();
  }

  async expectRunSucceeded(): Promise<void> {
    await expect(this.finishedRun).toBeVisible({ timeout: RUN_TIMEOUT_MS });
  }

  async expectUnseenRun(): Promise<void> {
    await expect(
      this.finishedRun.getByRole("img", { name: "New results" })
    ).toBeVisible();
    // The rail polls the unviewed count every 30 seconds.
    await expect(this.railUnseenMarker).toBeVisible({
      timeout: RAIL_COUNT_REFRESH_MS + 10_000,
    });
  }

  async openRun(): Promise<void> {
    await this.finishedRun.click();
    await this.page.waitForURL(/\/app\?chatId=/);
  }

  /** The rail and the sidebar show the Scheduled window with the task
   * selected, not Chats. */
  async expectScheduledWindow(taskName: string): Promise<void> {
    await expect(this.railTab.getByRole("link")).toHaveAttribute(
      "aria-current",
      "true"
    );
    await expect(
      this.page
        .getByTestId("ScheduledTaskRow")
        .filter({ hasText: taskName })
        .getByRole("link")
    ).toHaveAttribute("aria-current", "true");
  }

  /** Open the run's chat from a plain chat link, as a notification, a reload
   * or a copied link does. */
  async reopenRunFromChatLink(): Promise<void> {
    const url = new URL(this.page.url());
    url.searchParams.delete("scheduledTask");
    await this.page.goto(url.toString());
  }

  async expectRunBanner(taskName: string): Promise<void> {
    await expect(this.runBanner).toContainText(taskName);
  }

  async backToTask(): Promise<void> {
    await this.runBanner.getByRole("link", { name: "View task" }).click();
    await this.page.waitForURL(DETAIL_PATH);
  }

  async expectRunViewed(): Promise<void> {
    await expect(this.railUnseenMarker).toBeHidden();
    await expect(
      this.finishedRun.getByRole("img", { name: "New results" })
    ).toBeHidden();
  }
}
