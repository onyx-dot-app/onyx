"use client";

import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  InputSingleSelect,
  type SelectOption,
} from "@opal/components";
import { Content, ContentAction, Section } from "@opal/layouts";
import { SvgMinusCircle, SvgUsers } from "@opal/icons";
import type { MinimalUserGroupSnapshot } from "@/hooks/useShareableGroups";
import type { SkillInstallationPolicy } from "@/lib/skills/types";
import type { GroupAccessRow } from "@/lib/skills/sharing";
import {
  INHERIT,
  isPolicyChoice,
  type PolicyChoice,
} from "@/lib/skills/installationPolicy";
import { usePolicyOptions } from "@/lib/skills/hooks";
import type { RichStr } from "@opal/types";

interface SkillGroupAccessProps {
  rows: GroupAccessRow[];
  /** The Organization setting a group with no setting uses; null while the
   * skill loads. */
  company: SkillInstallationPolicy | null;
  groups: MinimalUserGroupSnapshot[];
  disabled?: boolean;
  onChoice: (groupId: number, choice: PolicyChoice) => void;
  onAdd: (group: MinimalUserGroupSnapshot) => void;
  onRemove: (groupId: number) => void;
  requiredDescription?: string | RichStr;
}

/** The install setting choices of a group: the Organization setting it
 * falls back to, then each setting. */
export function useGroupPolicyOptions(
  company: SkillInstallationPolicy | null,
  requiredDescription?: string | RichStr
): SelectOption[] {
  return usePolicyOptions({
    inherit: { scope: "group", policy: company },
  }).map((option) =>
    option.value === "REQUIRED" && requiredDescription
      ? { ...option, description: requiredDescription }
      : option
  );
}

interface GroupPolicySelectProps {
  name: string;
  value: PolicyChoice;
  options: SelectOption[];
  disabled?: boolean;
  onChange: (choice: PolicyChoice) => void;
}

/** A group's install setting, compact enough for a sharing row. */
export function GroupPolicySelect({
  name,
  value,
  options,
  disabled,
  onChange,
}: GroupPolicySelectProps) {
  const t = useTranslations("skills.modals.share.groupAccess");
  return (
    <InputSingleSelect
      placeholder={t("select", { name })}
      value={value}
      defaultOption={INHERIT}
      options={options}
      disabled={disabled}
      onValueChange={(next) => {
        if (isPolicyChoice(next)) onChange(next);
      }}
    />
  );
}

/** Claude's "Group access": one row for each group and its setting. A group
 * share keeps its row; choose the organization setting to clear it. */
export default function SkillGroupAccess({
  rows,
  company,
  groups,
  disabled = false,
  onChoice,
  onAdd,
  onRemove,
  requiredDescription,
}: SkillGroupAccessProps) {
  const t = useTranslations("skills.modals.share.groupAccess");
  const options = useGroupPolicyOptions(company, requiredDescription);
  // A group with a share cannot be Not available.
  const sharedOptions = options.filter(
    (option) => option.value !== "NOT_AVAILABLE"
  );
  const present = new Set(rows.map((row) => row.group_id));
  const candidates = groups.filter((group) => !present.has(group.id));
  if (rows.length === 0 && candidates.length === 0) return null;

  return (
    <Section gap={3} height="auto" alignItems="stretch">
      <ContentAction
        font="main-content-emphasis"
        title={t("title")}
        description={t("description")}
        padding={0}
        rightChildren={
          candidates.length > 0 && (
            <Section width={15} height="auto">
              <InputSingleSelect
                placeholder={t("add")}
                value=""
                search
                disabled={disabled}
                options={candidates.map((group) => ({
                  value: String(group.id),
                  title: group.name,
                  icon: SvgUsers,
                }))}
                onValueChange={(value) => {
                  const group = candidates.find(
                    (candidate) => String(candidate.id) === value
                  );
                  if (group) onAdd(group);
                }}
              />
            </Section>
          )
        }
      />
      {rows.length > 0 && (
        <Section gap={1} height="auto" alignItems="stretch">
          {rows.map((row) => (
            <GroupPolicyRow
              key={row.group_id}
              name={row.group_name}
              description={
                row.permission === null ? t("settingOnly") : t("shared")
              }
              value={row.choice}
              options={row.permission === null ? options : sharedOptions}
              disabled={disabled}
              onChange={(choice) => onChoice(row.group_id, choice)}
              onRemove={
                row.permission === null
                  ? () => onRemove(row.group_id)
                  : undefined
              }
            />
          ))}
        </Section>
      )}
    </Section>
  );
}

interface GroupPolicyRowProps {
  name: string;
  description?: string;
  value: PolicyChoice;
  options: SelectOption[];
  disabled?: boolean;
  onChange: (choice: PolicyChoice) => void;
  /** Shows a remove button. Only a row that holds just a setting has one. */
  onRemove?: () => void;
}

/** One group and its setting, with a remove button for a setting-only row. */
function GroupPolicyRow({
  name,
  description,
  value,
  options,
  disabled = false,
  onChange,
  onRemove,
}: GroupPolicyRowProps) {
  const t = useTranslations("skills.modals.share.groupAccess");
  return (
    <Card color="background-tint-01" rounding={3} padding={1}>
      <Section
        role="group"
        aria-label={name}
        flexDirection="row"
        justifyContent="between"
        wrap
        gap={2}
        height="auto"
      >
        <Section height="auto" alignItems="start" grow={1} basis={10}>
          <Content
            icon={SvgUsers}
            font="main-ui-body"
            title={name}
            description={description}
          />
        </Section>
        <Section
          flexDirection="row"
          width="auto"
          height="auto"
          gap={1}
          grow={1}
          basis={14}
        >
          <Section width="full" height="auto" alignItems="stretch">
            <GroupPolicySelect
              name={name}
              value={value}
              options={options}
              disabled={disabled}
              onChange={onChange}
            />
          </Section>
          {onRemove && (
            <Button
              icon={SvgMinusCircle}
              prominence="tertiary"
              tooltip={t("remove", { name })}
              aria-label={t("remove", { name })}
              disabled={disabled}
              onClick={onRemove}
            />
          )}
        </Section>
      </Section>
    </Card>
  );
}
