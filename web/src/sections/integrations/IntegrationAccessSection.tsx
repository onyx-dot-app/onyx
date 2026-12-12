"use client";

import { getUserInitials } from "@/lib/users/svc";
import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Divider,
  InputSingleSelect,
  MessageCard,
} from "@opal/components";
import { Content, ContentAction, Section, toast } from "@opal/layouts";
import { SvgUser, SvgX } from "@opal/icons";
import useShareableGroups from "@/hooks/useShareableGroups";
import useShareableUsers from "@/hooks/useShareableUsers";
import { Permission } from "@/lib/types";
import { setIntegrationAvailability } from "@/lib/integrations/svc";
import type {
  AdminIntegrationDetail,
  PluginInstallationPolicy,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import { INHERIT } from "@/lib/skills/installationPolicy";
import {
  groupAccessRows,
  groupSettingChanges,
  type GroupSettingRow,
} from "@/lib/skills/sharing";
import {
  AVAILABILITIES,
  useIntegrationPolicyOptions,
} from "@/sections/integrations/IntegrationAccessSetting";
import SkillGroupAccess from "@/sections/modals/skills/SkillGroupAccess";
import { useRefreshIntegration } from "@/lib/integrations/hooks";
import {
  AddPeoplePicker,
  useStagedPeople,
} from "@/sections/modals/AddPeoplePicker";
import { ShareAccessRow } from "@/sections/modals/ShareAccessRow";
import { fetchErrorDetail } from "@/lib/fetcher";

// The group rows reuse the skill sharing rows, which hold install settings.
// An integration has no Default level.
const POLICY_OF = {
  off: "NOT_AVAILABLE",
  available: "AVAILABLE",
  required: "REQUIRED",
} as const satisfies Record<IntegrationAvailability, PluginInstallationPolicy>;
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
  >;
}

/** Who gets an organization integration: the access for everyone, the
 * group settings and the users that get it as Available. `access_scope`
 * says which of them the user can change. Save stores every change in one
 * write. */
export default function IntegrationAccessSection({
  integration,
}: IntegrationAccessSectionProps) {
  const t = useTranslations("admin.integrations.access");
  const refreshIntegration = useRefreshIntegration(integration.id);
  const policyOptions = useIntegrationPolicyOptions();
  const groupPolicyOptions = useIntegrationPolicyOptions("group");
  const scope = integration.access_scope;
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
  const groupAccess = groupAccessRows(groupRows, []);
  // Only the users the user can give the integration to.
  const { data: allUsers } = useShareableUsers({
    includeApiKeys: false,
    manageableFor: Permission.MANAGE_ACTIONS,
  });
  const { data: allGroups } = useShareableGroups();
  const inScope = (groupId: number) =>
    scope.group_ids === null || scope.group_ids.includes(groupId);
  const groups = (allGroups ?? []).filter((group) => inScope(group.id));
  // The server refuses a Save that changes a group or a user out of scope.
  const readOnlyGroupIds = new Set(
    groupRows.map((row) => row.group_id).filter((id) => !inScope(id))
  );
  const grantableUserIds = new Set((allUsers ?? []).map((user) => user.id));
  const { stagedUsers, setStagedUsers, pickerProps } = useStagedPeople();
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
      toast.success(t("saved", { name: integration.name }));
      setPolicyDraft(null);
      setGroupEdits(new Map());
      setRemovedUserIds(new Set());
      setStagedUsers([]);
    } catch (saveError) {
      toast.error(fetchErrorDetail(saveError) ?? t("saveFailed"));
    } finally {
      await refreshIntegration();
      setBusy(false);
    }
  }

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      <Content font="main-content-emphasis" title={t("title")} />
      {/* While the organization connection is not set up, the server refuses
      a change that gives more access. A missing client or header template
      keeps it not set up in each sign-in mode. */}
      {(integration.setup_reason === "missing_client" ||
        integration.setup_reason === "missing_header_template" ||
        integration.organization_status?.state === "not_set_up") && (
        <MessageCard variant="default" title={t("needsSetup")} />
      )}
      {scope.can_set_company_access && (
        <ContentAction
          font="main-ui-action"
          title={t("everyone")}
          description={t("description")}
          padding={0}
          rightChildren={
            <Section width={15} height="auto">
              <InputSingleSelect
                placeholder={t("select", { name: integration.name })}
                value={policy}
                disabled={busy}
                options={policyOptions}
                onValueChange={(picked) =>
                  setPolicyDraft(
                    AVAILABILITIES.find((option) => option === picked) ?? policy
                  )
                }
              />
            </Section>
          }
        />
      )}
      <SkillGroupAccess
        rows={groupAccess}
        company={POLICY_OF[policy]}
        groups={groups}
        disabled={busy}
        readOnlyGroupIds={readOnlyGroupIds}
        markSettingOnly={false}
        onChoice={(groupId, choice) => {
          const row = groupAccess.find((r) => r.group_id === groupId);
          if (!row) return;
          editGroup(groupId, {
            group_id: groupId,
            group_name: row.group_name,
            choice,
          });
        }}
        // A new group gets Available, so Save works at once.
        onAdd={(group) =>
          editGroup(group.id, {
            group_id: group.id,
            group_name: group.name,
            choice: POLICY_OF.available,
          })
        }
        onRemove={(groupId) => editGroup(groupId, null)}
        options={[
          {
            value: INHERIT,
            title: t("inherit"),
            description: t("inheritDescription"),
          },
          ...groupPolicyOptions.map((option) => ({
            ...option,
            value: POLICY_OF[option.value],
          })),
        ]}
      />
      <Divider paddingParallel={0} paddingPerpendicular={0} />
      <Content
        font="main-content-emphasis"
        title={t("users.title")}
        description={t("users.description")}
      />
      <AddPeoplePicker
        disabled={busy}
        existingUserIds={new Set(users.map((user) => user.user_id))}
        existingGroupIds={new Set()}
        users={allUsers ?? []}
        groups={[]}
        placeholder={t("users.add")}
        {...pickerProps}
      />
      {users.length === 0 && stagedUsers.length === 0 && (
        <MessageCard variant="default" title={t("users.empty")} />
      )}
      {users.map((user) => (
        <ShareAccessRow
          key={user.user_id}
          icon={SvgUser}
          avatarInitials={getUserInitials(null, user.email)}
          title={user.email}
          rightChildren={
            (scope.group_ids === null ||
              grantableUserIds.has(user.user_id)) && (
              <Button
                size="sm"
                prominence="tertiary"
                icon={SvgX}
                disabled={busy}
                aria-label={t("users.remove", { name: user.email })}
                onClick={() =>
                  setRemovedUserIds(new Set(removedUserIds).add(user.user_id))
                }
              />
            )
          }
        />
      ))}
      <Section flexDirection="row" justifyContent="end" height="auto">
        <Button disabled={busy || !dirty} onClick={() => void save()}>
          {busy ? t("saving") : t("save")}
        </Button>
      </Section>
    </Section>
  );
}
