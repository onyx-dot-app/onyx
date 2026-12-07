"use client";

import { useNavigation } from "@opal/navigation";
import { IconLoader } from "@opal/loaders";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import useGroupMemberCandidates from "./useGroupMemberCandidates";
import { displayGroupName } from "@/views/admin/GroupsPage/utils";
import {
  Button,
  Card,
  Divider,
  MessageCard,
  InputSwitch,
  Table,
  useCreateModal,
  type TableColumn,
} from "@opal/components";
import {
  IllustrationContent,
  InputHorizontal,
  toast,
  Section,
} from "@opal/layouts";
import {
  SvgUsers,
  SvgTrash,
  SvgMinusCircle,
  SvgPlusCircle,
  SvgUserShield,
} from "@opal/icons";
import { markdown, richNodes } from "@opal/utils";
import SvgNoResult from "@opal/illustrations/no-result";
import { SettingsLayouts } from "@opal/layouts";
import { InputTypeIn, Text } from "@opal/components";
import { ConfirmationModalLayout } from "@opal/layouts";
import {
  errorHandlingFetcher,
  isNotFoundError,
  skipRetryOnAuthError,
} from "@/lib/fetcher";
import { AccountType } from "@/lib/types";
import type { SecuritySettings, UserGroup } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { Tier } from "@/lib/tiers/types";
import { tierAtLeast } from "@/lib/tiers/utils";
import type { MemberRow } from "./types";
import {
  makeBaseColumns,
  makeMemberTableColumns,
  PAGE_SIZE,
  type MemberColumnLabels,
} from "./shared";
import {
  renameGroup,
  updateGroup,
  setGroupIncognito,
  deleteGroup,
  updateAgentGroupSharing,
  updateDocSetGroupSharing,
  saveGroupPermissions,
  setGroupManager,
  refreshGroupLists,
} from "./svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import { userGroupUrl } from "@/hooks/useGroups";
import SharedGroupResources from "@/views/admin/GroupsPage/SharedGroupResources";
import GroupPermissionsSection from "./GroupPermissionsSection";
import GroupSpendingLimitsSection from "./GroupSpendingLimitsSection";
import { can } from "@/lib/permissions/resource-actions";

interface EditGroupPageProps {
  groupId: number;
}

