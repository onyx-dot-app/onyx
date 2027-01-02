"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import type { AgentBulkSharing } from "@onyx-ai/shared/api";
import {
  SvgLock,
  SvgOnyxOctagon,
  SvgOrganization,
  SvgUsers,
} from "@opal/icons";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { can } from "@/lib/permissions/resource-actions";
import { Permission } from "@/lib/types";
import type { AdminAgent } from "@/lib/agents/types";
import { usePolicyOptions } from "@/lib/skills/hooks";
import {
  AGENT_INSTALLATION_POLICIES,
  type AgentInstallationPolicy,
} from "@/lib/skills/installationPolicy";
import BulkSharingModal from "@/sections/modals/BulkSharingModal";
import {
  ShareLevelField,
  ShareScopeCards,
} from "@/sections/modals/ShareAccessTable";
import type { BulkSharingProps } from "@/sections/customize/useBulkActions";

const KEEP = "KEEP";
type BulkScope = typeof KEEP | "PRIVATE" | "PUBLIC";

/** Changes the access of the selected agents at once, in the layout of the
 * other share dialogs: people and groups to add, who can use the agents, and
 * their availability. */
export default function BulkAgentSharingModal({
  items,
  open,
  saving,
  onClose,
  onSave,
}: BulkSharingProps<AdminAgent, AgentBulkSharing>) {
  const t = useTranslations("admin.agents.bulk");
  const bulkCopy = useTranslations("skills.bulk");
  const shareCopy = useTranslations("skills.modals.share");
  const chatShareCopy = useTranslations("chat.modals.share");
  const agentShareCopy = useTranslations("agents.modals.shareAgent");
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_AGENTS
  );
  const count = items.length;
  // The API refuses a change of access that the user may not make.
  const canPublish = items.every((agent) => can(agent, "publish"));
  const policyOptions = usePolicyOptions({
    levels: AGENT_INSTALLATION_POLICIES,
  });
  const [scope, setScope] = useState<BulkScope>(KEEP);
  const [policy, setPolicy] = useState<typeof KEEP | AgentInstallationPolicy>(
    KEEP
  );

  return (
    <BulkSharingModal
      icon={SvgOnyxOctagon}
      title={t("shareTitle", { count })}
      description={t("shareDescription")}
      open={open}
      saving={saving}
      onClose={onClose}
      groupPermission={Permission.MANAGE_AGENTS}
      addAccessDescription={t("addAccessDescription")}
      settingsChanged={scope !== KEEP || policy !== KEEP}
      applyLabel={t("apply", { count })}
      onReset={() => {
        setScope(KEEP);
        setPolicy(KEEP);
      }}
      onSave={({ userShares, groupShares }) => {
        const sharing: AgentBulkSharing = {
          user_shares: userShares.map((share) => ({
            user_id: share.user.id,
            permission: share.permission,
          })),
          group_shares: groupShares.map((share) => ({
            group_id: share.group_id,
            permission: share.permission,
          })),
        };
        if (scope !== KEEP) sharing.is_public = scope === "PUBLIC";
        if (policy !== KEEP) sharing.installation_policy = policy;
        return onSave(sharing);
      }}
    >
      <ShareScopeCards
        label={shareCopy("accessTitle")}
        value={scope}
        disabled={saving}
        onChange={canPublish ? setScope : undefined}
        options={[
          {
            value: KEEP,
            title: bulkCopy("unchanged"),
            description: bulkCopy("keepDescription"),
            icon: SvgUsers,
          },
          {
            value: "PRIVATE",
            title: chatShareCopy("scope.invitedOnly.label"),
            description: agentShareCopy("scopeDescription.private"),
            icon: SvgLock,
          },
          {
            value: "PUBLIC",
            title: chatShareCopy("scope.organization.label"),
            description: agentShareCopy("scopeDescription.public"),
            icon: SvgOrganization,
          },
        ]}
      />
      {isOrganizationManager && (
        <ShareLevelField
          title={agentShareCopy("policy.title")}
          description={t("availabilityDescription")}
          value={policy}
          defaultOption={KEEP}
          disabled={saving}
          options={[
            { value: KEEP, title: bulkCopy("unchanged") },
            ...policyOptions,
          ]}
          onChange={(value) => {
            const next =
              value === KEEP
                ? KEEP
                : AGENT_INSTALLATION_POLICIES.find((level) => level === value);
            if (next) setPolicy(next);
          }}
        />
      )}
    </BulkSharingModal>
  );
}
