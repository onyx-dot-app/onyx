"use client";

import { useState, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import type { AdminHostedPage } from "@onyx-ai/shared/api";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import {
  Button,
  Card,
  InputSingleSelect,
  InputSwitch,
  MessageCard,
  OnyxLoader,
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
  InputHorizontal,
  Section,
  SettingsLayouts,
  toast,
} from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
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
import { useSettings } from "@/lib/settings/hooks";
import { updateAdminSettings } from "@/lib/settings/svc";
import type { Settings } from "@/lib/settings/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import AdminListHeader from "@/sections/admin/AdminListHeader";

const PAGE_SIZE = 10;
const route = ADMIN_ROUTES.ARTIFACTS;
const RETENTION_PRESET_DAYS = [30, 60, 90, 180, 365];
const RETENTION_DEFAULT_DAYS = 90;

/** The workspace's settings for hosted pages. Each control saves only its
 * own field. */
function HostedPageSettings() {
  const t = useTranslations("admin.chatPreferences");
  const tInputSelect = useTranslations("common.inputSelect");
  const navigation = useNavigation();
  const { mutate } = useSWRConfig();
  const settings = useSettings();
  const enabled = settings.hosted_pages_enabled ?? false;
  const retentionDays =
    settings.hosted_page_retention_days ?? RETENTION_DEFAULT_DAYS;
  // A period that the API saved outside the presets shows as its own option.
  const retentionOptions = [
    ...new Set([...RETENTION_PRESET_DAYS, retentionDays]),
  ]
    .sort((a, b) => a - b)
    .map((days) => ({
      value: String(days),
      title: t("hostedPages.retention.days", { days }),
    }));

  async function save(updates: Partial<Settings>) {
    try {
      await updateAdminSettings(updates);
      navigation.refresh();
      await mutate(SWR_KEYS.settings);
    } catch {
      toast.error(t("toasts.settingsUpdateFailed"));
    }
  }

  return (
    <Card border="solid" rounding={4}>
      <Section alignItems="stretch">
        <InputHorizontal
          title={t("hostedPages.title")}
          description={t("hostedPages.description")}
          withLabel
        >
          <InputSwitch
            checked={enabled}
            onCheckedChange={(checked) => {
              void save({ hosted_pages_enabled: checked });
            }}
          />
        </InputHorizontal>
        {enabled && (
          <InputHorizontal
            title={t("hostedPages.retention.title")}
            description={t("hostedPages.retention.description")}
            withLabel
            responsive
          >
            <div className="w-full sm:w-60">
              <InputSingleSelect
                aria-label={t("hostedPages.retention.title")}
                value={String(retentionDays)}
                // A page always has a period, so a second pick of the
                // saved one clears nothing.
                defaultOption={String(RETENTION_DEFAULT_DAYS)}
                onValueChange={(value) => {
                  void save({ hosted_page_retention_days: Number(value) });
                }}
                placeholder={tInputSelect("placeholder.fallback")}
                options={retentionOptions}
              />
            </div>
          </InputHorizontal>
        )}
      </Section>
    </Card>
  );
}

/** Renders a name inside the confirmation sentence with emphasis. */
function nameTag(chunks: ReactNode) {
  return (
    <Text as="span" color="text-05">
      {richNodes(chunks)}
    </Text>
  );
}

/** The settings for hosted pages, and every hosted page of the workspace,
 * for an admin, who can delete a page. The list also shows while the setting
 * is off. */
export default function HostedPagesPage() {
  const t = useTranslations("admin.hostedPages");
  const tList = useTranslations("admin.chatPreferences.hostedPages.manage");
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
  // A target stays set on close so its modal stays mounted while it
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
      weight: 24,
      truncate: true,
      cell: (_value: unknown, row: AdminHostedPage) => (
        <Content
          font="main-ui-action"
          title={publishedFileLabel(row)}
          titleMaxLines={1}
          description={
            row.title?.trim() ? stripBidiControls(row.name) : undefined
          }
          descriptionMaxLines={1}
        />
      ),
    },
    {
      kind: "data",
      field: "owner_email",
      title: t("table.columns.owner.header"),
      weight: 18,
      cell: (email) => (
        <Text as="span" font="secondary-body" color="text-03">
          {email}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "published_at",
      title: t("table.columns.published.header"),
      weight: 12,
      cell: (publishedAt) => (
        <Text as="span" font="secondary-body" color="text-03">
          {timeAgo(publishedAt, locale) ?? ""}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "last_opened_at",
      title: t("table.columns.lastOpened.header"),
      weight: 12,
      cell: (lastOpenedAt) => (
        <Text as="span" font="secondary-body" color="text-03">
          {timeAgo(lastOpenedAt, locale) ?? t("table.neverOpened")}
        </Text>
      ),
    },
    {
      kind: "actions",
      cell: (row) => (
        <Section flexDirection="row" gap={0.5} width="fit" height="fit">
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
        </Section>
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
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        title={adminRouteTitle(route)}
        icon={route.icon}
        description={t("page.description")}
        divider
      />

      <SettingsLayouts.Body>
        <HostedPageSettings />
        <Section gap={3} alignItems="stretch">
          <Content
            font="main-content-emphasis"
            title={tList("title")}
            description={tList("description")}
          />
          {/* In the list's place, so the settings stay in reach. */}
          {error ? (
            <MessageCard
              variant="error"
              role="alert"
              title={t("page.error.description")}
            />
          ) : isLoading ? (
            <Section height="fit" padding={6}>
              <OnyxLoader />
            </Section>
          ) : (
            <>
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
            </>
          )}
        </Section>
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
