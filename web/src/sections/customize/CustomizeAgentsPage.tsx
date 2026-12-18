"use client";

import { useEffect, useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Button } from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { SvgPlus } from "@opal/icons";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import type { IconProps } from "@opal/types";
import { useAgent, useAgents } from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import { groupBySection, searchItems } from "@/lib/customize/catalog";
import { agentHref } from "@/lib/customize/paths";
import { hasPermission } from "@/lib/permissions/utils";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { AgentMenu } from "@/sections/agents/AgentActions";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  useCatalogQuery,
  type CatalogCard,
} from "@/sections/customize/CustomizeList";
import AgentEditorPage from "@/views/AgentEditorPage/page";
import AgentEditorLoading from "@/views/AgentEditorPage/loading";

// Tests find the header's button by this label, so the empty state's button
// leaves it out.
const NEW_AGENT_BUTTON_ARIA_LABEL = "AgentsPage/new-agent-button";

function AgentEditor({ agentId }: { agentId: number }) {
  const navigation = useNavigation();
  const { agent, isLoading, refresh } = useAgent(agentId);
  useEffect(() => {
    if (!isLoading && !agent) navigation.go("/app/customize/agents");
  }, [isLoading, agent, navigation]);
  if (!agent) return <AgentEditorLoading />;
  return <AgentEditorPage agent={agent} refreshAgent={refresh} />;
}

/** The Agents tab of Customize: the catalog, an agent's page, or the editor
 * of a new or existing agent, from the path. */
export default function CustomizeAgentsPage() {
  const t = useTranslations("customize.agents");
  const agentsCopy = useTranslations("agents");
  const locale = useLocale();
  const navigation = useNavigation();
  const pathname = usePathname();
  const params = useParams<{ id?: string }>();
  const { user, isAdmin, permissions } = useUser();
  const canCreate = hasPermission(permissions, Permission.ADD_AGENTS);
  const { agents, isLoading, error } = useAgents({ includeExamples: true });
  const [query, setQuery] = useCatalogQuery("agents");
  // Featured agents lead their section; newer agents come first.
  const items = useMemo(
    () =>
      agents
        .filter((agent) => !agent.builtin_persona)
        .sort(
          (a, b) => Number(b.is_featured) - Number(a.is_featured) || b.id - a.id
        ),
    [agents]
  );

  const openId = Number(params.id);
  if (pathname.endsWith("/new")) return <AgentEditorPage />;
  // The layout keeps this page mounted, so the key gives each agent a new form.
  if (pathname.endsWith("/edit"))
    return <AgentEditor key={openId} agentId={openId} />;
  if (params.id) return <CustomizeAgentPage key={openId} agentId={openId} />;

  function card(agent: MinimalAgent): CatalogCard {
    return {
      id: String(agent.id),
      icon: (props: IconProps) => <AgentAvatar agent={agent} {...props} />,
      title: agent.name,
      description: agent.description,
      note: agent.owner?.email ?? agent.owner_group?.name,
      badge: agent.is_featured
        ? agentsCopy("modals.viewer.featured.label")
        : undefined,
      href: agentHref(agent.id),
      control: <AgentMenu agent={agent} />,
    };
  }
  const sections = groupBySection(
    searchItems(items, query, locale, (agent) =>
      [
        agent.name,
        agent.description,
        ...(agent.labels ?? []).map((l) => l.name),
      ].join(" ")
    ),
    (agent) => ({
      category: checkUserOwnsAgent(user, agent)
        ? "mine"
        : agent.owner || agent.owner_group
          ? "organization"
          : "builtin",
    }),
    locale
  ).map((section) => ({ ...section, items: section.items.map(card) }));

  const create = (
    <Button
      icon={SvgPlus}
      aria-label={NEW_AGENT_BUTTON_ARIA_LABEL}
      disabled={!canCreate}
      tooltip={
        canCreate
          ? undefined
          : agentsCopy("navigation.newAgent.noPermission.tooltip")
      }
      {...(canCreate ? navigation.linkTo("/app/customize/agents/new") : {})}
    >
      {agentsCopy("navigation.newAgent.label")}
    </Button>
  );
  return (
    <CustomizeCatalog
      tab="agents"
      query={query}
      onQueryChange={setQuery}
      sections={sections}
      canCreate={canCreate}
      empty={items.length === 0}
      emptyState={
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("empty.title")}
          description={t("empty.description")}
          action={
            canCreate && (
              <Button
                icon={SvgPlus}
                {...navigation.linkTo("/app/customize/agents/new")}
              >
                {agentsCopy("navigation.newAgent.label")}
              </Button>
            )
          }
        />
      }
      adminLink={isAdmin}
      controls={create}
      loading={isLoading}
      // A failed refresh keeps the agents already shown.
      error={error && agents.length === 0 ? t("loadFailed") : false}
    />
  );
}
