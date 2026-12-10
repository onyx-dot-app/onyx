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
import useShareableGroups from "@/hooks/useShareableGroups";
import useShareableUsers from "@/hooks/useShareableUsers";
import {
  setIntegrationAvailability,
  updateIntegrationShares,
} from "@/lib/integrations/svc";
import type {
  AdminIntegrationDetail,
  InstallationPolicy,
  IntegrationAvailability,
  IntegrationSharesView,
  MemberIntegration,
} from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { INHERIT } from "@/lib/skills/installationPolicy";
import {
  groupAccessRows,
  groupSettingChanges,
  type GroupSettingRow,
} from "@/lib/skills/sharing";
import { Permission } from "@/lib/types";
import {
  AVAILABILITIES,
  useIntegrationPolicyOptions,
} from "@/sections/integrations/IntegrationAccessSetting";
import SkillGroupAccess from "@/sections/modals/skills/SkillGroupAccess";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  AddPeoplePicker,
  useStagedPeople,
} from "@/sections/modals/AddPeoplePicker";
import { ShareAccessRow } from "@/sections/modals/ShareAccessRow";

type UserShare = IntegrationSharesView["user_shares"][number];
type GroupShare = IntegrationSharesView["group_shares"][number];

interface ShareDraft {
  users: UserShare[];
  groups: GroupShare[];
}

// The group rows reuse the skill sharing rows, which hold install settings.
const POLICY_OF = {
  off: "NOT_AVAILABLE",
  available: "AVAILABLE",
  required: "REQUIRED",
} as const satisfies Record<IntegrationAvailability, InstallationPolicy>;
const AVAILABILITY_OF = {
  NOT_AVAILABLE: "off",
  AVAILABLE: "available",
  REQUIRED: "required",
} as const satisfies Record<InstallationPolicy, IntegrationAvailability>;

export interface ShareIntegrationModalProps {
  integration: Pick<MemberIntegration, "id" | "name" | "auth_mode">;
  /** On the admin page: the install setting and the group settings, which
   * only an organization-wide action manager changes. */
  organization?: Pick<
    AdminIntegrationDetail,
    "state" | "setup_reason" | "group_settings" | "group_shares"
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
  const installation = useTranslations("admin.integrations.access");
  const shareCopy = useTranslations("skills.modals.share");
  const { mutate: mutateKey } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const policyOptions = useIntegrationPolicyOptions();
  const managesOrganization = organization !== undefined && isGlobalHolder;
  // Only a private integration has shares.
  const isPrivate = organization === undefined || organization.state === "off";
  const { data, error, mutate } = useSWR<IntegrationSharesView, Error>(
    isPrivate ? SWR_KEYS.integrationAccess(integration.id) : null,
    errorHandlingFetcher
  );
  const storedPolicy = organization?.state ?? null;
  const [policy, setPolicy] = useState(storedPolicy);
  const storedGroups: GroupSettingRow[] = (
    organization?.group_settings ?? []
  ).map((setting) => ({
    group_id: setting.group_id,
    group_name: setting.group_name,
    choice: POLICY_OF[setting.state],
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
  const { stagedUsers, stagedGroups, pickerProps } = useStagedPeople();
  const [busy, setBusy] = useState(false);

  const draft: ShareDraft | null =
    edited ??
    (data ? { users: data.user_shares, groups: data.group_shares } : null);
  const currentUsers = draft?.users ?? [];
  const currentGroups = draft?.groups ?? [];

  function edit(change: (current: ShareDraft) => ShareDraft) {
    if (draft) setEdited(change(draft));
  }

  function removeButton(
    name: string,
    remove: (current: ShareDraft) => ShareDraft
  ) {
    return (
      <Button
        size="sm"
        prominence="tertiary"
        icon={SvgX}
        disabled={busy}
        aria-label={t("remove.label", { name })}
        onClick={() => edit(remove)}
      />
    );
  }

  async function save() {
    const userIds = new Set([
      ...currentUsers.map((share) => share.user_id),
      ...stagedUsers.map((user) => user.id),
    ]);
    const groupIds = new Set([
      ...currentGroups.map((share) => share.group_id),
      ...stagedGroups.map((group) => group.id),
    ]);
    setBusy(true);
    try {
      // Only a private integration loads a share draft.
      if (draft) {
        const saved = await updateIntegrationShares(integration.id, {
          user_ids: [...userIds],
          group_ids: [...groupIds],
        });
        // A reopened dialog starts from the cache, so it must hold the saved list.
        await mutate(saved, { revalidate: false });
      }
      if (managesOrganization) {
        // Shares go first: only a private integration takes them.
        // The group rows hold the skill sharing choices, which map to the
        // integration's; Default never shows for an integration.
        const changes = groupSettingChanges(storedGroups, groupRows).flatMap(
          (change) =>
            change.installation_policy === "DEFAULT"
              ? []
              : [
                  {
                    group_id: change.group_id,
                    state:
                      change.installation_policy === null
                        ? null
                        : AVAILABILITY_OF[change.installation_policy],
                  },
                ]
        );
        if ((policy !== storedPolicy || changes.length > 0) && policy !== null)
          await setIntegrationAvailability(integration.id, {
            state: policy,
            group_settings: changes,
          });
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

  const needsSetup = (organization?.setup_reason ?? null) !== null;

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
            <>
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
                {...pickerProps}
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
                    rightChildren={removeButton(share.email, (current) => ({
                      ...current,
                      users: current.users.filter(
                        (other) => other.user_id !== share.user_id
                      ),
                    }))}
                  />
                ))}
                {currentGroups.map((share) => (
                  <ShareAccessRow
                    key={share.group_id}
                    icon={SvgUsers}
                    avatarIcon={SvgUsers}
                    title={share.group_name}
                    rightChildren={removeButton(
                      share.group_name,
                      (current) => ({
                        ...current,
                        groups: current.groups.filter(
                          (other) => other.group_id !== share.group_id
                        ),
                      })
                    )}
                  />
                ))}
              </Section>
            </>
          )}
          {managesOrganization && (
            <>
              {isPrivate && (
                <Divider paddingParallel={0} paddingPerpendicular={0} />
              )}
              <Content
                font="main-content-emphasis"
                title={shareCopy("generalAccessTitle")}
              />
              <ContentAction
                font="main-ui-action"
                title={installation("title")}
                description={
                  needsSetup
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
                      value={policy ?? ""}
                      disabled={busy}
                      options={policyOptions}
                      onValueChange={(picked) =>
                        setPolicy(
                          AVAILABILITIES.find((option) => option === picked) ??
                            policy
                        )
                      }
                    />
                  </Section>
                }
              />
              <SkillGroupAccess
                rows={groupAccess}
                company={policy === null ? null : POLICY_OF[policy]}
                groups={groups ?? []}
                disabled={busy}
                onChoice={(groupId, choice) => {
                  const row = groupAccess.find((r) => r.group_id === groupId);
                  if (!row) return;
                  setGroupDraft([
                    ...groupRows.filter((other) => other.group_id !== groupId),
                    { group_id: groupId, group_name: row.group_name, choice },
                  ]);
                }}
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
                options={[
                  {
                    value: INHERIT,
                    title: installation("inherit"),
                    description: installation("inheritDescription"),
                  },
                  ...policyOptions.map((option) => ({
                    ...option,
                    value: POLICY_OF[option.value],
                  })),
                ]}
              />
            </>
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
