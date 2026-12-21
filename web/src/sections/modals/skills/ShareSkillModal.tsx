"use client";

import { getUserInitials } from "@/lib/users/svc";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { RichStr } from "@opal/types";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { errorHandlingFetcher, isNotFoundError } from "@/lib/fetcher";
import { refreshSkillLists } from "@/lib/skills/cache";
import useShareableGroups from "@/hooks/useShareableGroups";
import useShareableUsers from "@/hooks/useShareableUsers";
import { Content, ContentAction, Section, toast } from "@opal/layouts";
import { useUser } from "@/providers/UserProvider";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Divider, Modal } from "@opal/components";
import {
  AddPeoplePicker,
  useStagedPeople,
} from "@/sections/modals/AddPeoplePicker";
import { ShareAccessRow } from "@/sections/modals/ShareAccessRow";
import {
  SharePermissionMenu,
  type SharePermissionMenuSection,
} from "@/lib/permissions/components";
import {
  useSharePermissionOptions,
  useShareScopeOptions,
} from "@/sections/modals/shareAccessConstants";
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
  StaticPermissionLabel,
  TransferTrailingButton,
} from "@/sections/modals/ShareModalPermissionControls";
import {
  updatePluginShares,
  takenPluginName,
  transferPluginOwnership,
} from "@/lib/skills/api";
import TakenNameField, { canUseName } from "@/sections/skills/TakenNameField";
import type {
  CustomSkill,
  SkillSharePermission,
  SkillInstallationPolicy,
} from "@/lib/skills/types";
import {
  canChangeOrganizationAccess,
  companyPolicyLevels,
  groupAccessRows,
  groupSettingChanges,
  hiddenFromOrganization,
  serializeSkillSharing,
  type GroupSettingRow,
  type SkillSharingDraft,
} from "@/lib/skills/sharing";
import { Permission } from "@/lib/types";
import { Button, InputSingleSelect, MessageCard, Text } from "@opal/components";
import {
  SvgArrowExchange,
  SvgArrowLeft,
  SvgBubbleText,
  SvgEyeOff,
  SvgLock,
  SvgOrganization,
  SvgShare,
  SvgUser,
  SvgUserManage,
  SvgUsers,
} from "@opal/icons";
import { markdown } from "@opal/utils";
import useUserSkills from "@/hooks/useUserSkills";
import {
  useOrganizationLibraryDefault,
  usePolicyOptions,
  useSharingAllowed,
} from "@/lib/skills/hooks";
import {
  INHERIT,
  fromPolicyChoice,
  isPolicyChoice,
  toPolicyChoice,
} from "@/lib/skills/installationPolicy";
import SharingOffNotice from "@/sections/modals/skills/SharingOffNotice";

type ShareModalView = "share" | "transfer";

type SkillShareDraftState = BaseShareDraftState<SkillSharePermission>;

type ShareSkillModalProps = {
  open: boolean;
  onClose: () => void;
} & (
  | {
      mode: "create";
      draft: SkillSharingDraft;
      onSaveDraft: (draft: SkillSharingDraft) => void;
    }
  | {
      mode: "edit";
      skillId: string;
      /** The title until the skill loads. */
      fallbackTitle: string | RichStr;
      onSaved: () => void;
      /** Opens as Move to organization, or Request for organization where
       * publishing needs a review: General access starts at the
       * organization, so a save publishes the skill. */
      toOrganization?: boolean;
    }
);

