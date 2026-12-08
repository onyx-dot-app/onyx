"use client";

/**
 * AgentsFilters — shared filter bar for agent lists.
 *
 * Renders "Created By" and "Actions" filter popovers that let users narrow
 * an agent list by creator and by attached tools.
 *
 * Usage:
 *
 * ```tsx
 * const { filtered, filterBar } = useAgentsFilters(agents);
 *
 * return (
 *   <>
 *     <div className="flex flex-row gap-2">{filterBar}</div>
 *     {filtered.map((agent) => (
 *       <AgentRow
 *         key={agent.id}
 *         agent={agent}
 *         mine={checkUserOwnsAgent(user, agent)}
 *         onView={() => openViewer(agent.id)}
 *       />
 *     ))}
 *   </>
 * );
 * ```
 *
 * `useAgentsFilters` returns:
 * - `filtered` — the input agents array with creator and action filters
 *   applied. When no filters are active, this is the original array.
 * - `filterBar` — a React node containing the two filter popovers, ready to
 *   render inline.
 * - `filterButton` — one filter icon whose list holds both filters.
 */

import { useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  SelectButton,
  type DropdownItem,
  type DropdownOption,
  type DropdownRow,
} from "@opal/components";
import { SvgActions, SvgFilter, SvgUser } from "@opal/icons";
import { useAvailableTools } from "@/lib/tools/hooks";
import useUsers from "@/hooks/useUsers";
import { useUser } from "@/providers/UserProvider";
import type { MinimalAgent } from "@/lib/agents/types";
import {
  OPEN_URL_TOOL_ID,
  OPEN_URL_TOOL_NAME,
  SYSTEM_TOOL_ICONS,
} from "@/lib/tools/constants";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type ActionFilterItem = {
  toolId: number;
  name: string;
  systemIcon?: React.FC;
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Returns true when the item is a built-in system tool (Search, Web Search, etc.). */
function isSystemTool(item: ActionFilterItem): boolean {
  return !!item.systemIcon;
}

/**
 * Moves the options whose value is in `leading` to the front of the list,
 * in a group of their own. Every other row keeps its place.
 */
function selectedFirst(
  items: DropdownItem[],
  leading: ReadonlySet<string>
): DropdownItem[] {
  const leads = (row: DropdownRow) =>
    row.kind === "option" && leading.has(row.value);
  const picked = items.flatMap((item) =>
    item.kind === "group" ? item.items.filter(leads) : leads(item) ? [item] : []
  );
  if (picked.length === 0) return items;
  const rest = items.flatMap((item): DropdownItem[] => {
    if (item.kind !== "group") return leads(item) ? [] : [item];
    const rows = item.items.filter((row) => !leads(row));
    return rows.length > 0 ? [{ ...item, items: rows }] : [];
  });
  return [{ kind: "group", items: picked }, ...rest];
}

/**
 * The selection as it stood when a list last opened. Rows picked before the
 * list opened lead it; a row picked while it is open stays in place until
 * the list opens again.
 */
function useSelectionAtOpen(selected: ReadonlySet<string>) {
  const [atOpen, setAtOpen] = useState<ReadonlySet<string>>(new Set());
  const onOpenChange = (open: boolean) => {
    if (open) setAtOpen(new Set(selected));
  };
  return { atOpen, onOpenChange };
}

// ---------------------------------------------------------------------------
// useAgentsFilters
// ---------------------------------------------------------------------------

interface UseAgentsFiltersReturn<T extends MinimalAgent> {
  /** The input agents with all active filters applied. */
  filtered: T[];

  /** A React node containing the two filter popovers, ready to render. */
  filterBar: React.ReactNode;

  /** One filter icon whose list holds both filters, for a header row. */
  filterButton: React.ReactNode;
}

/**
 * Hook that drives the agent filter bar.
 *
 * Accepts an array of agents, derives the available creators and actions,
 * and returns the filtered agents plus a renderable `filterBar`.
 */
export function useAgentsFilters<T extends MinimalAgent>(
  agents: T[]
): UseAgentsFiltersReturn<T> {
  const t = useTranslations("agents");
  const { user } = useUser();
  const { tools: allTools } = useAvailableTools();
  const { data: usersData } = useUsers({ includeApiKeys: false });

  // -- Selection state -------------------------------------------------------

  const [selectedCreatorIds, setSelectedCreatorIds] = useState<Set<string>>(
    new Set()
  );
  const [selectedActionKeys, setSelectedActionKeys] = useState<Set<string>>(
    new Set()
  );

  // -- Creator filter data ---------------------------------------------------

  /** All users in the organization, with the current user first. */
  const uniqueCreators = useMemo(() => {
    let creators = (usersData?.accepted ?? [])
      .map((u) => ({ id: u.id, email: u.email }))
      .sort((a, b) => a.email.localeCompare(b.email));

    // Pin current user to top
    if (user) {
      const hasCurrentUser = creators.some((c) => c.id === user.id);
      if (!hasCurrentUser) {
        creators = [{ id: user.id, email: user.email }, ...creators];
      } else {
        creators = creators.sort((a, b) => {
          if (a.id === user.id) return -1;
          if (b.id === user.id) return 1;
          return a.email.localeCompare(b.email);
        });
      }
    }

    return creators;
  }, [usersData, user]);

  // -- Actions filter data ---------------------------------------------------

  /**
   * Unique actions derived from ALL available tools (not just those on the
   * passed-in agents). This ensures the dropdown is consistent across all
   * pages.
   *
   * Ordering: system tools first (with their dedicated icons), then
   * OpenAPI/custom actions.
   */
  const uniqueActions: ActionFilterItem[] = useMemo(() => {
    const individualTools = new Map<number, ActionFilterItem>();

    allTools.forEach((tool) => {
      // Skip OpenURL — implicit tool, not user-facing
      if (
        tool.in_code_tool_id === OPEN_URL_TOOL_ID ||
        tool.name === OPEN_URL_TOOL_ID ||
        tool.name === OPEN_URL_TOOL_NAME
      ) {
        return;
      }

      individualTools.set(tool.id, {
        toolId: tool.id,
        name: tool.display_name,
        systemIcon: SYSTEM_TOOL_ICONS[tool.name],
      });
    });

    const toolItems = Array.from(individualTools.values());

    const systemItems = toolItems
      .filter((t) => !!t.systemIcon)
      .sort((a, b) => a.name.localeCompare(b.name));

    const otherItems = toolItems
      .filter((t) => !t.systemIcon)
      .sort((a, b) => a.name.localeCompare(b.name));

    return [...systemItems, ...otherItems];
  }, [allTools]);

  // -- Derived selection sets ------------------------------------------------

  const selectedToolIds = useMemo(
    () => new Set(Array.from(selectedActionKeys, Number)),
    [selectedActionKeys]
  );

  // -- Filter button labels --------------------------------------------------

  const creatorFilterButtonText = useMemo(() => {
    if (selectedCreatorIds.size === 0) return t("filters.creator.all.label");
    if (selectedCreatorIds.size === 1) {
      const selectedId = Array.from(selectedCreatorIds)[0];
      const creator = uniqueCreators.find((c) => c.id === selectedId);
      return creator
        ? t("filters.creator.single.label", { email: creator.email })
        : t("filters.creator.all.label");
    }
    return t("filters.creator.multiple.label", {
      count: selectedCreatorIds.size,
    });
  }, [selectedCreatorIds, uniqueCreators, t]);

  const actionsFilterButtonText = useMemo(() => {
    if (selectedActionKeys.size === 0) return t("filters.actions.all.label");
    if (selectedActionKeys.size === 1) {
      const key = Array.from(selectedActionKeys)[0];
      const item = uniqueActions.find((a) => String(a.toolId) === key);
      return item?.name ?? t("filters.actions.all.label");
    }
    return t("filters.actions.multiple.label", {
      count: selectedActionKeys.size,
    });
  }, [selectedActionKeys, uniqueActions, t]);

  // -- Filtered agents -------------------------------------------------------

  const filtered = useMemo(() => {
    // No filters active — return the original array (preserves identity)
    if (selectedCreatorIds.size === 0 && selectedActionKeys.size === 0) {
      return agents;
    }

    return agents.filter((agent) => {
      const creatorMatch =
        selectedCreatorIds.size === 0 ||
        (agent.owner != null && selectedCreatorIds.has(agent.owner.id));

      const actionsMatch =
        selectedActionKeys.size === 0 ||
        agent.tools.some((tool) => selectedToolIds.has(tool.id));

      return creatorMatch && actionsMatch;
    });
  }, [agents, selectedCreatorIds, selectedActionKeys, selectedToolIds]);

  // -- filterBar node --------------------------------------------------------

  const toggleIn =
    (setSelected: React.Dispatch<React.SetStateAction<Set<string>>>) =>
    (key: string) =>
      setSelected((prev) => {
        const next = new Set(prev);
        if (next.has(key)) next.delete(key);
        else next.add(key);
        return next;
      });
  const toggleCreator = toggleIn(setSelectedCreatorIds);
  const toggleAction = toggleIn(setSelectedActionKeys);

  // Each list shows the rows picked before it opened at the top.
  const creatorOpen = useSelectionAtOpen(selectedCreatorIds);
  const actionOpen = useSelectionAtOpen(selectedActionKeys);

  // Rows for the pickers. The list's own search filters them; system tools
  // sit in a group of their own, above the rest.
  const creatorItems: DropdownItem[] = uniqueCreators.map((creator) => ({
    kind: "option",
    value: creator.id,
    icon: SvgUser,
    title: creator.email,
    description:
      user != null && creator.id === user.id
        ? t("filters.creator.me.description")
        : undefined,
  }));
  const actionOption = (action: ActionFilterItem): DropdownOption => ({
    kind: "option",
    value: String(action.toolId),
    icon: action.systemIcon ? action.systemIcon : SvgActions,
    title: action.name,
  });
  const systemActions = uniqueActions.filter(isSystemTool);
  const otherActions = uniqueActions.filter((a) => !isSystemTool(a));
  const actionItems: DropdownItem[] = [];
  if (systemActions.length > 0 && otherActions.length > 0) {
    actionItems.push(
      { kind: "group", items: systemActions.map(actionOption) },
      { kind: "group", items: otherActions.map(actionOption) }
    );
  } else {
    actionItems.push(...uniqueActions.map(actionOption));
  }

  const filterBar = (
    <>
      {/* Created By filter */}
      <Dropdown onOpenChange={creatorOpen.onOpenChange}>
        <Dropdown.Trigger asChild>
          <SelectButton
            variant="select-filter"
            chevron
            labelFont="main-ui-action"
            icon={SvgUser}
            state={selectedCreatorIds.size > 0 ? "selected" : "empty"}
            onClear={() => setSelectedCreatorIds(new Set())}
          >
            {creatorFilterButtonText}
          </SelectButton>
        </Dropdown.Trigger>
        <Dropdown.Data
          label={creatorFilterButtonText}
          search={{ placeholder: t("filters.creator.search.placeholder") }}
          values={selectedCreatorIds}
          onSelect={(option) => toggleCreator(option.value)}
          items={selectedFirst(creatorItems, creatorOpen.atOpen)}
        />
      </Dropdown>

      {/* Actions filter */}
      <Dropdown onOpenChange={actionOpen.onOpenChange}>
        <Dropdown.Trigger asChild>
          <SelectButton
            variant="select-filter"
            chevron
            labelFont="main-ui-action"
            icon={SvgActions}
            state={selectedActionKeys.size > 0 ? "selected" : "empty"}
            onClear={() => setSelectedActionKeys(new Set())}
          >
            {actionsFilterButtonText}
          </SelectButton>
        </Dropdown.Trigger>
        <Dropdown.Data
          label={actionsFilterButtonText}
          search={{ placeholder: t("filters.actions.search.placeholder") }}
          values={selectedActionKeys}
          onSelect={(option) => toggleAction(option.value)}
          items={selectedFirst(actionItems, actionOpen.atOpen)}
        />
      </Dropdown>
    </>
  );

  // One list for both filters. Values carry a prefix, as a creator id and a
  // tool id may be equal.
  const CREATOR_PREFIX = "creator:";
  const ACTION_PREFIX = "action:";
  const combinedValues = new Set([
    ...Array.from(selectedCreatorIds, (id) => CREATOR_PREFIX + id),
    ...Array.from(selectedActionKeys, (key) => ACTION_PREFIX + key),
  ]);
  const prefixed = (prefix: string, items: DropdownItem[]): DropdownOption[] =>
    items.flatMap((item) =>
      item.kind === "option"
        ? [{ ...item, value: prefix + item.value }]
        : item.kind === "group"
          ? prefixed(prefix, item.items)
          : []
    );
  const filterActive = combinedValues.size > 0;
  const combinedOpen = useSelectionAtOpen(combinedValues);
  // Groups cannot nest, so each section's leading rows only move up.
  const leadingFirst = (rows: DropdownOption[]): DropdownOption[] => [
    ...rows.filter((row) => combinedOpen.atOpen.has(row.value)),
    ...rows.filter((row) => !combinedOpen.atOpen.has(row.value)),
  ];
  const filterButton = (
    <Dropdown align="end" onOpenChange={combinedOpen.onOpenChange}>
      <Dropdown.Trigger asChild>
        <Button
          prominence="tertiary"
          icon={SvgFilter}
          // Unset at rest, so an open list still shows on the button.
          interaction={filterActive ? "hover" : undefined}
          aria-label={t("filters.label")}
          tooltip={t("filters.label")}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("filters.label")}
        search={{ placeholder: t("filters.search.placeholder") }}
        values={combinedValues}
        onSelect={(option) => {
          if (option.value.startsWith(CREATOR_PREFIX))
            toggleCreator(option.value.slice(CREATOR_PREFIX.length));
          else if (option.value.startsWith(ACTION_PREFIX))
            toggleAction(option.value.slice(ACTION_PREFIX.length));
        }}
        items={[
          {
            kind: "group",
            title: t("filters.creator.title"),
            foldable: true,
            items: leadingFirst(prefixed(CREATOR_PREFIX, creatorItems)),
          },
          {
            kind: "group",
            title: t("filters.actions.title"),
            foldable: true,
            items: leadingFirst(prefixed(ACTION_PREFIX, actionItems)),
          },
        ]}
      />
    </Dropdown>
  );

  return { filtered, filterBar, filterButton };
}
