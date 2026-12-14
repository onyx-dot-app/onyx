"use client";

import { useEffect, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Text,
  type TableColumn,
  type SearchableTableSearch,
} from "@opal/components";
import AdminTable, {
  AdminNameCell,
  AdminSourceFilter,
} from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import { pluginSearchText } from "@/lib/customize/plugins";
import {
  keptMarketplaceFilter,
  marketplaceFilterGroups,
  matchesMarketplaceFilter,
  skillOrigin,
  type MarketplaceFilterOption,
} from "@/lib/customize/sources";
import { useMarketplaceTitle } from "@/lib/marketplaces/hooks";
import {
  SvgArrowUpRight,
  SvgCheckCircle,
  SvgShare,
  SvgXCircle,
} from "@opal/icons";
import { useSkillAudience } from "@/sections/skills/useSkillAudience";
import GroupFilter, { useGroupFilter } from "@/sections/skills/GroupFilter";
import useScreenSize from "@/hooks/useScreenSize";
import { searchItems } from "@/lib/customize/catalog";
import {
  canManageSkill,
  canShareSkill,
  hasUnpublishedChanges,
} from "@/lib/skills/sharing";
import {
  useBuiltInAvailability,
  type PluginEnablement,
  type PluginNoun,
} from "@/lib/skills/hooks";
import { isCustomSkill } from "@/lib/plugins/directory";
import type { CustomSkill, Skill } from "@/lib/skills/types";
import { skillIcon } from "@/sections/customize/skillIcon";
import { usePluginBulkActions } from "@/sections/skills/usePluginBulkActions";

/** The source and group filter selections of an admin table. `source` is a
 * source filter value and `group` a group id; null shows all. */
export interface AdminSkillsFilters {
  source: string | null;
  group: number | null;
}

export const NO_ADMIN_SKILLS_FILTERS: AdminSkillsFilters = {
  source: null,
  group: null,
};

interface AdminSkillsTableProps {
  /** Every row. The table's source filter, group filter and search narrow
   * them. A built-in row opens, and turns on or off for the organization. */
  skills: readonly Skill[];
  /** The search text, kept by the page. A change keeps the selected rows
   * that stay visible. */
  search: Omit<SearchableTableSearch, "readOnly">;
  /** The filter selections, kept by the page so that they stay while an
   * item's page shows. A change keeps the selected rows that stay visible. */
  filters: AdminSkillsFilters;
  onFiltersChange: (filters: AdminSkillsFilters) => void;
  enablement: Pick<PluginEnablement, "isPending" | "enabledOf">;
  noun: PluginNoun;
  onOpen: (skill: Skill) => void;
  onShare: (skill: CustomSkill) => void;
  /** The table's name. @default "Custom skills" */
  label?: string;
  /** The plugin of a row that is one skill of a plugin; that row only
   * opens, and its plugin page shares and uninstalls it. */
  pluginOf?: (skill: Skill) => string | null;
  /** Shown with no rows to show. `filtered` is true while the source or group
   * filter is set. */
  emptyState: (filtered: boolean) => ReactNode;
}

/** The admin table of skills or plugins, with its source and group filters,
 * search and bulk actions. Options of the group filter follow the source
 * filter. */
