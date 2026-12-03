"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button, type TableColumn } from "@opal/components";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import {
  ConfirmationModalLayout,
  Content,
  IllustrationContent,
  Section,
  toast,
} from "@opal/layouts";
import { SvgPlug, SvgXCircle } from "@opal/icons";
import { SvgUnPlugged } from "@opal/illustrations";
import {
  useNavigation,
  useParams,
  usePathname,
  useSearchParams,
} from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useScreenSize } from "@opal/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import {
  useAdminIntegrations,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import { deleteIntegration } from "@/lib/integrations/svc";
import type {
  AdminIntegration,
  IntegrationKind,
} from "@/lib/integrations/types";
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
import { useListCrumb } from "@/sections/customize/useListCrumb";
import AddIntegrationForm, {
  parseAddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import IntegrationDetailPage from "@/sections/integrations/IntegrationDetailPage";
import IntegrationInstallSetting from "@/sections/integrations/IntegrationInstallSetting";
import RequestedIntegrations, {
  useRequestedServers,
} from "@/sections/integrations/RequestedIntegrations";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import { AdminListLayout } from "@/sections/customize/CustomizeList";

import { useIntegrationStateReason } from "@/sections/customize/IntegrationAccessControls";

/** The admin list of integrations. An integration and the add form are
 * subpages in its place, from the URL. */
export default function IntegrationsPage() {
  const t = useTranslations("admin.integrations");
  const listCrumb = useListCrumb("integrations");
  const locale = useLocale();
  const navigation = useNavigation();
  const params = useParams<{ integrationId?: string }>();
  const searchParams = useSearchParams();
  const openId = parsePositiveId(params.integrationId);
  const addStart = usePathname().endsWith("/new")
    ? parseAddIntegrationStart(searchParams)
    : null;
  const toList = () => navigation.go(ADMIN_ROUTES.INTEGRATIONS.path);
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const canCreate = isGlobalHolder || isScopedManager;
  const { data, error, isLoading } = useAdminIntegrations();
  const hasAny = (data?.length ?? 0) > 0;
  const [query, setQuery] = useState("");
  // The open kind, "requested", or null for all.
  const [kind, setKind] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    new Set()
  );
  const [confirmUninstall, setConfirmUninstall] = useState(false);
  const [uninstalling, setUninstalling] = useState(false);
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const bulkCopy = useTranslations("admin.integrations.bulk");
  const moreCopy = useTranslations("skills.bulk");
  const overviewCopy = useTranslations("admin.integrations.detail.overview");
  const filterCopy = useTranslations("admin.integrations.filters");
  const { isMobile } = useScreenSize();

  const search = query.trim().toLocaleLowerCase();
  // One search bar for the integrations and the Requested servers.
  // A search clears the selection, as on the Skills and Plugins pages, so
  // the count never includes rows the search hides.
  const searchBar = {
    value: query,
    onChange: (next: string) => {
      setQuery(next);
      setSelectedIds(new Set());
    },
    placeholder: t("search"),
  };
  const requested = useRequestedServers(search);
  const requestedCopy = useTranslations("admin.integrations.requested");
  const integrations = sortIntegrations(data ?? [], locale).filter(
    (integration) =>
      (kind === null || integration.kind === kind) &&
      `${integration.name} ${integration.description ?? ""}`
        .toLocaleLowerCase()
        .includes(search)
  );

  const installColumn: TableColumn<AdminIntegration>[] = [
    {
      kind: "display",
      id: "installation",
      title: t("columns.installation"),
      width: { weight: 12 },
      cell: (row) => (
        <Section
          height="auto"
          alignItems="stretch"
          onClick={(event) => event.stopPropagation()}
        >
          <IntegrationInstallSetting quiet integration={row} />
        </Section>
      ),
    },
  ];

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
    if (done > 0) toast.success(bulkCopy("deleted", { count: done }));
    if (failed.length > 0)
      toast.error(bulkCopy("deleteFailure", { count: failed.length }));
    setSelectedIds(new Set());
    setConfirmUninstall(false);
    setUninstalling(false);
  }

  const columns: TableColumn<AdminIntegration>[] = [
    {
      kind: "qualifier",
      selectLabel: (row) => t("select", { name: row.name }),
      canSelect: (row) => row.can_delete,
    },
    {
      kind: "data",
      field: "name",
      title: t("columns.name"),
      weight: 40,
      truncate: true,
      cell: (_name, row) => <IntegrationName integration={row} />,
    },
    ...(isMobile ? [] : installColumn),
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

  // An integration and the add form are subpages in place of the list.
  if (openId !== null)
    return <IntegrationDetailPage key={openId} integrationId={openId} />;
  if (addStart)
    return (
      <AddIntegrationForm
        key={searchParams.toString()}
        from="admin"
        start={addStart}
        onClose={toList}
        page={{ trail: [listCrumb], icon: SvgPlug }}
      />
    );

  return (
    <AdminListLayout
      icon={ADMIN_ROUTES.INTEGRATIONS.icon}
      tab="integrations"
      description={t("description")}
      sources={[
        { value: "mcp", title: filterCopy("mcp") },
        { value: "api", title: filterCopy("api") },
        // The MCP servers that plugins need, in the same table.
        ...(requested.total > 0 || requested.failed || kind === "requested"
          ? [
              {
                value: "requested",
                title: requested.failed
                  ? requestedCopy("title")
                  : requestedCopy("titleCount", { count: requested.total }),
              },
            ]
          : []),
      ]}
      source={kind}
      onSource={(next) => {
        setKind(next);
        setSelectedIds(new Set());
      }}
      controls={canCreate && <AddIntegrationMenu from="admin" />}
      loading={isLoading}
      error={error ? t("loadFailed") : false}
    >
      {kind === "requested" ? (
        <RequestedIntegrations requested={requested} search={searchBar} />
      ) : (
        <AdminTable
          label={t("title")}
          items={integrations}
          columns={columns}
          search={searchBar}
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
                  title: overviewCopy("delete.label"),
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
          title={bulkCopy("deleteTitle", { count: selected.length })}
          onClose={uninstalling ? undefined : () => setConfirmUninstall(false)}
          submit={
            <Button
              variant="danger"
              disabled={uninstalling}
              onClick={() => void uninstallSelected()}
            >
              {overviewCopy("delete.confirm")}
            </Button>
          }
        >
          {overviewCopy("delete.confirmDescription")}
        </ConfirmationModalLayout>
      )}
    </AdminListLayout>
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
        (integration.enabled ? stateReason(integration) : null) ??
        (integration.description ||
          (integration.access.owner_email
            ? t("ownedBy", { owner: integration.access.owner_email })
            : undefined))
      }
    />
  );
}
