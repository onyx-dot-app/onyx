"use client";

import { useSearchableGrid } from "@opal/hooks";
import { SettingsLayouts } from "@opal/layouts";
import type { MinimalAgent } from "@/lib/agents/types";
import { useAgentsFilters } from "@/sections/agents/AgentsFilters";
import { CUSTOMIZE_ITEM_SELECTOR } from "@/sections/customize/CustomizeLayout";
import AgentsCatalogHeader from "@/views/AgentsCatalogPage/AgentsCatalogHeader";

const NO_AGENTS: MinimalAgent[] = [];

function ignoreQuery() {}

/** The agents catalog while it loads: the page's own header, so its buttons
 * do not come in after the page. */
export default function AgentsCatalogLoading() {
  const search = useSearchableGrid({
    query: "",
    setQuery: ignoreQuery,
    itemSelector: CUSTOMIZE_ITEM_SELECTOR,
  });
  const { filterButton } = useAgentsFilters(NO_AGENTS);
  return (
    <SettingsLayouts.Root width="lg" loading>
      <AgentsCatalogHeader
        search={search}
        query=""
        onQueryChange={ignoreQuery}
        filterButton={filterButton}
      />
      <SettingsLayouts.Body />
    </SettingsLayouts.Root>
  );
}
