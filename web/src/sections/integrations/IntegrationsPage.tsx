"use client";

import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Badge,
  Button,
  MessageCard,
  type DropdownMenuItem,
  type TableCellValue,
  type TableColumn,
} from "@opal/components";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import {
  ConfirmationModalLayout,
  IllustrationContent,
  Section,
  toast,
} from "@opal/layouts";
import {
  SvgCheck,
  SvgChevronLeft,
  SvgTrash,
  SvgUsers,
  SvgXCircle,
} from "@opal/icons";
import { SvgUnPlugged } from "@opal/illustrations";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import { useScreenSize } from "@opal/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import {
  useAdminIntegrations,
  useIntegrationCatalog,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import {
  deleteIntegration,
  setIntegrationAvailability,
} from "@/lib/integrations/svc";
import type {
  AdminIntegration,
  CatalogIntegrationView,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import { setUpCatalogEntryHref } from "@/lib/customize/paths";
import {
  canSetUpCatalogEntry,
  integrationDetailHref,
  parsePositiveId,
  sortIntegrations,
} from "@/lib/integrations/utils";
import {
  integrationLogo,
  catalogLogo,
} from "@/sections/integrations/integrationLogo";
import {
  useIntegrationStateCopy,
  useKindBadge,
} from "@/sections/integrations/integrationLabels";
import AddIntegrationMenu from "@/sections/integrations/AddIntegrationMenu";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";
import { usePlaygroundCaps } from "@/lib/playground/hooks";
import AddIntegrationPage from "@/sections/integrations/AddIntegrationPage";
import IntegrationDetailPage from "@/sections/integrations/IntegrationDetailPage";
import IntegrationAccessSetting, {
  useIntegrationPolicyOptions,
} from "@/sections/integrations/IntegrationAccessSetting";
import RequestedIntegrations, {
  useRequestedServers,
} from "@/sections/integrations/RequestedIntegrations";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import { AdminSourceFilter } from "@/sections/customize/AdminTable";
import { CustomizeEmpty } from "@/sections/customize/CustomizeList";

type AdminState = Parameters<
  ReturnType<typeof useIntegrationStateCopy>["adminLabel"]
>[0];

/** A row of the admin table: an integration, or a catalog entry that the
 * user can set up, with its access, or what it waits for. */
type Row = (
  | { integration: AdminIntegration; entry?: never }
  | { entry: CatalogIntegrationView; integration?: never }
) & { state: AdminState };

function rowId(row: Row): string {
  return row.integration
    ? String(row.integration.id)
    : `catalog:${row.entry.key}`;
}

/** Where a row's Needs setup goes: the configuration of an integration, or
 * the setup page of a catalog entry. */
function setUpHref(row: Row) {
  return row.integration
    ? integrationDetailHref(
        row.integration.id,
        row.integration.setup_reason !== null ? "configuration" : undefined
      )
    : setUpCatalogEntryHref(row.entry.key);
}

/** The admin list of integrations. An integration and the add form are
 * subpages in its place, from the URL. */
export default function IntegrationsPage() {
  const t = useTranslations("admin.integrations");
  const detailCopy = useTranslations("customize.detail");
  const listCrumb = useListCrumb("integrations");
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
  const catalog = useIntegrationCatalog(canCreate);
  const [query, setQuery] = useState("");
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    new Set()
  );
  const [confirmUninstall, setConfirmUninstall] = useState(false);
  const [busy, setBusy] = useState(false);
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const moreCopy = useTranslations("skills.bulk");
  const accessCopy = useTranslations("admin.integrations.access");
  const accessOptions = useIntegrationPolicyOptions();
  const stateCopy = useIntegrationStateCopy();
  const kindBadge = useKindBadge("mcp_server");
  const { isMobile } = useScreenSize();

  const search = query.trim().toLocaleLowerCase();
  // One search bar for the integrations and the Requested servers.
  const searchBar = {
    value: query,
    onChange: setQuery,
    placeholder: t("search"),
  };
  const requested = useRequestedServers(search);
  // The kind in the table's filter, or null for all.
  const [kind, setKind] = useState<string | null>(null);
  // The MCP servers that plugins need replace the table, from a header
  // button with their count.
  const [showRequested, setShowRequested] = useState(false);
  const hasRequested = requested.total > 0 || requested.failed;
  const integrations = sortIntegrations(data ?? [], locale).filter(
    (integration) =>
      (kind === null || integration.kind === kind) &&
      `${integration.name} ${integration.description ?? ""}`
        .toLocaleLowerCase()
        .includes(search)
  );

  const selected = integrations.filter((row) =>
    selectedIds.has(String(row.id))
  );
  // As on a row: only an organization-wide manager sets the access, and
  // only of an integration whose setup is done.
  const canSetAccess = (integration: AdminIntegration) =>
    isGlobalHolder &&
    integration.can_manage &&
    integration.setup_reason === null;
  // One table: every integration, then each catalog entry that the
  // organization has no shared integration of yet, as Needs setup. A
  // private one does not count. Browse the directory sets up an entry again.
  const sharedKeys = new Set(
    (data ?? [])
      .filter((integration) => integration.state !== "off")
      .map((integration) => integration.catalog_key)
  );
  const rows: Row[] = [
    ...integrations.map((integration) => ({
      integration,
      state:
        integration.setup_reason === null
          ? integration.state
          : stateCopy.adminSetupState(integration),
    })),
    ...(catalog.data ?? [])
      .filter(
        (entry) =>
          canSetUpCatalogEntry(entry, "admin") &&
          !sharedKeys.has(entry.key) &&
          kind !== "api" &&
          `${entry.name} ${entry.description}`
            .toLocaleLowerCase()
            .includes(search)
      )
      .map((entry) => ({ entry, state: "needs_setup" as const })),
  ];
  const hasAny =
    (data ?? []).length > 0 ||
    (catalog.data ?? []).some((entry) => canSetUpCatalogEntry(entry, "admin"));
  // A search or filter keeps only the selected rows that stay visible.
  const rowKey = rows.map(rowId).join();
  useEffect(() => {
    const visible = new Set(rowKey.split(","));
    setSelectedIds((current) =>
      [...current].every((id) => visible.has(id))
        ? current
        : new Set([...current].filter((id) => visible.has(id)))
    );
  }, [rowKey]);

  async function uninstallSelected() {
    setBusy(true);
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
    setBusy(false);
  }

  async function setSelectedAccess(state: IntegrationAvailability) {
    const targets = selected.filter(
      (integration) => integration.state !== state
    );
    if (targets.length === 0) return;
    setBusy(true);
    const results = await Promise.allSettled(
      targets.map((integration) =>
        setIntegrationAvailability(integration.id, {
          state,
          group_settings: [],
          added_user_ids: [],
          removed_user_ids: [],
        })
      )
    );
    await refreshIntegrationLists();
    const failedIds = targets.flatMap((integration, index) =>
      results[index]?.status === "rejected" ? [String(integration.id)] : []
    );
    const done = targets.length - failedIds.length;
    if (done > 0) toast.success(t("bulk.accessSaved", { count: done }));
    if (failedIds.length > 0)
      toast.error(t("bulk.accessFailure", { count: failedIds.length }));
    // The rows that failed stay selected to try again.
    setSelectedIds(new Set(failedIds));
    setBusy(false);
  }

  const selectedState = selected.every(
    (integration) => integration.state === selected[0]?.state
  )
    ? selected[0]?.state
    : undefined;
  const accessItem: DropdownMenuItem = {
    kind: "action",
    id: "access",
    icon: SvgUsers,
    title: accessCopy("title"),
    description:
      selectedState === undefined
        ? undefined
        : stateCopy.adminLabel(selectedState),
    disabled: !selected.every(canSetAccess),
    onSelect: (views) =>
      views.push({
        items: [
          {
            kind: "action",
            id: "back",
            icon: SvgChevronLeft,
            title: accessCopy("title"),
            onSelect: (back) => back.pop(),
          },
          ...accessOptions.map(
            (option): DropdownMenuItem => ({
              kind: "action",
              id: `access-${option.value}`,
              icon: option.value === selectedState ? SvgCheck : undefined,
              title: option.title,
              description: option.description,
              onSelect: () => void setSelectedAccess(option.value),
            })
          ),
        ],
      }),
  };

  const columns: TableColumn<Row>[] = [
    {
      kind: "qualifier",
      selectLabel: (row) =>
        t("select", {
          name: row.integration ? row.integration.name : row.entry.name,
        }),
      // A row is selectable for any bulk action it allows: Access or Delete.
      selectDisabledReason: (row) =>
        !row.integration
          ? t("selectReason.catalogEntry")
          : row.integration.can_delete || canSetAccess(row.integration)
            ? null
            : !row.integration.can_manage
              ? t("selectReason.notManaged")
              : isGlobalHolder
                ? accessCopy("needsSetup")
                : t("selectReason.onyxProvided"),
    },
    {
      kind: "data",
      id: "name",
      title: t("columns.name"),
      value: (row) => (row.integration ? row.integration.name : row.entry.name),
      weight: 40,
      minWidth: 200,
      truncate: true,
      cell: (_name: TableCellValue, row: Row) =>
        row.integration ? (
          <IntegrationName integration={row.integration} />
        ) : (
          <AdminNameCell
            icon={catalogLogo(row.entry)}
            title={row.entry.name}
            badge={kindBadge}
            description={row.entry.description}
          />
        ),
    },
    ...(isMobile
      ? []
      : [
          {
            kind: "data" as const,
            id: "access",
            title: t("columns.access"),
            value: (row: Row) => stateCopy.adminLabel(row.state),
            weight: 20,
            cell: (_state: TableCellValue, row: Row) => (
              <Section
                height="auto"
                alignItems="stretch"
                onClick={(event) => event.stopPropagation()}
              >
                {row.integration && row.integration.setup_reason === null ? (
                  <IntegrationAccessSetting integration={row.integration} />
                ) : row.entry || row.integration?.can_manage ? (
                  <Section
                    flexDirection="row"
                    justifyContent="start"
                    height="auto"
                  >
                    {/* The state is the one control: it opens the setup. */}
                    <Button
                      size="md"
                      prominence="tertiary"
                      onClick={() => navigation.go(setUpHref(row))}
                    >
                      {stateCopy.adminLabel(row.state)}
                    </Button>
                  </Section>
                ) : (
                  // A user who cannot set it up gets the state alone.
                  <Section
                    flexDirection="row"
                    justifyContent="start"
                    height="auto"
                  >
                    <Badge {...stateCopy.adminBadge(row.state)} />
                  </Section>
                )}
              </Section>
            ),
          },
        ]),
    {
      kind: "actions",
      showColumnVisibility: false,
      cell: (row) =>
        row.integration && (
          <IntegrationAdminMenu
            integration={row.integration}
            onOpen={() =>
              row.integration &&
              navigation.go(integrationDetailHref(row.integration.id))
            }
          />
        ),
    },
  ];

  if (openId !== null)
    return <IntegrationDetailPage key={openId} integrationId={openId} />;
  // A malformed id matches no integration.
  if (params.integrationId !== undefined)
    return (
      <CustomizePanel
        trail={[listCrumb]}
        title=""
        loading={false}
        error={false}
        notFound={detailCopy("notFoundMessage", { kind: "integration" })}
      />
    );
  if (openAdd) return <AddIntegrationPage />;

  return (
    <CustomizeLayout
      tab="integrations"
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
      // The empty state waits for the catalog: an entry to set up is a row.
      loading={isLoading || (!showRequested && !hasAny && catalog.isLoading)}
      error={error ? t("loadFailed") : false}
    >
      {canCreate && <PlaygroundCapsNotice caps={caps} kind="integrations" />}
      {!showRequested && catalog.error && (
        <MessageCard
          variant="error"
          title={t("catalog.loadFailed")}
          rightChildren={
            <Button
              prominence="secondary"
              onClick={() => void catalog.mutate()}
            >
              {t("catalog.retry")}
            </Button>
          }
        />
      )}
      {showRequested ? (
        <RequestedIntegrations requested={requested} search={searchBar} />
      ) : !hasAny && !isLoading ? (
        <CustomizeEmpty
          illustration={SvgUnPlugged}
          title={t("empty.title")}
          description={t("empty.description")}
          action={
            canCreate && (
              <Section
                flexDirection="row"
                justifyContent="center"
                gap={2}
                height="auto"
                wrap
              >
                <AddIntegrationMenu from="admin" inline />
              </Section>
            )
          }
        />
      ) : (
        <>
          <AdminTable
            label={t("title")}
            items={rows}
            columns={columns}
            search={searchBar}
            filters={[
              <AdminSourceFilter
                key="kind"
                label={t("filters.label")}
                allLabel={t("filters.all")}
                value={kind}
                options={[
                  { value: "mcp", title: t("filters.mcp") },
                  { value: "api", title: t("filters.api") },
                ]}
                onChange={setKind}
              />,
            ]}
            selectionBehavior="multi-select"
            values={selectedIds}
            onSelectionChange={setSelectedIds}
            actions={
              selected.length > 0 && (
                <MoreMenu
                  label={moreCopy("moreActions")}
                  disabled={busy}
                  items={[
                    ...(isGlobalHolder ? [accessItem] : []),
                    {
                      kind: "group",
                      items: [
                        {
                          kind: "action",
                          id: "delete",
                          icon: SvgTrash,
                          title: t("detail.overview.delete.label"),
                          danger: true,
                          disabled: selected.some(
                            (integration) => !integration.can_delete
                          ),
                          onSelect: () => setConfirmUninstall(true),
                        },
                      ],
                    },
                  ]}
                />
              )
            }
            getRowId={rowId}
            getRowLabel={(row) =>
              t("open", {
                name: row.integration ? row.integration.name : row.entry.name,
              })
            }
            onRowClick={(row) => navigation.go(setUpHref(row))}
            emptyState={
              <IllustrationContent
                illustration={SvgUnPlugged}
                title={t("empty.noResults")}
                description={t("empty.noResultsDescription")}
              />
            }
          />
        </>
      )}
      {confirmUninstall && (
        <ConfirmationModalLayout
          icon={SvgXCircle}
          color="error"
          title={t("bulk.deleteTitle", { count: selected.length })}
          onClose={busy ? undefined : () => setConfirmUninstall(false)}
          submit={
            <Button
              variant="danger"
              disabled={busy}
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
  const stateCopy = useIntegrationStateCopy();
  const kindBadge = useKindBadge(integration.shape);
  return (
    <AdminNameCell
      icon={integrationLogo(integration)}
      title={integration.name}
      badge={kindBadge}
      description={
        stateCopy.adminReason(integration) ??
        (integration.description || undefined)
      }
    />
  );
}
