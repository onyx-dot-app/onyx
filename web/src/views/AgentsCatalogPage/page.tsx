"use client";

import {
  useCallback,
  useDeferredValue,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { useTranslations } from "next-intl";
import { AgentViewer } from "@/lib/agents/components";
import { useUser } from "@/providers/UserProvider";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import { useAgents } from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { Section, SettingsLayouts } from "@opal/layouts";
import { SearchableListBody } from "@/lib/common/components";
import { useSearchableGrid } from "@opal/hooks";
import { CUSTOMIZE_ITEM_SELECTOR } from "@/sections/customize/CustomizeLayout";
import { useAgentsFilters } from "@/sections/agents/AgentsFilters";
import { AgentRow } from "@/sections/agents/AgentRow";
import CustomizeGroup from "@/sections/customize/CustomizeGroup";
import AgentsCatalogHeader from "@/views/AgentsCatalogPage/AgentsCatalogHeader";

const AGENT_GROUPS = ["featured", "mine", "others"] as const;
type AgentGroup = (typeof AGENT_GROUPS)[number];

export default function AgentsCatalogPage() {
  const t = useTranslations("agents");
  const { agents, isLoading, error } = useAgents({ includeExamples: true });
  const { user } = useUser();
  const [searchQuery, setSearchQuery] = useState("");
  // The field takes each key at once; the list follows.
  const listQuery = useDeferredValue(searchQuery);
  // One viewer for the listing, so the id lives here rather than in whichever
  // row happened to be clicked.
  const [viewedAgentId, setViewedAgentId] = useState<number | null>(null);
  const viewerOpenerRef = useRef<HTMLElement | null>(null);
  // Stable, so a memoized row skips the page's renders.
  const openViewer = useCallback((agentId: number) => {
    const opener = document.activeElement;
    viewerOpenerRef.current = opener instanceof HTMLElement ? opener : null;
    setViewedAgentId(agentId);
  }, []);
  function closeViewer() {
    setViewedAgentId(null);
    const opener = viewerOpenerRef.current;
    viewerOpenerRef.current = null;
    // After the dialog unmounts and its own focus handling runs.
    requestAnimationFrame(() => opener?.focus());
  }

  const nonBuiltinAgents = useMemo(
    () => agents.filter((a) => !a.builtin_persona),
    [agents]
  );

  const { filtered, filterButton } = useAgentsFilters(nonBuiltinAgents);
  const grid = useSearchableGrid({
    query: searchQuery,
    setQuery: setSearchQuery,
    itemSelector: CUSTOMIZE_ITEM_SELECTOR,
  });
  const search = {
    ...grid,
    onSearchKeyDown: (event: KeyboardEvent<HTMLInputElement>) => {
      // Until the list follows the text, its first row can be one that the
      // search is about to remove, and focus would go with it.
      const entersList = event.key === "Enter" || event.key === "ArrowDown";
      if (entersList && listQuery !== searchQuery) event.preventDefault();
      else grid.onSearchKeyDown(event);
    },
  };
  const { gridRef } = search;

  const visible = useMemo(() => {
    const query = listQuery.trim().toLowerCase();
    return filtered
      .filter(
        (agent) =>
          agent.name.toLowerCase().includes(query) ||
          agent.labels?.some((label) =>
            label.name.toLowerCase().includes(query)
          )
      )
      .sort((a, b) => b.id - a.id);
  }, [filtered, listQuery]);

  function groupOf(agent: MinimalAgent): AgentGroup {
    if (agent.is_featured) return "featured";
    return checkUserOwnsAgent(user, agent) ? "mine" : "others";
  }

  return (
    <SettingsLayouts.Root
      width="lg"
      loading={isLoading}
      // A failed refresh keeps the agents already shown.
      error={!!error && agents.length === 0}
      data-testid="AgentsPage/container"
      aria-label={t("navigation.page.ariaLabel")}
    >
      <AgentViewer agentId={viewedAgentId} onClose={closeViewer} />
      <AgentsCatalogHeader
        search={search}
        query={searchQuery}
        onQueryChange={setSearchQuery}
        filterButton={filterButton}
      />

      <SettingsLayouts.Body>
        {/* The arrow keys move between the rows in here. It has a box, so
            the pointer reaches it and ends keyboard mode. */}
        <Section ref={gridRef} gap={8} alignItems="stretch" height="auto">
          <SearchableListBody
            query={listQuery}
            hasMatches={visible.length > 0}
            item={t("navigation.empty.item")}
            emptyDescription={
              nonBuiltinAgents.length === 0
                ? t("navigation.empty.description")
                : t("navigation.empty.filteredDescription")
            }
          >
            {AGENT_GROUPS.map((group) => (
              <CustomizeGroup
                key={group}
                title={t(`navigation.sections.${group}.title`)}
              >
                {visible
                  .filter((agent) => groupOf(agent) === group)
                  .map((agent) => (
                    <AgentRow
                      key={agent.id}
                      agent={agent}
                      mine={checkUserOwnsAgent(user, agent)}
                      viewing={agent.id === viewedAgentId}
                      onView={openViewer}
                    />
                  ))}
              </CustomizeGroup>
            ))}
          </SearchableListBody>
        </Section>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
