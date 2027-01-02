"use client";

import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSeeds } from "@/lib/dev/hooks";
import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { mutate } from "swr";
import { Button, Dropdown, Text, useCreateModal } from "@opal/components";
import { ConfirmationModalLayout, Section, toast } from "@opal/layouts";
import { escapeMarkdown, markdown } from "@opal/utils";
import {
  SvgCopy,
  SvgEdit,
  SvgMoreHorizontal,
  SvgPauseCircle,
  SvgPlayCircle,
  SvgTrash,
  SvgZap,
} from "@opal/icons";
import { useStartScheduledRun } from "@/lib/scheduledTasks/hooks";
import { useUnsavedChangesNavigation } from "@/providers/UnsavedChangesNavigationProvider";
import {
  duplicateScheduledTaskHref,
  editScheduledTaskHref,
} from "@/lib/scheduledTasks/paths";
import {
  deleteScheduledTask,
  updateScheduledTask,
} from "@/lib/scheduledTasks/svc";
import type { ScheduledTaskListItem } from "@/lib/scheduledTasks/types";
import { isTaskPageGone } from "@/lib/scheduledTasks/utils";
import { useNavigation } from "@opal/navigation";
import { SWR_KEYS } from "@/lib/swr-keys";

/** Run once, Pause or Resume, and Delete with its confirmation. */
export function useScheduledTaskActions(
  task:
    | Pick<ScheduledTaskListItem, "id" | "name" | "status" | "page">
    | undefined,
  onDeleted?: () => void
) {
  const t = useTranslations("scheduledTasks.actions");
  const tStatus = useTranslations("scheduledTasks");
  const [busy, setBusy] = useState(false);
  const deleteModal = useCreateModal();
  const { workspace, executeDemo } = useSeeds();
  const demo = isFixtureId(task?.id);
  const enabled =
    !!executeDemo &&
    workspace?.profiles.automations !== "restricted" &&
    !!task &&
    workspace?.ids.automations?.includes(task.id);
  const toggleAction = task?.status === "ACTIVE" ? "pause" : "resume";
  // A task whose page is gone does not run or resume. It still pauses.
  const pageGone = !!task && isTaskPageGone(task);
  const allowed = !demo || !!enabled;
  const canRun = allowed && !pageGone;
  const canToggle = allowed && (!pageGone || task?.status === "ACTIVE");
  const pageGoneTooltip = pageGone ? tStatus("taskPageGoneTooltip") : undefined;
  const startRun = useStartScheduledRun();

  async function act(work: () => Promise<string>, failure: string) {
    setBusy(true);
    try {
      toast.success(await work());
    } catch (err) {
      toast.error(err instanceof Error ? err.message : failure);
    } finally {
      setBusy(false);
    }
  }

  async function runNow() {
    if (!task || !canRun) return;
    if (demo) {
      void act(async () => {
        await executeDemo?.({ id: task.id, action: "run" });
        return t("toasts.runQueued", { name: task.name });
      }, t("toasts.runFailed"));
      return;
    }
    setBusy(true);
    try {
      await startRun(task.id, {
        started: t("toasts.runQueued", { name: task.name }),
        inProgress: {
          title: t("toasts.runInProgressTitle"),
          description: t("toasts.runInProgress", { name: task.name }),
        },
        failed: t("toasts.runFailed"),
        unconfirmed: {
          title: t("toasts.runUnconfirmedTitle"),
          description: t("toasts.runUnconfirmed", { name: task.name }),
        },
      });
    } finally {
      setBusy(false);
    }
  }

  function toggleStatus() {
    if (!task || !canToggle) return;
    const next = task.status === "ACTIVE" ? "PAUSED" : "ACTIVE";
    void act(async () => {
      if (demo) {
        await executeDemo?.({ id: task.id, action: toggleAction });
        return t(next === "ACTIVE" ? "toasts.resumed" : "toasts.paused");
      }
      const saved = await updateScheduledTask(task.id, { status: next });
      await Promise.all([
        mutate(SWR_KEYS.chatScheduledTasks),
        mutate(SWR_KEYS.chatScheduledTask(task.id)),
      ]);
      return t(
        saved.status === "COMPLETED"
          ? "toasts.completed"
          : saved.status === "ACTIVE"
            ? "toasts.resumed"
            : "toasts.paused"
      );
    }, t("toasts.statusFailed"));
  }

  function confirmDelete() {
    if (!task || demo) return;
    void act(async () => {
      await deleteScheduledTask(task.id);
      deleteModal.toggle(false);
      await Promise.all([
        mutate(SWR_KEYS.chatScheduledTasks),
        mutate(SWR_KEYS.chatScheduledTasksUnviewedCount),
      ]);
      onDeleted?.();
      return t("toasts.deleted", { name: task.name });
    }, t("toasts.deleteFailed"));
  }

  const modal: ReactNode = (
    <deleteModal.Provider>
      {task && (
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={markdown(
            t("confirmDelete.title", { name: escapeMarkdown(task.name) })
          )}
          onClose={() => deleteModal.toggle(false)}
          submit={
            <Button
              variant="danger"
              disabled={busy}
              onClick={confirmDelete}
              data-testid="confirm-delete-scheduled-task"
            >
              {t("confirmDelete.submit")}
            </Button>
          }
        >
          <Section alignItems="start" gap={2}>
            <Text font="main-ui-body" color="text-03">
              {t("confirmDelete.description")}
            </Text>
          </Section>
        </ConfirmationModalLayout>
      )}
    </deleteModal.Provider>
  );

  return {
    busy,
    demo,
    canRun,
    canToggle,
    /** Why Run once, and Resume of a paused task, are off; else undefined. */
    pageGoneTooltip,
    runNow: () => void runNow(),
    toggleStatus,
    requestDelete: () => deleteModal.toggle(true),
    modal,
  };
}

