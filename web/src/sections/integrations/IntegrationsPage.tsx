"use client";

import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button, type TableColumn } from "@opal/components";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import {
  ConfirmationModalLayout,
  IllustrationContent,
  Section,
  toast,
} from "@opal/layouts";
import { SvgXCircle } from "@opal/icons";
import { SvgUnPlugged } from "@opal/illustrations";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useScreenSize } from "@opal/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import {
  useAdminIntegrations,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import { deleteIntegration } from "@/lib/integrations/svc";
import type { AdminIntegration } from "@/lib/integrations/types";
import {
  integrationDetailHref,
  parsePositiveId,
  sortIntegrations,
} from "@/lib/integrations/utils";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import {
  useIntegrationLabels,
  useKindBadge,
} from "@/sections/integrations/integrationLabels";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";
import { usePlaygroundCaps } from "@/lib/playground/hooks";
import AddIntegrationPage from "@/sections/integrations/AddIntegrationPage";
import IntegrationDetailPage from "@/sections/integrations/IntegrationDetailPage";
import IntegrationInstallSetting from "@/sections/integrations/IntegrationInstallSetting";
import RequestedIntegrations, {
  useRequestedServers,
} from "@/sections/integrations/RequestedIntegrations";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import { AdminSourceFilter } from "@/sections/customize/AdminTable";
import GroupFilter, { useGroupFilter } from "@/sections/skills/GroupFilter";
import { useIntegrationStateReason } from "@/sections/customize/IntegrationAccessControls";

/** The admin list of integrations. An integration and the add form are
 * subpages in its place, from the URL. */
