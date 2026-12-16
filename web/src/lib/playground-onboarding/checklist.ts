import type { ScheduledTaskTemplateId } from "@/lib/scheduledTasks/templates";
import type {
  ChecklistStatus,
  ChecklistSteps,
  UseCase,
} from "@/lib/playground-onboarding/types";

export type ChecklistStepId =
  | "source"
  | "question"
  | "file"
  | "agent"
  | "scheduledTask"
  | "invite";

/** The steps in the order the card lists them, each with its status field. */
const STEPS: readonly (readonly [ChecklistStepId, keyof ChecklistSteps])[] = [
  ["source", "source"],
  ["question", "question"],
  ["file", "file"],
  ["agent", "agent"],
  ["scheduledTask", "scheduled_task"],
  ["invite", "invite"],
];

/** The weekly scheduled task template the step opens, by use case. Both
 * search the creator's documents, not the web. */
export const CHECKLIST_TASK_TEMPLATES: Record<
  UseCase,
  ScheduledTaskTemplateId
> = {
  hr: "teamUpdate",
  engineering: "teamUpdate",
  support: "customerFeedback",
  sales: "teamUpdate",
  other: "teamUpdate",
};

export interface ChecklistStep {
  id: ChecklistStepId;
  done: boolean;
}

export interface ChecklistProgress {
  steps: ChecklistStep[];
  done: number;
  total: number;
  /** The first step not done; null once all are. */
  current: ChecklistStepId | null;
  stillIndexing: boolean;
}

/** The steps this workspace has, with what is done. Without chat sandboxes the
 * file step is left out. */
export function checklistProgress(status: ChecklistStatus): ChecklistProgress {
  const steps = STEPS.filter(
    ([id]) => id !== "file" || status.sandbox_available
  ).map(([id, field]) => ({ id, done: status.steps[field] }));
  const done = steps.filter((step) => step.done).length;
  return {
    steps,
    done,
    total: steps.length,
    current: steps.find((step) => !step.done)?.id ?? null,
    stillIndexing: status.still_indexing,
  };
}