interface ScheduledTaskMenuProps {
  task: ScheduledTaskListItem;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Where the button is. In a card it is the card's action button: it has
   * the size that aligns with the card's title. @default "row" */
  placement?: "row" | "card";
}

export default function ScheduledTaskMenu({
  task,
  open,
  onOpenChange,
  placement = "row",
}: ScheduledTaskMenuProps) {
  const t = useTranslations("scheduledTasks.actions");
  const navigation = useNavigation();
  const { requestNavigation } = useUnsavedChangesNavigation();
  const actions = useScheduledTaskActions(task);
  const label = t("menu", { name: task.name });
  return (
    <>
      <Dropdown width={60} side="right" open={open} onOpenChange={onOpenChange}>
        <Dropdown.Trigger asChild>
          <Button
            icon={SvgMoreHorizontal}
            {...(placement === "card"
              ? { prominence: "tertiary" }
              : { prominence: "internal", size: "sm" })}
            interaction={open ? "hover" : "rest"}
            aria-label={label}
          />
        </Dropdown.Trigger>
        <Dropdown.Data
          label={label}
          maxHeight="none"
          items={[
            {
              kind: "action",
              id: "run",
              icon: SvgZap,
              title: t("runNow"),
              disabled: actions.busy || !actions.canRun,
              tooltip: actions.pageGoneTooltip,
              onSelect: actions.runNow,
            },
            ...(task.status === "COMPLETED"
              ? []
              : [
                  {
                    kind: "action" as const,
                    id: "toggle",
                    icon:
                      task.status === "ACTIVE" ? SvgPauseCircle : SvgPlayCircle,
                    title: t(task.status === "ACTIVE" ? "pause" : "resume"),
                    disabled: actions.busy || !actions.canToggle,
                    tooltip: actions.canToggle
                      ? undefined
                      : actions.pageGoneTooltip,
                    onSelect: actions.toggleStatus,
                  },
                ]),
            {
              kind: "action",
              id: "edit",
              icon: SvgEdit,
              title: t("edit"),
              disabled: actions.demo,
              onSelect: () =>
                requestNavigation(() =>
                  navigation.go(editScheduledTaskHref(task.id))
                ),
            },
            {
              kind: "action",
              id: "duplicate",
              icon: SvgCopy,
              title: t("duplicate"),
              disabled: actions.demo,
              onSelect: () =>
                requestNavigation(() =>
                  navigation.go(duplicateScheduledTaskHref(task.id))
                ),
            },
            {
              kind: "group",
              items: [
                {
                  kind: "action",
                  id: "delete",
                  icon: SvgTrash,
                  title: t("delete"),
                  danger: true,
                  disabled: actions.busy || actions.demo,
                  onSelect: actions.requestDelete,
                },
              ],
            },
          ]}
        />
      </Dropdown>
      {actions.modal}
    </>
  );
}
