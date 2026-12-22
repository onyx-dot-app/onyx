"use client";

import type { MinimalUserSnapshot } from "@onyx-ai/shared/api";
import { useTranslations } from "next-intl";
import { Divider, RowAction } from "@opal/components";
import { SvgLock, SvgOrganization, SvgUser, SvgUsers } from "@opal/icons";
import { Section } from "@opal/layouts";
import type { MinimalUserGroupSnapshot } from "@/hooks/useShareableGroups";
import type {
  IntegrationAvailability,
  PluginInstallationPolicy,
} from "@/lib/integrations/types";
import type { GroupSettingRow } from "@/lib/skills/sharing";
import {
  AVAILABILITIES,
  useIntegrationPolicyOptions,
} from "@/sections/integrations/IntegrationAccessSetting";
import {
  SharePermissionMenu,
  type SharePermissionMenuOption,
} from "@/lib/permissions/components";
import {
  ShareAccessTable,
  ShareScopeRow,
  type ShareAccessTableRow,
} from "@/sections/modals/ShareAccessTable";
import { SharePeoplePicker } from "@/sections/modals/SharePeoplePicker";
import {
  type ShareScope,
  useShareScopeOptions,
} from "@/sections/modals/shareAccessConstants";
import {
  setupPendingAfterAdd,
  type SignInDraft,
} from "@/sections/integrations/signIn";

// The group rows reuse the skill group settings, which hold install
// settings. An integration has no Default level.
export const POLICY_OF = {
  off: "NOT_AVAILABLE",
  available: "AVAILABLE",
  required: "REQUIRED",
} as const satisfies Record<IntegrationAvailability, PluginInstallationPolicy>;

/** One edit of the access: the organization setting, or one group's row
 * (null removes the group's setting). */
export type AccessEdit =
  | { policy: IntegrationAvailability }
  | { groupId: number; row: GroupSettingRow | null };

/** The organization setting that Add sends with the sign-in: Required waits
 * until the setup is done. */
export function availabilityAfterAdd(
  policy: IntegrationAvailability,
  signIn: SignInDraft
): IntegrationAvailability {
  return policy === "required" && setupPendingAfterAdd(signIn)
    ? "available"
    : policy;
}

/** One user with a grant. */
export interface IntegrationAccessUser {
  id: string;
  email: string;
  /** The user can lose the grant here. */
  removable: boolean;
}

interface IntegrationAccessFieldsProps {
  name: string;
  policy: IntegrationAvailability;
  /** Changes the organization setting; without it the menu is read-only. */
  onPolicyChange?: (policy: IntegrationAvailability) => void;
  /** On create, the sign-in that Add saves with the access. Required is
   * off while that sign-in leaves the setup pending. */
  createSignIn?: SignInDraft;
  /** The draft with the edit gives more access than the saved access while
   * the setup is not done. The server refuses it, so the choice is off. */
  widens?: (edit: AccessEdit) => boolean;
  disabled: boolean;
  groups: {
    rows: GroupSettingRow[];
    /** The groups the user can add. Left out, the list is read-only. */
    candidates?: MinimalUserGroupSnapshot[];
    readOnlyGroupIds: ReadonlySet<number>;
    /** A null row removes the group's setting. */
    onEdit: (groupId: number, row: GroupSettingRow | null) => void;
  };
  users: {
    /** The stored and staged user grants. */
    rows: IntegrationAccessUser[];
    /** The users the user can add. Left out, the list is read-only. */
    candidates?: MinimalUserSnapshot[];
    onAdd: (user: MinimalUserSnapshot) => void;
    onRemove: (userId: string) => void;
    /** Why a user cannot get a grant now. */
    blockedReason?: (userId: string) => string | undefined;
  };
}

/** Who gets an integration, in the share dialogs' layout: the people
 * picker, the organization setting as the general access, and a row for
 * each group setting and each user grant. */
