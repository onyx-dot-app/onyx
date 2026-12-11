"use client";

import { getUserInitials } from "@/lib/users/svc";
import { useMemo, useState } from "react";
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
  setIntegrationGroupSettings,
  setIntegrationInstallationPolicy,
  updateIntegrationShares,
} from "@/lib/integrations/svc";
import type {
  AdminIntegrationDetail,
  IntegrationSharesView,
  MemberIntegration,
} from "@/lib/integrations/types";
import {
  SharePermissionMenu,
  type SharePermissionMenuSection,
} from "@/lib/permissions/components";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { usePolicyOptions } from "@/lib/skills/hooks";
import {
  INHERIT,
  INSTALLATION_POLICIES,
  isPolicyChoice,
} from "@/lib/skills/installationPolicy";
import {
  groupAccessRows,
  groupSettingChanges,
  type GroupSettingRow,
} from "@/lib/skills/sharing";
import { Permission } from "@/lib/types";
import { useIntegrationPolicyOptions } from "@/sections/integrations/IntegrationInstallSetting";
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
 * admin page it also holds the install setting and per-group install settings,
 * matching the skill Share dialog. Save stores every change. */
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
  const storedGroups: GroupSettingRow[] = useMemo(
    () =>
      (organization?.group_settings ?? []).map((setting) => ({
        group_id: setting.group_id,
        group_name: setting.group_name,
        choice: setting.installation_policy,
      })),
    [organization?.group_settings]
  );
  const [groupDraft, setGroupDraft] = useState<GroupSettingRow[] | null>(null);
  const groupRows = groupDraft ?? storedGroups;
  const { data: users } = useShareableUsers({ includeApiKeys: false });
  const { data: groups } = useShareableGroups();
  const [edited, setEdited] = useState<ShareDraft | null>(null);
  const {
    stagedUsers,
    stagedGroups,
    setStagedUsers,
    setStagedGroups,
    pickerProps,
  } = useStagedPeople();
  const [busy, setBusy] = useState(false);

  const draft: ShareDraft | null =
    edited ??
    (data ? { users: data.user_shares, groups: data.group_shares } : null);
  const currentUsers = draft?.users ?? [];
  const currentGroups = draft?.groups ?? [];

  const effectiveUsers = useMemo(() => {
    const byId = new Map<string, UserShare>();
    for (const share of currentUsers) byId.set(share.user_id, share);
    for (const user of stagedUsers) {
      if (!byId.has(user.id))
        byId.set(user.id, { user_id: user.id, email: user.email });
    }
    return [...byId.values()];
  }, [currentUsers, stagedUsers]);

  const effectiveGroups = useMemo(() => {
    const byId = new Map<number, GroupShare>();
    for (const share of currentGroups) byId.set(share.group_id, share);
    for (const group of stagedGroups) {
      if (!byId.has(group.id))
        byId.set(group.id, { group_id: group.id, group_name: group.name });
    }
    return [...byId.values()];
  }, [currentGroups, stagedGroups]);

  const shownGroupRows = useMemo(
    () =>
      groupAccessRows(
        managesOrganization ? groupRows : [],
        (isPrivate ? effectiveGroups : (organization?.group_shares ?? [])).map(
          (share) => ({
            ...share,
            permission: "VIEWER" as const,
          })
        )
      ),
    [
      managesOrganization,
      groupRows,
      isPrivate,
      effectiveGroups,
      organization?.group_shares,
    ]
  );

  const groupPolicyOptions = usePolicyOptions({
    inherit: { scope: "group", policy },
  }).map((option) => {
    if (option.value === "REQUIRED")
      return { ...option, description: installation("required") };
    if (option.value === "NOT_AVAILABLE")
      return { ...option, description: installation("notAvailable") };
    return option;
  });

  function edit(change: (current: ShareDraft) => ShareDraft) {
    if (draft) setEdited(change(draft));
  }

  function removeUserShare(userId: string) {
    setStagedUsers((staged) => staged.filter((user) => user.id !== userId));
    edit((current) => ({
      ...current,
      users: current.users.filter((other) => other.user_id !== userId),
    }));
  }

  function removeGroupShare(groupId: number) {
    setStagedGroups((staged) => staged.filter((group) => group.id !== groupId));
    edit((current) => ({
      ...current,
      groups: current.groups.filter((other) => other.group_id !== groupId),
    }));
  }

  function removeGroupSetting(groupId: number) {
    setGroupDraft(groupRows.filter((row) => row.group_id !== groupId));
  }

  function removeButton(name: string, onRemove: () => void) {
    return (
      <Button
        size="sm"
        prominence="tertiary"
        icon={SvgX}
        disabled={busy}
        aria-label={t("remove.label", { name })}
        onClick={onRemove}
      />
    );
  }

  function installSection(
    row: (typeof shownGroupRows)[number]
  ): SharePermissionMenuSection | undefined {
    if (!managesOrganization) return undefined;
    return {
      title: shareCopy("groupAccess.section", { name: row.group_name }),
      value: row.choice,
      options: groupPolicyOptions.map((option) => ({
        value: option.value,
        label: option.title,
        shortLabel:
          option.value === INHERIT
            ? shareCopy("groupAccess.sameAsEveryone")
            : undefined,
        description: option.description,
      })),
      onChange: (choice) => {
        if (busy || !isPolicyChoice(choice)) return;
        // A shared group cannot be Not available.
        if (choice === "NOT_AVAILABLE" && row.permission !== null)
          removeGroupShare(row.group_id);
        setGroupDraft([
          ...groupRows.filter((setting) => setting.group_id !== row.group_id),
          { group_id: row.group_id, group_name: row.group_name, choice },
        ]);
      },
    };
  }

  // With any group row, every people row keeps the install column.
  const installColumn =
    managesOrganization && shownGroupRows.length > 0 ? null : undefined;

  const existingUserIds = useMemo(
    () => new Set(effectiveUsers.map((share) => share.user_id)),
    [effectiveUsers]
  );

  const existingGroupIds = useMemo(
    () =>
      new Set(
        isPrivate
          ? effectiveGroups.map((share) => share.group_id)
          : shownGroupRows.map((row) => row.group_id)
      ),
    [effectiveGroups, isPrivate, shownGroupRows]
  );

  async function save() {
    const userIds = new Set(effectiveUsers.map((share) => share.user_id));
    const groupIds = new Set(effectiveGroups.map((share) => share.group_id));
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
        const newPolicy =
          policy !== storedPolicy && policy !== null ? policy : undefined;
        const changes = groupSettingChanges(storedGroups, groupRows);
        if (changes.length > 0)
          await setIntegrationGroupSettings(integration.id, changes, newPolicy);
        else if (newPolicy)
          await setIntegrationInstallationPolicy(integration.id, newPolicy);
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

  return (
    <Modal open onOpenChange={(open) => !open && !busy && onClose()}>
      <Modal.Content
        height={managesOrganization ? "lg" : "fit"}
        width="md"
        maxHeight="80dvh"
        preventAccidentalClose={false}
      >
        <Modal.Header
          icon={SvgShare}
          title={t("title", { name: integration.name })}
          description={isPrivate ? t("description") : undefined}
          onClose={busy ? undefined : onClose}
        />
        <Modal.Body twoTone={false} padding={4} gap={4} alignItems="stretch">
          {(isPrivate || managesOrganization) && (
            <Section gap={3} height="auto" alignItems="stretch">
              {isPrivate && integration.auth_mode === "shared" && (
                <MessageCard
                  variant="info"
                  title={t("sharedSignIn", { name: integration.name })}
                />
              )}
              {isPrivate && error && (
                <MessageCard variant="error" title={t("loadFailed")} />
              )}
              <AddPeoplePicker
                disabled={busy || (isPrivate && draft === null)}
                existingUserIds={existingUserIds}
                existingGroupIds={existingGroupIds}
                users={isPrivate ? (users ?? []) : []}
                groups={groups ?? []}
                showStaged={false}
                {...pickerProps}
                onAddGroup={(group) => {
                  if (isPrivate) {
                    pickerProps.onAddGroup(group);
                    if (
                      groupRows.some(
                        (row) =>
                          row.group_id === group.id &&
                          row.choice === "NOT_AVAILABLE"
                      )
                    ) {
                      setGroupDraft(
                        groupRows.filter((row) => row.group_id !== group.id)
                      );
                    }
                  } else if (
                    !groupRows.some((row) => row.group_id === group.id)
                  ) {
                    setGroupDraft([
                      ...groupRows,
                      {
                        group_id: group.id,
                        group_name: group.name,
                        choice: INHERIT,
                      },
                    ]);
                  }
                }}
              />
              <Section gap={1} alignItems="stretch" height="auto">
                <Content
                  font="main-content-emphasis"
                  title={shareCopy("peopleTitle")}
                />
                {isPrivate &&
                  effectiveUsers.length === 0 &&
                  shownGroupRows.length === 0 && (
                    <MessageCard variant="default" title={t("empty")} />
                  )}
                {isPrivate &&
                  effectiveUsers.map((share) => (
                    <ShareAccessRow
                      key={share.user_id}
                      install={installColumn}
                      icon={SvgUser}
                      avatarInitials={getUserInitials(null, share.email)}
                      title={share.email}
                      rightChildren={removeButton(share.email, () =>
                        removeUserShare(share.user_id)
                      )}
                    />
                  ))}
                {shownGroupRows.map((row) => {
                  const section = installSection(row);
                  return (
                    <ShareAccessRow
                      key={row.group_id}
                      avatarIcon={SvgUsers}
                      icon={SvgUsers}
                      title={row.group_name}
                      description={
                        row.permission === null
                          ? shareCopy("groupAccess.settingOnly")
                          : undefined
                      }
                      install={
                        section ? (
                          <SharePermissionMenu
                            ariaLabel={shareCopy("groupAccess.select", {
                              name: row.group_name,
                            })}
                            disabled={busy}
                            value=""
                            options={[]}
                            section={section}
                            onRemove={
                              row.permission === null
                                ? () => removeGroupSetting(row.group_id)
                                : undefined
                            }
                            removeLabel={shareCopy("groupAccess.remove", {
                              name: row.group_name,
                            })}
                          />
                        ) : (
                          installColumn
                        )
                      }
                      rightChildren={
                        row.permission !== null && isPrivate
                          ? removeButton(row.group_name, () =>
                              removeGroupShare(row.group_id)
                            )
                          : undefined
                      }
                    />
                  );
                })}
              </Section>
            </Section>
          )}
          {managesOrganization && (
            <>
              <Divider paddingParallel={0} paddingPerpendicular={0} />
              <Section gap={3} height="auto" alignItems="stretch">
                <Content
                  font="main-content-emphasis"
                  title={shareCopy("generalAccessTitle")}
                />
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
                        value={policy ?? ""}
                        disabled={busy}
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
              </Section>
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
