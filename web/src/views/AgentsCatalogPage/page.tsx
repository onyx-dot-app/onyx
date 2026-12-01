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
import { NoItems, NoResults } from "@/lib/common/components";
import { useNavigation } from "@opal/navigation";
import { Button, InputTypeIn } from "@opal/components";
import { SvgPlus } from "@opal/icons";
import { useAgentsFilters } from "@/sections/agents/AgentsFilters";
import { AgentRow } from "@/sections/agents/AgentRow";
import { CustomizeGroup } from "@/sections/customize/CustomizeList";

// e2e locator, not user copy.
const NEW_AGENT_BUTTON_ARIA_LABEL = "AgentsPage/new-agent-button";

const AGENT_GROUPS = ["featured", "mine", "others"] as const;
type AgentGroup = (typeof AGENT_GROUPS)[number];

export default function AgentsCatalogPage() {
  const t = useTranslations("agents");
  const { agents, isLoading, error } = useAgents();
  const { user, permissions } = useUser();
  const navigation = useNavigation();
  const canCreateAgent = hasPermission(permissions, Permission.ADD_AGENTS);
  const [searchQuery, setSearchQuery] = useState("");
  // One viewer for the listing, so the id lives here rather than in whichever
  // row happened to be clicked.
  const [viewedAgentId, setViewedAgentId] = useState<number | null>(null);
  // The row that opened the viewer: focus goes back to it on close.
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
        title={t("navigation.header.title")}
        stackActionsOnMobile
        actions={[
          <Section key="search" height="auto" basis={16}>
            <InputTypeIn
              icon="search"
              value={searchQuery}
              placeholder={t("navigation.search.placeholder")}
              aria-label={t("navigation.search.placeholder")}
              onChange={(event) => setSearchQuery(event.target.value)}
            />
          </Section>,
          <Section key="filter" width="auto" height="auto">
            {filterButton}
          </Section>,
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
      />

      <SettingsLayouts.Body>
        {/* A typed search reads as "nothing matched" even when there are no
            agents at all: that is what the user just asked. */}
        {visible.length === 0 && searchQuery.trim() !== "" ? (
          <NoResults item={t("navigation.empty.item")} />
        ) : visible.length === 0 ? (
          <NoItems
            item={t("navigation.empty.item")}
            description={
              nonBuiltinAgents.length === 0
                ? t("navigation.empty.description")
                : t("navigation.empty.filteredDescription")
            }
          />
        ) : (
          AGENT_GROUPS.map((group) => (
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
          ))
        )}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
