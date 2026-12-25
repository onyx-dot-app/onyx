"use client";

import { useTranslations } from "next-intl";
import type { AgentBulkSharing } from "@onyx-ai/shared/api";
import type { DropdownMenuItem, DropdownView } from "@opal/components";
import { SvgCheck, SvgChevronLeft, SvgUsers } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import { Permission } from "@/lib/types";
import { sharedValue } from "@/lib/utils";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { useAgentBulkSelection } from "@/lib/agents/hooks";
import type { AdminAgent, AvatarAgent } from "@/lib/agents/types";
import { can } from "@/lib/permissions/resource-actions";
import BulkAgentSharingModal from "@/sections/modals/agents/BulkAgentSharingModal";
import {
  useBulkActions,
  type BulkActions,
} from "@/sections/customize/useBulkActions";
import { AGENT_INSTALLATION_POLICIES } from "@/lib/skills/installationPolicy";

/** An agent's avatar as an icon, for a row or a list. */
export function agentIcon(agent: AvatarAgent): IconFunctionComponent {
  return function AgentIcon({ size }) {
    return <AgentAvatar agent={agent} size={size} />;
  };
}

/** The Availability item of the bulk menu, with its submenu of levels, as
 * skills and plugins have Install. The level every selected agent has shows
 * a check. */
function useAvailabilityMenuItem(): (
  agents: readonly AdminAgent[],
  options: {
    disabled: boolean;
    onSelect: (sharing: AgentBulkSharing) => void;
  }
) => DropdownMenuItem {
  const policyCopy = useTranslations("agents.modals.shareAgent.policy");
  const levelCopy = useInstallationPolicyCopy();
  return (agents, { disabled, onSelect }) => {
    const current = sharedValue(
      agents.map((agent) => agent.installation_policy)
    );
    const view: DropdownView = {
      items: [
        {
          kind: "action",
          id: "back",
          icon: SvgChevronLeft,
          title: policyCopy("title"),
          onSelect: (views) => views.pop(),
        },
        ...AGENT_INSTALLATION_POLICIES.map(
          (policy): DropdownMenuItem => ({
            kind: "action",
            id: `availability-${policy}`,
            icon: policy === current ? SvgCheck : undefined,
            title: levelCopy.label(policy),
            description: levelCopy.description(policy),
            onSelect: () =>
              onSelect({
                installation_policy: policy,
                user_shares: [],
                group_shares: [],
              }),
          })
        ),
      ],
    };
    return {
      kind: "action",
      id: "availability",
      icon: SvgUsers,
      title: policyCopy("title"),
      description: current ? levelCopy.label(current) : undefined,
      disabled,
      onSelect: (views) => views.push(view),
    };
  };
}

/** The bulk toolbar actions, failure report and dialogs for the admin table
 * of agents. */
export function useAgentBulkActions({
  items,
}: {
  items: readonly AdminAgent[];
}): BulkActions<AdminAgent> {
  const t = useTranslations("admin.agents.bulk");
  const selection = useAgentBulkSelection(items);
  const availabilityItem = useAvailabilityMenuItem();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_AGENTS
  );
  return useBulkActions({
    selection,
    deleteCopy: {
      oneTitle: (name) => t("deleteOneTitle", { name }),
      oneDescription: t("deleteOneDescription"),
      title: (count) => t("deleteTitle", { count }),
      description: (count) => t("deleteDescription", { count }),
    },
    canDelete: (agent) => !agent.builtin_persona && can(agent, "delete"),
    icon: agentIcon,
    sharing: (props) => <BulkAgentSharingModal {...props} />,
    // Only an organization-wide agent manager sets availability.
    leadingItems: (selected, { canShare, share }) =>
      isOrganizationManager
        ? [availabilityItem(selected, { disabled: !canShare, onSelect: share })]
        : [],
  });
}