function EditGroupPage({ groupId }: EditGroupPageProps) {
  const t = useTranslations("admin.groups");
  const navigation = useNavigation();
  const { mutate } = useSWRConfig();
  const settings = useSettings();
  const { user } = useUser();
  const currentUserId = user?.id;
  const isEnterpriseTier = tierAtLeast(settings.tier, Tier.ENTERPRISE);
  const tokenLimitsDisabledTooltip = markdown(t("tokenLimits.disabledTooltip"));

  const {
    data: groupData,
    isLoading: groupLoading,
    error: groupError,
  } = useSWR<UserGroup>(userGroupUrl(groupId), errorHandlingFetcher, {
    refreshInterval: (latestData) =>
      latestData && !latestData.is_up_to_date ? 5000 : 0,
  });
  const group = groupData ?? null;

  const canManage = can(group, "manage");
  const canManageMembers = can(group, "manage_members");
  const canDelete = can(group, "delete");
  const canEditPermissions = can(group, "edit_permissions");
  const canEditTokenLimits = can(group, "edit_token_limits");
  const isDefaultGroup = group?.is_default ?? false;

  const isSyncing = group != null && !group.is_up_to_date;

  const { data: groupPermissions, isLoading: permissionsLoading } = useSWR<
    string[]
  >(
    canEditPermissions ? SWR_KEYS.userGroupPermissions(groupId) : null,
    errorHandlingFetcher
  );

  const { data: securitySettings } = useSWR<
    Pick<SecuritySettings, "incognito_availability">
  >(SWR_KEYS.adminSecuritySettings, errorHandlingFetcher, {
    onErrorRetry: skipRetryOnAuthError,
  });
  const showIncognitoField =
    securitySettings?.incognito_availability === "groups";

  const [groupName, setGroupName] = useState("");
  const [selectedUserIds, setSelectedUserIds] = useState<string[]>([]);
  const [searchTerm, setSearchTerm] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const isSubmittingRef = useRef(false);
  const [selectedCcPairIds, setSelectedCcPairIds] = useState<number[]>([]);
  const [selectedDocSetIds, setSelectedDocSetIds] = useState<number[]>([]);
  const [selectedAgentIds, setSelectedAgentIds] = useState<number[]>([]);
  const [enabledPermissions, setEnabledPermissions] = useState<Set<string>>(
    new Set()
  );
  const [incognitoEnabled, setIncognitoEnabled] = useState(false);
  const deleteModal = useCreateModal();
  const [isDeleting, setIsDeleting] = useState(false);
  const [initialized, setInitialized] = useState(false);
  const [isAddingMembers, setIsAddingMembers] = useState(false);
  const initialAgentIdsRef = useRef<number[]>([]);
  const initialDocSetIdsRef = useRef<number[]>([]);

  const {
    rows: allRows,
    isLoading: candidatesLoading,
    error: candidatesError,
  } = useGroupMemberCandidates();

  const isLoading = groupLoading || candidatesLoading || permissionsLoading;
  const error =
    (isNotFoundError(groupError) ? undefined : groupError) ?? candidatesError;

  useEffect(() => {
    if (group && !initialized) {
      setGroupName(group.name);
      setSelectedUserIds(group.users.map((u) => u.id));
      setSelectedCcPairIds(group.cc_pairs.map((cc) => cc.id));
      const docSetIds = group.document_sets.map((ds) => ds.id);
      setSelectedDocSetIds(docSetIds);
      initialDocSetIdsRef.current = docSetIds;
      const agentIds = group.personas.map((p) => p.id);
      setSelectedAgentIds(agentIds);
      initialAgentIdsRef.current = agentIds;
      setIncognitoEnabled(group.incognito_enabled);
      setInitialized(true);
    }
  }, [group, initialized]);

  const permissionsSeededRef = useRef(false);
  useEffect(() => {
    if (groupPermissions && !permissionsSeededRef.current) {
      permissionsSeededRef.current = true;
      setEnabledPermissions(new Set(groupPermissions));
    }
  }, [groupPermissions]);

  const memberRows = useMemo(() => {
    const selected = new Set(selectedUserIds);
    return allRows.filter((r) => selected.has(r.id ?? r.email));
  }, [allRows, selectedUserIds]);

  const selectedValues = useMemo(
    () => new Set(selectedUserIds),
    [selectedUserIds]
  );

  const handleRemoveMember = useCallback((userId: string) => {
    setSelectedUserIds((prev) => prev.filter((id) => id !== userId));
  }, []);

  const managerIds = useMemo(() => new Set(group?.manager_ids ?? []), [group]);
  // Manager must be a saved member (can't assign one that isn't persisted yet).
  const persistedMemberIds = useMemo(
    () => new Set(group?.users.map((u) => u.id) ?? []),
    [group]
  );
  const [pendingManagerIds, setPendingManagerIds] = useState<Set<string>>(
    () => new Set()
  );

  const isOwnManagerRow = useCallback(
    (userId: string) =>
      currentUserId != null &&
      userId === currentUserId &&
      (managerIds.has(userId) || pendingManagerIds.has(userId)),
    [currentUserId, managerIds, pendingManagerIds]
  );

  const isLastGroupMember = useCallback(
    (row: MemberRow) =>
      row.account_type === AccountType.STANDARD &&
      persistedMemberIds.has(row.id ?? row.email) &&
      row.groups.length <= 1,
    [persistedMemberIds]
  );

  const handleToggleManager = useCallback(
    async (userId: string, makeManager: boolean) => {
      setPendingManagerIds((prev) => new Set(prev).add(userId));
      try {
        await setGroupManager(groupId, userId, makeManager);
        await refreshGroupLists(mutate);
      } catch (err) {
        console.error("Failed to update manager:", err);
        toast.error(
          err instanceof Error
            ? err.message
            : t("edit.toasts.managerUpdateFailed")
        );
      } finally {
        setPendingManagerIds((prev) => {
          const next = new Set(prev);
          next.delete(userId);
          return next;
        });
      }
    },
    [groupId, mutate, t]
  );

  const columnLabels: MemberColumnLabels = useMemo(
    () => ({
      name: t("members.table.name.header"),
      accountType: t("members.table.accountType.header"),
      manager: t("members.managerTag.label"),
    }),
    [t]
  );

  const addModeColumns = useMemo(
    () => makeMemberTableColumns(columnLabels),
    [columnLabels]
  );

  const memberColumns = useMemo(
    (): TableColumn<MemberRow>[] => [
      ...makeBaseColumns(columnLabels, (row) =>
        managerIds.has(row.id ?? row.email)
      ),
      {
        kind: "actions",
        showSorting: false,
        showColumnVisibility: false,
        cell: (row: MemberRow) => {
          if (!canManageMembers) return null;
          const userId = row.id ?? row.email;
          const isManager = managerIds.has(userId);
          const isPersisted = persistedMemberIds.has(userId);
          const isPending = pendingManagerIds.has(userId);
          const isOwnManager = isOwnManagerRow(userId);
          const isLastGroup = isLastGroupMember(row);
          return (
            <div className="flex items-center gap-1">
              {canManage && (
                <Button
                  icon={isPending ? IconLoader : SvgUserShield}
                  prominence="tertiary"
                  interaction={isManager ? "hover" : "rest"}
                  disabled={!isPersisted || isPending || isOwnManager}
                  aria-label={
                    isManager
                      ? t("members.revokeManager.label")
                      : t("members.makeManager.label")
                  }
                  tooltip={
                    !isPersisted
                      ? t("members.saveBeforeManager.tooltip")
                      : isOwnManager
                        ? t("members.ownManager.tooltip")
                        : isManager
                          ? t("members.revokeManager.label")
                          : t("members.makeManager.label")
                  }
                  onClick={(e) => {
                    e.stopPropagation();
                    handleToggleManager(userId, !isManager);
                  }}
                />
              )}
              <Button
                icon={SvgMinusCircle}
                prominence="tertiary"
                disabled={isOwnManager || isLastGroup}
                aria-label={t("members.removeMember.label")}
                tooltip={
                  isOwnManager
                    ? t("members.removeSelf.tooltip")
                    : isLastGroup
                      ? t("members.lastGroup.tooltip")
                      : undefined
                }
                onClick={(e) => {
                  e.stopPropagation();
                  handleRemoveMember(userId);
                }}
              />
            </div>
          );
        },
      },
    ],
    [
      columnLabels,
      handleRemoveMember,
      handleToggleManager,
      isLastGroupMember,
      isOwnManagerRow,
      managerIds,
      persistedMemberIds,
      pendingManagerIds,
      canManage,
      canManageMembers,
      t,
    ]
  );

  const hiddenMemberIds = useMemo(() => {
    const visibleIds = new Set(allRows.map((r) => r.id ?? r.email));
    return selectedUserIds.filter((id) => !visibleIds.has(id));
  }, [allRows, selectedUserIds]);

  const handleSelectionChange = useCallback(
    (kept: ReadonlySet<string>) => {
      if (!initialized) return;
      const forcedIds: string[] = [];

      if (
        currentUserId &&
        isOwnManagerRow(currentUserId) &&
        !kept.has(currentUserId)
      ) {
        toast.error(t("members.removeSelf.tooltip"));
        forcedIds.push(currentUserId);
      }

      const strandedIds = allRows
        .filter((row) => {
          const rowId = row.id ?? row.email;
          return (
            !kept.has(rowId) &&
            !forcedIds.includes(rowId) &&
            isLastGroupMember(row)
          );
        })
        .map((row) => row.id ?? row.email);
      if (strandedIds.length > 0) {
        toast.error(t("edit.toasts.membersStranded"));
        forcedIds.push(...strandedIds);
      }

      setSelectedUserIds([
        ...new Set([...forcedIds, ...kept, ...hiddenMemberIds]),
      ]);
    },
    [
      initialized,
      hiddenMemberIds,
      currentUserId,
      isOwnManagerRow,
      isLastGroupMember,
      allRows,
      t,
    ]
  );

  async function handleSave() {
    if (isSubmittingRef.current) return;

    const trimmed = groupName.trim();
    if (!trimmed) {
      toast.error(t("form.toasts.nameRequired"));
      return;
    }

    const freshGroupResponse = await fetch(userGroupUrl(groupId));
    if (!freshGroupResponse.ok) {
      toast.error(t("edit.toasts.updateFailed"));
      return;
    }
    const freshGroup: UserGroup = await freshGroupResponse.json();
    if (!freshGroup.is_up_to_date) {
      toast.error(t("edit.toasts.syncing"));
      return;
    }

    isSubmittingRef.current = true;
    setIsSubmitting(true);
    try {
      if (canManage && group && trimmed !== group.name) {
        await renameGroup(group.id, trimmed);
      }

      await updateGroup(groupId, selectedUserIds, selectedCcPairIds);

      if (canManage) {
        await updateAgentGroupSharing(
          groupId,
          initialAgentIdsRef.current,
          selectedAgentIds
        );

        await updateDocSetGroupSharing(
          groupId,
          initialDocSetIdsRef.current,
          selectedDocSetIds
        );
      }

      if (canEditPermissions) {
        await saveGroupPermissions(groupId, enabledPermissions);
      }

      // Last: granting incognito access must not outlive a save that then
      // fails, which would report an error while members already had it.
      if (canManage && group && incognitoEnabled !== group.incognito_enabled) {
        await setGroupIncognito(groupId, incognitoEnabled);
      }

      initialAgentIdsRef.current = selectedAgentIds;
      initialDocSetIdsRef.current = selectedDocSetIds;

      refreshGroupLists(mutate);
      if (canEditPermissions) {
        mutate(SWR_KEYS.userGroupPermissions(groupId));
      }
      mutate(SWR_KEYS.incognitoAvailability);
      toast.success(t("edit.toasts.updated", { name: trimmed }));
      navigation.go("/admin/groups");
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("edit.toasts.updateFailed")
      );
    } finally {
      isSubmittingRef.current = false;
      setIsSubmitting(false);
    }
  }

  async function handleDelete() {
    setIsDeleting(true);
    try {
      await deleteGroup(groupId);
      refreshGroupLists(mutate);
      toast.success(t("edit.toasts.deleted", { name: group?.name ?? "" }));
      navigation.go("/admin/groups");
    } catch (e) {
      toast.error(
        e instanceof Error ? e.message : t("edit.toasts.deleteFailed")
      );
    } finally {
      setIsDeleting(false);
      deleteModal.toggle(false);
    }
  }

  if (!isLoading && !error && !canManageMembers) {
    return (
      <SettingsLayouts.Root>
        <SettingsLayouts.Header
          icon={SvgUsers}
          title={t("edit.notFound.header.title")}
          divider
        />
        <SettingsLayouts.Body>
          <IllustrationContent
            illustration={SvgNoResult}
            title={t("edit.notFound.title")}
            description={t("edit.notFound.description")}
          />
        </SettingsLayouts.Body>
      </SettingsLayouts.Root>
    );
  }

  const headerActions = [
    <Button
      key="submit"
      onClick={handleSave}
      disabled={
        !groupName.trim() || isSubmitting || isSyncing || !canManageMembers
      }
      tooltip={isSyncing ? t("edit.syncing.tooltip") : undefined}
    >
      {isSubmitting
        ? t("edit.saving.label")
        : isSyncing
          ? t("edit.syncing.label")
          : t("edit.submit.label")}
    </Button>,
  ];

  return (
    <>
      <SettingsLayouts.Root
        loading={isLoading}
        error={error ? t("edit.loadError.text") : false}
      >
        <SettingsLayouts.Header
          icon={SvgUsers}
          title={t("edit.header.title")}
          divider
          cancel={() => navigation.go("/admin/groups")}
          actions={headerActions}
        />

        <SettingsLayouts.Body>
          {group && (
            <>
              {isDefaultGroup && (
                <MessageCard
                  variant="info"
                  title={t("edit.systemGroup.title")}
                  description={t(
                    canEditPermissions
                      ? "edit.systemGroup.basicDescription"
                      : "edit.systemGroup.description",
                    { appName: settings.appName }
                  )}
                />
              )}

              <Section
                gap={2}
                height="auto"
                alignItems="stretch"
                justifyContent="start"
              >
                <Text font="main-ui-body" color="text-04">
                  {t("form.name.label")}
                </Text>
                <InputTypeIn
                  placeholder={t("form.name.placeholder")}
                  value={
                    isDefaultGroup ? displayGroupName(group, t) : groupName
                  }
                  variant={canManage ? "primary" : "readOnly"}
                  onChange={(e) => setGroupName(e.target.value)}
                />
              </Section>

              <Divider paddingParallel={0} paddingPerpendicular={0} />

              <Section
                gap={3}
                height="auto"
                alignItems="stretch"
                justifyContent="start"
              >
                <Section
                  flexDirection="row"
                  gap={2}
                  height="auto"
                  alignItems="center"
                  justifyContent="start"
                >
                  <InputTypeIn
                    value={searchTerm}
                    onChange={(e) => setSearchTerm(e.target.value)}
                    placeholder={
                      isAddingMembers
                        ? t("members.searchUsers.placeholder")
                        : t("members.searchMembers.placeholder")
                    }
                    icon="search"
                  />
                  {isAddingMembers ? (
                    <Button
                      prominence="secondary"
                      onClick={() => setIsAddingMembers(false)}
                    >
                      {t("members.done.label")}
                    </Button>
                  ) : (
                    canManageMembers && (
                      <Button
                        prominence="tertiary"
                        icon={SvgPlusCircle}
                        onClick={() => setIsAddingMembers(true)}
                      >
                        {t("members.add.label")}
                      </Button>
                    )
                  )}
                </Section>

                {isAddingMembers ? (
                  <Table
                    key="add-members"
                    items={allRows as MemberRow[]}
                    columns={addModeColumns}
                    getRowId={(row) => row.id ?? row.email}
                    pageSize={PAGE_SIZE}
                    query={searchTerm}
                    selectionBehavior="multi-select"
                    values={selectedValues}
                    onSelectionChange={handleSelectionChange}
                    footer={{}}
                    emptyState={
                      <IllustrationContent
                        illustration={SvgNoResult}
                        title={t("members.noUsers.title")}
                        description={t("members.noUsers.description")}
                      />
                    }
                  />
                ) : (
                  <Table
                    items={memberRows}
                    columns={memberColumns}
                    getRowId={(row) => row.id ?? row.email}
                    pageSize={PAGE_SIZE}
                    query={searchTerm}
                    footer={{}}
                    emptyState={
                      <IllustrationContent
                        illustration={SvgNoResult}
                        title={t("members.noMembers.title")}
                        description={t("members.noMembers.description")}
                      />
                    }
                  />
                )}
              </Section>

              {canEditPermissions && (
                <GroupPermissionsSection
                  enabledPermissions={enabledPermissions}
                  onPermissionsChange={setEnabledPermissions}
                  isDefaultGroup={isDefaultGroup}
                />
              )}

              {canManage && (
                <>
                  <SharedGroupResources
                    selectedCcPairIds={selectedCcPairIds}
                    onCcPairIdsChange={setSelectedCcPairIds}
                    selectedDocSetIds={selectedDocSetIds}
                    onDocSetIdsChange={setSelectedDocSetIds}
                    selectedAgentIds={selectedAgentIds}
                    onAgentIdsChange={setSelectedAgentIds}
                    attachedAgents={group?.personas}
                  />

                  <GroupSpendingLimitsSection
                    groupId={groupId}
                    disabled={!isEnterpriseTier || !canEditTokenLimits}
                    disabledTooltip={tokenLimitsDisabledTooltip}
                  />
                </>
              )}

              {canManage && showIncognitoField && (
                <Card border="solid" rounding={4}>
                  <Section alignItems="start" height="fit">
                    <InputHorizontal
                      title={t("edit.incognito.title")}
                      description={t("edit.incognito.description")}
                      withLabel
                    >
                      <InputSwitch
                        checked={incognitoEnabled}
                        onCheckedChange={setIncognitoEnabled}
                      />
                    </InputHorizontal>
                  </Section>
                </Card>
              )}

              {canDelete && (
                <Card border="solid" rounding={4}>
                  <Section alignItems="start" height="fit">
                    <InputHorizontal
                      title={t("edit.delete.title")}
                      description={t("edit.delete.description")}
                      center
                    >
                      <Button
                        variant="danger"
                        prominence="secondary"
                        icon={SvgTrash}
                        onClick={() => deleteModal.toggle(true)}
                      >
                        {t("edit.delete.button.label")}
                      </Button>
                    </InputHorizontal>
                  </Section>
                </Card>
              )}
            </>
          )}
        </SettingsLayouts.Body>
      </SettingsLayouts.Root>

      <deleteModal.Provider>
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={t("edit.deleteModal.title")}
          onClose={() => deleteModal.toggle(false)}
          submit={
            <Button
              variant="danger"
              onClick={handleDelete}
              disabled={isDeleting}
            >
              {isDeleting
                ? t("edit.deleteModal.deleting.label")
                : t("edit.deleteModal.submit.label")}
            </Button>
          }
        >
          <Text as="p" color="text-03">
            {richNodes(
              t.rich("edit.deleteModal.description", {
                name: group?.name ?? "",
                highlight: (chunks) => (
                  <Text as="span" color="text-05">
                    {richNodes(chunks)}
                  </Text>
                ),
              })
            )}
          </Text>
        </ConfirmationModalLayout>
      </deleteModal.Provider>
    </>
  );
}

export default EditGroupPage;
