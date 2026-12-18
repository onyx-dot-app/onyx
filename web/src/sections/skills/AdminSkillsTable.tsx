"use client";

import { useEffect, type ReactNode } from "react";
import { useFormatter, useLocale, useTranslations } from "next-intl";
import {
  Tag,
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
  originFilterValue,
  matchesMarketplaceFilter,
  skillOrigin,
  type MarketplaceFilterOption,
} from "@/lib/customize/sources";
import { useMarketplaceTitle } from "@/lib/marketplaces/hooks";
import { SvgBlocks, SvgPlug, SvgZap } from "@opal/icons";
import { Section } from "@opal/layouts";
import {
  AUDIENCE_KINDS,
  audienceKind,
  isAudienceKind,
  useSkillAudience,
  type AudienceKind,
} from "@/sections/skills/useSkillAudience";
import GroupFilter, { useGroupFilter } from "@/sections/skills/GroupFilter";
import useScreenSize from "@/hooks/useScreenSize";
import { searchItems } from "@/lib/customize/catalog";
import { canManageSkill, hasUnpublishedChanges } from "@/lib/skills/sharing";
import {
  useAdminRowMenu,
  useSkillStatusBadge,
  type PluginEnablement,
  type PluginNoun,
} from "@/lib/skills/hooks";
import { isCustomSkill } from "@/lib/plugins/directory";
import type { CustomSkill, Skill } from "@/lib/skills/types";
import { skillIcon } from "@/sections/customize/skillIcon";
import { usePluginBulkActions } from "@/sections/skills/usePluginBulkActions";

/** The filter selections of an admin table. `source` is a source filter
 * value, `group` a group id and `audience` who the row reaches. Null shows
 * all. */
export interface AdminSkillsFilters {
  source: string | null;
  group: number | null;
  audience: AudienceKind | null;
}

export const NO_ADMIN_SKILLS_FILTERS: AdminSkillsFilters = {
  source: null,
  group: null,
  audience: null,
};

interface AdminSkillsTableProps {
  /** Every row. The table's filters and search narrow them. A built-in row
   * only opens. */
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
  /** Opens the upload of a new version. Left out, no row offers it. */
  onUploadVersion?: (skill: CustomSkill) => void;
  /** Opens the versions of a row. Left out, no row offers it. */
  onOpenVersions?: (skill: CustomSkill) => void;
  /** The table's name. @default "Custom skills" */
  label?: string;
  /** The plugin of a row that is one skill of a plugin; that row only
   * opens, and its plugin page shares and uninstalls it. */
  pluginOf?: (skill: Skill) => string | null;
  /** Shown with no rows to show. `filtered` is true while a filter is set. */
  emptyState: (filtered: boolean) => ReactNode;
  /** The users of each plugin in the last 30 days, by plugin id. With it
   * the table has the Users column. */
  userCounts?: ReadonlyMap<string, number>;
}

