"use client";

import type { MinimalUserSnapshot } from "@onyx-ai/shared/api";
import { useState, type Ref } from "react";
import { useTranslations } from "next-intl";
import { Tag } from "@opal/components";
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
  IntegrationAvailabilityUpdate,
  IntegrationAccessDraft,
} from "@/lib/integrations/types";
import {
  groupSettingChanges,
  type GroupSettingRow,
} from "@/lib/skills/sharing";
import IntegrationAccessFields, {
  POLICY_OF,
} from "@/sections/integrations/IntegrationAccessFields";
import DetailSection from "@/sections/customize/DetailSection";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import { useRefreshIntegration } from "@/lib/integrations/hooks";
import { AddPeoplePicker } from "@/sections/modals/AddPeoplePicker";
import type { SignInDraft } from "@/sections/integrations/signIn";
import { fetchErrorDetail } from "@/lib/fetcher";

const AVAILABILITY_OF = {
  NOT_AVAILABLE: "off",
  AVAILABLE: "available",
  REQUIRED: "required",
} as const satisfies Record<
  Exclude<PluginInstallationPolicy, "DEFAULT">,
  IntegrationAvailability
>;

/** The order of the settings, as the server ranks install settings
 * (`db/plugin_access.py:_POLICY_RANK`). */
const ACCESS_RANK: Record<IntegrationAvailability, number> = {
  off: 0,
  available: 1,
  required: 2,
};

export const EMPTY_ACCESS_DRAFT: IntegrationAccessDraft = {
  policy: null,
  groupEdits: new Map(),
  removedUserIds: new Set(),
  stagedUsers: [],
};

type StoredAccess = Pick<
  AdminIntegrationDetail,
  "group_settings" | "user_grants"
>;

/** The stored group settings, as rows. */
function storedGroupRows(stored: StoredAccess): GroupSettingRow[] {
  return stored.group_settings.map((setting) => ({
    group_id: setting.group_id,
    group_name: setting.group_name,
    choice: POLICY_OF[setting.state],
  }));
}

/** The group rows that show: each stored row with its edit, then each
 * added group. */
function groupRowsOf(
  stored: StoredAccess,
  draft: IntegrationAccessDraft
): GroupSettingRow[] {
  const storedRows = storedGroupRows(stored);
  const storedIds = new Set(storedRows.map((row) => row.group_id));
  return [
    ...storedRows.map((row) =>
      draft.groupEdits.has(row.group_id)
        ? draft.groupEdits.get(row.group_id)
        : row
    ),
    ...[...draft.groupEdits.entries()]
      .filter(([groupId]) => !storedIds.has(groupId))
      .map(([, row]) => row),
  ].filter((row): row is GroupSettingRow => !!row);
}

/** The setup is not done and a Save of the draft gives more access than
 * the stored access, which the server then refuses
 * (`integrations/service.py:set_availability__no_commit`): a higher
 * organization setting, a group setting above the group's stored one (a
 * group with no setting of its own has the organization setting: the stored
 * one before, the saved one after), or a new user grant. */
function widensAccess(
  stored: StoredAccess & Pick<AdminIntegrationDetail, "state" | "setup_reason">,
  draft: IntegrationAccessDraft
): boolean {
  if (stored.setup_reason === null) return false;
  const policy = draft.policy ?? stored.state;
  const storedGroups = new Map(
    stored.group_settings.map((setting) => [setting.group_id, setting.state])
  );
  const changes = accessChanges(stored, draft);
  return (
    ACCESS_RANK[policy] > ACCESS_RANK[stored.state] ||
    changes.group_settings.some(
      (change) =>
        ACCESS_RANK[change.state ?? policy] >
        ACCESS_RANK[storedGroups.get(change.group_id) ?? stored.state]
    ) ||
    changes.added_user_ids.length > 0
  );
}

/** The group settings and the user grants that a write sends for the
 * draft. Only the admin's own edits go out, so a group or a grant that
 * another admin changed since the last refetch stays as it is. */
