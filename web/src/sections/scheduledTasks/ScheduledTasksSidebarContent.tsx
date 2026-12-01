"use client";

import { useTranslations } from "next-intl";
import { Button, SidebarTab, Text } from "@opal/components";
import { Hoverable } from "@opal/core";
import { Section, SidebarLayouts } from "@opal/layouts";
import { SidebarLoader } from "@opal/loaders";
import { useNavigation, usePathname } from "@opal/navigation";
import { useAppPosition } from "@/lib/navigation/hooks";
import UnseenMarker from "@/refresh-components/UnseenMarker";
import { useScheduledTasks } from "@/lib/scheduledTasks/hooks";
import { scheduledTaskHref } from "@/lib/scheduledTasks/paths";
import type { ScheduledTaskListItem } from "@/lib/scheduledTasks/types";
import ScheduledTaskMenu from "@/sections/scheduledTasks/ScheduledTaskMenu";

interface TaskRowProps {
  task: ScheduledTaskListItem;
  selected: boolean;
}

function TaskRow({ task, selected }: TaskRowProps) {
  const t = useTranslations("scheduledTasks");
  const navigation = useNavigation();
  const menu = <ScheduledTaskMenu task={task} />;
  return (
    <Hoverable.Root group="ScheduledTaskRow" data-testid="ScheduledTaskRow">
      <SidebarTab
        {...navigation.linkTo(scheduledTaskHref(task.id), { scroll: false })}
        selected={selected}
        rightChildrenAtRest={task.unviewed_run_count > 0}
        rightChildren={
          task.unviewed_run_count > 0 ? (
            <Hoverable.Item
              group="ScheduledTaskRow"
              variant="replace-on-hover"
              resting={
                <UnseenMarker
                  label={t("unviewedResults")}
                  className="mx-2 block"
                />
              }
            >
              {menu}
            </Hoverable.Item>
          ) : (
            <Hoverable.Item group="ScheduledTaskRow">{menu}</Hoverable.Item>
          )
        }
      >
        {task.name}
      </SidebarTab>
    </Hoverable.Root>
  );
}

/** The Scheduled window: the user's tasks, newest first as the API sends
 * them. */
export default function ScheduledTasksSidebarContent() {
  const t = useTranslations("scheduledTasks.home");
  const pathname = usePathname();
  const runTaskId = useAppPosition().scheduledRunTask();
  const { data, error, isLoading, mutate } = useScheduledTasks();
  const tasks = data?.items ?? [];
  return (
    <SidebarLayouts.Body scrollKey="scheduled-sidebar">
      <SidebarLayouts.Section title={t("sidebarTitle")}>
        {isLoading ? (
          <SidebarLoader count={3} />
        ) : error && tasks.length === 0 ? (
          // A failed refresh keeps the tasks already shown.
          <Section height="auto" alignItems="start" gap={0.5} className="ms-2">
            <Text as="p" font="main-ui-muted" color="text-03">
              {t("loadFailed")}
            </Text>
            <Button
              size="sm"
              prominence="secondary"
              onClick={() => void mutate()}
            >
              {t("retry")}
            </Button>
          </Section>
        ) : tasks.length === 0 ? (
          <Section height="auto" alignItems="start" className="ms-2">
            <Text as="p" font="main-ui-muted" color="text-03">
              {t("noTasks")}
            </Text>
          </Section>
        ) : (
          tasks.map((task) => {
            const href = scheduledTaskHref(task.id);
            return (
              <TaskRow
                key={task.id}
                task={task}
                selected={
                  runTaskId === task.id ||
                  pathname === href ||
                  pathname.startsWith(`${href}/`)
                }
              />
            );
          })
        )}
      </SidebarLayouts.Section>
    </SidebarLayouts.Body>
  );
}