export default function ShareSkillModal(props: ShareSkillModalProps) {
  const { open, onClose } = props;
  const skillId = props.mode === "edit" ? props.skillId : null;
  const toOrganization = props.mode === "edit" && !!props.toOrganization;
  const { mutate } = useSWRConfig();
  const {
    data: loadedSkill,
    error: loadError,
    isValidating,
    mutate: refreshSkill,
  } = useSWR<CustomSkill>(
    open && skillId ? SWR_KEYS.pluginSharing(skillId) : null,
    errorHandlingFetcher,
    {
      // Deleted elsewhere: the refreshed list drops it.
      onError: (error) => {
        if (isNotFoundError(error)) void refreshSkillLists(mutate);
      },
    }
  );
  const skill = props.mode === "create" ? props.draft : loadedSkill;
  const t = useTranslations("skills.modals");
  const shareCopy =
    loadedSkill?.kind === "plugin"
      ? ("share.plugin" as const)
      : ("share" as const);
  const skillCopy = useTranslations("skills");
  const defaultAccessCopy = useTranslations(
    "admin.skillPublishing.defaultAccess"
  );
  const permissionOptions = useSharePermissionOptions();
  const scopeOptions = useShareScopeOptions();
  const { data: shareableUsersData } = useShareableUsers({
    includeApiKeys: true,
  });
  const { data: transferableUsersData } = useShareableUsers({
    includeApiKeys: false,
  });
  // A group share change needs the skill-manager permission for the group.
  const {
    data: shareableGroupsData,
    error: groupsError,
    refreshShareableGroups,
  } = useShareableGroups(true, Permission.MANAGE_PLUGINS);
  const manageableGroupIds = useMemo(
    () => new Set((shareableGroupsData ?? []).map((group) => group.id)),
    [shareableGroupsData]
  );
  const { isAdmin, user: currentUser } = useUser();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const sharingAllowed = useSharingAllowed();
  // A new skill has no publish_action of its own; the skills list carries
  // the user's.
  const newSkillList = useUserSkills(props.mode === "create");
  const newSkillListFailed = !newSkillList.data && !!newSkillList.error;
  const publishAction =
    props.mode === "create"
      ? newSkillList.data?.publish_action
      : loadedSkill?.publish_action;
  // The version of a publish request that waits for an admin.
  const pendingVersion = loadedSkill?.pending_version_number ?? null;
  const publishedVersion = loadedSkill?.published_version_number ?? null;

  const [draftState, setDraftState] = useState<SkillShareDraftState | null>(
    null
  );
  const [initialState, setInitialState] = useState<SkillShareDraftState | null>(
    null
  );
  const {
    stagedUsers,
    stagedGroups,
    setStagedUsers,
    setStagedGroups,
    pickerProps,
  } = useStagedPeople();
  const [stagedPermission, setStagedPermission] =
    useState<SkillSharePermission>("VIEWER");
  const [transferTarget, setTransferTarget] =
    useState<TransferOwnershipTarget>(null);
  const [transferTakenNames, setTransferTakenNames] = useState<string[]>([]);
  const [transferName, setTransferName] = useState("");
  // The selected recipient, read after an await to drop a stale refusal.
  const selectedTransferTarget = useRef<TransferOwnershipTarget>(null);
  useEffect(() => {
    selectedTransferTarget.current = transferTarget;
  }, [transferTarget]);
  const [view, setView] = useState<ShareModalView>("share");
  const [installationPolicy, setInstallationPolicy] =
    useState<SkillInstallationPolicy | null>(null);
  const [initialPolicy, setInitialPolicy] =
    useState<SkillInstallationPolicy | null>(null);
  const [groupSettings, setGroupSettings] = useState<GroupSettingRow[]>([]);
  const [initialGroupSettings, setInitialGroupSettings] = useState<
    GroupSettingRow[]
  >([]);
  const [saving, setSaving] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  // The skill as the dialog was filled, so a save sends only the fields the
  // user changed even after a background refresh.
  const [baseline, setBaseline] = useState<SkillSharingDraft | null>(null);

  // Hydrate once per open session: a background SWR refresh of `skill` must
  // not wipe in-progress staged edits.
  useEffect(() => {
    if (!open) {
      setHydrated(false);
      setDraftState(null);
      return;
    }
    if (!skill || hydrated || (skillId && isValidating)) return;
    const nextState: SkillShareDraftState = {
      groupShares: skill.group_shares,
      isPublic: skill.public_permission !== null,
      // The organization can only view; editors are named users and groups.
      publicPermission: "VIEWER",
      userShares: skill.user_shares,
    };
    setInstallationPolicy(skill.installation_policy);
    setInitialPolicy(skill.installation_policy);
    // A shared group with no setting comes from the share draft, so its row
    // goes away with its share.
    const nextGroupSettings: GroupSettingRow[] = (
      loadedSkill?.group_summaries ?? []
    )
      .filter((summary) => summary.installation_policy !== null)
      .map((summary) => ({
        group_id: summary.group_id,
        group_name: summary.group_name,
        choice: toPolicyChoice(summary.installation_policy),
      }));
    setGroupSettings(nextGroupSettings);
    setInitialGroupSettings(nextGroupSettings);
    setDraftState(
      toOrganization ? { ...nextState, isPublic: true } : nextState
    );
    setInitialState(nextState);
    setBaseline(skill);
    setStagedUsers([]);
    setStagedGroups([]);
    setStagedPermission("VIEWER");
    setTransferTarget(null);
    setView("share");
    setHydrated(true);
  }, [
    open,
    skill,
    loadedSkill,
    hydrated,
    skillId,
    isValidating,
    toOrganization,
  ]);

  const effectiveState = useMemo(() => {
    if (!draftState) return null;
    return applyStagedShares(
      draftState,
      stagedUsers,
      stagedGroups,
      stagedPermission
    );
  }, [draftState, stagedGroups, stagedPermission, stagedUsers]);

  const canEditShares =
    skill?.user_permission === "OWNER" || skill?.user_permission === "EDITOR";
  // A group share change is checked against every current group share, so a
  // scoped manager cannot change any while one is outside their scope.
  const groupSharesLocked =
    !isOrganizationManager &&
    (initialState?.groupShares ?? []).some(
      (share) => !manageableGroupIds.has(share.group_id)
    );
  const canEditOrgVisibility =
    !!skill && canChangeOrganizationAccess(skill, isOrganizationManager);
  const isPublished = props.mode === "edit" && initialState?.isPublic === true;
  const isPublic = !!effectiveState?.isPublic;
  const isPublishing = isPublic && !isPublished;
  // With publishing off, a skill set to the organization stays private.
  const staysPrivate = !isPublic || publishAction === "off";
  // A publish moves a private skill to the Organization library, so after
  // the save it follows that library's Default Access. It loads before the
  // publish, so the outcome shows at once.
  const {
    data: libraryDefault,
    error: libraryDefaultError,
    mutate: refreshLibraryDefault,
  } = useOrganizationLibraryDefault(
    open && hydrated && isOrganizationManager && !isPublished
  );
  const defaultPolicy = isPublishing
    ? (libraryDefault?.installation_policy ?? null)
    : (loadedSkill?.default_installation_policy ?? null);
  // A manager's publish with no own setting has a known outcome only when
  // Default Access is loaded. Members cannot read it.
  const publishOutcomeUnknown =
    isOrganizationManager &&
    isPublishing &&
    installationPolicy === null &&
    libraryDefault === undefined;
  const companyOptions = usePolicyOptions({
    levels: companyPolicyLevels(isPublic, installationPolicy),
    inherit: { scope: "skill", policy: defaultPolicy },
  });
  const groupPolicyOptions = usePolicyOptions({
    inherit: { scope: "group", policy: installationPolicy ?? defaultPolicy },
  });
  const isHidden =
    isPublic && hiddenFromOrganization(installationPolicy, defaultPolicy);
  const canSetGroupSettings = props.mode === "edit" && isOrganizationManager;
  const shownGroupRows = useMemo(
    () => groupAccessRows(groupSettings, effectiveState?.groupShares ?? []),
    [effectiveState, groupSettings]
  );
  const groupChanges = useMemo(
    () => groupSettingChanges(initialGroupSettings, shownGroupRows),
    [initialGroupSettings, shownGroupRows]
  );
  const viewerLabel = permissionOptions.find(
    (option) => option.value === "VIEWER"
  )?.label;
  const canTransfer =
    props.mode === "edit" &&
    !!skill &&
    !skill.content_locked &&
    sharingAllowed &&
    (skill.user_permission === "OWNER" || (isAdmin && skill.ownership_vacant));
  const levelOptions = (current: SkillSharePermission) =>
    sharingAllowed
      ? permissionOptions
      : permissionOptions.filter((option) => option.value === current);
  const isDirty =
    !!effectiveState &&
    !!initialState &&
    (serializeDraftState(effectiveState) !==
      serializeDraftState(initialState) ||
      installationPolicy !== initialPolicy ||
      groupChanges.length > 0);

  const existingUserIds = useMemo(() => {
    const ids = new Set(draftState?.userShares.map((share) => share.user.id));
    const ownerId = skill?.owner?.id;
    if (ownerId) ids.add(ownerId);
    return ids;
  }, [draftState?.userShares, skill?.owner?.id]);
  const existingGroupIds = useMemo(
    () => new Set(draftState?.groupShares.map((share) => share.group_id)),
    [draftState?.groupShares]
  );

  const closeModal = useCallback(() => {
    setView("share");
    onClose();
  }, [onClose]);

  const updateUserSharePermission = useCallback(
    (userId: string, permission: SkillSharePermission) => {
      const stagedUser = stagedUsers.find((user) => user.id === userId);
      if (stagedUser) {
        setStagedUsers((currentUsers) =>
          currentUsers.filter((user) => user.id !== userId)
        );
        setDraftState((currentDraftState) =>
          currentDraftState
            ? {
                ...currentDraftState,
                userShares: [
                  ...currentDraftState.userShares.filter(
                    (share) => share.user.id !== userId
                  ),
                  { permission, user: stagedUser },
                ],
              }
            : currentDraftState
        );
        return;
      }
      setDraftState((currentDraftState) =>
        currentDraftState
          ? {
              ...currentDraftState,
              userShares: currentDraftState.userShares.map((share) =>
                share.user.id === userId ? { ...share, permission } : share
              ),
            }
          : currentDraftState
      );
    },
    [stagedUsers]
  );

  const updateGroupSharePermission = useCallback(
    (groupId: number, permission: SkillSharePermission) => {
      const stagedGroup = stagedGroups.find((group) => group.id === groupId);
      if (stagedGroup) {
        setStagedGroups((currentGroups) =>
          currentGroups.filter((group) => group.id !== groupId)
        );
        setDraftState((currentDraftState) =>
          currentDraftState
            ? {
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
              }
            : currentDraftState
        );
        return;
      }
      setDraftState((currentDraftState) =>
        currentDraftState
          ? {
              ...currentDraftState,
              groupShares: currentDraftState.groupShares.map((share) =>
                share.group_id === groupId ? { ...share, permission } : share
              ),
            }
          : currentDraftState
      );
    },
    [stagedGroups]
  );

  const removeUserShare = useCallback((userId: string) => {
    setStagedUsers((currentUsers) =>
      currentUsers.filter((user) => user.id !== userId)
    );
    setDraftState((currentDraftState) =>
      currentDraftState
        ? {
            ...currentDraftState,
            userShares: currentDraftState.userShares.filter(
              (share) => share.user.id !== userId
            ),
          }
        : currentDraftState
    );
  }, []);

  const removeGroupShare = useCallback((groupId: number) => {
    setStagedGroups((currentGroups) =>
      currentGroups.filter((group) => group.id !== groupId)
    );
    setDraftState((currentDraftState) =>
      currentDraftState
        ? {
            ...currentDraftState,
            groupShares: currentDraftState.groupShares.filter(
              (share) => share.group_id !== groupId
            ),
          }
        : currentDraftState
    );
  }, []);

  async function handleSave() {
    if (!skill || !effectiveState || loadError) return;
    if (!isDirty) {
      closeModal();
      return;
    }

    setSaving(true);
    try {
      const nextDraft: SkillSharingDraft = {
        ...skill,
        user_shares: effectiveState.userShares,
        group_shares: effectiveState.groupShares,
        public_permission: effectiveState.isPublic
          ? effectiveState.publicPermission
          : null,
        installation_policy: installationPolicy,
      };
      if (props.mode === "create") {
        props.onSaveDraft(nextDraft);
        closeModal();
        return;
      }
      const payload = serializeSkillSharing(
        nextDraft,
        isOrganizationManager,
        baseline ?? undefined
      );
      if (canSetGroupSettings && groupChanges.length > 0) {
        payload.group_settings = groupChanges;
      }
      const saved = await updatePluginShares(props.skillId, payload);
      void refreshSkill();
      if (
        isPublishing &&
        saved.public_permission === null &&
        saved.pending_version_number !== null
      ) {
        toast.info(t("share.reviewRequestedToast.message"));
      } else {
        toast.success(t("share.savedToast.message"));
      }
      props.onSaved();
      closeModal();
    } catch (err) {
      console.error("Failed to update skill sharing", err);
      toast.error(
        err instanceof Error ? err.message : t("share.saveErrorToast.message")
      );
    } finally {
      setSaving(false);
    }
  }

  async function handleTransfer() {
    if (
      props.mode !== "edit" ||
      !skill ||
      !transferTarget ||
      transferTarget.type !== "user"
    )
      return;

    const submittedTarget = transferTarget;
    setSaving(true);
    try {
      const request: { new_owner_user_id: string; name?: string } = {
        new_owner_user_id: transferTarget.value.replace("user-", ""),
      };
      if (transferTakenNames.length > 0) request.name = transferName;
      await transferPluginOwnership(props.skillId, request);
      toast.success(t("share.transferredToast.message"));
      props.onSaved();
      closeModal();
    } catch (err) {
      const taken = takenPluginName(err);
      if (taken !== null) {
        // The name is taken for the recipient of this request only.
        if (selectedTransferTarget.current?.value !== submittedTarget.value)
          return;
        setTransferTakenNames((names) => [...names, taken]);
        setTransferName(taken);
        return;
      }
      console.error("Failed to transfer skill ownership", err);
      toast.error(
        err instanceof Error
          ? err.message
          : t("share.transferErrorToast.message")
      );
    } finally {
      setSaving(false);
    }
  }

  function renderSharingContent() {
    if (!skill || !draftState || !effectiveState) return null;

    // An admin sets each group's install setting in the group's menu. Not
    // available removes the group's share, since a shared group cannot have
    // it.
    // With any group row, every people row keeps the install column.
    const installColumn =
      canSetGroupSettings && shownGroupRows.length > 0 ? null : undefined;

    function installSection(
      row: (typeof shownGroupRows)[number]
    ): SharePermissionMenuSection | undefined {
      if (!canSetGroupSettings) return undefined;
      return {
        title: t("share.groupAccess.section", { name: row.group_name }),
        value: row.choice,
        options: groupPolicyOptions.map((option) => ({
          value: option.value,
          label: option.title,
          shortLabel:
            option.value === INHERIT
              ? t("share.groupAccess.sameAsEveryone")
              : undefined,
          description: option.description,
        })),
        onChange: (choice) => {
          if (saving || !isPolicyChoice(choice)) return;
          if (choice === "NOT_AVAILABLE" && row.permission !== null)
            removeGroupShare(row.group_id);
          setGroupSettings((settings) => [
            ...settings.filter((setting) => setting.group_id !== row.group_id),
            { group_id: row.group_id, group_name: row.group_name, choice },
          ]);
        },
      };
    }

    // General access of a skill that is not published yet.
    function publishingAccessDescription(): string | undefined {
      if (staysPrivate) return t("share.privateDescription");
      if (publishOutcomeUnknown)
        return libraryDefaultError ? undefined : t("share.loading.message");
      if (isHidden) return t(`${shareCopy}.hidden.description`);
      return publishAction === "review"
        ? t(`${shareCopy}.published.reviewDescription`)
        : t(`${shareCopy}.published.draftDescription`);
    }

    function publishWarningDescription(): string {
      if (publishAction === "review")
        return t(`${shareCopy}.publishWarning.reviewDescription`);
      if (publishOutcomeUnknown) return t("share.loading.message");
      return t(`${shareCopy}.publishWarning.description`);
    }

    const userTitle = (user: { id: string; email: string }) =>
      user.id === currentUser?.id
        ? t("share.currentUserLabel", { email: user.email })
        : user.email;
    const transferButton = canTransfer ? (
      <TransferTrailingButton onTransfer={() => setView("transfer")} />
    ) : undefined;

    return (
      <Section gap={4} height="auto" alignItems="stretch">
        <Section gap={3} height="auto" alignItems="stretch">
          {canEditShares && !sharingAllowed && <SharingOffNotice />}
          {canEditShares && (
            <AddPeoplePicker
              disabled={!sharingAllowed}
              existingGroupIds={existingGroupIds}
              existingUserIds={existingUserIds}
              groups={groupSharesLocked ? [] : (shareableGroupsData ?? [])}
              onStagedPermissionChange={setStagedPermission}
              stagedPermission={stagedPermission}
              showStaged={false}
              {...pickerProps}
              users={shareableUsersData ?? []}
            />
          )}
          <Section gap={1} height="auto" alignItems="stretch">
            <Content
              font="main-content-emphasis"
              title={t("share.peopleTitle")}
            />
            {skill.owner ? (
              <ShareAccessRow
                install={installColumn}
                avatarInitials={getUserInitials(null, skill.owner.email)}
                icon={SvgUser}
                rightChildren={
                  <StaticPermissionLabel
                    icon={SvgUserManage}
                    label={t("share.ownerLabel")}
                    muted={!canTransfer}
                  />
                }
                title={userTitle(skill.owner)}
                trailing={transferButton}
              />
            ) : (
              // With no owner, the row is only a way to assign one.
              canTransfer && (
                <ShareAccessRow
                  install={installColumn}
                  icon={SvgUserManage}
                  title={t("share.noOwnerTitle")}
                  trailing={transferButton}
                />
              )
            )}
            {effectiveState.userShares.map((share) => (
              <ShareAccessRow
                install={installColumn}
                avatarInitials={getUserInitials(null, share.user.email)}
                icon={SvgUser}
                key={share.user.id}
                rightChildren={
                  <SharePermissionMenu
                    ariaLabel={t("share.permissionMenu.ariaLabel", {
                      name: share.user.email,
                    })}
                    disabled={!canEditShares}
                    onChange={(permission) =>
                      updateUserSharePermission(share.user.id, permission)
                    }
                    onRemove={() => removeUserShare(share.user.id)}
                    options={levelOptions(share.permission)}
                    value={share.permission}
                  />
                }
                title={userTitle(share.user)}
              />
            ))}

            {groupsError && effectiveState.groupShares.length > 0 ? (
              <Section
                flexDirection="row"
                justifyContent="between"
                gap={2}
                height="auto"
              >
                <Text as="p" font="secondary-body" color="text-03" role="alert">
                  {t("share.groupsLoadFailed")}
                </Text>
                <Button
                  prominence="secondary"
                  onClick={() => void refreshShareableGroups()}
                >
                  {t("share.retry")}
                </Button>
              </Section>
            ) : canEditShares && groupSharesLocked ? (
              <Text as="p" font="secondary-body" color="text-03">
                {t("share.groupSharesLocked")}
              </Text>
            ) : null}
            {[
              ...effectiveState.groupShares,
              ...(canSetGroupSettings
                ? shownGroupRows.filter((row) => row.permission === null)
                : []),
            ].map((group) => {
              const row = shownGroupRows.find(
                (shown) => shown.group_id === group.group_id
              );
              const section = row && installSection(row);
              const shareEditable =
                canEditShares &&
                !groupSharesLocked &&
                manageableGroupIds.has(group.group_id);
              return (
                <ShareAccessRow
                  avatarIcon={SvgUsers}
                  icon={SvgUsers}
                  key={group.group_id}
                  title={group.group_name}
                  description={
                    group.permission === null
                      ? t("share.groupAccess.settingOnly")
                      : undefined
                  }
                  install={
                    section ? (
                      <SharePermissionMenu
                        ariaLabel={t("share.groupAccess.select", {
                          name: group.group_name,
                        })}
                        value=""
                        options={[]}
                        section={section}
                        onRemove={
                          group.permission === null
                            ? () =>
                                setGroupSettings((settings) =>
                                  settings.filter(
                                    (setting) =>
                                      setting.group_id !== group.group_id
                                  )
                                )
                            : undefined
                        }
                        removeLabel={t("share.groupAccess.remove", {
                          name: group.group_name,
                        })}
                      />
                    ) : (
                      installColumn
                    )
                  }
                  rightChildren={
                    group.permission !== null && (
                      <SharePermissionMenu
                        ariaLabel={t("share.permissionMenu.ariaLabel", {
                          name: group.group_name,
                        })}
                        disabled={!shareEditable}
                        onChange={(permission) =>
                          updateGroupSharePermission(group.group_id, permission)
                        }
                        onRemove={() => removeGroupShare(group.group_id)}
                        options={levelOptions(group.permission)}
                        value={group.permission}
                      />
                    )
                  }
                />
              );
            })}
          </Section>
        </Section>
        <Divider paddingParallel={0} paddingPerpendicular={0} />
        <Section gap={3} height="auto" alignItems="stretch">
          <Content
            font="main-content-emphasis"
            title={t("share.generalAccessTitle")}
          />
          {isPublished ? (
            <ShareAccessRow
              icon={isHidden ? SvgEyeOff : SvgOrganization}
              title={t("share.published.title")}
              description={
                isHidden
                  ? t(`${shareCopy}.hidden.description`)
                  : t(`${shareCopy}.published.description`)
              }
              rightChildren={
                viewerLabel ? (
                  <StaticPermissionLabel
                    icon={SvgBubbleText}
                    label={viewerLabel}
                  />
                ) : undefined
              }
            />
          ) : (
            <ShareAccessRow
              icon={
                staysPrivate ? SvgLock : isHidden ? SvgEyeOff : SvgOrganization
              }
              description={publishingAccessDescription()}
              titleSlot={
                <SharePermissionMenu
                  ariaLabel={t("share.scopeMenu.ariaLabel")}
                  disabled={!canEditOrgVisibility}
                  onChange={(scope) => {
                    setDraftState((currentDraftState) =>
                      currentDraftState
                        ? { ...currentDraftState, isPublic: scope === "PUBLIC" }
                        : currentDraftState
                    );
                  }}
                  options={scopeOptions}
                  showTriggerIcon={false}
                  value={effectiveState.isPublic ? "PUBLIC" : "PRIVATE"}
                />
              }
            />
          )}
          {pendingVersion !== null && (
            <MessageCard
              variant="info"
              outerPadding={1}
              innerPadding={1}
              title={t("share.pendingReview.title")}
              description={
                publishedVersion === null
                  ? t("share.pendingReview.firstPublish", {
                      number: pendingVersion,
                    })
                  : t("share.pendingReview.update", {
                      number: pendingVersion,
                      published: publishedVersion,
                    })
              }
            />
          )}
          {skill.content_locked && (
            <Text as="p" font="secondary-body" color="text-03">
              {t("versions.locked")}
            </Text>
          )}
          {isPublishing && newSkillListFailed && (
            <Section
              flexDirection="row"
              justifyContent="between"
              gap={2}
              height="auto"
            >
              <Text as="p" font="secondary-body" color="text-03" role="alert">
                {t("share.publishActionLoadFailed")}
              </Text>
              <Button
                prominence="secondary"
                onClick={() => void newSkillList.refresh()}
              >
                {t("share.retry")}
              </Button>
            </Section>
          )}
          {isPublishing && publishAction === "off" && (
            <MessageCard
              variant="error"
              outerPadding={1}
              innerPadding={1}
              title={t("share.publishOff.title")}
              description={t(`${shareCopy}.publishOff.description`)}
            />
          )}
          {publishOutcomeUnknown && libraryDefaultError && (
            <MessageCard
              variant="error"
              outerPadding={1}
              innerPadding={1}
              title={defaultAccessCopy("loadFailed")}
              description={t("share.defaultAccessError.description")}
              rightChildren={
                <Button
                  prominence="secondary"
                  onClick={() => void refreshLibraryDefault()}
                >
                  {defaultAccessCopy("retry")}
                </Button>
              }
            />
          )}
          {isPublishing &&
            !!publishAction &&
            publishAction !== "off" &&
            !(publishOutcomeUnknown && libraryDefaultError) && (
              <MessageCard
                variant="warning"
                outerPadding={1}
                innerPadding={1}
                title={t("share.publishWarning.title")}
                description={publishWarningDescription()}
              />
            )}
          {isOrganizationManager && (
            <ContentAction
              font="main-ui-action"
              title={t("share.installation.title")}
              description={t(`${shareCopy}.installation.description`)}
              padding={0}
              rightChildren={
                <Section width={15} height="auto">
                  <InputSingleSelect
                    placeholder={t("share.installation.title")}
                    value={toPolicyChoice(installationPolicy)}
                    defaultOption={INHERIT}
                    options={companyOptions}
                    disabled={saving || !canEditShares}
                    onValueChange={(value) => {
                      if (isPolicyChoice(value))
                        setInstallationPolicy(fromPolicyChoice(value));
                    }}
                  />
                </Section>
              }
            />
          )}
        </Section>
      </Section>
    );
  }

  return (
    <Modal open={open} onOpenChange={(isOpen) => !isOpen && closeModal()}>
      <Modal.Content
        height={props.mode === "edit" && view !== "transfer" ? "lg" : "fit"}
        width={view === "transfer" ? "sm" : "md"}
        maxHeight="80dvh"
      >
        <Modal.Header
          icon={view === "transfer" ? SvgArrowExchange : SvgShare}
          title={
            !skill
              ? props.mode === "edit"
                ? props.fallbackTitle
                : t("share.accessTitle")
              : view === "transfer"
                ? markdown(
                    t("share.header.transferTitle", { name: skill.name })
                  )
                : toOrganization
                  ? t(
                      publishAction === "review"
                        ? "share.header.requestTitle"
                        : "share.header.moveTitle",
                      { name: skill.name }
                    )
                  : t("share.header.title", { name: skill.name })
          }
          description={
            view === "share" && props.mode === "create"
              ? t("share.description")
              : undefined
          }
          gap={1}
          onClose={closeModal}
        />
        <Modal.Body twoTone={false} alignItems="stretch">
          {loadError ? (
            <Text>{skillCopy("editor.loadError.description")}</Text>
          ) : !skill || !draftState ? (
            <Text>{t("share.loading.message")}</Text>
          ) : view === "transfer" ? (
            <>
              <TransferOwnershipView
                agent={{ owner: skill.owner, owner_group: null }}
                groups={[]}
                onSelectedTargetChange={(target) => {
                  setTransferTarget(target);
                  setTransferTakenNames([]);
                }}
                selectedTarget={transferTarget}
                users={transferableUsersData ?? []}
              />
              {transferTakenNames.length > 0 && (
                <TakenNameField
                  value={transferName}
                  takenNames={transferTakenNames}
                  disabled={saving}
                  onChange={setTransferName}
                />
              )}
            </>
          ) : (
            renderSharingContent()
          )}
        </Modal.Body>
        <Modal.Footer justifyContent="between">
          {view === "transfer" ? (
            <Button
              disabled={saving}
              icon={SvgArrowLeft}
              onClick={() => {
                setTransferTarget(null);
                setTransferTakenNames([]);
                setView("share");
              }}
              prominence="secondary"
            >
              {t("share.backButton.label")}
            </Button>
          ) : (
            <span aria-hidden />
          )}

          <Section flexDirection="row" gap={2} width="auto" height="auto">
            <Button
              disabled={saving}
              onClick={closeModal}
              prominence="secondary"
            >
              {view === "transfer" || canEditShares
                ? t("share.cancelButton.label")
                : t("share.doneButton.label")}
            </Button>
            {view === "transfer" ? (
              <Button
                disabled={
                  !transferTarget ||
                  transferTarget.type !== "user" ||
                  saving ||
                  (transferTakenNames.length > 0 &&
                    !canUseName(transferName, transferTakenNames))
                }
                onClick={handleTransfer}
              >
                {t("share.transferButton.label")}
              </Button>
            ) : canEditShares ? (
              <Button
                disabled={
                  !isDirty ||
                  saving ||
                  !!loadError ||
                  publishOutcomeUnknown ||
                  (isPublishing && (!publishAction || publishAction === "off"))
                }
                onClick={handleSave}
              >
                {toOrganization
                  ? t(
                      publishAction === "review"
                        ? "share.requestButton.label"
                        : "share.moveButton.label"
                    )
                  : t("share.saveButton.label")}
              </Button>
            ) : null}
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
