"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Divider,
  Dropdown,
  InputSingleSelect,
  Tag,
  Text,
} from "@opal/components";
import { SvgUsers } from "@opal/icons";
import { Content, ContentAction, Section } from "@opal/layouts";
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
import { AddPeoplePicker } from "@/sections/modals/AddPeoplePicker";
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

interface IntegrationAccessFieldsProps {
  name: string;
  policy: IntegrationAvailability;
  /** Changes the organization setting; without it the select is hidden. */
  onPolicyChange?: (policy: IntegrationAvailability) => void;
  /** On create, the sign-in that Add saves with the access. Required is
   * off while that sign-in leaves the setup pending. */
  createSignIn?: SignInDraft;
  disabled: boolean;
  groups?: {
    rows: GroupSettingRow[];
    /** The groups the user can add. Left out, the list is read-only. */
    candidates?: MinimalUserGroupSnapshot[];
    readOnlyGroupIds: ReadonlySet<number>;
    /** A null row removes the group's setting. */
    onEdit: (groupId: number, row: GroupSettingRow | null) => void;
  };
  users?: {
    /** The user grants that are stored or staged. */
    hasGrants: boolean;
    /** One Tag for each user grant. */
    items: ReactNode[];
    /** The picker that stages more users; left out when read-only. */
    picker?: ReactNode;
  };
}

/** Who gets an integration: the organization setting, the group settings
 * and the users with a grant. Create shows only the organization setting. */
export default function IntegrationAccessFields({
  name,
  policy,
  onPolicyChange,
  createSignIn,
  disabled,
  groups,
  users,
}: IntegrationAccessFieldsProps) {
  const t = useTranslations("admin.integrations.access");
  const policyOptions = useIntegrationPolicyOptions();
  const requiredBlocked =
    createSignIn !== undefined && setupPendingAfterAdd(createSignIn);
  const shownPolicy = createSignIn
    ? availabilityAfterAdd(policy, createSignIn)
    : policy;
  // A grant gives at least Available, so it changes access only for users
  // whom the organization or a group setting keeps at Not available.
  const showUsers =
    users !== undefined &&
    (shownPolicy === "off" ||
      (groups?.rows.some((row) => row.choice === POLICY_OF.off) ?? false) ||
      users.hasGrants);

  const groupCandidates = (groups?.candidates ?? []).filter(
    (group) => !groups?.rows.some((row) => row.group_id === group.id)
  );
  const showGroups =
    groups !== undefined &&
    (groups.rows.length > 0 || groupCandidates.length > 0);

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {onPolicyChange && (
        <ContentAction
          font="main-ui-action"
          title={t("everyone")}
          description={t("description")}
          padding={0}
          rightChildren={
            <Section width={15} height="auto">
              <InputSingleSelect
                placeholder={name ? t("select", { name }) : t("title")}
                value={shownPolicy}
                disabled={disabled}
                options={policyOptions.map((option) => {
                  const blocked =
                    requiredBlocked && option.value === "required";
                  return {
                    ...option,
                    disabled: blocked,
                    tooltip: blocked ? t("requiredAfterSetup") : undefined,
                  };
                })}
                onValueChange={(picked) => {
                  const next = AVAILABILITIES.find(
                    (option) => option === picked
                  );
                  if (next) onPolicyChange(next);
                }}
              />
            </Section>
          }
        />
      )}
      {showGroups && (
        <>
          <Divider paddingParallel={0} paddingPerpendicular={0} />
          <AccessList
            title={t("groups.title")}
            description={t("groups.description")}
            empty={t("groups.empty")}
            items={groups.rows.map((row) => {
              const setting = policyOptions.find(
                (option) => POLICY_OF[option.value] === row.choice
              );
              const title = t("groups.item", {
                name: row.group_name,
                setting: setting?.title ?? "",
              });
              if (
                disabled ||
                !groups.candidates ||
                groups.readOnlyGroupIds.has(row.group_id)
              ) {
                return (
                  <Tag
                    key={row.group_id}
                    icon={SvgUsers}
                    title={title}
                    truncate
                    disabled={disabled}
                  />
                );
              }
              return (
                <Dropdown key={row.group_id}>
                  <Dropdown.Trigger asChild>
                    <Tag
                      icon={SvgUsers}
                      title={title}
                      onClick={() => undefined}
                      onRemove={() => groups.onEdit(row.group_id, null)}
                    />
                  </Dropdown.Trigger>
                  <Dropdown.Data
                    label={t("groups.select", { name: row.group_name })}
                    value={setting?.value ?? ""}
                    items={policyOptions.map((option) => ({
                      kind: "option" as const,
                      ...option,
                    }))}
                    onSelect={(option) => {
                      const next = AVAILABILITIES.find(
                        (availability) => availability === option.value
                      );
                      if (next)
                        groups.onEdit(row.group_id, {
                          ...row,
                          choice: POLICY_OF[next],
                        });
                    }}
                  />
                </Dropdown>
              );
            })}
            picker={
              groups.candidates && (
                <AddPeoplePicker
                  disabled={disabled}
                  existingUserIds={new Set()}
                  existingGroupIds={new Set()}
                  users={[]}
                  groups={groupCandidates}
                  placeholder={t("groups.add")}
                  showStaged={false}
                  stagedUsers={[]}
                  stagedGroups={[]}
                  onAddUser={() => undefined}
                  onRemoveUser={() => undefined}
                  onRemoveGroup={() => undefined}
                  // A new group gets Available, so Save works at once.
                  onAddGroup={(group) =>
                    groups.onEdit(group.id, {
                      group_id: group.id,
                      group_name: group.name,
                      choice: POLICY_OF.available,
                    })
                  }
                />
              )
            }
          />
        </>
      )}
      {showUsers && (
        <>
          {/* Groups and Users are one block; only the organization access
              stands apart. */}
          {!showGroups && (
            <Divider paddingParallel={0} paddingPerpendicular={0} />
          )}
          <AccessList
            title={t("users.title")}
            description={t("users.description")}
            empty={t("users.empty")}
            items={users.items}
            picker={users.picker}
          />
        </>
      )}
    </Section>
  );
}

interface AccessListProps {
  title: string;
  description: string;
  /** Shows in place of the items while there are none. */
  empty: string;
  items: ReactNode[];
  picker?: ReactNode;
}

/** The Groups or the Users of Access: a label, the items as pills and the
 * picker that adds more. */
function AccessList({
  title,
  description,
  empty,
  items,
  picker,
}: AccessListProps) {
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Content font="main-ui-action" title={title} description={description} />
      {/* One row of pills tall when empty, so a first add or a last remove
          does not move the picker. */}
      <Section
        role="group"
        aria-label={title}
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        gap={1}
        height="auto"
        minHeight={1.5}
        wrap
      >
        {items.length === 0 ? (
          <Text as="p" font="secondary-body" color="text-03">
            {empty}
          </Text>
        ) : (
          items
        )}
      </Section>
      {picker}
    </Section>
  );
}