export default function IntegrationsPage() {
  const t = useTranslations("admin.integrations");
  const locale = useLocale();
  const navigation = useNavigation();
  const params = useParams<{ integrationId?: string }>();
  const openId = parsePositiveId(params.integrationId);
  const openAdd = usePathname().endsWith("/new");
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const canCreate = isGlobalHolder || isScopedManager;
  const { caps } = usePlaygroundCaps();
  const { data, error, isLoading } = useAdminIntegrations();
  const hasAny = (data?.length ?? 0) > 0;
  const [query, setQuery] = useState("");
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    new Set()
  );
  const [confirmUninstall, setConfirmUninstall] = useState(false);
  const [uninstalling, setUninstalling] = useState(false);
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const moreCopy = useTranslations("skills.bulk");
  const { isMobile } = useScreenSize();

  const search = query.trim().toLocaleLowerCase();
  // One search bar for the integrations and the Requested servers. A search
  // clears the selection, so the count never includes hidden rows.
  const searchBar = {
    value: query,
    onChange: (next: string) => {
      setQuery(next);
      setSelectedIds(new Set());
    },
    placeholder: t("search"),
  };
  const requested = useRequestedServers(search);
  // The kind and group in the table's filters, or null for all.
  const [kind, setKind] = useState<string | null>(null);
  const [group, setGroup] = useState<number | null>(null);
  // The MCP servers that plugins need replace the table, from a header
  // button with their count.
  const [showRequested, setShowRequested] = useState(false);
  const hasRequested = requested.total > 0 || requested.failed;
  const fromKind = sortIntegrations(data ?? [], locale).filter(
    (integration) => kind === null || integration.kind === kind
  );
  const groupFilter = useGroupFilter(fromKind, group);
  const activeGroup = groupFilter.active;
  useEffect(() => {
    if (activeGroup !== group) setGroup(activeGroup);
  }, [activeGroup, group]);
  const integrations = fromKind
    .filter(groupFilter.matches)
    .filter((integration) =>
      `${integration.name} ${integration.description ?? ""} ${(integration.group_summaries ?? []).map((summary) => summary.group_name).join(" ")}`
        .toLocaleLowerCase()
        .includes(search)
    );

  const selected = integrations.filter((row) =>
    selectedIds.has(String(row.id))
  );

  async function uninstallSelected() {
    setUninstalling(true);
    const results = await Promise.allSettled(
      selected.map((row) => deleteIntegration(row.id))
    );
    await refreshIntegrationLists();
    const failed = results.filter((result) => result.status === "rejected");
    const done = results.length - failed.length;
    if (done > 0) toast.success(t("bulk.deleted", { count: done }));
    if (failed.length > 0)
      toast.error(t("bulk.deleteFailure", { count: failed.length }));
    setSelectedIds(new Set());
    setConfirmUninstall(false);
    setUninstalling(false);
  }

  const columns: TableColumn<AdminIntegration>[] = [
    {
      kind: "qualifier",
      selectLabel: (row) => t("select", { name: row.name }),
      // The only bulk action is delete.
      selectDisabledReason: (row) =>
        row.can_delete
          ? null
          : row.can_manage
            ? t("selectReason.onyxProvided")
            : t("selectReason.notManaged"),
    },
    {
      kind: "data",
      field: "name",
      title: t("columns.name"),
      weight: 40,
      truncate: true,
      cell: (_name, row) => <IntegrationName integration={row} />,
    },
    ...(isMobile
      ? []
      : [
          {
            kind: "display" as const,
            id: "installation",
            title: t("columns.installation"),
            width: { weight: 12 },
            cell: (row: AdminIntegration) => (
              <Section
                height="auto"
                alignItems="stretch"
                onClick={(event) => event.stopPropagation()}
              >
                <IntegrationInstallSetting integration={row} />
              </Section>
            ),
          },
        ]),
    {
      kind: "actions",
      showColumnVisibility: false,
      showSorting: false,
      cell: (row) => (
        <IntegrationAdminMenu
          integration={row}
          onOpen={() => navigation.go(integrationDetailHref(row.id))}
        />
      ),
    },
  ];

  if (openId !== null)
    return <IntegrationDetailPage key={openId} integrationId={openId} />;
  if (openAdd) return <AddIntegrationPage />;

  return (
    <CustomizeLayout
      icon={ADMIN_ROUTES.INTEGRATIONS.icon}
      tab="integrations"
      description={t("description")}
      controls={
        <>
          {(hasRequested || showRequested) && (
            <Button
              prominence={showRequested ? "primary" : "secondary"}
              aria-pressed={showRequested}
              onClick={() => {
                setShowRequested((open) => !open);
                setSelectedIds(new Set());
              }}
            >
              {requested.failed
                ? t("requested.title")
                : t("requested.titleCount", { count: requested.total })}
            </Button>
          )}
          {canCreate && <AddIntegrationMenu from="admin" />}
        </>
      }
      loading={isLoading}
      error={error ? t("loadFailed") : false}
    >
      {canCreate && <PlaygroundCapsNotice caps={caps} kind="integrations" />}
      {showRequested ? (
        <RequestedIntegrations requested={requested} search={searchBar} />
      ) : (
        <AdminTable
          label={t("title")}
          items={integrations}
          columns={columns}
          search={searchBar}
          filters={
            <>
              <AdminSourceFilter
                label={t("filters.label")}
                allLabel={t("filters.all")}
                value={kind}
                options={[
                  { value: "mcp", title: t("filters.mcp") },
                  { value: "api", title: t("filters.api") },
                ]}
                onChange={(next) => {
                  setKind(next);
                  setSelectedIds(new Set());
                }}
              />
              {groupFilter.groups.length > 0 && (
                <GroupFilter
                  filter={groupFilter}
                  disabled={uninstalling}
                  onChange={(next) => {
                    setGroup(next);
                    setSelectedIds(new Set());
                  }}
                />
              )}
            </>
          }
          selectionBehavior="multi-select"
          values={selectedIds}
          onSelectionChange={setSelectedIds}
          actions={
            <MoreMenu
              label={moreCopy("moreActions")}
              disabled={selected.length === 0 || uninstalling}
              items={[
                {
                  kind: "action",
                  id: "uninstall",
                  icon: SvgXCircle,
                  title: t("detail.overview.delete.label"),
                  danger: true,
                  onSelect: () => setConfirmUninstall(true),
                },
              ]}
            />
          }
          getRowId={(row) => String(row.id)}
          getRowLabel={(row) => t("open", { name: row.name })}
          onRowClick={(row) => navigation.go(integrationDetailHref(row.id))}
          emptyState={
            <IllustrationContent
              illustration={SvgUnPlugged}
              title={hasAny ? t("empty.noResults") : t("empty.title")}
              description={
                hasAny
                  ? t("empty.noResultsDescription")
                  : t("empty.description")
              }
            />
          }
        />
      )}
      {confirmUninstall && (
        <ConfirmationModalLayout
          icon={SvgXCircle}
          color="error"
          title={t("bulk.deleteTitle", { count: selected.length })}
          onClose={uninstalling ? undefined : () => setConfirmUninstall(false)}
          submit={
            <Button
              variant="danger"
              disabled={uninstalling}
              onClick={() => void uninstallSelected()}
            >
              {t("detail.overview.delete.confirm")}
            </Button>
          }
        >
          {t("detail.overview.delete.confirmDescription")}
        </ConfirmationModalLayout>
      )}
    </CustomizeLayout>
  );
}

interface IntegrationNameProps {
  integration: AdminIntegration;
}

function IntegrationName({ integration }: IntegrationNameProps) {
  const t = useTranslations("admin.integrations");
  const labels = useIntegrationLabels();
  const stateReason = useIntegrationStateReason();
  const kindBadge = useKindBadge(integration.shape);
  const status = labels.status(integration);
  return (
    <AdminNameCell
      icon={integrationLogo(integration)}
      title={integration.name}
      badge={
        status.color === "success"
          ? kindBadge
          : [kindBadge, { ...status, size: 5 }]
      }
      description={
        stateReason(integration) ??
        (integration.description ||
          (integration.access.owner_email
            ? t("ownedBy", { owner: integration.access.owner_email })
            : undefined))
      }
    />
  );
}
