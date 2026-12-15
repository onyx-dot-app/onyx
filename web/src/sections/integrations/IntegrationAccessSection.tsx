"use client";

import { useState, type Ref } from "react";
import { useTranslations } from "next-intl";
import { MessageCard, Tag } from "@opal/components";
import { toast } from "@opal/layouts";
import { SvgUser } from "@opal/icons";
import useShareableGroups from "@/hooks/useShareableGroups";
import useShareableUsers from "@/hooks/useShareableUsers";
import { Permission } from "@/lib/types";
import { setIntegrationAvailability } from "@/lib/integrations/svc";
import type {
  AdminIntegrationDetail,
  PluginInstallationPolicy,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import {
  groupSettingChanges,
  type GroupSettingRow,
} from "@/lib/skills/sharing";
import IntegrationAccessFields, {
  POLICY_OF,
} from "@/sections/integrations/IntegrationAccessFields";
import IntegrationSection from "@/sections/integrations/IntegrationSection";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import { useRefreshIntegration } from "@/lib/integrations/hooks";
import {
  AddPeoplePicker,
  useStagedPeople,
} from "@/sections/modals/AddPeoplePicker";
import { fetchErrorDetail } from "@/lib/fetcher";

const AVAILABILITY_OF = {
  NOT_AVAILABLE: "off",
  AVAILABLE: "available",
  REQUIRED: "required",
} as const satisfies Record<
  Exclude<PluginInstallationPolicy, "DEFAULT">,
  IntegrationAvailability
>;

interface IntegrationAccessSectionProps {
  integration: Pick<
    AdminIntegrationDetail,
    | "id"
    | "name"
    | "state"
    | "setup_reason"
    | "organization_status"
    | "group_settings"
    | "user_grants"
    | "access_scope"
    | "can_manage"
  >;
  /** The section card, which takes focus when a page opens the section. */
  ref?: Ref<HTMLDivElement>;
}

/** Who gets an organization integration: the access for everyone, the
 * group settings and the users that get it as Available. `access_scope`
 * says which of them the user can change. Save stores every change in one
 * write. A user who cannot manage the integration reads the group settings
 * and the users. */
export default function IntegrationAccessSection({
  integration,
  ref,
}: IntegrationAccessSectionProps) {
  const t = useTranslations("admin.integrations.access");
  const configurationCopy = useTranslations(
    "admin.integrations.detail.configuration"
  );
  const refreshIntegration = useRefreshIntegration(integration.id);
  const scope = integration.access_scope;
  const readOnly = !integration.can_manage;
  const storedGroups: GroupSettingRow[] = integration.group_settings.map(
    (setting) => ({
      group_id: setting.group_id,
      group_name: setting.group_name,
      choice: POLICY_OF[setting.state],
    })
  );
  // Null until the user picks, so a refetch shows another admin's change.
  const [policyDraft, setPolicyDraft] =
    useState<IntegrationAvailability | null>(null);
  const policy = policyDraft ?? integration.state;
  // The user's own edits, by group ID (null: removed) and user ID, over the
  // stored rows. A refetch then shows another admin's change, and Save sends
  // only these edits.
  const [groupEdits, setGroupEdits] = useState<
    ReadonlyMap<number, GroupSettingRow | null>
  >(new Map());
  const [removedUserIds, setRemovedUserIds] = useState<ReadonlySet<string>>(
    new Set()
  );
  const storedGroupIds = new Set(storedGroups.map((row) => row.group_id));
  const groupRows = [
    ...storedGroups.map((row) =>
      groupEdits.has(row.group_id) ? groupEdits.get(row.group_id) : row
    ),
    ...[...groupEdits.entries()]
      .filter(([groupId]) => !storedGroupIds.has(groupId))
      .map(([, row]) => row),
  ].filter((row): row is GroupSettingRow => !!row);
  const users = integration.user_grants.filter(
    (user) => !removedUserIds.has(user.user_id)
  );
  const editGroup = (groupId: number, row: GroupSettingRow | null) =>
    setGroupEdits(new Map(groupEdits).set(groupId, row));
  // Only the users the user can give the integration to.
  const { data: allUsers } = useShareableUsers({
    includeApiKeys: false,
    enabled: !readOnly,
    manageableFor: Permission.MANAGE_ACTIONS,
  });
  const { data: allGroups } = useShareableGroups(!readOnly);
  const inScope = (groupId: number) =>
    !readOnly &&
    (scope.group_ids === null || scope.group_ids.includes(groupId));
  const groups = (allGroups ?? []).filter((group) => inScope(group.id));
  // The server refuses a Save that changes a group or a user out of scope.
  const readOnlyGroupIds = new Set(
    groupRows.map((row) => row.group_id).filter((id) => !inScope(id))
  );
  const grantableUserIds = new Set((allUsers ?? []).map((user) => user.id));
  const { stagedUsers, setStagedUsers, pickerProps } = useStagedPeople();
  const listedUsers = [
    ...users.map((user) => ({
      id: user.user_id,
      email: user.email,
      staged: false,
    })),
    ...stagedUsers
      .filter((staged) => !users.some((user) => user.user_id === staged.id))
      .map((staged) => ({ id: staged.id, email: staged.email, staged: true })),
  ];
  const [busy, setBusy] = useState(false);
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
  // Only this admin's own adds and removes go out, so a grant that another
  // admin changed since the last refetch stays as it is.
  const addedUserIds = stagedUsers
    .map((user) => user.id)
    .filter(
      (id) => !integration.user_grants.some((user) => user.user_id === id)
    );
  // A user removed and then added back keeps the grant.
  const removedIds = [...removedUserIds].filter(
    (id) => !stagedUsers.some((user) => user.id === id)
  );
  const usersChanged = addedUserIds.length > 0 || removedIds.length > 0;
  const dirty =
    policy !== integration.state || changes.length > 0 || usersChanged;
  const unsavedChanges = useUnsavedChangesGuard({ isDirty: dirty });

  function discard() {
    setPolicyDraft(null);
    setGroupEdits(new Map());
    setRemovedUserIds(new Set());
    setStagedUsers([]);
  }

  async function save() {
    setBusy(true);
    try {
      await setIntegrationAvailability(integration.id, {
        // Null keeps the company setting, so a group or user edit never
        // writes back a value that another admin has since changed.
        state: policy !== integration.state ? policy : null,
        group_settings: changes,
        added_user_ids: addedUserIds,
        removed_user_ids: removedIds,
      });
    } catch (saveError) {
      toast.error(fetchErrorDetail(saveError) ?? t("saveFailed"));
      setBusy(false);
      return;
    }
    toast.success(t("saved", { name: integration.name }));
    // The drafts stay until the refetch has the saved access, so the old
    // access never shows in between.
    await refreshIntegration();
    discard();
    setBusy(false);
  }

  return (
    <IntegrationSection
      ref={ref}
      title={t("title")}
      save={
        readOnly
          ? undefined
          : {
              dirty,
              busy,
              label: configurationCopy("saveLabel", { card: "access" }),
              onSave: () => void save(),
              onCancel: discard,
            }
      }
    >
      {/* While the organization connection is not set up, the server refuses
      a change that gives more access. A missing client or header template
      keeps it not set up in each sign-in mode. */}
      {!readOnly &&
        (integration.setup_reason === "missing_client" ||
          integration.setup_reason === "missing_header_template" ||
          integration.organization_status?.state === "not_set_up") && (
          <MessageCard variant="default" title={t("needsSetup")} />
        )}
      <IntegrationAccessFields
        name={integration.name}
        policy={policy}
        onPolicyChange={
          !readOnly && scope.can_set_company_access ? setPolicyDraft : undefined
        }
        disabled={busy}
        groups={{
          rows: groupRows,
          candidates: readOnly ? undefined : groups,
          readOnlyGroupIds,
          onEdit: editGroup,
        }}
        users={{
          // Stored and staged grants keep the list, so an edit never hides
          // itself.
          hasGrants:
            integration.user_grants.length > 0 || stagedUsers.length > 0,
          items: listedUsers.map((user) => (
            <Tag
              key={user.id}
              icon={SvgUser}
              title={user.email}
              truncate
              disabled={busy}
              onRemove={
                !readOnly &&
                (user.staged ||
                  scope.group_ids === null ||
                  grantableUserIds.has(user.id))
                  ? () =>
                      user.staged
                        ? pickerProps.onRemoveUser(user.id)
                        : setRemovedUserIds(
                            new Set(removedUserIds).add(user.id)
                          )
                  : undefined
              }
            />
          )),
          picker: !readOnly && (
            <AddPeoplePicker
              disabled={busy}
              existingUserIds={new Set()}
              existingGroupIds={new Set()}
              users={(allUsers ?? []).filter(
                (candidate) =>
                  !users.some((user) => user.user_id === candidate.id)
              )}
              groups={[]}
              placeholder={t("users.add")}
              showStaged={false}
              {...pickerProps}
            />
          ),
        }}
      />
      <UnsavedChangesModal
        open={unsavedChanges.confirmationOpen}
        onCancel={unsavedChanges.cancelLeave}
        onDiscard={unsavedChanges.discardAndLeave}
      />
    </IntegrationSection>
  );
}
