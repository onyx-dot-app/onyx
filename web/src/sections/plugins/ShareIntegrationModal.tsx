"use client";

import { getUserInitials } from "@/lib/users/svc";
import { useState } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import {
  BasicModalFooter,
  Button,
  Divider,
  InputSingleSelect,
  MessageCard,
  Modal,
} from "@opal/components";
import { Content, ContentAction, Section, toast } from "@opal/layouts";
import { SvgShare, SvgUser, SvgUsers, SvgX } from "@opal/icons";
import { errorHandlingFetcher } from "@/lib/fetcher";
import useShareableGroups, {
  type MinimalUserGroupSnapshot,
} from "@/hooks/useShareableGroups";
import useShareableUsers from "@/hooks/useShareableUsers";
import {
  setIntegrationGroupSettings,
  setIntegrationInstallationPolicy,
  updateIntegrationShares,
} from "@/lib/integrations/svc";
import type {
  AdminIntegrationDetail,
  IntegrationGroupSettingChange,
  IntegrationSharesView,
  MemberIntegration,
} from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  fromPolicyChoice,
  INHERIT,
  INSTALLATION_POLICIES,
  type PolicyChoice,
} from "@/lib/skills/installationPolicy";
import { groupAccessRows, type GroupSettingRow } from "@/lib/skills/sharing";
import { Permission } from "@/lib/types";
import { useIntegrationPolicyOptions } from "@/sections/integrations/IntegrationInstallSetting";
import SkillGroupAccess from "@/sections/modals/skills/SkillGroupAccess";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { MinimalUserSnapshot } from "@/lib/types";
import { AddPeoplePicker } from "@/sections/modals/AddPeoplePicker";
import { ShareAccessRow } from "@/sections/modals/ShareAccessRow";

type UserShare = IntegrationSharesView["user_shares"][number];
type GroupShare = IntegrationSharesView["group_shares"][number];

interface ShareDraft {
  users: UserShare[];
  groups: GroupShare[];
}

export interface ShareIntegrationModalProps {
  integration: Pick<MemberIntegration, "id" | "name" | "auth_mode">;
  /** On the admin page: the install setting and the group settings, which
   * only an organization-wide action manager changes. */
  organization?: Pick<
    AdminIntegrationDetail,
    "installation_policy" | "needs_setup" | "group_settings" | "group_shares"
  >;
  onClose: () => void;
  onSaved: () => void;
}

/** Share a private integration with specific people, and with groups in
 * the Enterprise edition. A share gives use of the integration only. On the
 * admin page it also holds the install setting and the group settings, as
 * the skill Share dialog does. Save stores every change. */
