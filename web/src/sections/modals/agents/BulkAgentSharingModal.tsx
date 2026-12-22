"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import type { AgentBulkSharing } from "@onyx-ai/shared/api";
import { Button, Card, Divider, Modal, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  SvgLock,
  SvgOnyxOctagon,
  SvgOrganization,
  SvgUser,
  SvgUsers,
} from "@opal/icons";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { can } from "@/lib/permissions/resource-actions";
import { Permission } from "@/lib/types";
import useShareableUsers from "@/hooks/useShareableUsers";
import useShareableGroups from "@/hooks/useShareableGroups";
import type { Agent, PersonaSharePermission } from "@/lib/agents/types";
import { usePolicyOptions } from "@/lib/skills/hooks";
import { SharePeoplePicker } from "@/sections/modals/SharePeoplePicker";
import {
  ShareAccessTable,
  ShareLevelField,
  ShareScopeCards,
} from "@/sections/modals/ShareAccessTable";
import { useSharePermissionOptions } from "@/sections/modals/shareAccessConstants";
import type {
  ShareDraftGroupShare,
  ShareDraftUserShare,
} from "@/sections/modals/shareDraftState";
import { SharePermissionMenu } from "@/lib/permissions/components";
import type { BulkSharingProps } from "@/sections/customize/useBulkActions";

const KEEP = "KEEP";
const AGENT_POLICIES = ["REQUIRED", "DEFAULT", "AVAILABLE"] as const;
type AgentPolicy = (typeof AGENT_POLICIES)[number];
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
}: BulkSharingProps<Agent, AgentBulkSharing>) {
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
  const policyOptions = usePolicyOptions({ levels: AGENT_POLICIES });
  const permissionOptions = useSharePermissionOptions();
  // The parent keeps this modal mounted; fetch only while it is open.
  const { data: users } = useShareableUsers({
    includeApiKeys: true,
    enabled: open,
  });
  const { data: groups } = useShareableGroups(open);
  const [scope, setScope] = useState<BulkScope>(KEEP);
  const [policy, setPolicy] = useState<typeof KEEP | AgentPolicy>(KEEP);
  const [userShares, setUserShares] = useState<
    ShareDraftUserShare<PersonaSharePermission>[]
  >([]);
  const [groupShares, setGroupShares] = useState<
    ShareDraftGroupShare<PersonaSharePermission>[]
  >([]);
  const changed =
    scope !== KEEP ||
    policy !== KEEP ||
    userShares.length > 0 ||
    groupShares.length > 0;

  // The parent keeps this modal mounted, so a generic close (X, backdrop)
  // keeps the staged edits. Cancel and a submitted save discard them.
  function reset() {
    setScope(KEEP);
    setPolicy(KEEP);
    setUserShares([]);
    setGroupShares([]);
  }

  function removeUser(userId: string) {
    setUserShares((shares) =>
      shares.filter((share) => share.user.id !== userId)
    );
  }

  function removeGroup(groupId: number) {
    setGroupShares((shares) =>
      shares.filter((share) => share.group_id !== groupId)
    );
  }

  async function save() {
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
    await onSave(sharing);
    reset();
  }

  return (
    <Modal
      open={open}
      onOpenChange={(isOpen) => {
        if (!isOpen && !saving) onClose();
      }}
    >
      <Modal.Content width="md" height="fit">
        <Modal.Header
          icon={SvgOnyxOctagon}
          title={t("shareTitle", { count })}
          description={t("shareDescription")}
          onClose={() => {
            if (!saving) onClose();
          }}
        />
        <Modal.Body padding={2}>
          <Card padding={2}>
            <Section gap={2} height="auto" alignItems="stretch">
              <SharePeoplePicker
                disabled={saving}
                users={users ?? []}
                groups={groups ?? []}
                sharedUserIds={userShares.map((share) => share.user.id)}
                sharedGroupIds={groupShares.map((share) => share.group_id)}
                onAddUser={(user) =>
                  setUserShares((shares) => [
                    ...shares,
                    { user, permission: "VIEWER" },
                  ])
                }
                onAddGroup={(group) =>
                  setGroupShares((shares) => [
                    ...shares,
                    {
                      group_id: group.id,
                      group_name: group.name,
                      permission: "VIEWER",
                    },
                  ])
                }
                onRemoveUser={removeUser}
                onRemoveGroup={removeGroup}
              />
              <ShareAccessTable
                label={shareCopy("peopleTitle")}
                rows={[
                  ...userShares.map((share) => ({
                    id: `user:${share.user.id}`,
                    name: share.user.email,
                    icon: SvgUser,
                    trailing: (
                      <SharePermissionMenu
                        ariaLabel={shareCopy("permissionMenu.ariaLabel", {
                          name: share.user.email,
                        })}
                        disabled={saving}
                        onChange={(next) =>
                          setUserShares((shares) =>
                            shares.map((current) =>
                              current.user.id === share.user.id
                                ? { ...current, permission: next }
                                : current
                            )
                          )
                        }
                        onRemove={() => removeUser(share.user.id)}
                        options={permissionOptions}
                        value={share.permission}
                        layout="row"
                      />
                    ),
                  })),
                  ...groupShares.map((share) => ({
                    id: `group:${share.group_id}`,
                    name: share.group_name,
                    icon: SvgUsers,
                    trailing: (
                      <SharePermissionMenu
                        ariaLabel={shareCopy("permissionMenu.ariaLabel", {
                          name: share.group_name,
                        })}
                        disabled={saving}
                        onChange={(next) =>
                          setGroupShares((shares) =>
                            shares.map((current) =>
                              current.group_id === share.group_id
                                ? { ...current, permission: next }
                                : current
                            )
                          )
                        }
                        onRemove={() => removeGroup(share.group_id)}
                        options={permissionOptions}
                        value={share.permission}
                        layout="row"
                      />
                    ),
                  })),
                ]}
              />
              <Text as="p" font="secondary-body" color="text-03">
                {t("addAccessDescription")}
              </Text>
              <Divider paddingParallel={0} paddingPerpendicular={0} />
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
                        : AGENT_POLICIES.find((level) => level === value);
                    if (next) setPolicy(next);
                  }}
                />
              )}
            </Section>
          </Card>
        </Modal.Body>
        <Modal.Footer>
          <Button
            prominence="secondary"
            disabled={saving}
            onClick={() => {
              reset();
              onClose();
            }}
          >
            {shareCopy("cancelButton.label")}
          </Button>
          <Button disabled={!changed || saving} onClick={() => void save()}>
            {t("apply", { count })}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
