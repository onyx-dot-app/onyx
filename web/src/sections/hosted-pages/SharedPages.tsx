"use client";

import { useEffect, useLayoutEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import type {
  PaginatedReturnSharedHostedPage,
  SharedHostedPage,
} from "@onyx-ai/shared/api";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { Table, Text, type TableColumn } from "@opal/components";
import { SvgFiles } from "@opal/icons";
import { SvgEmpty, SvgNoAccess } from "@opal/illustrations";
import {
  Content,
  IllustrationContent,
  PageCenter,
  SettingsLayouts,
} from "@opal/layouts";
import { NavLink, useNavigation } from "@opal/navigation";
import { timeAgo } from "@opal/time";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { useHostedPageRoleLabel } from "@/lib/hostedPages/hooks";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

const PAGE_SIZE = 25;

/** The hosted pages of other users that are shared with the user, latest
 * change first, each a link to the page. The server pages the list. */
export default function SharedPages() {
  const t = useTranslations("chat.hostedPage");
  const locale = useLocale();
  const navigation = useNavigation();
  const roleLabel = useHostedPageRoleLabel();
  const settings = useSettings();
  const enabled = settings.hosted_pages_enabled ?? false;
  const title = t("sharedList.title");
  // The tab reads as a hosted page's does: the name, then the app's.
  useLayoutEffect(() => {
    document.title = `${title} | ${settings.appName}`;
  }, [title, settings.appName]);
  const [pageNum, setPageNum] = useState(0);
  const [tableKey, setTableKey] = useState(0);
  const { data, error, isLoading } = useSWR<
    PaginatedReturnSharedHostedPage,
    Error
  >(
    enabled ? SWR_KEYS.sharedHostedPages(pageNum, PAGE_SIZE) : null,
    errorHandlingFetcher,
    // The rows of the last page stay while the next one loads.
    { keepPreviousData: true }
  );

  // The table keeps its own page number, so a list that got shorter than
  // the shown page starts the table again.
  const pastEnd = !!data && data.items.length === 0 && pageNum > 0;
  useEffect(() => {
    if (!pastEnd) return;
    setPageNum(0);
    setTableKey((key) => key + 1);
  }, [pastEnd]);

  const secondary = (text: string) => (
    <Text as="span" font="secondary-body" color="text-03">
      {text}
    </Text>
  );
  // The server gives the order, latest change first, so no column sorts.
  const columns: TableColumn<SharedHostedPage>[] = [
    {
      kind: "data",
      id: "page",
      value: (row) => publishedFileLabel(row),
      title: t("sharedList.columns.page.header"),
      weight: 36,
      sortable: false,
      cell: (_value: unknown, row: SharedHostedPage) => (
        <NavLink href={hostedPagePath(row.artifact_id)}>
          <Content
            font="main-ui-action"
            title={publishedFileLabel(row)}
            titleMaxLines={1}
            description={
              row.title?.trim() ? stripBidiControls(row.name) : undefined
            }
            descriptionMaxLines={1}
          />
        </NavLink>
      ),
    },
    {
      kind: "data",
      field: "owner_email",
      title: t("sharedList.columns.owner.header"),
      weight: 30,
      sortable: false,
      cell: (email) => secondary(email),
    },
    {
      kind: "data",
      field: "role",
      title: t("sharedList.columns.role.header"),
      weight: 16,
      sortable: false,
      cell: (role) => secondary(roleLabel(role)),
    },
    {
      kind: "data",
      field: "updated_at",
      title: t("sharedList.columns.updated.header"),
      weight: 18,
      sortable: false,
      cell: (updatedAt) => secondary(timeAgo(updatedAt, locale) ?? "—"),
    },
  ];

  return (
    <SettingsLayouts.Root
      loading={settings.isLoading || (enabled && !data)}
      error={
        error
          ? (fetchErrorDetail(error) ?? t("sharedList.error.description"))
          : false
      }
    >
      <SettingsLayouts.Header
        icon={SvgFiles}
        title={title}
        description={t("sharedList.description")}
        back={{ title: t("homeButton.tooltip"), href: "/app" }}
        divider
      />
      <SettingsLayouts.Body>
        {!enabled ? (
          <PageCenter>
            <IllustrationContent
              illustration={SvgNoAccess}
              title={t("sharedList.off.title")}
              description={t("sharedList.off.description")}
            />
          </PageCenter>
        ) : data?.total_items === 0 ? (
          <PageCenter>
            <IllustrationContent
              illustration={SvgEmpty}
              title={t("sharedList.empty.title")}
              description={t("sharedList.empty.description")}
            />
          </PageCenter>
        ) : (
          <Table
            key={tableKey}
            label={title}
            items={data?.items ?? []}
            columns={columns}
            getRowId={(row) => row.artifact_id}
            pageSize={PAGE_SIZE}
            serverSide={{
              totalItems: data?.total_items ?? 0,
              isLoading,
              onPaginationChange: (pageIndex) => setPageNum(pageIndex),
              onSortingChange: () => undefined,
              onQueryChange: () => undefined,
            }}
            onRowClick={(row) => navigation.go(hostedPagePath(row.artifact_id))}
            getRowLabel={(row) =>
              t("sharedList.openRow.label", { name: publishedFileLabel(row) })
            }
          />
        )}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
