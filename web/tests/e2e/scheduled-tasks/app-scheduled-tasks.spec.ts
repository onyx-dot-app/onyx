import { test } from "@playwright/test";
import { loginAsWorkerUser } from "@tests/e2e/utils/auth";
import { AppScheduledTasksPage } from "@tests/e2e/pages/AppScheduledTasksPage";

// Needs the scheduled_tasks Celery worker; without it runs never finish.
test.describe("Scheduled tasks in chat", () => {
  test("a run opens as a chat and clears its unseen dot", async ({
    page,
  }, testInfo) => {
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const tasks = new AppScheduledTasksPage(page);
    const name = `E2E chat task ${Date.now()}`;

    await tasks.gotoList();
    try {
      await tasks.createAndRun(name, "say hi");
      await tasks.expectRunSucceeded();
      await tasks.expectUnseenRun();

      await tasks.openRun();
      await tasks.expectRunBanner(name);
      await tasks.expectScheduledWindow(name);

      await tasks.reopenRunFromChatLink();
      await tasks.expectRunBanner(name);
      await tasks.expectScheduledWindow(name);

      await tasks.backToTask();
      await tasks.expectRunViewed();
    } finally {
      await tasks.deleteCreatedTask();
    }
  });

  test("the sidebar's All Tasks entry opens the task list", async ({
    page,
  }, testInfo) => {
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const tasks = new AppScheduledTasksPage(page);
    await tasks.gotoList();
    await tasks.openListFromNewTaskForm();
  });

  test("a suggestion fills the new task form", async ({ page }, testInfo) => {
    await loginAsWorkerUser(page, testInfo.workerIndex);
    const tasks = new AppScheduledTasksPage(page);

    await tasks.gotoList();
    await tasks.openSuggestion("industryNews");
    await tasks.expectForm("Industry news", /\[your industry\]/);
  });
});
