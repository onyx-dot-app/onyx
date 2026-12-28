"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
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
  SvgTrash,
} from "@opal/icons";
import { SvgGitHub, SvgOnyxLogo } from "@opal/logos";
import type { IconFunctionComponent } from "@opal/types";
import { searchItems } from "@/lib/customize/catalog";
import {
  originFilterValue,
  type FixedOriginKind,
} from "@/lib/customize/sources";
import { fetchErrorDetail } from "@/lib/fetcher";
import {
  replaceMarketplaceLogin,
  setMarketplaceDefaultAccess,
  syncMarketplace,
} from "@/lib/marketplaces/api";
import {
  useMarketplaceExample,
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
import { useCanCreatePlugins } from "@/lib/plugins/hooks";
import { setOrganizationLibraryDefaultAccess } from "@/lib/skills/api";
import {
  useAnnouncedOrganizationLibraryDefault,
  useInstallationPolicyCopy,
} from "@/lib/skills/hooks";
import { Permission } from "@/lib/types";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useUser } from "@/providers/UserProvider";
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
  const { user } = useUser();
  const exampleFor = useMarketplaceExample();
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
      if (!isFixtureId(row.id)) await refresh();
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
      async (id) => exampleFor(id)?.sync(id) ?? syncMarketplace(id),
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
      async (id) =>
        exampleFor(id)?.sync(
          id,
          user ? { id: user.id, email: user.email } : undefined
        ) ?? replaceMarketplaceLogin(id),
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
    // Replace login starts a sync, so the server refuses it without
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
            icon: SvgTrash,
            title: t("remove.label"),
            danger: true,
            disabled,
            onSelect: () => remove(row),
          },
        ],
      });
    return groups;
  }

  // The login that the confirm names: none when it is gone, or is the user.
  const replacedLogin =
    loginTarget?.login_user && loginTarget.login_user.id !== user?.id
      ? loginTarget.login_user
      : null;
  const modals = (
    <>
      {defaultTarget && (
        <MarketplaceDefaultAccessModal
          description={t("defaultAccess.description", {
            name: defaultTarget.name,
          })}
          value={defaultTarget.default_installation_policy}
          levels={MARKETPLACE_DEFAULT_POLICIES}
          save={async (policy) => {
            const demo = exampleFor(defaultTarget.id);
            if (demo) demo.access(defaultTarget.id, policy);
            else await setMarketplaceDefaultAccess(defaultTarget.id, policy);
          }}
          onClose={() => setDefaultTarget(null)}
          onSaved={() => {
            setDefaultTarget(null);
            if (!isFixtureId(defaultTarget.id)) void refresh();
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
              if (!isFixtureId(removeTarget.id)) void refresh();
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
              replacedLogin
                ? t("replaceLogin.confirmDescription", {
                    email: replacedLogin.email,
                  })
                : t("replaceLogin.confirmDescriptionNoLogin")
            }
            onClose={() => loginModal.toggle(false)}
            cancelLabel={t("defaultAccess.cancel")}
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

/** A row's `title` is its shown name, which the table sorts by. A row has
 * the shape of a `SkillOrigin`, so `originFilterValue` takes it. */
type MarketplaceRow =
  | {
      kind: "marketplace";
      id: string;
      title: string;
      marketplace: MarketplaceSummary;
    }
  | {
      kind: FixedOriginKind;
      id: FixedOriginKind;
      title: string;
      description: string;
      pluginCount: number;
    };

const FIXED_ICON = {
  library: SvgOrganization,
  upload: SvgUsers,
  builtin: SvgOnyxLogo,
} as const satisfies Record<FixedOriginKind, IconFunctionComponent>;

/** What the Sync column says for a marketplace that does not sync. */
const FIXED_SYNC = {
  library: "uploadOnly",
  upload: "uploadOnly",
  builtin: "managedByOnyx",
} as const satisfies Record<FixedOriginKind, string>;

interface MarketplacesTableProps {
  /** The page's one subscription, so a sync refreshes the skill lists once. */
  list: MarketplacesState;
  onOpen: (marketplace: MarketplaceSummary) => void;
  /** How many plugins the Plugins table lists for each value of its
   * marketplace filter. With it the table also lists the marketplaces that no
   * one adds: Organization library, Made by members and Onyx library. */
  pluginCounts?: ReadonlyMap<string, number>;
  /** Opens the Plugins table on one value of its marketplace filter. */
  onViewPlugins?: (filter: string) => void;
}

export default function MarketplacesTable({
  list,
  onOpen,
  pluginCounts,
  onViewPlugins,
}: MarketplacesTableProps) {
  const t = useTranslations("plugins.marketplaces");
  const tableCopy = useTranslations("skills.adminTable");
  const fixedCopy = useTranslations("customize.adminSource");
  const marketplaceTitle = useMarketplaceTitle();
  const policyCopy = useInstallationPolicyCopy();
  const locale = useLocale();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  // Only an organization-wide plugin manager reads and sets this default.
  const libraryDefault = useAnnouncedOrganizationLibraryDefault(
    pluginCounts !== undefined && isOrganizationManager
  );
  const [settingLibraryDefault, setSettingLibraryDefault] = useState(false);
  const { marketplaces, error, isLoading, refresh } = list;
  const { busy, canSync, syncNow, menu, modals } = useMarketplaceActions(
    async () => {
      await refresh();
    }
  );

  // The Plugins table offers a filter value only when it lists a plugin of
  // it. A GitHub marketplace can count plugins that the table does not list.
  function viewsPlugins(row: MarketplaceRow): boolean {
    return (
      onViewPlugins !== undefined &&
      (pluginCounts?.get(originFilterValue(row)) ?? 0) > 0
    );
  }

  function viewPluginsItem(row: MarketplaceRow): DropdownMenuRow[] {
    if (!viewsPlugins(row)) return [];
    return [
      {
        kind: "action",
        id: "view-plugins",
        icon: SvgBlocks,
        title: t("viewPlugins.label"),
        onSelect: () => onViewPlugins?.(originFilterValue(row)),
      },
    ];
  }

  function rowMenu(row: MarketplaceRow): DropdownMenuItem[] {
    if (row.kind === "marketplace")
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
    switch (row.kind) {
      case "marketplace": {
        const policy = row.marketplace.default_installation_policy;
        return policy === null ? null : policyCopy.label(policy);
      }
      case "library":
        return libraryDefault.data
          ? policyCopy.label(libraryDefault.data.installation_policy)
          : null;
      case "upload":
      case "builtin":
        return null;
    }
  }

  const columns: TableColumn<MarketplaceRow>[] = [
    {
      kind: "data",
      field: "title",
      title: t("columns.marketplace"),
      weight: 44,
      cell: (_title, row) => {
        if (row.kind !== "marketplace")
          return (
            <AdminNameCell
              icon={FIXED_ICON[row.kind]}
              title={row.title}
              description={row.description}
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
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {t("items", {
            count:
              row.kind === "marketplace"
                ? row.marketplace.plugin_count
                : row.pluginCount,
          })}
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
            <Text
              font="main-ui-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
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
        row.kind === "marketplace" ? (
          <Badge
            size={6}
            title={t(`sync.state.${marketplaceSyncState(row.marketplace)}`)}
            color={SYNC_STATE_COLOR[marketplaceSyncState(row.marketplace)]}
          />
        ) : (
          <Text
            font="main-ui-body"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {t(`library.${FIXED_SYNC[row.kind]}`)}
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
          <MoreMenu
            label={t("menu", { name: row.title })}
            width={60}
            maxHeight="24rem"
            items={items}
          />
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
  const githubRows: MarketplaceRow[] = github.map((marketplace) => ({
    kind: "marketplace",
    id: marketplace.id,
    title: marketplaceTitle(marketplace),
    marketplace,
  }));
  function fixedRow(
    kind: FixedOriginKind,
    counts: ReadonlyMap<string, number>
  ): MarketplaceRow {
    return {
      kind,
      id: kind,
      title: fixedCopy(kind),
      description: fixedCopy(`${kind}Description`),
      pluginCount: counts.get(originFilterValue({ kind })) ?? 0,
    };
  }
  // The order of the Plugins table's marketplace filter.
  const rows = pluginCounts
    ? [
        fixedRow("library", pluginCounts),
        fixedRow("upload", pluginCounts),
        ...githubRows,
        fixedRow("builtin", pluginCounts),
      ]
    : githubRows;
  const shownRows = [
    ...searchItems(rows, query, locale, (row) =>
      [
        row.title,
        row.kind === "marketplace"
          ? marketplaceSource(row.marketplace)
          : row.description,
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
          row.kind === "marketplace"
            ? onOpen(row.marketplace)
            : onViewPlugins?.(originFilterValue(row))
        }
        canClickRow={(row) => row.kind === "marketplace" || viewsPlugins(row)}
        getRowLabel={(row) =>
          row.kind === "marketplace"
            ? t("open", { name: row.title })
            : t("viewPlugins.row", { name: row.title })
        }
      />
      {modals}
      {settingLibraryDefault && libraryDefault.data && (
        <MarketplaceDefaultAccessModal
          description={t("defaultAccess.libraryDescription")}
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