export default function AdminSkillsTable({
  skills,
  search,
  filters,
  onFiltersChange,
  enablement,
  noun,
  onOpen,
  onShare,
  label,
  pluginOf = () => null,
  emptyState,
}: AdminSkillsTableProps) {
  const t = useTranslations("skills.adminTable");
  const filterCopy = useTranslations("customize.adminSource");
  const sectionCopy = useTranslations("customize.catalog.sections");
  const locale = useLocale();
  const { ref: searchRef, value: query, onChange, placeholder } = search;

  const marketplaceTitle = useMarketplaceTitle();
  const audience = useSkillAudience();
  // The marketplace filter: the organization's library, uploads and GitHub
  // marketplaces by their shown title, then Onyx's built-ins.
  const sourced = skills.map((skill) => {
    const origin = skillOrigin(skill);
    const option: MarketplaceFilterOption & { rank: number } =
      origin.kind === "marketplace"
        ? {
            value: `marketplace:${origin.marketplace.id}`,
            title: marketplaceTitle(origin.marketplace),
            owner: "organization",
            rank: 2,
          }
        : origin.kind === "library"
          ? {
              value: "library",
              title: filterCopy("library"),
              owner: "organization",
              rank: 0,
            }
          : origin.kind === "builtin"
            ? {
                value: "builtin",
                title: filterCopy("builtin"),
                owner: "onyx",
                rank: 3,
              }
            : {
                value: "upload",
                title: filterCopy("upload"),
                owner: "organization",
                rank: 1,
              };
    return { skill, option };
  });
  const sourceOptions = [
    ...new Map(sourced.map(({ option }) => [option.value, option])).values(),
  ].sort(
    (a, b) =>
      a.rank - b.rank ||
      a.title.localeCompare(b.title, locale, { sensitivity: "base" })
  );
  const sourceGroups = marketplaceFilterGroups(sourceOptions, {
    organization: {
      title: sectionCopy("organization"),
      all: filterCopy("organizationAll"),
    },
    // Onyx has one marketplace, so it takes no row for all of them.
    onyx: { title: sectionCopy("builtin") },
  });
  const source = keptMarketplaceFilter(
    filters.source,
    sourceOptions,
    sourceGroups
  );
  const fromSource = sourced.flatMap(({ skill, option }) =>
    matchesMarketplaceFilter(option, source) ? [skill] : []
  );
  const groupFilter = useGroupFilter(fromSource, filters.group);
  // A source or group whose last item is gone is dropped, so it does not
  // come back on its own when the item does.
  const group = groupFilter.active;
  useEffect(() => {
    if (source !== filters.source || group !== filters.group)
      onFiltersChange({ source, group });
  }, [source, group, filters, onFiltersChange]);
  // The search matches the plugin search text, and what the table adds: the
  // plugin of a skill, the source as the source filter names it, and the
  // audience.
  const sourceTitles = new Map(
    sourced.map(({ skill, option }) => [skill.id, option.title])
  );
  const rows = searchItems(
    fromSource.filter(groupFilter.matches),
    query,
    locale,
    (skill) =>
      [
        pluginSearchText({ skill }),
        pluginOf(skill) ?? "",
        sourceTitles.get(skill.id) ?? "",
        audience.label(skill),
      ].join("\n")
  );
  const bulk = usePluginBulkActions({
    // A plugin's skills change with their plugin, on the Plugins page.
    items: rows
      .filter(isCustomSkill)
      .filter((skill) => pluginOf(skill) === null),
    enablement,
    noun,
  });
  const tagCopy = useTranslations("customize.skills.tag");
  const stateCopy = useTranslations("customize.catalog.state");
  const cardCopy = useTranslations("cards");
  const menuCopy = useTranslations("customize.skills.menu");
  const sourceCopy = useTranslations("customize.skills");
  const { isMobile } = useScreenSize();
  const setBuiltInAvailable = useBuiltInAvailability();

  const columns: TableColumn<Skill>[] = [
    {
      kind: "qualifier",
      selectLabel: (skill) => t("select", { name: skill.name }),
      // The bulk actions change a whole plugin, and need edit access.
      selectDisabledReason: (skill) => {
        const plugin = pluginOf(skill);
        if (plugin !== null) return t("selectReason.pluginSkill", { plugin });
        if (skill.source === "builtin") return t("selectReason.builtIn");
        if (!canManageSkill(skill))
          return t("selectReason.noEditAccess", { kind: skill.kind });
        return null;
      },
    },
    {
      kind: "data",
      field: "name",
      title: t("columns.name"),
      weight: 42,
      truncate: true,
      cell: (name, skill) => (
        <AdminNameCell
          icon={skillIcon(skill)}
          title={name}
          description={withPlugin(skill)}
          descriptionOverflowTooltip={false}
          badge={
            skill.is_valid === false
              ? { title: tagCopy("invalid"), color: "error" }
              : skill.installation_policy === "REQUIRED"
                ? { title: stateCopy("required"), color: "info" }
                : skill.pending_version_number !== null
                  ? { title: tagCopy("pending"), color: "warning" }
                  : hasUnpublishedChanges(skill)
                    ? {
                        title: cardCopy("skill.tags.unpublished.label"),
                        color: "warning",
                      }
                    : undefined
          }
        />
      ),
    },
    {
      kind: "display",
      id: "version",
      title: t("columns.version"),
      width: { weight: 10 },
      cell: (skill) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
          {/* A built-in ships with Onyx and has no saved versions. */}
          {isCustomSkill(skill)
            ? t("version", {
                current: skill.current_version_number ?? 1,
                published:
                  skill.published_version_number === null
                    ? "none"
                    : String(skill.published_version_number),
              })
            : "—"}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "audience",
      title: t("columns.audience"),
      width: { weight: 26 },
      cell: (skill) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {audience.label(skill)}
        </Text>
      ),
    },
    {
      kind: "actions",
      cell: (skill) => (
        <MoreMenu
          label={t("menu", { name: skill.name })}
          items={[
            {
              kind: "action",
              id: "open",
              icon: SvgArrowUpRight,
              title: t("viewDetails"),
              onSelect: () => onOpen(skill),
            },
            ...(pluginOf(skill) === null &&
            isCustomSkill(skill) &&
            canShareSkill(skill)
              ? [
                  {
                    kind: "action" as const,
                    id: "share",
                    icon: SvgShare,
                    title: t("share"),
                    onSelect: () => onShare(skill),
                  },
                ]
              : []),
            ...(skill.source === "builtin" && pluginOf(skill) === null
              ? [
                  {
                    kind: "group" as const,
                    items: [
                      skill.is_available === false
                        ? {
                            kind: "action" as const,
                            id: "turn-on",
                            icon: SvgCheckCircle,
                            title: t("turnOn"),
                            onSelect: () =>
                              void setBuiltInAvailable(skill, true),
                          }
                        : {
                            kind: "action" as const,
                            id: "turn-off",
                            icon: SvgXCircle,
                            title: t("turnOff"),
                            danger: true,
                            onSelect: () =>
                              void setBuiltInAvailable(skill, false),
                          },
                    ],
                  },
                ]
              : []),
            ...(pluginOf(skill) !== null || !isCustomSkill(skill)
              ? []
              : [
                  {
                    kind: "group" as const,
                    items: [
                      {
                        kind: "action" as const,
                        id: "delete",
                        icon: SvgXCircle,
                        title: menuCopy("uninstall"),
                        danger: true,
                        disabled: !skill.can_delete,
                        onSelect: () => bulk.confirmDelete([skill]),
                      },
                    ],
                  },
                ]),
          ]}
        />
      ),
    },
  ];
  function withPlugin(skill: Skill): string {
    const plugin = pluginOf(skill);
    return plugin === null
      ? skill.description
      : sourceCopy("subtitle", {
          source: sourceCopy("source.from", { name: plugin }),
          description: skill.description,
        });
  }

  const phoneColumns = columns
    .filter((column) => column.kind !== "display")
    .map((column) =>
      column.kind === "data" ? { ...column, weight: 100 } : column
    );

  return (
    <>
      {bulk.failures}
      <AdminTable
        label={label ?? t("label")}
        items={[...rows]}
        columns={isMobile ? phoneColumns : columns}
        getRowId={(skill) => skill.id}
        initialColumnVisibility={{ version: false }}
        selectionBehavior="multi-select"
        values={bulk.selectedIds}
        onSelectionChange={bulk.select}
        onRowClick={onOpen}
        getRowLabel={(skill) => t("open", { name: skill.name })}
        emptyState={emptyState(source !== null || group !== null)}
        search={{
          value: query,
          onChange,
          placeholder,
          ref: searchRef,
          readOnly: bulk.busy,
        }}
        filters={[
          sourceOptions.length > 1 && (
            <AdminSourceFilter
              key="source"
              label={filterCopy("label")}
              allLabel={filterCopy("all")}
              value={source}
              options={sourceGroups}
              disabled={bulk.busy}
              onChange={(next) => onFiltersChange({ source: next, group })}
            />
          ),
          groupFilter.groups.length > 0 && (
            <GroupFilter
              key="group"
              filter={groupFilter}
              disabled={bulk.busy}
              onChange={(next) => onFiltersChange({ source, group: next })}
            />
          ),
        ]}
        actions={bulk.toolbarActions}
      />
      {bulk.modals}
    </>
  );
}
