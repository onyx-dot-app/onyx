"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import type { AgentBulkSharing } from "@onyx-ai/shared/api";
import { Button, InputSingleSelect, Modal, Text } from "@opal/components";
import { Content, InputPadder, Section } from "@opal/layouts";
import { SvgOnyxOctagon, SvgUsers } from "@opal/icons";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { can } from "@/lib/permissions/resource-actions";
import { Permission } from "@/lib/types";
import useShareableUsers from "@/hooks/useShareableUsers";
import useShareableGroups from "@/hooks/useShareableGroups";
import type { Agent, PersonaSharePermission } from "@/lib/agents/types";
import { usePolicyOptions } from "@/lib/skills/hooks";
import {
  useShareScopeOptions,
  type ShareScope,
} from "@/sections/modals/shareAccessConstants";
import {
  AddPeoplePicker,
  useStagedPeople,
} from "@/sections/modals/AddPeoplePicker";
import { SharePermissionMenu } from "@/lib/permissions/components";
import type { BulkSharingProps } from "@/sections/customize/useBulkActions";

const KEEP = "KEEP";
const AGENT_POLICIES = ["REQUIRED", "DEFAULT", "AVAILABLE"] as const;
type AgentPolicy = (typeof AGENT_POLICIES)[number];

/** Changes the access of the selected agents at once: their availability,
 * who can access them, and people and groups to add. */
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
  const policyCopy = useTranslations("agents.modals.shareAgent.policy");
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_AGENTS
  );
  const count = items.length;
  // The API refuses a change of access that the user may not make.
  const canPublish = items.every((agent) => can(agent, "publish"));
  const scopeOptions = useShareScopeOptions();
  const policyOptions = usePolicyOptions({ levels: AGENT_POLICIES });
  // The parent keeps this modal mounted; fetch only while it is open.
  const { data: users } = useShareableUsers({
    includeApiKeys: true,
    enabled: open,
  });
  const { data: groups } = useShareableGroups(open);
  const [scope, setScope] = useState<typeof KEEP | ShareScope>(KEEP);
  const [policy, setPolicy] = useState<typeof KEEP | AgentPolicy>(KEEP);
  const [permission, setPermission] =
    useState<PersonaSharePermission>("VIEWER");
  const {
    stagedUsers,
    stagedGroups,
    setStagedUsers,
    setStagedGroups,
    pickerProps,
  } = useStagedPeople();
  const changed =
    scope !== KEEP ||
    policy !== KEEP ||
    stagedUsers.length > 0 ||
    stagedGroups.length > 0;

  // The parent keeps this modal mounted, so a generic close (X, backdrop)
  // keeps the staged edits. Cancel and a submitted save discard them.
  function reset() {
    setScope(KEEP);
    setPolicy(KEEP);
    setPermission("VIEWER");
    setStagedUsers([]);
    setStagedGroups([]);
  }

  async function save() {
    const sharing: AgentBulkSharing = {
      user_shares: stagedUsers.map((user) => ({
        user_id: user.id,
        permission,
      })),
      group_shares: stagedGroups.map((group) => ({
        group_id: group.id,
        permission,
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
        <Modal.Body>
          <Section gap={4} height="auto" alignItems="stretch">
            {isOrganizationManager && (
              <Section gap={2} height="auto" alignItems="stretch">
                <Content
                  font="main-ui-action"
                  title={policyCopy("title")}
                  description={t("availabilityDescription")}
                />
                <InputPadder>
                  <InputSingleSelect
                    placeholder={policyCopy("title")}
                    value={policy}
                    defaultOption={KEEP}
                    disabled={saving}
                    options={[
                      { value: KEEP, title: bulkCopy("unchanged") },
                      ...policyOptions,
                    ]}
                    onValueChange={(value) => {
                      const next =
                        value === KEEP
                          ? KEEP
                          : AGENT_POLICIES.find((level) => level === value);
                      if (next) setPolicy(next);
                    }}
                  />
                </InputPadder>
              </Section>
            )}
            <Section gap={2} height="auto" alignItems="stretch">
              <Content font="main-ui-action" title={shareCopy("accessTitle")} />
              <SharePermissionMenu
                value={scope}
                onChange={setScope}
                ariaLabel={shareCopy("accessTitle")}
                disabled={saving || !canPublish}
                options={[
                  {
                    value: KEEP,
                    label: bulkCopy("unchanged"),
                    icon: SvgUsers,
                  },
                  ...scopeOptions,
                ]}
              />
            </Section>
            <Section gap={2} height="auto" alignItems="stretch">
              <Content font="main-ui-action" title={shareCopy("peopleTitle")} />
              <Text font="secondary-body" color="text-03">
                {t("addAccessDescription")}
              </Text>
              <AddPeoplePicker
                disabled={saving}
                existingUserIds={new Set()}
                existingGroupIds={new Set()}
                users={users ?? []}
                groups={groups ?? []}
                stagedPermission={permission}
                onStagedPermissionChange={setPermission}
                {...pickerProps}
              />
            </Section>
          </Section>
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
