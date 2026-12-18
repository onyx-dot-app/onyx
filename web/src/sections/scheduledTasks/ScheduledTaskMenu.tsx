"use client";

import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useSeeds } from "@/lib/dev/hooks";
import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { mutate } from "swr";
import { Button, Dropdown, useCreateModal } from "@opal/components";
import { ConfirmationModalLayout, toast } from "@opal/layouts";
import {
  SvgEdit,
  SvgMoreHorizontal,
  SvgPauseCircle,
  SvgPlayCircle,
  SvgTrash,
  SvgZap,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { revalidateScheduledRunViews } from "@/lib/scheduledTasks/hooks";
import { editScheduledTaskHref } from "@/lib/scheduledTasks/paths";
import {
  deleteScheduledTask,
  runScheduledTaskNow,
  updateScheduledTask,
} from "@/lib/scheduledTasks/svc";
import type { ScheduledTaskListItem } from "@/lib/scheduledTasks/types";
import { SWR_KEYS } from "@/lib/swr-keys";

/** Run once, Pause or Resume, and Delete with its confirmation. */
export function useScheduledTaskActions(
  task: Pick<ScheduledTaskListItem, "id" | "name" | "status"> | undefined,
  onDeleted?: () => void
) {
  const t = useTranslations("scheduledTasks.actions");
  const [busy, setBusy] = useState(false);
  const deleteModal = useCreateModal();
  const { workspace, transition } = useSeeds();
  const demo = isFixtureId(task?.id);
  const options = workspace?.records.find(
    (row) => row.id === task?.id
  )?.actions;
  const runAction = options?.includes("retry") ? "retry" : "run";
  const toggleAction = task?.status === "ACTIVE" ? "pause" : "resume";
  const canRun = !demo || !!options?.includes(runAction);
  const canToggle = !demo || !!options?.includes(toggleAction);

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

  function runNow() {
    if (!task || !canRun) return;
    void act(async () => {
      if (demo) {
        await transition?.({ id: task.id, action: runAction });
        return t("toasts.runQueued", { name: task.name });
      }
      await runScheduledTaskNow(task.id);
      await revalidateScheduledRunViews(task.id);
      return t("toasts.runQueued", { name: task.name });
    }, t("toasts.runFailed"));
  }

  function toggleStatus() {
    if (!task || !canToggle) return;
    const next = task.status === "ACTIVE" ? "PAUSED" : "ACTIVE";
    void act(async () => {
      if (demo) {
        await transition?.({ id: task.id, action: toggleAction });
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
          title={t("confirmDelete.title", { name: task.name })}
          description={t("confirmDelete.description")}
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
        />
      )}
    </deleteModal.Provider>
  );

  return {
    busy,
    demo,
    canRun,
    canToggle,
    runNow,
    toggleStatus,
    requestDelete: () => deleteModal.toggle(true),
    modal,
  };
}

interface ScheduledTaskMenuProps {
  task: ScheduledTaskListItem;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

export default function ScheduledTaskMenu({
  task,
  open,
  onOpenChange,
}: ScheduledTaskMenuProps) {
  const t = useTranslations("scheduledTasks.actions");
  const navigation = useNavigation();
  const actions = useScheduledTaskActions(task);
  const label = t("menu", { name: task.name });
  return (
    <>
      <Dropdown width={60} side="right" open={open} onOpenChange={onOpenChange}>
        <Dropdown.Trigger asChild>
          <Button
            icon={SvgMoreHorizontal}
            prominence="internal"
            size="sm"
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
                    onSelect: actions.toggleStatus,
                  },
                ]),
            {
              kind: "action",
              id: "edit",
              icon: SvgEdit,
              title: t("edit"),
              disabled: actions.demo,
              onSelect: () => navigation.go(editScheduledTaskHref(task.id)),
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
