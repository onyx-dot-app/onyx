"use client";

import { useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import SvgNoResult from "@opal/illustrations/no-result";
import { SvgPlus } from "@opal/icons";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import type { IconProps } from "@opal/types";
import { useAgent, useAgents, usePinnedAgents } from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { checkUserOwnsAgent } from "@/lib/agents/utils";
import { agentHref } from "@/lib/customize/paths";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { placeItem } from "@/lib/customize/placement";
import { hasPermission } from "@/lib/permissions/utils";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { AgentRowControl } from "@/sections/agents/AgentActions";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import {
  CustomizeCatalog,
  CustomizeEmpty,
  useCatalogQuery,
  type PlacedCard,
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
  const navigation = useNavigation();
  const pathname = usePathname();
  const params = useParams<{ id?: string }>();
  const { user, isAdmin, permissions } = useUser();
  const canCreate = hasPermission(permissions, Permission.ADD_AGENTS);
  const { agents, isLoading, error } = useAgents({ includeExamples: true });
  const { pinnedAgents } = usePinnedAgents();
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

  const pinnedIds = new Set(pinnedAgents.map((agent) => agent.id));
  const rows = items.flatMap((agent): PlacedCard[] => {
    const placement = placeItem({
      kind: "agent",
      agent,
      mine: checkUserOwnsAgent(user, agent),
      pinned: pinnedIds.has(agent.id),
    });
    if (!placement) return [];
    return [
      {
        placement,
        searchText: [
          agent.name,
          agent.description,
          ...(agent.labels ?? []).map((label) => label.name),
        ].join(" "),
        card: {
          id: String(agent.id),
          icon: (props: IconProps) => <AgentAvatar agent={agent} {...props} />,
          title: agent.name,
          description: agent.description,
          badge: agent.is_featured
            ? agentsCopy("modals.viewer.featured.label")
            : undefined,
          // A guest cannot open an agent's page (it needs sign-in), so the
          // card opens a chat with the agent, as it did before.
          href: user?.is_anonymous_user
            ? (`/app?${SEARCH_PARAM_NAMES.AGENT_ID}=${agent.id}` as const)
            : agentHref(agent.id),
          control: <AgentRowControl agent={agent} placement={placement} />,
        },
      },
    ];
  });

  // Hidden without the permission, as on Skills, Integrations and Plugins.
  const create = canCreate && (
    <Button
      icon={SvgPlus}
      aria-label={NEW_AGENT_BUTTON_ARIA_LABEL}
      {...navigation.linkTo("/app/customize/agents/new")}
    >
      {agentsCopy("navigation.newAgent.label")}
    </Button>
  );
  return (
    <CustomizeCatalog
      tab="agents"
      query={query}
      onQueryChange={setQuery}
      rows={rows}
      empty={rows.length === 0}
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
