"use client";

import { useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useNavigation, useParams, usePathname } from "@opal/navigation";
import { Button, MessageCard } from "@opal/components";
import { IllustrationContent, Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus } from "@opal/icons";
import SvgNoResult from "@opal/illustrations/no-result";
import useOnMount from "@/hooks/useOnMount";
import { useAdminAgents } from "@/lib/agents/hooks";
import { updateAgentDisplayPriorities } from "@/lib/agents/svc";
import type { Agent } from "@/lib/agents/types";
import { adminAgentHref, agentEditorHref } from "@/lib/customize/paths";
import { hasPermission } from "@/lib/permissions/utils";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import { can } from "@/lib/permissions/resource-actions";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import CustomizeAgentPage from "@/sections/customize/CustomizeAgentPage";
import { CustomizeEmpty } from "@/sections/customize/CustomizeList";
import AdminAgentsTable, {
  NO_ADMIN_AGENTS_FILTERS,
  type AdminAgentsFilters,
} from "@/sections/agents/AdminAgentsTable";
import AgentEditorPage from "@/views/AgentEditorPage/page";
import EditAgentPage from "@/views/AgentEditorPage/EditAgentPage";

/** Matches the server's order: display_priority (nulls last), then |id|. */
function compareAgentOrder(a: Agent, b: Agent): number {
  const pa = a.display_priority ?? Number.POSITIVE_INFINITY;
  const pb = b.display_priority ?? Number.POSITIVE_INFINITY;
  if (pa !== pb) return pa - pb;
  return Math.abs(a.id) - Math.abs(b.id);
}

/**
 * Merges the reordered visible IDs back into the full agent order and returns
 * the priority map for every agent whose position changed. The table may show
 * a filtered subset, and untouched agents may have stale or null priorities,
 * so the whole list is renumbered.
 */
export function buildDisplayPriorityMap(
  allAgents: readonly Agent[],
  reorderedVisibleIds: string[]
): Record<string, number> {
  const visible = new Set(reorderedVisibleIds);
  const queue = [...reorderedVisibleIds];
  const fullOrder = allAgents.map((agent) => {
    const id = String(agent.id);
    return visible.has(id) ? (queue.shift() ?? id) : id;
  });

  const priorityById = new Map(
    allAgents.map((agent) => [String(agent.id), agent.display_priority])
  );
  const changed: Record<string, number> = {};
  fullOrder.forEach((id, index) => {
    if (priorityById.get(id) !== index) changed[id] = index;
  });
  return changed;
}

/** Admin → Agents: the organization's agents in the admin table, one
 * agent's page, or the editor of a new or existing agent. It stays mounted
 * across all of them, so its search and filters stay. */
export default function AdminAgentsPage() {
  const openId = useParams<{ id?: string }>().id;
  const pathname = usePathname();
  const { permissions } = useUser();
  const canCreate = hasPermission(permissions, Permission.ADD_AGENTS);
  const t = useTranslations("admin.agents");
  const listCopy = useTranslations("customize.agents");
  const agentsCopy = useTranslations("agents");
  const navigation = useNavigation();
  const { agents, error, isLoading, refresh } = useAdminAgents();
  const [searchQuery, setSearchQuery] = useState("");
  const [filters, setFilters] = useState<AdminAgentsFilters>(
    NO_ADMIN_AGENTS_FILTERS
  );
  const searchInputRef = useRef<HTMLInputElement>(null);

  useOnMount(() => {
    searchInputRef.current?.focus();
  });

  // The default agent has its own admin page.
  const ordered = useMemo(
    () =>
      agents.filter((agent) => !agent.builtin_persona).sort(compareAgentOrder),
    [agents]
  );
  const canReorder = ordered.some((agent) => can(agent, "reorder"));

  async function handleReorder(orderedIds: string[]) {
    const priorityMap = buildDisplayPriorityMap(ordered, orderedIds);
    if (Object.keys(priorityMap).length === 0) return;

    // Apply the new order locally so the row does not snap back while saving.
    void refresh(
      (current) =>
        Array.isArray(current)
          ? current.map((agent) => {
              const priority = priorityMap[String(agent.id)];
              return priority === undefined
                ? agent
                : { ...agent, display_priority: priority };
            })
          : current,
      { revalidate: false }
    );

    try {
      await updateAgentDisplayPriorities(priorityMap);
    } catch (err) {
      toast.error(
        err instanceof Error ? err.message : t("reorderError.message")
      );
    }
    void refresh();
  }

  const agentId = openId === undefined ? NaN : Number(openId);
  if (pathname.endsWith("/new")) return <AgentEditorPage />;
  // The layout keeps this page mounted, so the key gives each agent a new form.
  if (pathname.endsWith("/edit"))
    return <EditAgentPage key={openId} agentId={agentId} />;
  if (openId !== undefined)
    return <CustomizeAgentPage key={openId} agentId={agentId} from="admin" />;

  const addButton = (
    <Button icon={SvgPlus} {...navigation.linkTo(agentEditorHref("admin"))}>
      {agentsCopy("navigation.newAgent.label")}
    </Button>
  );

  return (
    <CustomizeLayout
      tab="agents"
      testId="AdminAgentsPage/container"
      controls={canCreate && addButton}
    >
      {isLoading && <IconLoader />}

      {error && !isLoading && (
        <MessageCard variant="error" title={listCopy("loadFailed")} />
      )}

      {!isLoading && !error && ordered.length === 0 && (
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={listCopy("empty.title")}
          description={t("emptyState.noAgents")}
          action={canCreate && addButton}
        />
      )}
      {!isLoading && !error && ordered.length > 0 && (
        <Section height="auto" alignItems="stretch">
          <AdminAgentsTable
            agents={ordered}
            search={{
              value: searchQuery,
              onChange: setSearchQuery,
              placeholder: t("search.placeholder"),
              ref: searchInputRef,
            }}
            filters={filters}
            onFiltersChange={setFilters}
            onOpen={(agent) => navigation.go(adminAgentHref(agent.id))}
            onReorder={canReorder ? handleReorder : undefined}
            emptyState={(filtered) => (
              <IllustrationContent
                illustration={SvgNoResult}
                title={t("emptyState.title")}
                description={
                  filtered
                    ? t("emptyState.filterDescription")
                    : t("emptyState.description")
                }
              />
            )}
          />
        </Section>
      )}
    </CustomizeLayout>
  );
}
