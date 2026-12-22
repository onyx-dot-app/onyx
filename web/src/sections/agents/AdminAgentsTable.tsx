"use client";

import { useEffect, useMemo, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Text,
  type SearchableTableSearch,
  type SelectOptions,
  type TableColumn,
} from "@opal/components";
import { Content } from "@opal/layouts";
import AdminTable, {
  AdminNameCell,
  AdminSourceFilter,
} from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import GroupFilter, { useGroupFilter } from "@/sections/skills/GroupFilter";
import useScreenSize from "@/hooks/useScreenSize";
import useShareableGroups from "@/hooks/useShareableGroups";
import { searchItems } from "@/lib/customize/catalog";
import { can } from "@/lib/permissions/resource-actions";
import type { Agent } from "@/lib/agents/types";
import { useAdminAgentMenu } from "@/sections/agents/useAdminAgentMenu";
import {
  agentIcon,
  useAgentBulkActions,
} from "@/sections/agents/useAgentBulkActions";

/** Who an agent reaches, as the access filter names it. */
export const AGENT_ACCESS_KINDS = [
  "REQUIRED",
  "DEFAULT",
  "AVAILABLE",
  "shared",
  "private",
] as const;
export type AgentAccessKind = (typeof AGENT_ACCESS_KINDS)[number];

function isAgentAccessKind(value: string): value is AgentAccessKind {
  return AGENT_ACCESS_KINDS.some((kind) => kind === value);
}

/** Group ownership counts as shared, also with an empty share list. */
function isShared(agent: Agent): boolean {
  return (
    agent.groups.length > 0 ||
    agent.users.length > 0 ||
    agent.owner_group !== null
  );
}

export function agentAccessKind(agent: Agent): AgentAccessKind {
  if (agent.is_public)
    return agent.installation_policy === "REQUIRED" ||
      agent.installation_policy === "DEFAULT"
      ? agent.installation_policy
      : "AVAILABLE";
  return isShared(agent) ? "shared" : "private";
}

/** The owner filter value of an agent: its owner group, its owner, or none. */
function ownerValue(agent: Agent): string {
  if (agent.owner_group) return `group:${agent.owner_group.id}`;
  if (agent.owner) return `user:${agent.owner.id}`;
  return "none";
}

/** The filter selections of the table. Null shows all. */
export interface AdminAgentsFilters {
  owner: string | null;
  group: number | null;
  access: AgentAccessKind | null;
}

export const NO_ADMIN_AGENTS_FILTERS: AdminAgentsFilters = {
  owner: null,
  group: null,
  access: null,
};

interface AdminAgentsTableProps {
  /** Every agent, in display order. The filters and search narrow them. */
  agents: readonly Agent[];
  search: Omit<SearchableTableSearch, "readOnly">;
  /** Kept by the page, so that they stay while an agent's page shows. */
  filters: AdminAgentsFilters;
  onFiltersChange: (filters: AdminAgentsFilters) => void;
  onOpen: (agent: Agent) => void;
  /** Saves the new order of the shown rows. Left out, rows do not drag. */
  onReorder?: (orderedIds: string[]) => void;
  /** Shown with no rows to show. `filtered` is true while a filter is set. */
  emptyState: (filtered: boolean) => ReactNode;
}

/** The admin table of agents, with its owner, group and access filters,
 * search, bulk actions and drag reorder. */