export default function ShareIntegrationModal({
  integration,
  organization,
  onClose,
  onSaved,
}: ShareIntegrationModalProps) {
  const t = useTranslations("integrations.share");
  const installation = useTranslations("admin.integrations.installation");
  const shareCopy = useTranslations("skills.modals.share");
  const { mutate: mutateKey } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const policyOptions = useIntegrationPolicyOptions();
  const managesOrganization = organization !== undefined && isGlobalHolder;
  // Only a private integration has shares.
  const isPrivate =
    organization === undefined ||
    organization.installation_policy === "NOT_AVAILABLE";
  const { data, error, mutate } = useSWR<IntegrationSharesView, Error>(
    isPrivate ? SWR_KEYS.integrationAccess(integration.id) : null,
    errorHandlingFetcher
  );
  const storedPolicy = organization?.installation_policy ?? null;
  const [policy, setPolicy] = useState(storedPolicy);
  const storedGroups: GroupSettingRow[] = (
    organization?.group_settings ?? []
  ).map((setting) => ({
    group_id: setting.group_id,
    group_name: setting.group_name,
    choice: setting.installation_policy,
  }));
  const [groupDraft, setGroupDraft] = useState<GroupSettingRow[] | null>(null);
  const groupRows = groupDraft ?? storedGroups;
  const groupAccess = groupAccessRows(
    groupRows,
    (organization?.group_shares ?? []).map((share) => ({
      ...share,
      permission: "VIEWER" as const,
    }))
  );
  const { data: users } = useShareableUsers({ includeApiKeys: false });
  const { data: groups } = useShareableGroups();
  const [edited, setEdited] = useState<ShareDraft | null>(null);
  const [stagedUsers, setStagedUsers] = useState<MinimalUserSnapshot[]>([]);
  const [stagedGroups, setStagedGroups] = useState<MinimalUserGroupSnapshot[]>(
    []
  );
  const [busy, setBusy] = useState(false);

  const draft: ShareDraft | null =
    edited ??
    (data ? { users: data.user_shares, groups: data.group_shares } : null);
  const currentUsers = draft?.users ?? [];
  const currentGroups = draft?.groups ?? [];

  function edit(change: (current: ShareDraft) => ShareDraft) {
    if (draft) setEdited(change(draft));
  }

  function chooseGroup(groupId: number, choice: PolicyChoice) {
    const row = groupAccess.find((other) => other.group_id === groupId);
    if (!row) return;
    setGroupDraft([
      ...groupRows.filter((other) => other.group_id !== groupId),
      { group_id: groupId, group_name: row.group_name, choice },
    ]);
  }

  /** The group settings that differ from the stored ones. */
  function groupChanges(): IntegrationGroupSettingChange[] {
    const draft = new Map(groupRows.map((row) => [row.group_id, row.choice]));
    const stored = new Map(
      storedGroups.map((row) => [row.group_id, row.choice])
    );
    const ids = new Set([...draft.keys(), ...stored.keys()]);
    return [...ids]
      .map((groupId) => ({
        group_id: groupId,
        installation_policy: fromPolicyChoice(draft.get(groupId) ?? INHERIT),
      }))
      .filter(
        (change) =>
          change.installation_policy !==
          fromPolicyChoice(stored.get(change.group_id) ?? INHERIT)
      );
  }

  async function save() {
    setBusy(true);
    try {
      if (isPrivate && draft) {
        const userIds = new Set([
          ...draft.users.map((share) => share.user_id),
          ...stagedUsers.map((user) => user.id),
        ]);
        const groupIds = new Set([
          ...draft.groups.map((share) => share.group_id),
          ...stagedGroups.map((group) => group.id),
        ]);
        const saved = await updateIntegrationShares(integration.id, {
          user_ids: [...userIds],
          group_ids: [...groupIds],
        });
        // A reopened dialog starts from the cache, so it must hold the
        // saved list.
        await mutate(saved, { revalidate: false });
      }
      if (managesOrganization) {
        // Shares go first: only a private integration takes them.
        if (policy !== storedPolicy && policy !== null)
          await setIntegrationInstallationPolicy(integration.id, policy);
        const changes = groupChanges();
        if (changes.length > 0)
          await setIntegrationGroupSettings(integration.id, changes);
      }
      toast.success(t("saved", { name: integration.name }));
      onSaved();
    } catch (saveError) {
      toast.error(saveError instanceof Error ? saveError.message : t("failed"));
    } finally {
      if (organization !== undefined)
        await Promise.all([
          mutateKey(SWR_KEYS.adminIntegrations),
          mutateKey(SWR_KEYS.adminIntegration(integration.id)),
          mutateKey(SWR_KEYS.integrations),
        ]);
      setBusy(false);
    }
  }

  const settingsLocked = busy || (organization?.needs_setup ?? false);

  return (
    <Modal open onOpenChange={(open) => !open && !busy && onClose()}>
      <Modal.Content width="md" preventAccidentalClose={false}>
        <Modal.Header
          icon={SvgShare}
          title={t("title", { name: integration.name })}
          description={isPrivate ? t("description") : undefined}
          onClose={busy ? undefined : onClose}
        />
        <Modal.Body padding={4} gap={4} alignItems="stretch">
          {isPrivate && (
            <Section gap={4} alignItems="stretch" height="auto">
              {integration.auth_mode === "shared" && (
                <MessageCard
                  variant="info"
                  title={t("sharedSignIn", { name: integration.name })}
                />
              )}
              {error && <MessageCard variant="error" title={t("loadFailed")} />}
              <AddPeoplePicker
                disabled={busy || draft === null}
                existingUserIds={
                  new Set(currentUsers.map((share) => share.user_id))
                }
                existingGroupIds={
                  new Set(currentGroups.map((share) => share.group_id))
                }
                users={users ?? []}
                groups={groups ?? []}
                stagedUsers={stagedUsers}
                stagedGroups={stagedGroups}
                onAddUser={(user) =>
                  setStagedUsers((staged) => [...staged, user])
                }
                onAddGroup={(group) =>
                  setStagedGroups((staged) => [...staged, group])
                }
                onRemoveUser={(userId) =>
                  setStagedUsers((staged) =>
                    staged.filter((user) => user.id !== userId)
                  )
                }
                onRemoveGroup={(groupId) =>
                  setStagedGroups((staged) =>
                    staged.filter((group) => group.id !== groupId)
                  )
                }
              />
              <Section gap={1} alignItems="stretch" height="auto">
                <Content
                  font="main-content-emphasis"
                  title={shareCopy("peopleTitle")}
                />
                {currentUsers.length === 0 && currentGroups.length === 0 && (
                  <MessageCard variant="default" title={t("empty")} />
                )}
                {currentUsers.map((share) => (
                  <ShareAccessRow
                    key={share.user_id}
                    icon={SvgUser}
                    avatarInitials={getUserInitials(null, share.email)}
                    title={share.email}
                    rightChildren={
                      <Button
                        size="sm"
                        prominence="tertiary"
                        icon={SvgX}
                        disabled={busy}
                        aria-label={t("remove.label", { name: share.email })}
                        onClick={() =>
                          edit((current) => ({
                            ...current,
                            users: current.users.filter(
                              (other) => other.user_id !== share.user_id
                            ),
                          }))
                        }
                      />
                    }
                  />
                ))}
                {currentGroups.map((share) => (
                  <ShareAccessRow
                    key={share.group_id}
                    icon={SvgUsers}
                    avatarIcon={SvgUsers}
                    title={share.group_name}
                    rightChildren={
                      <Button
                        size="sm"
                        prominence="tertiary"
                        icon={SvgX}
                        disabled={busy}
                        aria-label={t("remove.label", {
                          name: share.group_name,
                        })}
                        onClick={() =>
                          edit((current) => ({
                            ...current,
                            groups: current.groups.filter(
                              (other) => other.group_id !== share.group_id
                            ),
                          }))
                        }
                      />
                    }
                  />
                ))}
              </Section>
            </Section>
          )}
          {isPrivate && managesOrganization && (
            <Divider paddingParallel={0} paddingPerpendicular={0} />
          )}
          {managesOrganization && (
            <Content
              font="main-content-emphasis"
              title={shareCopy("generalAccessTitle")}
            />
          )}
          {managesOrganization && (
            <ContentAction
              font="main-ui-action"
              title={installation("title")}
              description={
                organization.needs_setup
                  ? installation("needsSetup")
                  : installation("description")
              }
              padding={0}
              rightChildren={
                <Section width={15} height="auto">
                  <InputSingleSelect
                    placeholder={installation("select", {
                      name: integration.name,
                    })}
                    value={
                      organization.needs_setup
                        ? "NOT_AVAILABLE"
                        : (policy ?? "")
                    }
                    disabled={settingsLocked}
                    options={policyOptions}
                    onValueChange={(picked) =>
                      setPolicy(
                        INSTALLATION_POLICIES.find(
                          (option) => option === picked
                        ) ?? policy
                      )
                    }
                  />
                </Section>
              }
            />
          )}
          {managesOrganization && (
            <SkillGroupAccess
              rows={groupAccess}
              company={policy}
              groups={groups ?? []}
              disabled={settingsLocked}
              onChoice={chooseGroup}
              onAdd={(group) =>
                setGroupDraft([
                  ...groupRows,
                  {
                    group_id: group.id,
                    group_name: group.name,
                    choice: INHERIT,
                  },
                ])
              }
              onRemove={(groupId) =>
                setGroupDraft(
                  groupRows.filter((row) => row.group_id !== groupId)
                )
              }
              requiredDescription={installation("required")}
            />
          )}
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button prominence="secondary" disabled={busy} onClick={onClose}>
                {t("cancel.label")}
              </Button>
            }
            submit={
              <Button
                disabled={busy || (isPrivate && draft === null)}
                onClick={() => void save()}
              >
                {busy ? t("submit.pendingLabel") : t("submit.label")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
