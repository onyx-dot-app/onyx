"use client";

import type { MinimalUserSnapshot } from "@onyx-ai/shared/api";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import useShareableGroups, {
  type MinimalUserGroupSnapshot,
} from "@/hooks/useShareableGroups";
import useShareableUsers from "@/hooks/useShareableUsers";
import { InputPadder, Section, toast } from "@opal/layouts";
import { useAgent, useRefreshAgentLists } from "@/lib/agents/hooks";
import type { FullAgent, PersonaSharePermission } from "@/lib/agents/types";
import {
  removeSelfFromAgentShares,
  setAgentInstallationPolicy,
  transferAgentOwnership,
  updateAgentShares,
} from "@/lib/agents/svc";
import { Permission } from "@/lib/types";
import { hasPermission } from "@/lib/permissions/utils";
import { can } from "@/lib/permissions/resource-actions";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { Modal } from "@opal/components";
import {
  Button,
  Card,
  CopyButton,
  RowAction,
  Divider,
  Text,
} from "@opal/components";
import {
  SvgArrowExchange,
  SvgArrowLeft,
  SvgEdit,
  SvgLock,
  SvgOrganization,
  SvgShare,
  SvgUser,
  SvgUserManage,
  SvgUsers,
} from "@opal/icons";
import { escapeMarkdown, markdown } from "@opal/utils";
import { useModal } from "@opal/components";
import { SharePermissionMenu } from "@/lib/permissions/components";
import { useSharePermissionOptions } from "@/sections/modals/shareAccessConstants";
import {
  applyStagedShares,
  serializeDraftState,
  type ShareDraftState as BaseShareDraftState,
} from "@/sections/modals/shareDraftState";
import {
  TransferOwnershipTarget,
  TransferOwnershipView,
} from "@/sections/modals/TransferOwnershipView";
import {
  ShareAccessTable,
  ShareLevelField,
  ShareScopeCards,
  type ShareAccessTableRow,
} from "@/sections/modals/ShareAccessTable";
import { SharePeoplePicker } from "@/sections/modals/SharePeoplePicker";
import {
  AGENT_INSTALLATION_POLICIES,
  INHERIT,
  fromPolicyChoice,
  isPolicyChoice,
  type AgentInstallationPolicy,
  type PolicyChoice,
} from "@/lib/skills/installationPolicy";
import { usePolicyOptions } from "@/lib/skills/hooks";

type ShareModalView = "share" | "transfer";

export type ShareDraftState = BaseShareDraftState<PersonaSharePermission>;

export interface ShareAgentModalProps {
  agentId: number;
}

function buildInitialDraftState(agent: FullAgent | null): ShareDraftState {
  if (agent) {
    return {
      groupShares: agent.group_shares,
      isPublic: agent.is_public,
      publicPermission: agent.public_permission,
      userShares: agent.user_shares,
    };
  }
  return {
    groupShares: [],
    isPublic: false,
    publicPermission: "VIEWER",
    userShares: [],
  };
}