/** The admin table of skills or plugins, with its source, group and audience
 * filters, search and bulk actions. Options of the group filter follow the source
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
  onUploadVersion,
  onOpenVersions,
  label,
  pluginOf = () => null,
  emptyState,
  userCounts,
}: AdminSkillsTableProps) {
  const t = useTranslations("skills.adminTable");
  const format = useFormatter();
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
    const value = originFilterValue(origin);
    const option: MarketplaceFilterOption & { rank: number } =
      origin.kind === "marketplace"
        ? {
            value,
            title: marketplaceTitle(origin.marketplace),
            owner: "organization",
            rank: 2,
          }
        : origin.kind === "library"
          ? {
              value,
              title: filterCopy("library"),
              description: filterCopy("libraryDescription"),
              owner: "organization",
              rank: 0,
            }
          : origin.kind === "builtin"
            ? {
                value,
                title: filterCopy("builtin"),
                description: filterCopy("builtinDescription"),
                owner: "onyx",
                rank: 3,
              }
            : {
                value,
                title: filterCopy("upload"),
                description: filterCopy("uploadDescription"),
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
  const { audience: audienceFilter } = filters;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- writes the dropped filters back to the parent's state, which a render must not set
  useEffect(() => {
    if (source !== filters.source || group !== filters.group)
      onFiltersChange({ ...filters, source, group });
  }, [source, group, filters, onFiltersChange]);
  // The search matches the plugin search text, and what the table adds: the
  // plugin of a skill, the source as the source filter names it, and the
  // audience.
  const sourceTitles = new Map(
    sourced.map(({ skill, option }) => [skill.id, option.title])
  );
  const rows = searchItems(
    fromSource
      .filter(groupFilter.matches)
      .filter(
        (skill) =>
          audienceFilter === null || audienceKind(skill) === audienceFilter
      ),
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
  const statusBadge = useSkillStatusBadge();
  const cardCopy = useTranslations("cards");
  const sourceCopy = useTranslations("customize.skills");
  const { isMobile } = useScreenSize();
  const rowMenu = useAdminRowMenu({
    noun,
    pluginOf,
    onOpen,
    onShare,
    onDelete: (skill) => bulk.confirmDelete([skill]),
    onUploadVersion,
    onOpenVersions,
  });

  const capabilities: TableColumn<Skill> = {
    kind: "display",
    id: "capabilities",
    title: t("columns.capabilities"),
    width: { weight: 16 },
    cell: (skill) => {
      const counts = [
        {
          id: "skills",
          icon: SvgBlocks,
          count: skill.plugin?.skills.length ?? 0,
        },
        {
          id: "integrations",
          icon: SvgPlug,
          count: skill.plugin?.needs.length ?? 0,
        },
        { id: "hooks", icon: SvgZap, count: skill.plugin?.hooks.length ?? 0 },
      ] as const;
      const shown = counts.filter((part) => part.count > 0);
      if (shown.length === 0)
        return (
          <Text font="main-ui-body" color="text-03">
            —
          </Text>
        );
      return (
        <Section
          flexDirection="row"
          justifyContent="start"
          gap={1}
          height="auto"
        >
          {shown.map((part) => (
            <Tag
              key={part.id}
              icon={part.icon}
              title={format.number(part.count)}
              tooltip={t(`capabilities.${part.id}`, { count: part.count })}
            />
          ))}
        </Section>
      );
    },
  };

  const columns: TableColumn<Skill>[] = [
    {
      kind: "qualifier",
      selectLabel: (skill) => t("select", { name: skill.name }),
      // The bulk actions change a whole plugin, and need edit access.
      selectDisabledReason: (skill) => {
        if (skill.source === "builtin") return t("selectReason.builtIn");
        const plugin = pluginOf(skill);
        if (plugin !== null) return t("selectReason.pluginSkill", { plugin });
        if (!canManageSkill(skill))
          return t("selectReason.noEditAccess", { kind: skill.kind });
        return null;
      },
    },
    {
      kind: "data",
      field: "name",
      title: t("columns.name"),
      weight: 30,
      truncate: true,
      cell: (name, skill) => (
        <AdminNameCell
          icon={skillIcon(skill)}
          title={name}
          // A phone has no Audience column, so the audience takes the
          // description's line.
          description={isMobile ? audience.label(skill) : withPlugin(skill)}
          badge={
            // Audience says when a skill is Required.
            statusBadge(skill) ??
            (skill.pending_version_number !== null
              ? { title: tagCopy("pending"), color: "warning" }
              : hasUnpublishedChanges(skill)
                ? {
                    title: cardCopy("skill.tags.unpublished.label"),
                    color: "warning",
                  }
                : undefined)
          }
        />
      ),
    },
    {
      kind: "data",
      id: "marketplace",
      value: (skill) => sourceTitles.get(skill.id) ?? "",
      title: t("columns.marketplace"),
      weight: 20,
      truncate: true,
      cell: (_title: unknown, skill: Skill) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {sourceTitles.get(skill.id) ?? ""}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "version",
      title: t("columns.version"),
      width: { weight: 10 },
      cell: (skill) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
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
    // A skill has no skills, integrations or hooks of its own to count.
    ...(noun === "plugin" ? [capabilities] : []),
    ...(userCounts
      ? [
          {
            kind: "data" as const,
            id: "users",
            value: (skill: Skill) => userCounts.get(skill.id) ?? 0,
            title: t("columns.users"),
            weight: 10,
            // A built-in has no usage record.
            cell: (_users: unknown, skill: Skill) => (
              <Text font="main-ui-body" color="text-03">
                {isCustomSkill(skill)
                  ? format.number(userCounts.get(skill.id) ?? 0)
                  : "—"}
              </Text>
            ),
          },
        ]
      : []),
    {
      kind: "data",
      id: "updated",
      value: (skill) => skill.updated_at ?? "",
      title: t("columns.updated"),
      weight: 12,
      cell: (_updated: unknown, skill: Skill) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {skill.updated_at === null
            ? "—"
            : format.dateTime(new Date(skill.updated_at), {
                dateStyle: "medium",
              })}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "audience",
      title: t("columns.audience"),
      width: { weight: 20 },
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
          width={60}
          maxHeight="24rem"
          items={rowMenu(skill)}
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
    .filter(
      (column) =>
        column.kind === "qualifier" ||
        column.kind === "actions" ||
        (column.kind === "data" && "field" in column && column.field === "name")
    )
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
        initialColumnVisibility={{ updated: false }}
        selectionBehavior="multi-select"
        values={bulk.selectedIds}
        onSelectionChange={bulk.select}
        onRowClick={onOpen}
        getRowLabel={(skill) => t("open", { name: skill.name })}
        emptyState={emptyState(
          source !== null || group !== null || audienceFilter !== null
        )}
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
              onChange={(next) =>
                onFiltersChange({ ...filters, source: next, group })
              }
            />
          ),
          groupFilter.groups.length > 0 && (
            <GroupFilter
              key="group"
              filter={groupFilter}
              disabled={bulk.busy}
              onChange={(next) =>
                onFiltersChange({ ...filters, source, group: next })
              }
            />
          ),
          <AdminSourceFilter
            key="audience"
            label={t("audienceFilter.label")}
            allLabel={t("audienceFilter.all")}
            value={audienceFilter}
            options={AUDIENCE_KINDS.map((kind) => ({
              value: kind,
              title: t(`audienceFilter.${kind}`),
            }))}
            disabled={bulk.busy}
            onChange={(next) =>
              onFiltersChange({
                ...filters,
                source,
                group,
                audience: next !== null && isAudienceKind(next) ? next : null,
              })
            }
          />,
        ]}
        actions={bulk.toolbarActions}
      />
      {bulk.modals}
    </>
  );
}
