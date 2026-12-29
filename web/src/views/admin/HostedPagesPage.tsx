"use client";

import { useState, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import type { AdminHostedPage } from "@onyx-ai/shared/api";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import {
  Button,
  Table,
  Text,
  useCreateModal,
  type TableColumn,
} from "@opal/components";
import { SvgTrash } from "@opal/icons";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  ConfirmationModalLayout,
  Content,
  IllustrationContent,
  SettingsLayouts,
  toast,
} from "@opal/layouts";
import { timeAgo } from "@opal/time";
import { richNodes } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { fetchErrorDetail } from "@/lib/fetcher";
import {
  deleteHostedPageAsAdmin,
  fetchHostedPagesAsAdmin,
} from "@/lib/hostedPages/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import AdminListHeader from "@/sections/admin/AdminListHeader";

const PAGE_SIZE = 10;
const parent = ADMIN_ROUTES.CHAT_PREFERENCES;

/** Renders a name inside the confirmation sentence with emphasis. */
function nameTag(chunks: ReactNode) {
  return (
    <Text as="span" color="text-05">
      {richNodes(chunks)}
    </Text>
  );
}

/** Every hosted page of the workspace, for an admin, who can delete a page. */
export default function HostedPagesPage() {
  const t = useTranslations("admin.hostedPages");
  const locale = useLocale();
  const adminRouteTitle = useAdminRouteTitle();
  const {
    data: pages,
    error,
    isLoading,
    mutate,
  } = useSWR<AdminHostedPage[], Error>(
    SWR_KEYS.adminHostedPages,
    fetchHostedPagesAsAdmin
  );
  const [search, setSearch] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<AdminHostedPage | null>(
    null
  );
  // The target stays set on close so the modal stays mounted while it
  // animates out.
  const deleteModal = useCreateModal();

  const handleDelete = async (page: AdminHostedPage) => {
    try {
      await deleteHostedPageAsAdmin(page.artifact_id);
      toast.success(t("toasts.deleted", { name: publishedFileLabel(page) }));
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("toasts.deleteFailed"));
    }
    // Also after a failure: another admin can have deleted the page.
    await mutate();
  };

  const columns: TableColumn<AdminHostedPage>[] = [
    {
      kind: "data",
      id: "page",
      value: (row) => publishedFileLabel(row),
      title: t("table.columns.page.header"),
      weight: 34,
      cell: (_value: unknown, row: AdminHostedPage) => (
        <Content
          font="main-ui-action"
          title={publishedFileLabel(row)}
          description={
            row.title?.trim() ? stripBidiControls(row.name) : undefined
          }
        />
      ),
    },
    {
      kind: "data",
      field: "owner_email",
      title: t("table.columns.owner.header"),
      weight: 28,
      cell: (email) => (
        <Text as="span" font="secondary-body" color="text-03">
          {email}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "updated_at",
      title: t("table.columns.updated.header"),
      weight: 16,
      cell: (updatedAt) => (
        <Text as="span" font="secondary-body" color="text-03">
          {timeAgo(updatedAt, locale) ?? "—"}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "last_opened_at",
      title: t("table.columns.lastOpened.header"),
      weight: 16,
      cell: (lastOpenedAt) => (
        <Text as="span" font="secondary-body" color="text-03">
          {timeAgo(lastOpenedAt, locale) ?? t("table.neverOpened")}
        </Text>
      ),
    },
    {
      kind: "actions",
      cell: (row) => (
        <Button
          icon={SvgTrash}
          prominence="tertiary"
          tooltip={t("table.deleteButton.tooltip")}
          aria-label={t("table.deleteButton.label", {
            name: publishedFileLabel(row),
          })}
          onClick={() => {
            setDeleteTarget(row);
            deleteModal.toggle(true);
          }}
        />
      ),
    },
  ];

  const hasPages = (pages?.length ?? 0) > 0;
  // The table's own search also reads the date columns.
  const wanted = search.trim().toLowerCase();
  const shownPages = (pages ?? []).filter((row) =>
    [publishedFileLabel(row), row.name, row.owner_email].some((text) =>
      text.toLowerCase().includes(wanted)
    )
  );

  return (
    <SettingsLayouts.Root
      loading={isLoading}
      error={error ? t("page.error.description") : false}
    >
      <SettingsLayouts.Header
        title={t("page.title")}
        icon={parent.icon}
        description={t("page.description")}
        back={{ href: parent.path, title: adminRouteTitle(parent) }}
        divider
      />

      <SettingsLayouts.Body>
        <AdminListHeader
          hasItems={hasPages}
          searchQuery={search}
          onSearchQueryChange={setSearch}
          placeholder={t("list.search.placeholder")}
          emptyStateText={t("list.empty.description")}
        />
        {hasPages && (
          <Table
            items={shownPages}
            getRowId={(row) => row.artifact_id}
            columns={columns}
            pageSize={PAGE_SIZE}
            emptyState={
              <IllustrationContent
                illustration={SvgNoResult}
                title={t("table.noMatch.title")}
                description={t("table.noMatch.description")}
              />
            }
          />
        )}
      </SettingsLayouts.Body>

      <deleteModal.Provider>
        {deleteTarget && (
          <ConfirmationModalLayout
            icon={SvgTrash}
            title={t("deleteModal.title")}
            onClose={() => deleteModal.toggle(false)}
            submit={
              <Button
                variant="danger"
                onClick={async () => {
                  deleteModal.toggle(false);
                  await handleDelete(deleteTarget);
                }}
              >
                {t("deleteModal.submit.label")}
              </Button>
            }
          >
            <Text as="p" color="text-03">
              {richNodes(
                t.rich("deleteModal.description", {
                  name: publishedFileLabel(deleteTarget),
                  owner: deleteTarget.owner_email,
                  strong: nameTag,
                })
              )}
            </Text>
          </ConfirmationModalLayout>
        )}
      </deleteModal.Provider>
    </SettingsLayouts.Root>
  );
}
