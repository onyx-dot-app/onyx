"use client";

import { useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import type {
  AdminScheduledTaskItem,
  AdminScheduledTaskListResponse,
} from "@onyx-ai/shared/api";
import {
  Badge,
  Button,
  Dropdown,
  MessageCard,
  Table,
  Text,
  useCreateModal,
  type TableColumn,
} from "@opal/components";
import {
  ConfirmationModalLayout,
  Content,
  Section,
  SettingsLayouts,
  toast,
} from "@opal/layouts";
import {
  SvgArrowExchange,
  SvgMoreHorizontal,
  SvgPauseCircle,
} from "@opal/icons";
import { escapeMarkdown, markdown } from "@opal/utils";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { AccountType } from "@/lib/types";
import type { FullUserSnapshot } from "@onyx-ai/shared/api";
import { useScheduledTaskFormat } from "@/lib/scheduledTasks/hooks";
import AdminListHeader from "@/sections/admin/AdminListHeader";
import {
  TransferOwnershipView,
  type TransferOwnershipTarget,
} from "@/sections/modals/TransferOwnershipView";
import {
  RunStatusBadge,
  TaskStatusBadge,
} from "@/sections/scheduledTasks/StatusBadges";
import { IconLoader } from "@opal/loaders";
import {
  pauseAutomation,
  transferAutomation,
} from "@/views/admin/AutomationsPage/svc";

const route = ADMIN_ROUTES.AUTOMATIONS;

/** Admin → Automations: the automations of every user, with Pause and
 * Transfer. Only the owner edits, runs or resumes an automation. */
export default function AutomationsPage() {
  const t = useTranslations("admin.automations");
  const adminRouteTitle = useAdminRouteTitle();
  const fmt = useScheduledTaskFormat();
  const { data, isLoading, error, mutate } =
    useSWR<AdminScheduledTaskListResponse>(
      SWR_KEYS.adminScheduledTasks,
      errorHandlingFetcher
    );
  const [search, setSearch] = useState("");
  const [transferTask, setTransferTask] =
    useState<AdminScheduledTaskItem | null>(null);
  const transferModal = useCreateModal();

  const tasks = data?.items ?? [];
  const query = search.trim().toLowerCase();
  const filteredTasks = tasks.filter(
    (task) =>
      !query ||
      task.name.toLowerCase().includes(query) ||
      task.owner_email.toLowerCase().includes(query)
  );

  async function handlePause(task: AdminScheduledTaskItem) {
    try {
      await pauseAutomation(task.id);
      toast.success(t("toasts.paused"));
      void mutate();
    } catch (e) {
      toast.error(t("toasts.pauseFailed"), {
        description: e instanceof Error ? e.message : undefined,
      });
    }
  }

  const columns = useMemo(
    (): TableColumn<AdminScheduledTaskItem>[] => [
      {
        kind: "data",
        field: "name",
        title: t("table.columns.name.header"),
        weight: 30,
        truncate: true,
        cell: (value) => (
          <Content font="main-ui-body" title={value} titleMaxLines={1} />
        ),
      },
      {
        kind: "data",
        field: "owner_email",
        title: t("table.columns.owner.header"),
        weight: 30,
        truncate: true,
        cell: (_, row) => (
          <Section
            flexDirection="row"
            justifyContent="start"
            gap={0.5}
            height="auto"
          >
            <Text
              font="secondary-body"
              color="text-04"
              maxLines={1}
              overflowTooltip
            >
              {row.owner_email}
            </Text>
            {!row.owner_is_active && (
              <Badge color="warning" title={t("table.owner.inactive")} />
            )}
          </Section>
        ),
      },
      {
        kind: "display",
        id: "status",
        title: t("table.columns.status.header"),
        width: { weight: 15, minWidth: 110 },
        cell: (row) => <TaskStatusBadge status={row.status} />,
      },
      {
        kind: "display",
        id: "lastRun",
        title: t("table.columns.lastRun.header"),
        width: { weight: 20, minWidth: 140 },
        cell: (row) =>
          row.last_run ? (
            <Section
              flexDirection="row"
              justifyContent="start"
              gap={0.5}
              height="auto"
            >
              <RunStatusBadge
                status={row.last_run.status}
                errorClass={row.last_run.error_class}
              />
              <Text font="secondary-body" color="text-03">
                {fmt.relative(row.last_run.started_at)}
              </Text>
            </Section>
          ) : (
            <Text font="secondary-body" color="text-03">
              {t("table.lastRun.none")}
            </Text>
          ),
      },
      {
        kind: "actions",
        cell: (row) => (
          <Dropdown>
            <Dropdown.Trigger asChild>
              <Button
                icon={SvgMoreHorizontal}
                prominence="tertiary"
                tooltip={t("table.moreButton.tooltip")}
                aria-label={t("table.moreButton.tooltip")}
              />
            </Dropdown.Trigger>
            <Dropdown.Data
              label={t("table.moreButton.tooltip")}
              items={[
                ...(row.status === "ACTIVE"
                  ? [
                      {
                        kind: "action" as const,
                        id: "pause",
                        icon: SvgPauseCircle,
                        title: t("table.actions.pause.label"),
                        onSelect: () => void handlePause(row),
                      },
                    ]
                  : []),
                {
                  kind: "action" as const,
                  id: "transfer",
                  icon: SvgArrowExchange,
                  title: t("table.actions.transfer.label"),
                  onSelect: () => {
                    setTransferTask(row);
                    transferModal.toggle(true);
                  },
                },
              ]}
            />
          </Dropdown>
        ),
      },
    ],
    [t, fmt]
  );

  return (
    <SettingsLayouts.Root
      loading={isLoading}
      error={error && !data ? t("page.error.description") : false}
    >
      <SettingsLayouts.Header
        title={adminRouteTitle(route)}
        icon={route.icon}
        description={t("page.description")}
        divider
      />
      <SettingsLayouts.Body>
        <Section gap={0} height="auto" alignItems="stretch">
          <AdminListHeader
            hasItems={tasks.length > 0}
            searchQuery={search}
            onSearchQueryChange={setSearch}
            placeholder={t("list.search.placeholder")}
            emptyStateText={t("list.empty.description")}
          />
          {tasks.length > 0 && (
            <Table
              items={filteredTasks}
              getRowId={(row) => row.id}
              columns={columns}
              query={query}
            />
          )}
        </Section>
      </SettingsLayouts.Body>

      <transferModal.Provider>
        {transferTask && (
          <TransferAutomationModal
            task={transferTask}
            onClose={() => transferModal.toggle(false)}
            onTransferred={() => void mutate()}
          />
        )}
      </transferModal.Provider>
    </SettingsLayouts.Root>
  );
}

interface TransferAutomationModalProps {
  task: AdminScheduledTaskItem;
  onClose: () => void;
  onTransferred: () => void;
}

function TransferAutomationModal({
  task,
  onClose,
  onTransferred,
}: TransferAutomationModalProps) {
  const t = useTranslations("admin.automations");
  const [target, setTarget] = useState<TransferOwnershipTarget>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const owners = useSWR<FullUserSnapshot[]>(
    SWR_KEYS.acceptedUsers,
    errorHandlingFetcher
  );
  // The server accepts only an active standard user as the new owner.
  const candidates = (owners.data ?? []).filter(
    (user) =>
      user.id !== task.owner_id &&
      user.is_active &&
      user.account_type === AccountType.STANDARD
  );
  const newOwner = target?.type === "user" ? target : null;

  async function handleTransfer() {
    if (!newOwner) return;
    setIsSubmitting(true);
    try {
      const result = await transferAutomation(
        task.id,
        newOwner.value.replace("user-", "")
      );
      const problems = result.integration_problems.map((p) => p.name);
      if (problems.length > 0) {
        toast.warning(t("toasts.transferredWithProblems"), {
          description: problems.join(", "),
        });
      } else {
        toast.success(t("toasts.transferred"));
      }
      onTransferred();
      onClose();
    } catch (e) {
      toast.error(t("toasts.transferFailed"), {
        description: e instanceof Error ? e.message : undefined,
      });
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <ConfirmationModalLayout
      icon={SvgArrowExchange}
      title={t("transferModal.title")}
      onClose={isSubmitting ? undefined : onClose}
      cancelLabel={t("transferModal.cancel.label")}
      submit={
        <Button
          disabled={isSubmitting || !newOwner}
          onClick={() => void handleTransfer()}
        >
          {t("transferModal.submit.label")}
        </Button>
      }
    >
      <Section gap={3} height="auto" alignItems="stretch">
        <Text as="p" color="text-03">
          {markdown(
            t("transferModal.description", {
              name: escapeMarkdown(task.name),
              owner: escapeMarkdown(task.owner_email),
            })
          )}
        </Text>
        {owners.isLoading ? (
          <IconLoader />
        ) : owners.error ? (
          <MessageCard
            variant="error"
            title={t("transferModal.ownersLoadFailed")}
          />
        ) : (
          <TransferOwnershipView
            agent={null}
            groups={[]}
            onSelectedTargetChange={setTarget}
            selectedTarget={target}
            users={candidates.map((user) => ({
              id: user.id,
              email: user.email,
            }))}
          />
        )}
      </Section>
    </ConfirmationModalLayout>
  );
}