export function accessChanges(
  stored: StoredAccess,
  draft: IntegrationAccessDraft
): Required<Omit<IntegrationAvailabilityUpdate, "state">> {
  const stagedIds = draft.stagedUsers.map((user) => user.id);
  return {
    group_settings: groupSettingChanges(
      storedGroupRows(stored),
      groupRowsOf(stored, draft)
    ).flatMap((change) =>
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
    ),
    added_user_ids: stagedIds.filter(
      (id) => !stored.user_grants.some((user) => user.user_id === id)
    ),
    // A user removed and then added back keeps the grant.
    removed_user_ids: [...draft.removedUserIds].filter(
      (id) => !stagedIds.includes(id)
    ),
  };
}

/** An add: the section's values go with Add, so it has no Save. */
interface IntegrationAccessCreate {
  name: string;
  /** An organization-wide action manager picks the organization setting. A
   * scoped manager's integration starts Off. */
  canSetCompanyAccess: boolean;
  /** The sign-in that Add saves: Required is off while it leaves the setup
   * pending. */
  signIn: SignInDraft;
  draft: IntegrationAccessDraft;
  onChange: (draft: IntegrationAccessDraft) => void;
  disabled: boolean;
}

type StoredIntegration = Pick<
  AdminIntegrationDetail,
  | "id"
  | "name"
  | "state"
  | "setup_reason"
  | "group_settings"
  | "user_grants"
  | "access_scope"
  | "can_manage"
>;

type IntegrationAccessSectionProps =
  | {
      integration: StoredIntegration;
      /** The section card, which takes focus when a page opens the section. */
      ref?: Ref<HTMLDivElement>;
      create?: never;
    }
  | { create: IntegrationAccessCreate; integration?: never; ref?: never };

/** Who gets an organization integration: the access for everyone, the
 * group settings and the users that get it as Available. On Configuration,
 * `access_scope` says which of them the user can change, and Save stores
 * every change in one write; a user who cannot manage the integration reads
 * them. On an add, the same fields go with Add. */
