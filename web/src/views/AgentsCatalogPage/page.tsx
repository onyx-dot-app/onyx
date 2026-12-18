"use client";

import { useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { AgentViewer } from "@/lib/agents/components";
import { useUser } from "@/providers/UserProvider";
import { hasPermission } from "@/lib/permissions/utils";
import { Permission } from "@/lib/types";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import { useAgents } from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { Section, SettingsLayouts } from "@opal/layouts";
import { GridSearchInput, SearchableListBody } from "@/lib/common/components";
import { useSearchableGrid } from "@opal/hooks";
import { CUSTOMIZE_ITEM_SELECTOR } from "@/sections/customize/CustomizeLayout";
import { useNavigation } from "@opal/navigation";
import { Button } from "@opal/components";
import { SvgOnyxOctagon, SvgPlus } from "@opal/icons";
import { useAgentsFilters } from "@/sections/agents/AgentsFilters";
import { AgentRow } from "@/sections/agents/AgentRow";
import CustomizeGroup from "@/sections/customize/CustomizeGroup";

const NEW_AGENT_BUTTON_ARIA_LABEL = "AgentsPage/new-agent-button";

const AGENT_GROUPS = ["featured", "mine", "others"] as const;
type AgentGroup = (typeof AGENT_GROUPS)[number];

export default function AgentsCatalogPage() {
  const t = useTranslations("agents");
  const { agents, isLoading, error } = useAgents({ includeExamples: true });
  const { user, permissions } = useUser();
  const navigation = useNavigation();
  const canCreateAgent = hasPermission(permissions, Permission.ADD_AGENTS);
  const [searchQuery, setSearchQuery] = useState("");
  // One viewer for the listing, so the id lives here rather than in whichever
  // row happened to be clicked.
  const [viewedAgentId, setViewedAgentId] = useState<number | null>(null);
  const viewerOpenerRef = useRef<HTMLElement | null>(null);
  function openViewer(agentId: number) {
    const opener = document.activeElement;
    viewerOpenerRef.current = opener instanceof HTMLElement ? opener : null;
    setViewedAgentId(agentId);
  }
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
  const search = useSearchableGrid({
    query: searchQuery,
    setQuery: setSearchQuery,
    itemSelector: CUSTOMIZE_ITEM_SELECTOR,
  });
  const { gridRef } = search;

  const visible = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return filtered
      .filter(
        (agent) =>
          agent.name.toLowerCase().includes(query) ||
          agent.labels?.some((label) =>
            label.name.toLowerCase().includes(query)
          )
      )
      .sort((a, b) => b.id - a.id);
  }, [filtered, searchQuery]);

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
      <SettingsLayouts.Header
        icon={SvgOnyxOctagon}
        title={t("navigation.header.title")}
        stackActionsOnMobile
        actions={[
          <Button
            key="primary"
            {...(canCreateAgent ? navigation.linkTo("/app/agents/create") : {})}
            icon={SvgPlus}
            aria-label={NEW_AGENT_BUTTON_ARIA_LABEL}
            disabled={!canCreateAgent}
            tooltip={
              !canCreateAgent
                ? t("navigation.newAgent.noPermission.tooltip")
                : undefined
            }
          >
            {t("navigation.newAgent.label")}
          </Button>,
        ]}
      >
        <Section flexDirection="row" alignItems="center" height="auto" gap={2}>
          <GridSearchInput
            search={search}
            value={searchQuery}
            onChange={setSearchQuery}
            item={t("navigation.empty.item")}
            label={t("navigation.search.placeholder")}
          />
          {filterButton}
        </Section>
      </SettingsLayouts.Header>

      <SettingsLayouts.Body>
        {/* The arrow keys move between the rows in here. It has a box, so
            the pointer reaches it and ends keyboard mode. */}
        <Section ref={gridRef} gap={8} alignItems="stretch" height="auto">
          <SearchableListBody
            query={searchQuery}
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
                      onView={() => openViewer(agent.id)}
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