export default function AdminAgentsTable({
  agents,
  search,
  filters,
  onFiltersChange,
  onOpen,
  onReorder,
  emptyState,
}: AdminAgentsTableProps) {
  const t = useTranslations("admin.agents");
  const tableCopy = useTranslations("skills.adminTable");
  const tabCopy = useTranslations("customize.tabs");
  const policyCopy = useTranslations("skills.installationPolicy");
  const locale = useLocale();
  const { isMobile } = useScreenSize();
  const { ref: searchRef, value: query, onChange, placeholder } = search;

  function accessTitle(kind: AgentAccessKind): string {
    if (kind === "shared") return t("table.access.shared.label");
    if (kind === "private") return t("table.access.private.label");
    return policyCopy(`${kind}.label`);
  }

  function ownerTitle(agent: Agent): string {
    return agent.owner_group?.name ?? agent.owner?.email ?? "—";
  }

  // The owner filter: owner groups, then people, by their shown name.
  const ownerOptions = useMemo(() => {
    const byName = (a: { title: string }, b: { title: string }) =>
      a.title.localeCompare(b.title, locale, { sensitivity: "base" });
    const groups = new Map<string, string>();
    const people = new Map<string, string>();
    let ownerless = false;
    for (const agent of agents) {
      const value = ownerValue(agent);
      if (agent.owner_group) groups.set(value, agent.owner_group.name);
      else if (agent.owner) people.set(value, agent.owner.email);
      else ownerless = true;
    }
    const options: SelectOptions = [];
    if (groups.size > 0)
      options.push({
        title: t("ownerFilter.groups"),
        options: Array.from(groups, ([value, title]) => ({
          value,
          title,
        })).sort(byName),
      });
    if (people.size > 0)
      options.push({
        title: t("ownerFilter.people"),
        options: Array.from(people, ([value, title]) => ({
          value,
          title,
        })).sort(byName),
      });
    if (ownerless)
      options.push({ value: "none", title: t("ownerFilter.none") });
    return {
      options,
      values: new Set([
        ...groups.keys(),
        ...people.keys(),
        ...(ownerless ? ["none"] : []),
      ]),
    };
  }, [agents, locale, t]);
  const owner =
    filters.owner !== null && ownerOptions.values.has(filters.owner)
      ? filters.owner
      : null;
  const fromOwner = agents.filter(
    (agent) => owner === null || ownerValue(agent) === owner
  );

  // The group filter names the groups the agents are shared with.
  const { data: shareableGroups } = useShareableGroups();
  const grouped = useMemo(() => {
    const names = new Map(
      (shareableGroups ?? []).map((group) => [group.id, group.name])
    );
    return fromOwner.map((agent) => ({
      agent,
      group_summaries: agent.groups.flatMap((group_id) => {
        const group_name = names.get(group_id);
        return group_name === undefined ? [] : [{ group_id, group_name }];
      }),
    }));
  }, [fromOwner, shareableGroups]);
  const groupFilter = useGroupFilter(grouped, filters.group);
  const group = groupFilter.active;
  const { access } = filters;
  // An owner or group whose last agent is gone is dropped, so it does not
  // come back on its own when the agent does.
  useEffect(() => {
    if (owner !== filters.owner || group !== filters.group)
      onFiltersChange({ ...filters, owner, group });
  }, [owner, group, filters, onFiltersChange]);

  const rows = searchItems(
    grouped
      .filter(groupFilter.matches)
      .map(({ agent }) => agent)
      .filter((agent) => access === null || agentAccessKind(agent) === access),
    query,
    locale,
    (agent) =>
      [
        agent.name,
        agent.description,
        ownerTitle(agent),
        accessTitle(agentAccessKind(agent)),
      ].join("\n")
  );

  const bulk = useAgentBulkActions({ items: rows });
  const menu = useAdminAgentMenu({
    onOpen,
    onDelete: (agent) => bulk.confirmDelete([agent]),
  });

  function renderAccess(agent: Agent) {
    return (
      <Content
        font="main-ui-action"
        title={
          agent.is_public
            ? t("table.access.public.label")
            : isShared(agent)
              ? t("table.access.shared.label")
              : t("table.access.private.label")
        }
        titleMaxLines={1}
        descriptionMaxLines={1}
        description={
          !agent.is_listed
            ? t("table.access.unlisted.label")
            : agent.is_public && agent.installation_policy !== "AVAILABLE"
              ? policyCopy(`${agent.installation_policy}.label`)
              : undefined
        }
      />
    );
  }

  const columns: TableColumn<Agent>[] = [
    {
      kind: "qualifier",
      selectLabel: (agent) => tableCopy("select", { name: agent.name }),
      // The bulk actions share and delete.
      selectDisabledReason: (agent) =>
        can(agent, "share") || can(agent, "delete")
          ? null
          : t("table.selectReason.noEditAccess"),
    },
    {
      kind: "data",
      field: "name",
      title: t("table.nameColumn.header"),
      weight: 40,
      truncate: true,
      cell: (name, agent) => (
        <AdminNameCell
          icon={agentIcon(agent)}
          title={name}
          // A phone has no Access column, so the access takes the
          // description's line.
          description={
            isMobile ? accessTitle(agentAccessKind(agent)) : agent.description
          }
        />
      ),
    },
    {
      kind: "data",
      id: "owner",
      value: ownerTitle,
      title: t("table.createdByColumn.header"),
      weight: 25,
      truncate: true,
      cell: (_owner: unknown, agent: Agent) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {ownerTitle(agent)}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "access",
      title: t("table.accessColumn.header"),
      width: { weight: 20 },
      cell: renderAccess,
    },
    {
      kind: "actions",
      cell: (agent) => (
        <MoreMenu
          label={tableCopy("menu", { name: agent.name })}
          width={60}
          items={menu.menu(agent)}
        />
      ),
    },
  ];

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
        label={tabCopy("agents")}
        items={[...rows]}
        columns={isMobile ? phoneColumns : columns}
        getRowId={(agent) => String(agent.id)}
        selectionBehavior="multi-select"
        values={bulk.selectedIds}
        onSelectionChange={bulk.select}
        onRowClick={onOpen}
        getRowLabel={(agent) => tableCopy("open", { name: agent.name })}
        draggable={onReorder && !bulk.busy ? { onReorder } : undefined}
        emptyState={emptyState(
          owner !== null || group !== null || access !== null
        )}
        search={{
          value: query,
          onChange,
          placeholder,
          ref: searchRef,
          readOnly: bulk.busy,
        }}
        filters={[
          ownerOptions.values.size > 1 && (
            <AdminSourceFilter
              key="owner"
              label={t("ownerFilter.label")}
              allLabel={t("ownerFilter.all")}
              value={owner}
              options={ownerOptions.options}
              disabled={bulk.busy}
              onChange={(next) =>
                onFiltersChange({ ...filters, owner: next, group })
              }
            />
          ),
          groupFilter.groups.length > 0 && (
            <GroupFilter
              key="group"
              filter={groupFilter}
              disabled={bulk.busy}
              onChange={(next) =>
                onFiltersChange({ ...filters, owner, group: next })
              }
            />
          ),
          <AdminSourceFilter
            key="access"
            label={t("accessFilter.label")}
            allLabel={t("accessFilter.all")}
            value={access}
            options={AGENT_ACCESS_KINDS.map((kind) => ({
              value: kind,
              title: accessTitle(kind),
            }))}
            disabled={bulk.busy}
            onChange={(next) =>
              onFiltersChange({
                ...filters,
                owner,
                group,
                access: next !== null && isAgentAccessKind(next) ? next : null,
              })
            }
          />,
        ]}
        actions={bulk.toolbarActions}
      />
      {bulk.modals}
      {menu.modals}
    </>
  );
}
