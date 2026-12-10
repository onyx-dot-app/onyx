import {
  CHECKLIST_TASK_TEMPLATES,
  checklistProgress,
} from "@/lib/playground-onboarding/checklist";
import type {
  ChecklistStatus,
  ChecklistSteps,
} from "@/lib/playground-onboarding/types";
import { SCHEDULED_TASK_TEMPLATES } from "@/lib/scheduledTasks/templates";

function status(
  steps: Partial<ChecklistSteps> = {},
  sandbox_available = true
): ChecklistStatus {
  return {
    steps: {
      source: false,
      question: false,
      file: false,
      agent: false,
      scheduled_task: false,
      invite: false,
      ...steps,
    },
    sandbox_available,
    still_indexing: false,
  };
}

describe("checklistProgress", () => {
  test("lists six steps in order with a sandbox", () => {
    const progress = checklistProgress(status({ source: true }));

    expect(progress.steps.map((step) => step.id)).toEqual([
      "source",
      "question",
      "file",
      "agent",
      "scheduledTask",
      "invite",
    ]);
    expect(progress).toMatchObject({ done: 1, total: 6, current: "question" });
  });

  test("leaves the file step out without a sandbox, even when it is done", () => {
    const progress = checklistProgress(
      status({ source: true, file: true }, false)
    );

    expect(progress.steps.map((step) => step.id)).not.toContain("file");
    expect(progress).toMatchObject({ done: 1, total: 5 });
  });

  test("the current step is the first open one, not the last done", () => {
    const progress = checklistProgress(
      status({ source: true, agent: true, invite: true })
    );

    expect(progress).toMatchObject({ done: 3, current: "question" });
  });

  test("has no current step once all are done", () => {
    const progress = checklistProgress(
      status({
        source: true,
        question: true,
        file: true,
        agent: true,
        scheduled_task: true,
        invite: true,
      })
    );

    expect(progress).toMatchObject({ done: 6, total: 6, current: null });
  });
});

test("every use case opens a weekly task", () => {
  for (const template of Object.values(CHECKLIST_TASK_TEMPLATES)) {
    expect(SCHEDULED_TASK_TEMPLATES[template].schedule.weekdays).toHaveLength(
      1
    );
  }
});