export default function IntegrationAccessSection({
  integration,
  ref,
  create,
}: IntegrationAccessSectionProps) {
  const t = useTranslations("admin.integrations.access");
  const configurationCopy = useTranslations(
    "admin.integrations.detail.configuration"
  );
  // An add starts with the organization setting it gets with no pick.
  const stored: StoredIntegration = integration ?? {
    id: 0,
    name: create.name,
    state: create.canSetCompanyAccess ? "available" : "off",
    setup_reason: null,
    group_settings: [],
    user_grants: [],
    access_scope: {
      can_set_company_access: create.canSetCompanyAccess,
      // The pickers offer only the groups and users in the user's scope.
      group_ids: null,
    },
    can_manage: true,
  };
  const refreshIntegration = useRefreshIntegration(stored.id);
  const scope = stored.access_scope;
  const readOnly = !stored.can_manage;
  // Kept empty until the user edits, so a refetch shows another admin's
  // change. An add holds its draft in the form.
  const [ownDraft, setOwnDraft] =
    useState<IntegrationAccessDraft>(EMPTY_ACCESS_DRAFT);
  const draft = create?.draft ?? ownDraft;
  const setDraft = create?.onChange ?? setOwnDraft;
  const policy = draft.policy ?? stored.state;
  const groupRows = groupRowsOf(stored, draft);
  const users = stored.user_grants.filter(
    (user) => !draft.removedUserIds.has(user.user_id)
  );
  const editGroup = (groupId: number, row: GroupSettingRow | null) =>
    setDraft({
      ...draft,
      groupEdits: new Map(draft.groupEdits).set(groupId, row),
    });
  // Only the users and the groups the user can give the integration to.
  const { data: allUsers } = useShareableUsers({
    includeApiKeys: false,
    enabled: !readOnly,
    manageableFor: Permission.MANAGE_ACTIONS,
  });
  const { data: allGroups } = useShareableGroups(
    !readOnly,
    Permission.MANAGE_ACTIONS
  );
  const inScope = (groupId: number) =>
    !readOnly &&
    (scope.group_ids === null || scope.group_ids.includes(groupId));
  const groups = (allGroups ?? []).filter((group) => inScope(group.id));
  // The server refuses a Save that changes a group or a user out of scope.
  const readOnlyGroupIds = new Set(
    groupRows.map((row) => row.group_id).filter((id) => !inScope(id))
  );
  const grantableUserIds = new Set((allUsers ?? []).map((user) => user.id));
  const listedUsers = [
    ...users.map((user) => ({
      id: user.user_id,
      email: user.email,
      staged: false,
    })),
    ...draft.stagedUsers
      .filter((staged) => !users.some((user) => user.user_id === staged.id))
      .map((staged) => ({ id: staged.id, email: staged.email, staged: true })),
  ];
  const removeStagedUser = (userId: string) =>
    setDraft({
      ...draft,
      stagedUsers: draft.stagedUsers.filter((user) => user.id !== userId),
    });
  const [busy, setBusy] = useState(false);
  const disabled = create?.disabled ?? busy;
  const changes = accessChanges(stored, draft);
  const dirty =
    policy !== stored.state ||
    changes.group_settings.length > 0 ||
    changes.added_user_ids.length > 0 ||
    changes.removed_user_ids.length > 0;
  const unsavedChanges = useUnsavedChangesGuard({ isDirty: !create && dirty });

  async function save() {
    setBusy(true);
    try {
      await setIntegrationAvailability(stored.id, {
        // Null keeps the company setting, so a group or user edit never
        // writes back a value that another admin has since changed.
        state: policy !== stored.state ? policy : null,
        ...changes,
      });
    } catch (saveError) {
      toast.error(fetchErrorDetail(saveError) ?? t("saveFailed"));
      setBusy(false);
      return;
    }
    toast.success(t("saved", { name: stored.name }));
    // The drafts stay until the refetch has the saved access, so the old
    // access never shows in between.
    await refreshIntegration();
    setOwnDraft(EMPTY_ACCESS_DRAFT);
    setBusy(false);
  }

  return (
    <DetailSection
      ref={ref}
      title={t("title")}
      save={
        readOnly || create
          ? undefined
          : {
              dirty,
              busy,
              label: configurationCopy("saveLabel", { card: "access" }),
              onSave: () => void save(),
              onCancel: () => setOwnDraft(EMPTY_ACCESS_DRAFT),
            }
      }
    >
      <IntegrationAccessFields
        name={stored.name}
        policy={policy}
        onPolicyChange={
          !readOnly && scope.can_set_company_access
            ? (next) => setDraft({ ...draft, policy: next })
            : undefined
        }
        createSignIn={create?.signIn}
        widens={(edit) =>
          widensAccess(
            stored,
            "policy" in edit
              ? { ...draft, policy: edit.policy }
              : {
                  ...draft,
                  groupEdits: new Map(draft.groupEdits).set(
                    edit.groupId,
                    edit.row
                  ),
                }
          )
        }
        disabled={disabled}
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
            stored.user_grants.length > 0 || draft.stagedUsers.length > 0,
          items: listedUsers.map((user) => (
            <Tag
              key={user.id}
              icon={SvgUser}
              title={user.email}
              truncate
              disabled={disabled}
              onRemove={
                !readOnly &&
                (user.staged ||
                  scope.group_ids === null ||
                  grantableUserIds.has(user.id))
                  ? () =>
                      user.staged
                        ? removeStagedUser(user.id)
                        : setDraft({
                            ...draft,
                            removedUserIds: new Set(draft.removedUserIds).add(
                              user.id
                            ),
                          })
                  : undefined
              }
            />
          )),
          picker: !readOnly && (
            <AddPeoplePicker
              disabled={disabled}
              existingUserIds={new Set()}
              existingGroupIds={new Set()}
              users={(allUsers ?? []).filter(
                (candidate) =>
                  !users.some((user) => user.user_id === candidate.id)
              )}
              groups={[]}
              placeholder={t("users.add")}
              showStaged={false}
              stagedUsers={draft.stagedUsers}
              stagedGroups={[]}
              onAddUser={(user) =>
                setDraft({
                  ...draft,
                  stagedUsers: [...draft.stagedUsers, user],
                })
              }
              onRemoveUser={removeStagedUser}
              // A new grant gives the integration to more people.
              userBlockedReason={(userId) =>
                widensAccess(stored, {
                  ...draft,
                  stagedUsers: [
                    ...draft.stagedUsers,
                    { id: userId, email: "" },
                  ],
                })
                  ? t("needsSetup")
                  : undefined
              }
              onAddGroup={() => undefined}
              onRemoveGroup={() => undefined}
            />
          ),
        }}
      />
      {!create && (
        <UnsavedChangesModal
          open={unsavedChanges.confirmationOpen}
          onCancel={unsavedChanges.cancelLeave}
          onDiscard={unsavedChanges.discardAndLeave}
        />
      )}
    </DetailSection>
  );
}