export function ShareAgentModal({ agentId }: ShareAgentModalProps) {
  const t = useTranslations("agents.modals");
  const tShare = useTranslations("chat.modals.share");
  const shareAgentModal = useModal();
  const permissionOptions = useSharePermissionOptions();
  const { agent, refresh: refreshAgent } = useAgent(agentId);
  // The agent, every agent list and the agent states: the sharing and the
  // availability decide each user's agent states.
  const refreshAgentLists = useRefreshAgentLists();
  const { data: shareableUsersData } = useShareableUsers({
    includeApiKeys: true,
  });
  const { data: transferableUsersData } = useShareableUsers({
    includeApiKeys: false,
  });
  // Only the groups whose shares the user can change: a scoped manager's
  // managed groups, every group for an organization-wide manager.
  const { data: shareableGroupsData } = useShareableGroups(
    true,
    Permission.MANAGE_AGENTS
  );
  const { isAdmin, user: currentUser, adminCapabilities } = useUser();
  const settings = useSettings();

  const shareableUsers = shareableUsersData ?? [];
  const transferableUsers = transferableUsersData ?? [];
  const shareableGroups = shareableGroupsData ?? [];

  // Publish is owner-or-admin per agent, so use the server's answer, not a role check.
  const canPublish = can(agent, "publish");
  // Attaching an agent to a group is a MANAGE_AGENTS action (decision D7), so a plain
  // owner can share with users but not with groups.
  const canGroupShare = hasPermission(
    adminCapabilities,
    Permission.MANAGE_AGENTS
  );
  const isPaidEnterpriseFeaturesEnabled =
    !settings.isLoading && settings.enterprise !== null;

  const initialValues = useMemo(() => buildInitialDraftState(agent), [agent]);

  const [draftState, setDraftState] = useState<ShareDraftState>(initialValues);
  const [modalInitialState, setModalInitialState] =
    useState<ShareDraftState>(initialValues);
  const [stagedUsers, setStagedUsers] = useState<MinimalUserSnapshot[]>([]);
  const [stagedGroups, setStagedGroups] = useState<MinimalUserGroupSnapshot[]>(
    []
  );
  const [transferTarget, setTransferTarget] =
    useState<TransferOwnershipTarget>(null);
  const [view, setView] = useState<ShareModalView>("share");
  const [isSaving, setIsSaving] = useState(false);
  const [isRemovingSelf, setIsRemovingSelf] = useState(false);
  const wasOpenRef = useRef(false);
  const [hydratedFromAgent, setHydratedFromAgent] = useState(false);
  const [policyEdit, setPolicyEdit] = useState<AgentInstallationPolicy>();
  const [groupPolicyEdits, setGroupPolicyEdits] = useState(
    new Map<number, PolicyChoice>()
  );
  const [isRefreshingAgent, setIsRefreshingAgent] = useState(false);

  useEffect(() => {
    if (shareAgentModal.isOpen && !wasOpenRef.current) {
      setView("share");
      setTransferTarget(null);
      setStagedUsers([]);
      setStagedGroups([]);
      setHydratedFromAgent(false);
      setPolicyEdit(undefined);
      setGroupPolicyEdits(new Map());
      // useAgent turns off SWR revalidation, so owner and share state changed
      // elsewhere would be stale here. Refetch on open before hydrating. The
      // rows stay behind the loading state until then, and a failed refetch
      // falls back to the cached snapshot.
      setIsRefreshingAgent(true);
      void refreshAgent().finally(() => setIsRefreshingAgent(false));
      wasOpenRef.current = true;
      return;
    }

    if (
      shareAgentModal.isOpen &&
      agent &&
      !isRefreshingAgent &&
      !hydratedFromAgent
    ) {
      setDraftState(initialValues);
      setModalInitialState(initialValues);
      setHydratedFromAgent(true);
    }

    if (!shareAgentModal.isOpen) {
      setHydratedFromAgent(false);
    }

    wasOpenRef.current = shareAgentModal.isOpen;
  }, [
    agent,
    hydratedFromAgent,
    initialValues,
    isRefreshingAgent,
    refreshAgent,
    shareAgentModal.isOpen,
  ]);

  const effectiveState = useMemo(
    () => applyStagedShares(draftState, stagedUsers, stagedGroups, "VIEWER"),
    [draftState, stagedGroups, stagedUsers]
  );

  const canEditShares =
    isAdmin ||
    agent?.user_permission === "OWNER" ||
    agent?.user_permission === "EDITOR";

  // Adding or removing a group needs MANAGE_AGENTS. The owner may still
  // change the level of a group the agent keeps; an editor may not.
  const canEditGroupShares = canEditShares && canGroupShare;
  const canChangeGroupLevels =
    canEditGroupShares || agent?.user_permission === "OWNER";

  const canTransfer =
    agent?.user_permission === "OWNER" ||
    (isAdmin && agent?.ownership_vacant === true);

  const canSetPolicy = can(agent, "set_policy");
  const storedPolicy = agent?.installation_policy ?? "AVAILABLE";
  const policy = policyEdit ?? storedPolicy;
  const policyOptions = usePolicyOptions({
    levels: AGENT_INSTALLATION_POLICIES,
  });
  // A group of a private agent gets Available, whatever the stored setting.
  const groupPolicyOptions = usePolicyOptions({
    levels: AGENT_INSTALLATION_POLICIES,
    inherit: {
      scope: "group",
      policy: effectiveState.isPublic ? policy : "AVAILABLE",
    },
  });
  const storedGroupPolicy = (groupId: number): PolicyChoice =>
    agent?.group_shares.find((share) => share.group_id === groupId)
      ?.installation_policy ?? INHERIT;
  const groupPolicy = (groupId: number) =>
    groupPolicyEdits.get(groupId) ?? storedGroupPolicy(groupId);
  const groupSettingChanges = effectiveState.groupShares
    .filter(
      ({ group_id }) => groupPolicy(group_id) !== storedGroupPolicy(group_id)
    )
    .map(({ group_id }) => ({
      group_id,
      installation_policy: fromPolicyChoice(groupPolicy(group_id)),
    }));
  const policyDirty = policy !== storedPolicy || groupSettingChanges.length > 0;
  const sharesDirty =
    serializeDraftState(effectiveState) !==
    serializeDraftState(modalInitialState);
  const isDirty = sharesDirty || policyDirty;

  const agentName = agent?.name ?? t("shareAgent.agentFallback.name");

  const closeModal = useCallback(() => {
    setView("share");
    shareAgentModal.toggle(false);
  }, [shareAgentModal]);

  const updateUserSharePermission = useCallback(
    (userId: string, permission: PersonaSharePermission) => {
      // Staged entries live outside the draft under one default permission —
      // promote them into the draft so a per-row choice sticks
      const stagedUser = stagedUsers.find((user) => user.id === userId);
      if (stagedUser) {
        setStagedUsers((currentUsers) =>
          currentUsers.filter((user) => user.id !== userId)
        );
        setDraftState((currentDraftState) => ({
          ...currentDraftState,
          userShares: [
            ...currentDraftState.userShares.filter(
              (share) => share.user.id !== userId
            ),
            { permission, user: stagedUser },
          ],
        }));
        return;
      }
      setDraftState((currentDraftState) => ({
        ...currentDraftState,
        userShares: currentDraftState.userShares.map((share) =>
          share.user.id === userId ? { ...share, permission } : share
        ),
      }));
    },
    [stagedUsers]
  );

  const updateGroupSharePermission = useCallback(
    (groupId: number, permission: PersonaSharePermission) => {
      const stagedGroup = stagedGroups.find((group) => group.id === groupId);
      if (stagedGroup) {
        setStagedGroups((currentGroups) =>
          currentGroups.filter((group) => group.id !== groupId)
        );
        setDraftState((currentDraftState) => ({
          ...currentDraftState,
          groupShares: [
            ...currentDraftState.groupShares.filter(
              (share) => share.group_id !== groupId
            ),
            {
              group_id: stagedGroup.id,
              group_name: stagedGroup.name,
              permission,
            },
          ],
        }));
        return;
      }
      setDraftState((currentDraftState) => ({
        ...currentDraftState,
        groupShares: currentDraftState.groupShares.map((share) =>
          share.group_id === groupId ? { ...share, permission } : share
        ),
      }));
    },
    [stagedGroups]
  );

  const removeUserShare = useCallback((userId: string) => {
    setStagedUsers((currentUsers) =>
      currentUsers.filter((user) => user.id !== userId)
    );
    setDraftState((currentDraftState) => ({
      ...currentDraftState,
      userShares: currentDraftState.userShares.filter(
        (share) => share.user.id !== userId
      ),
    }));
  }, []);

  const removeGroupShare = useCallback((groupId: number) => {
    setStagedGroups((currentGroups) =>
      currentGroups.filter((group) => group.id !== groupId)
    );
    setDraftState((currentDraftState) => ({
      ...currentDraftState,
      groupShares: currentDraftState.groupShares.filter(
        (share) => share.group_id !== groupId
      ),
    }));
  }, []);

  const handleSelfRemove = useCallback(async () => {
    // The current user hasn't loaded yet: don't no-op-and-close (that would
    // leave the share intact while signalling success).
    if (!currentUser) {
      return;
    }

    setIsRemovingSelf(true);
    const error = await removeSelfFromAgentShares(agentId);
    setIsRemovingSelf(false);

    if (error) {
      toast.error(error);
      return;
    }

    await refreshAgentLists();
    toast.success(t("shareAgent.toasts.accessRemoved"));
    closeModal();
  }, [agentId, closeModal, currentUser, refreshAgentLists, t]);

  function addUser(user: MinimalUserSnapshot) {
    setStagedUsers((currentUsers) => [...currentUsers, user]);
  }

  function addGroup(group: MinimalUserGroupSnapshot) {
    setStagedGroups((currentGroups) => [...currentGroups, group]);
  }

  function unpickUser(userId: string) {
    // Self-removal applies at once, so leave it to the row's Remove action
    if (userId === currentUser?.id) return;
    removeUserShare(userId);
  }

  async function handleSave() {
    if (!isDirty) {
      closeModal();
      return;
    }

    setIsSaving(true);

    try {
      const shareError = sharesDirty
        ? await updateAgentShares(
            agentId,
            {
              group_shares: effectiveState.groupShares
                .filter((share) => share.group_id !== agent?.owner_group?.id)
                .map((share) => ({
                  group_id: share.group_id,
                  permission: share.permission,
                })),
              is_public: effectiveState.isPublic,
              public_permission: effectiveState.publicPermission,
              user_shares: effectiveState.userShares
                .filter((share) => share.user.id !== agent?.owner?.id)
                .map((share) => ({
                  permission: share.permission,
                  user_id: share.user.id,
                })),
            },
            isPaidEnterpriseFeaturesEnabled
          )
        : null;

      if (shareError) {
        toast.error(shareError);
        return;
      }

      const policyError = policyDirty
        ? await setAgentInstallationPolicy(agentId, {
            installation_policy: policy !== storedPolicy ? policy : null,
            group_settings: groupSettingChanges,
          }).then(
            () => null,
            (error: Error) => error.message
          )
        : null;
      if (policyError) {
        // The shares are saved. Keep the setting edits so Save retries only
        // them.
        if (sharesDirty) {
          await refreshAgentLists();
          setDraftState(effectiveState);
          setModalInitialState(effectiveState);
          setStagedUsers([]);
          setStagedGroups([]);
        }
        toast.error(
          sharesDirty
            ? t("shareAgent.toasts.policyNotSaved", { error: policyError })
            : policyError
        );
        return;
      }

      await refreshAgentLists();
      toast.success(t("shareAgent.toasts.sharingUpdated"));
      closeModal();
    } finally {
      setIsSaving(false);
    }
  }

  async function handleTransfer() {
    if (!transferTarget) {
      return;
    }

    setIsSaving(true);
    try {
      const error =
        transferTarget.type === "user"
          ? await transferAgentOwnership(agentId, {
              new_owner_user_id: transferTarget.value.replace("user-", ""),
            })
          : await transferAgentOwnership(agentId, {
              new_owner_group_id: Number(
                transferTarget.value.replace("group-", "")
              ),
            });

      if (error) {
        toast.error(error);
        return;
      }

      await refreshAgentLists();
      toast.success(t("shareAgent.toasts.ownershipTransferred"));
      closeModal();
    } finally {
      setIsSaving(false);
    }
  }

  function renderShareRows() {
    // The owner level opens the transfer view when the viewer may transfer,
    // and is static otherwise. RowAction keeps one box either way, so it
    // lines up with the permission menus below it.
    const ownerLabel = canTransfer ? (
      <RowAction
        icon={SvgUserManage}
        rightIcon={SvgArrowExchange}
        tooltip={tShare("transferOwnership.trailingButton.tooltip")}
        onClick={() => setView("transfer")}
      >
        {t("shareAgent.permission.owner.label")}
      </RowAction>
    ) : (
      <RowAction icon={SvgUserManage}>
        {t("shareAgent.permission.owner.label")}
      </RowAction>
    );

    const owner = agent?.owner;

    const tableRows: ShareAccessTableRow[] = [];
    // Admins always appear and always hold edit access (ENG-4175); on vacant
    // agents this row carries the transfer affordance
    if (agent) {
      tableRows.push({
        id: "admins",
        name: t("shareAgent.admins.title"),
        description: t("shareAgent.admins.description", {
          count: agent.admin_count,
        }),
        icon: SvgUserManage,
        trailing: agent.ownership_vacant ? (
          ownerLabel
        ) : (
          <RowAction icon={SvgEdit}>
            {t("shareAgent.permission.edit.label")}
          </RowAction>
        ),
      });
    }
    if (owner) {
      tableRows.push({
        id: "owner",
        name:
          currentUser && owner.id === currentUser.id
            ? t("shareAgent.row.you.title", { email: owner.email })
            : owner.email,
        icon: SvgUser,
        trailing: ownerLabel,
      });
    }
    if (agent?.owner_group) {
      tableRows.push({
        id: "owner-group",
        name: agent.owner_group.name,
        icon: SvgUsers,
        trailing: ownerLabel,
      });
    }
    for (const share of effectiveState.userShares) {
      const isCurrentUser = currentUser?.id === share.user.id;
      tableRows.push({
        id: `user:${share.user.id}`,
        name: isCurrentUser
          ? t("shareAgent.row.you.title", { email: share.user.email })
          : share.user.email,
        icon: SvgUser,
        trailing: (
          <SharePermissionMenu
            ariaLabel={t("shareAgent.row.updateAccess.ariaLabel", {
              name: share.user.email,
            })}
            disabled={!canEditShares && !isCurrentUser}
            onChange={
              canEditShares
                ? (permission) =>
                    updateUserSharePermission(share.user.id, permission)
                : undefined
            }
            onRemove={
              isCurrentUser
                ? handleSelfRemove
                : canEditShares
                  ? () => removeUserShare(share.user.id)
                  : undefined
            }
            options={permissionOptions}
            value={share.permission}
            layout="row"
          />
        ),
      });
    }
    const groupSectionOptions = groupPolicyOptions.map((option) => ({
      value: option.value,
      label: option.title,
      shortLabel:
        option.value === INHERIT
          ? t("shareAgent.policy.sameAsEveryone")
          : undefined,
      description: option.description,
    }));
    for (const share of effectiveState.groupShares) {
      const choice = groupPolicy(share.group_id);
      const setting = groupSectionOptions.find(
        (option) => option.value === choice
      );
      tableRows.push({
        id: `group:${share.group_id}`,
        name: share.group_name,
        description:
          canSetPolicy && choice !== INHERIT && setting
            ? t("shareAgent.policy.groupSummary", { setting: setting.label })
            : undefined,
        icon: SvgUsers,
        trailing: (
          <SharePermissionMenu
            section={
              canSetPolicy
                ? {
                    title: t("shareAgent.policy.groupSection", {
                      name: share.group_name,
                    }),
                    value: choice,
                    options: groupSectionOptions,
                    onChange: (next) => {
                      if (isSaving || !isPolicyChoice(next)) return;
                      setGroupPolicyEdits((edits) =>
                        new Map(edits).set(share.group_id, next)
                      );
                    },
                  }
                : undefined
            }
            ariaLabel={t("shareAgent.row.updateAccess.ariaLabel", {
              name: share.group_name,
            })}
            disabled={!canChangeGroupLevels}
            onChange={(permission) =>
              updateGroupSharePermission(share.group_id, permission)
            }
            onRemove={
              canEditGroupShares
                ? () => removeGroupShare(share.group_id)
                : undefined
            }
            options={permissionOptions}
            value={share.permission}
            layout="row"
          />
        ),
      });
    }

    return (
      <Card padding={2}>
        <Section gap={2} height="auto" alignItems="stretch">
          {canEditShares ? (
            <SharePeoplePicker
              focusOnMount
              users={shareableUsers}
              groups={canGroupShare ? shareableGroups : []}
              ownerUserId={owner?.id}
              ownerGroupId={agent?.owner_group?.id}
              sharedUserIds={effectiveState.userShares.map(
                (share) => share.user.id
              )}
              sharedGroupIds={effectiveState.groupShares.map(
                (share) => share.group_id
              )}
              onAddUser={addUser}
              onAddGroup={addGroup}
              onRemoveUser={unpickUser}
              onRemoveGroup={removeGroupShare}
            />
          ) : null}
          <ShareAccessTable
            label={t("shareAgent.people.label")}
            rows={tableRows}
          />

          <Divider paddingParallel={0} paddingPerpendicular={0} />

          <ShareScopeCards
            label={t("shareAgent.scopeMenu.ariaLabel")}
            value={effectiveState.isPublic ? "PUBLIC" : "PRIVATE"}
            onChange={
              canEditShares && canPublish
                ? (scope) =>
                    setDraftState((currentDraftState) => ({
                      ...currentDraftState,
                      isPublic: scope === "PUBLIC",
                    }))
                : undefined
            }
            options={[
              {
                value: "PRIVATE",
                title: tShare("scope.invitedOnly.label"),
                description: t("shareAgent.scopeDescription.private"),
                icon: SvgLock,
              },
              {
                value: "PUBLIC",
                title: tShare("scope.organization.label"),
                description: t("shareAgent.scopeDescription.public"),
                icon: SvgOrganization,
              },
            ]}
          />
          {effectiveState.isPublic && (
            <ShareLevelField
              title={t("shareAgent.organizationAccess.title")}
              value={effectiveState.publicPermission}
              options={permissionOptions.map((option) => ({
                value: option.value,
                title: option.label,
                icon: option.icon,
              }))}
              disabled={!canEditShares || !canPublish}
              onChange={(permission) => {
                const next = permissionOptions.find(
                  (option) => option.value === permission
                );
                if (!next) return;
                setDraftState((currentDraftState) => ({
                  ...currentDraftState,
                  publicPermission: next.value,
                }));
              }}
            />
          )}
          {canSetPolicy && effectiveState.isPublic && (
            <ShareLevelField
              title={t("shareAgent.policy.title")}
              description={t("shareAgent.policy.description")}
              value={policy}
              options={policyOptions}
              disabled={isSaving}
              onChange={(value) => {
                const next = AGENT_INSTALLATION_POLICIES.find(
                  (level) => level === value
                );
                if (next) setPolicyEdit(next);
              }}
            />
          )}
        </Section>
      </Card>
    );
  }

  return (
    <Modal open={shareAgentModal.isOpen} onOpenChange={shareAgentModal.toggle}>
      <Modal.Content height="lg" width={view === "transfer" ? "sm" : "md"}>
        <Modal.Header
          icon={view === "transfer" ? SvgArrowExchange : SvgShare}
          onClose={closeModal}
          title={
            view === "transfer"
              ? markdown(
                  t("shareAgent.transfer.title", {
                    name: escapeMarkdown(agentName),
                  })
                )
              : markdown(
                  t("shareAgent.share.title", {
                    name: escapeMarkdown(agentName),
                  })
                )
          }
        />

        <Modal.Body padding={2}>
          {view === "transfer" ? (
            <InputPadder>
              <TransferOwnershipView
                agent={agent}
                // Handing an agent to a group attaches it to that group, so it answers to
                // MANAGE_AGENTS like group sharing does; transfer to a user stays open.
                groups={canGroupShare ? shareableGroups : []}
                onSelectedTargetChange={setTransferTarget}
                selectedTarget={transferTarget}
                users={transferableUsers}
              />
            </InputPadder>
          ) : shareAgentModal.isOpen && !hydratedFromAgent ? (
            <InputPadder>
              <Section height="auto" padding={6}>
                <Text as="p" color="text-03" font="secondary-body">
                  {t("shareAgent.loading.description")}
                </Text>
              </Section>
            </InputPadder>
          ) : (
            renderShareRows()
          )}
        </Modal.Body>

        <Modal.Footer justifyContent="between">
          {view === "transfer" ? (
            <Button
              disabled={isSaving}
              icon={SvgArrowLeft}
              onClick={() => {
                setTransferTarget(null);
                setView("share");
              }}
              prominence="secondary"
            >
              {t("shareAgent.back.label")}
            </Button>
          ) : (
            <CopyButton
              prominence="secondary"
              getCopyText={() =>
                `${window.location.origin}/app?agentId=${agentId}`
              }
            >
              {t("shareAgent.copyLink.label")}
            </CopyButton>
          )}

          <Section flexDirection="row" gap={2} width="auto" height="auto">
            <Button
              disabled={isSaving || isRemovingSelf}
              onClick={closeModal}
              prominence="secondary"
            >
              {view === "transfer" || canEditShares
                ? t("shareAgent.cancel.label")
                : t("shareAgent.done.label")}
            </Button>
            {view === "transfer" ? (
              <Button
                disabled={!transferTarget || isSaving}
                onClick={handleTransfer}
              >
                {t("shareAgent.transfer.label")}
              </Button>
            ) : canEditShares ? (
              <Button
                disabled={!isDirty || isSaving || isRemovingSelf}
                onClick={handleSave}
              >
                {t("shareAgent.save.label")}
              </Button>
            ) : null}
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
