"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import useSWR from "swr";
import {
  Badge,
  Button,
  type DropdownMenuItem,
  type DropdownMenuRow,
  MessageCard,
  Text,
  type TableColumn,
  useCreateModal,
} from "@opal/components";
import { ConfirmationModalLayout, Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import {
  SvgArrowUpRight,
  SvgBlocks,
  SvgOrganization,
  SvgRefreshCw,
  SvgUserSync,
  SvgUsers,
  SvgXCircle,
} from "@opal/icons";
import { SvgGitHub, SvgOnyxLogo } from "@opal/logos";
import type { IconFunctionComponent } from "@opal/types";
import { searchItems } from "@/lib/customize/catalog";
import { originFilterValue } from "@/lib/customize/sources";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import {
  replaceMarketplaceLogin,
  setMarketplaceDefaultAccess,
  syncMarketplace,
} from "@/lib/marketplaces/api";
import {
  useMarketplaceTitle,
  type MarketplacesState,
} from "@/lib/marketplaces/hooks";
import type {
  MarketplaceDetail,
  MarketplaceSummary,
} from "@/lib/marketplaces/types";
import {
  MARKETPLACE_DEFAULT_POLICIES,
  ORGANIZATION_LIBRARY_POLICIES,
  marketplaceSource,
  marketplaceSyncState,
} from "@/lib/marketplaces/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { useCanCreatePlugins } from "@/lib/plugins/hooks";
import { setOrganizationLibraryDefaultAccess } from "@/lib/skills/api";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import type { OrganizationLibraryDefaultAccess } from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import MarketplaceDefaultAccessModal from "@/sections/marketplaces/MarketplaceDefaultAccessModal";
import { SYNC_STATE_COLOR } from "@/sections/marketplaces/MarketplaceSyncStatus";
import RemoveMarketplaceModal from "@/sections/marketplaces/RemoveMarketplaceModal";

/** Sync, default access, login and remove for the marketplaces a user manages.
 * Render `modals` once. A sync can add plugins, so it needs create:plugins. */
export function useMarketplaceActions(
  refresh: () => Promise<void>,
  onRemoved?: () => void
) {
  const canSync = useCanCreatePlugins();
  const t = useTranslations("plugins.marketplaces");
  const marketplaceTitle = useMarketplaceTitle();
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [defaultTarget, setDefaultTarget] = useState<MarketplaceSummary | null>(
    null
  );
  const [removeTarget, setRemoveTarget] = useState<MarketplaceSummary | null>(
    null
  );
  const [loginTarget, setLoginTarget] = useState<MarketplaceSummary | null>(
    null
  );
  const removeModal = useCreateModal();
  const loginModal = useCreateModal();

  async function act(
    row: MarketplaceSummary,
    call: (id: string) => Promise<MarketplaceDetail>,
    success: string,
    failure: string,
    warning?: (detail: MarketplaceDetail) => string | null
  ) {
    setBusy((current) => new Set(current).add(row.id));
    try {
      const detail = await call(row.id);
      await refresh();
      const caution = warning?.(detail) ?? null;
      if (caution) toast.warning(caution);
      else toast.success(success);
    } catch (caught) {
      toast.error(fetchErrorDetail(caught) ?? failure);
    } finally {
      setBusy((current) => {
        const next = new Set(current);
        next.delete(row.id);
        return next;
      });
    }
  }

  function syncNow(row: MarketplaceSummary) {
    void act(
      row,
      syncMarketplace,
      t("sync.requested", { name: marketplaceTitle(row) }),
      t("sync.failed")
    );
  }

  function remove(row: MarketplaceSummary) {
    setRemoveTarget(row);
    removeModal.toggle(true);
  }

  function replaceLogin(row: MarketplaceSummary) {
    loginModal.toggle(false);
    void act(
      row,
      replaceMarketplaceLogin,
      t("replaceLogin.done", { name: marketplaceTitle(row) }),
      t("replaceLogin.failed"),
      (detail) =>
        detail.login_has_github
          ? null
          : t("replaceLogin.doneWithoutGithub", {
              name: marketplaceTitle(row),
            })
    );
  }

  /** `besideButtons` leaves out Sync now and Remove, which then show as
   * buttons beside the menu. */
  function menu(
    row: MarketplaceSummary,
    besideButtons = false
  ): DropdownMenuItem[] {
    const disabled = busy.has(row.id);
    const items: DropdownMenuRow[] = [];
    if (!besideButtons && canSync)
      items.push({
        kind: "action",
        id: "sync",
        icon: SvgRefreshCw,
        title: t("sync.now"),
        disabled: disabled || row.syncing,
        onSelect: () => syncNow(row),
      });
    if (row.scope === "company")
      items.push({
        kind: "action",
        id: "default-access",
        icon: SvgUsers,
        title: t("defaultAccess.title"),
        disabled,
        onSelect: () => setDefaultTarget(row),
      });
    // The new login starts a sync, which the server refuses without
    // create:plugins.
    if (canSync)
      items.push({
        kind: "action",
        id: "replace-login",
        icon: SvgUserSync,
        title: t("replaceLogin.label"),
        description: t("replaceLogin.description"),
        disabled,
        onSelect: () => {
          setLoginTarget(row);
          loginModal.toggle(true);
        },
      });
    const groups: DropdownMenuItem[] =
      items.length > 0 ? [{ kind: "group", items }] : [];
    if (!besideButtons)
      groups.push({
        kind: "group",
        items: [
          {
            kind: "action",
            id: "remove",
            icon: SvgXCircle,
            title: t("remove.label"),
            danger: true,
            disabled,
            onSelect: () => remove(row),
          },
        ],
      });
    return groups;
  }

  const modals = (
    <>
      {defaultTarget && (
        <MarketplaceDefaultAccessModal
          name={defaultTarget.name}
          value={defaultTarget.default_installation_policy}
          levels={MARKETPLACE_DEFAULT_POLICIES}
          save={async (policy) => {
            await setMarketplaceDefaultAccess(defaultTarget.id, policy);
          }}
          onClose={() => setDefaultTarget(null)}
          onSaved={() => {
            setDefaultTarget(null);
            void refresh();
          }}
        />
      )}
      <removeModal.Provider>
        {removeTarget && (
          <RemoveMarketplaceModal
            marketplace={removeTarget}
            onClose={() => removeModal.toggle(false)}
            onRemoved={() => {
              removeModal.toggle(false);
              setRemoveTarget(null);
              void refresh();
              onRemoved?.();
            }}
          />
        )}
      </removeModal.Provider>
      <loginModal.Provider>
        {loginTarget && (
          <ConfirmationModalLayout
            icon={SvgUserSync}
            title={t("replaceLogin.confirmTitle", {
              name: marketplaceTitle(loginTarget),
            })}
            description={
              loginTarget.login_user
                ? t("replaceLogin.confirmDescription", {
                    email: loginTarget.login_user.email,
                  })
                : t("replaceLogin.confirmDescriptionNoLogin")
            }
            onClose={() => loginModal.toggle(false)}
            submit={
              <Button onClick={() => replaceLogin(loginTarget)}>
                {t("replaceLogin.label")}
              </Button>
            }
          />
        )}
      </loginModal.Provider>
    </>
  );

  return { busy, canSync, syncNow, remove, menu, modals };
}

/** The marketplaces that every organization has and no one adds, in the
 * order of the Plugins table's marketplace filter. */
const LIBRARY_KINDS = ["library", "upload", "builtin"] as const;

export type LibraryKind = (typeof LIBRARY_KINDS)[number];

/** How many plugins each library has. */
export type LibraryCounts = Record<LibraryKind, number>;

/** A row's `title` is its shown name, which the table sorts by. */
type MarketplaceRow =
  | {
      kind: "github";
      id: string;
      title: string;
      marketplace: MarketplaceSummary;
    }
  | { kind: LibraryKind; id: LibraryKind; title: string; pluginCount: number };

const LIBRARY_ICON = {
  library: SvgOrganization,
  upload: SvgUsers,
  builtin: SvgOnyxLogo,
} as const satisfies Record<LibraryKind, IconFunctionComponent>;

/** What the Sync column says for a marketplace that does not sync. */
const LIBRARY_SYNC = {
  library: "uploadOnly",
  upload: "uploadOnly",
  builtin: "managedByOnyx",
} as const satisfies Record<LibraryKind, string>;

function rowPluginCount(row: MarketplaceRow): number {
  return row.kind === "github" ? row.marketplace.plugin_count : row.pluginCount;
}

/** The value of the Plugins table's marketplace filter that keeps the row's
 * plugins. */
function rowFilterValue(row: MarketplaceRow): string {
  return originFilterValue(
    row.kind === "github"
      ? { kind: "marketplace", marketplace: row.marketplace }
      : row
  );
}

interface MarketplacesTableProps {
  /** The page's one subscription, so a sync refreshes the skill lists once. */
  list: MarketplacesState;
  onOpen: (marketplace: MarketplaceSummary) => void;
  /** The plugin count of each marketplace that no one adds. With them the
   * table lists those marketplaces with the GitHub ones. */
  libraries?: LibraryCounts;
  /** Opens the Plugins table on the plugins of one marketplace, by the value
   * of its marketplace filter. */
  onViewPlugins?: (filter: string) => void;
}

export default function MarketplacesTable({
  list,
  onOpen,
  libraries,
  onViewPlugins,
}: MarketplacesTableProps) {
  const t = useTranslations("plugins.marketplaces");
  const tableCopy = useTranslations("skills.adminTable");
  const libraryCopy = useTranslations("customize.adminSource");
  const marketplaceTitle = useMarketplaceTitle();
  const policyCopy = useInstallationPolicyCopy();
  const locale = useLocale();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  // Only an organization-wide plugin manager reads and sets this default.
  const libraryDefault = useSWR<OrganizationLibraryDefaultAccess, Error>(
    libraries && isOrganizationManager
      ? SWR_KEYS.organizationLibraryDefaultAccess
      : null,
    errorHandlingFetcher
  );
  const [settingLibraryDefault, setSettingLibraryDefault] = useState(false);
  const { marketplaces, error, isLoading, refresh } = list;
  const { busy, canSync, syncNow, menu, modals } = useMarketplaceActions(
    async () => {
      await refresh();
    }
  );

  // A marketplace with no plugins has no row in the filter of the Plugins
  // table.
  function viewsPlugins(row: MarketplaceRow): boolean {
    return onViewPlugins !== undefined && rowPluginCount(row) > 0;
  }

  function viewPluginsItem(row: MarketplaceRow): DropdownMenuRow[] {
    if (!viewsPlugins(row)) return [];
    return [
      {
        kind: "action",
        id: "view-plugins",
        icon: SvgBlocks,
        title: t("viewPlugins.label"),
        onSelect: () => onViewPlugins?.(rowFilterValue(row)),
      },
    ];
  }

  function rowMenu(row: MarketplaceRow): DropdownMenuItem[] {
    if (row.kind === "github")
      return row.marketplace.can_manage
        ? [
            {
              kind: "action",
              id: "open",
              icon: SvgArrowUpRight,
              title: tableCopy("viewDetails"),
              onSelect: () => onOpen(row.marketplace),
            },
            ...viewPluginsItem(row),
            ...menu(row.marketplace),
          ]
        : viewPluginsItem(row);
    const items = viewPluginsItem(row);
    if (row.kind === "library" && libraryDefault.data)
      items.push({
        kind: "action",
        id: "default-access",
        icon: SvgUsers,
        title: t("defaultAccess.title"),
        onSelect: () => setSettingLibraryDefault(true),
      });
    return items;
  }

  function defaultAccess(row: MarketplaceRow): string | null {
    const policy =
      row.kind === "github"
        ? row.marketplace.default_installation_policy
        : row.kind === "library"
          ? (libraryDefault.data?.installation_policy ?? null)
          : null;
    return policy === null ? null : policyCopy.label(policy);
  }

  const columns: TableColumn<MarketplaceRow>[] = [
    {
      kind: "data",
      field: "title",
      title: t("columns.marketplace"),
      weight: 44,
      cell: (_title, row) => {
        if (row.kind !== "github")
          return (
            <AdminNameCell
              icon={LIBRARY_ICON[row.kind]}
              title={row.title}
              description={libraryCopy(`${row.kind}Description`)}
              descriptionOverflowTooltip={false}
            />
          );
        const { marketplace } = row;
        const source = marketplaceSource(marketplace);
        // The Attention cards give the reason only for rows the user manages.
        const failure =
          !marketplace.can_manage &&
          marketplaceSyncState(marketplace) === "failed"
            ? marketplace.last_error
            : null;
        return (
          <AdminNameCell
            icon={SvgGitHub}
            title={row.title}
            // The source repeats the name of a marketplace named after its repository.
            description={
              failure ?? (source === marketplace.name ? undefined : source)
            }
            descriptionOverflowTooltip={false}
          />
        );
      },
    },
    {
      kind: "display",
      id: "items",
      title: t("columns.items"),
      width: { weight: 14 },
      cell: (row) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
          {t("items", { count: rowPluginCount(row) })}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "default-access",
      title: t("defaultAccess.title"),
      width: { weight: 18 },
      cell: (row) => {
        const access = defaultAccess(row);
        return (
          access !== null && (
            <Text font="main-ui-body" color="text-03" maxLines={1}>
              {access}
            </Text>
          )
        );
      },
    },
    {
      kind: "display",
      id: "sync",
      title: t("columns.sync"),
      width: { weight: 20 },
      cell: (row) =>
        row.kind === "github" ? (
          <Badge
            size={6}
            title={t(`sync.state.${marketplaceSyncState(row.marketplace)}`)}
            color={SYNC_STATE_COLOR[marketplaceSyncState(row.marketplace)]}
          />
        ) : (
          <Text font="main-ui-body" color="text-03" maxLines={1}>
            {t(`library.${LIBRARY_SYNC[row.kind]}`)}
          </Text>
        ),
    },
    {
      kind: "actions",
      showColumnVisibility: false,
      showSorting: false,
      cell: (row) => {
        const items = rowMenu(row);
        return items.length > 0 ? (
          <MoreMenu label={t("menu", { name: row.title })} items={items} />
        ) : null;
      },
    },
  ];
  const [query, setQuery] = useState("");
  if (isLoading)
    return (
      <Section height="auto" className="min-h-20">
        <IconLoader />
      </Section>
    );
  if (error)
    return (
      <MessageCard
        variant="error"
        outerPadding={1}
        innerPadding={1}
        title={t("loadFailed")}
        description={fetchErrorDetail(error) ?? undefined}
      />
    );
  const github = marketplaces ?? [];
  const libraryRows: MarketplaceRow[] = libraries
    ? LIBRARY_KINDS.map((kind) => ({
        kind,
        id: kind,
        title: libraryCopy(kind),
        pluginCount: libraries[kind],
      }))
    : [];
  const rows: MarketplaceRow[] = [
    ...libraryRows.filter((row) => row.kind !== "builtin"),
    ...github.map((marketplace) => ({
      kind: "github" as const,
      id: marketplace.id,
      title: marketplaceTitle(marketplace),
      marketplace,
    })),
    ...libraryRows.filter((row) => row.kind === "builtin"),
  ];
  const shownRows = [
    ...searchItems(rows, query, locale, (row) =>
      [
        row.title,
        row.kind === "github"
          ? marketplaceSource(row.marketplace)
          : libraryCopy(`${row.kind}Description`),
      ].join("\n")
    ),
  ];
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      {github
        .filter(
          (row) => row.can_manage && marketplaceSyncState(row) === "failed"
        )
        .map((row) => (
          <MessageCard
            key={row.id}
            variant="error"
            outerPadding={1}
            innerPadding={1}
            title={t("attention.failedTitle", { name: marketplaceTitle(row) })}
            description={row.last_error ?? undefined}
            rightChildren={
              canSync && (
                <Button
                  prominence="secondary"
                  size="sm"
                  icon={SvgRefreshCw}
                  disabled={busy.has(row.id)}
                  onClick={() => syncNow(row)}
                >
                  {t("sync.now")}
                </Button>
              )
            }
          />
        ))}
      <AdminTable
        label={t("tableLabel")}
        items={shownRows}
        search={{
          value: query,
          onChange: setQuery,
          placeholder: t("search"),
        }}
        columns={columns}
        getRowId={(row) => row.id}
        onRowClick={(row) =>
          row.kind === "github"
            ? onOpen(row.marketplace)
            : onViewPlugins?.(rowFilterValue(row))
        }
        canClickRow={(row) => row.kind === "github" || viewsPlugins(row)}
        getRowLabel={(row) =>
          row.kind === "github"
            ? t("open", { name: row.title })
            : t("viewPlugins.row", { name: row.title })
        }
      />
      {modals}
      {settingLibraryDefault && libraryDefault.data && (
        <MarketplaceDefaultAccessModal
          name={libraryCopy("library")}
          value={libraryDefault.data.installation_policy}
          levels={ORGANIZATION_LIBRARY_POLICIES}
          save={async (policy) => {
            await setOrganizationLibraryDefaultAccess(policy);
          }}
          onClose={() => setSettingLibraryDefault(false)}
          onSaved={() => {
            setSettingLibraryDefault(false);
            void libraryDefault.mutate();
          }}
        />
      )}
    </Section>
  );
}