export default function IntegrationAccessFields({
  name,
  policy,
  onPolicyChange,
  createSignIn,
  widens,
  disabled,
  groups,
  users,
}: IntegrationAccessFieldsProps) {
  const t = useTranslations("admin.integrations.access");
  const tShare = useTranslations("chat.modals.share");
  const requiredBlocked =
    createSignIn !== undefined && setupPendingAfterAdd(createSignIn);
  const settingOptions = useIntegrationPolicyOptions();
  const policyOptionsOf = (
    editOf: (value: IntegrationAvailability) => AccessEdit
  ): SharePermissionMenuOption<IntegrationAvailability>[] =>
    settingOptions.map((option) => ({
      value: option.value,
      label: option.title,
      description: option.description,
      disabledReason:
        requiredBlocked && option.value === "required"
          ? t("requiredAfterSetup")
          : widens?.(editOf(option.value))
            ? t("needsSetup")
            : undefined,
    }));
  const shownPolicy = createSignIn
    ? availabilityAfterAdd(policy, createSignIn)
    : policy;
  const canEdit = !disabled;
  const scopeOptions = useShareScopeOptions();
  const organizationReason = policyOptionsOf((next) => ({
    policy: next,
  })).find((option) => option.value === "available")?.disabledReason;
  const scopeReasons: Record<ShareScope, string | undefined> = {
    PRIVATE: undefined,
    PUBLIC: organizationReason,
  };

  const rows: ShareAccessTableRow[] = [
    ...groups.rows.map((row): ShareAccessTableRow => {
      const choice =
        requiredBlocked && row.choice === POLICY_OF.required
          ? POLICY_OF.available
          : row.choice;
      const value =
        AVAILABILITIES.find((option) => POLICY_OF[option] === choice) ??
        "available";
      const editable =
        canEdit &&
        !!groups.candidates &&
        !groups.readOnlyGroupIds.has(row.group_id);
      return {
        id: `group:${row.group_id}`,
        name: row.group_name,
        icon: SvgUsers,
        trailing: (
          <SharePermissionMenu
            ariaLabel={t("groups.select", { name: row.group_name })}
            disabled={!editable}
            onChange={(next) =>
              groups.onEdit(row.group_id, { ...row, choice: POLICY_OF[next] })
            }
            onRemove={
              // Without its own setting, the group gets the organization
              // setting.
              widens?.({ groupId: row.group_id, row: null })
                ? undefined
                : () => groups.onEdit(row.group_id, null)
            }
            options={policyOptionsOf((next) => ({
              groupId: row.group_id,
              row: { ...row, choice: POLICY_OF[next] },
            }))}
            value={value}
            layout="row"
          />
        ),
      };
    }),
    ...users.rows.map(
      (user): ShareAccessTableRow => ({
        id: `user:${user.id}`,
        name: user.email,
        icon: SvgUser,
        trailing: (
          // A grant always gives Available; it can only be removed.
          <SharePermissionMenu
            ariaLabel={t("users.select", { name: user.email })}
            disabled={!canEdit || !user.removable}
            onRemove={() => users.onRemove(user.id)}
            options={policyOptionsOf(() => ({ policy })).filter(
              (option) => option.value === "available"
            )}
            value="available"
            layout="row"
          />
        ),
      })
    ),
  ];

  const canAdd = !!groups.candidates || !!users.candidates;

  return (
    <Section gap={2} alignItems="stretch" height="auto">
      {canAdd && (
        <SharePeoplePicker
          disabled={disabled}
          placeholder={t("add")}
          users={users.candidates ?? []}
          groups={groups.candidates ?? []}
          sharedUserIds={users.rows.map((user) => user.id)}
          sharedGroupIds={groups.rows.map((row) => row.group_id)}
          lockedUserIds={users.rows
            .filter((user) => !user.removable)
            .map((user) => user.id)}
          lockedGroupIds={groups.rows
            .map((row) => row.group_id)
            .filter(
              (groupId) =>
                groups.readOnlyGroupIds.has(groupId) ||
                !!widens?.({ groupId, row: null })
            )}
          userBlockedReason={users.blockedReason}
          onAddUser={users.onAdd}
          onRemoveUser={users.onRemove}
          // A new group gets Available, so Save works at once. While the
          // setup is not done, it gets no more than the organization setting.
          onAddGroup={(group) => {
            const row = {
              group_id: group.id,
              group_name: group.name,
              choice: POLICY_OF.available,
            };
            groups.onEdit(
              group.id,
              widens?.({ groupId: group.id, row })
                ? { ...row, choice: POLICY_OF.off }
                : row
            );
          }}
          onRemoveGroup={(groupId) => groups.onEdit(groupId, null)}
        />
      )}
      <ShareScopeRow
        icon={shownPolicy === "off" ? SvgLock : SvgOrganization}
        scopeMenu={
          // Off keeps the integration to the groups and users added here,
          // as a share does.
          <SharePermissionMenu
            ariaLabel={name ? t("select", { name }) : t("title")}
            disabled={disabled || !onPolicyChange}
            onChange={(scope) => {
              // Picking the scope it already has keeps Required.
              if ((scope === "PRIVATE") === (shownPolicy === "off")) return;
              onPolicyChange?.(scope === "PRIVATE" ? "off" : "available");
            }}
            options={scopeOptions.map((option) => ({
              ...option,
              disabledReason: scopeReasons[option.value],
            }))}
            showTriggerIcon={false}
            width="fit"
            value={shownPolicy === "off" ? "PRIVATE" : "PUBLIC"}
            layout="row"
          />
        }
        description={t(shownPolicy)}
        accessMenu={
          shownPolicy !== "off" ? (
            <SharePermissionMenu
              ariaLabel={t("availability", { name })}
              disabled={disabled || !onPolicyChange}
              onChange={(next) => onPolicyChange?.(next)}
              options={policyOptionsOf((next) => ({ policy: next })).filter(
                (option) => option.value !== "off"
              )}
              value={shownPolicy}
              layout="row"
            />
          ) : undefined
        }
      />
      {rows.length > 0 && (
        <>
          <Divider paddingParallel={0} paddingPerpendicular={0} />
          <ShareAccessTable label={t("title")} rows={rows} />
        </>
      )}
    </Section>
  );
}
