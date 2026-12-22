"use client";

import { useTranslations } from "next-intl";
import type { IconFunctionComponent } from "@opal/types";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { useAgentBulkSelection } from "@/lib/agents/hooks";
import type { Agent, AnswerAgent } from "@/lib/agents/types";
import { can } from "@/lib/permissions/resource-actions";
import BulkAgentSharingModal from "@/sections/modals/agents/BulkAgentSharingModal";
import {
  useBulkActions,
  type BulkActions,
} from "@/sections/customize/useBulkActions";

/** An agent's avatar as an icon, for a row or a list. */
export function agentIcon(agent: AnswerAgent): IconFunctionComponent {
  return function AgentIcon({ size }) {
    return <AgentAvatar agent={agent} size={size} />;
  };
}

interface AgentBulkActionsOptions {
  items: readonly Agent[];
  /** Called with the ids of the agents a delete removed. */
  onDeleted?: (ids: ReadonlySet<string>) => void;
}

/** The bulk toolbar actions, failure report and dialogs for the admin table
 * of agents. */
export function useAgentBulkActions({
  items,
  onDeleted,
}: AgentBulkActionsOptions): BulkActions<Agent> {
  const t = useTranslations("admin.agents.bulk");
  const { failuresTitle, ...selection } = useAgentBulkSelection({
    items,
    onDeleted,
  });
  return useBulkActions({
    selection,
    failuresTitle,
    deleteCopy: {
      oneTitle: (name) => t("deleteOneTitle", { name }),
      oneDescription: t("deleteOneDescription"),
      title: (count) => t("deleteTitle", { count }),
      description: (count) => t("deleteDescription", { count }),
    },
    canDelete: (agent) => !agent.builtin_persona && can(agent, "delete"),
    icon: agentIcon,
    sharing: (props) => <BulkAgentSharingModal {...props} />,
  });
}
