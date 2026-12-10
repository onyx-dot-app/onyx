"use client";

import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import { useNavigation } from "@opal/navigation";
import { editScheduledTaskHref } from "@/lib/scheduledTasks/paths";
import type { ScheduledTaskDetail } from "@/lib/scheduledTasks/types";
import { useIntegrationProblemText } from "@/lib/scheduledTasks/hooks";
import { blocksRuns } from "@/lib/scheduledTasks/utils";

interface TaskIntegrationAlertProps {
  task: ScheduledTaskDetail;
}

/** The integrations of the task that a run cannot use, with what to do. */
export default function TaskIntegrationAlert({
  task,
}: TaskIntegrationAlertProps) {
  const t = useTranslations("scheduledTasks.integrationProblems");
  const navigation = useNavigation();
  const text = useIntegrationProblemText();
  const problems = task.integration_problems;
  if (problems.length === 0) return null;

  return (
    <MessageCard
      variant="warning"
      title={t(blocksRuns(problems) ? "title.skipped" : "title.without")}
      description={problems.map(text).join(" ")}
      rightChildren={
        <Button
          prominence="secondary"
          {...navigation.linkTo(editScheduledTaskHref(task.id))}
        >
          {t("fix")}
        </Button>
      }
    />
  );
}
