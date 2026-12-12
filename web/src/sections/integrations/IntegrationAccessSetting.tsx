"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, Dropdown, InputChoice } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import { InputVertical, toast } from "@opal/layouts";
import { setIntegrationAvailability } from "@/lib/integrations/svc";
import type {
  AdminIntegration,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useRefreshIntegration } from "@/lib/integrations/hooks";
import { Permission } from "@/lib/types";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import { fetchErrorDetail } from "@/lib/fetcher";

/** The access choices of an integration: Off, Available and Required. */
export const AVAILABILITIES = [
  "off",
  "available",
  "required",
] as const satisfies readonly IntegrationAvailability[];

/** The access choices with their labels, the same words as the admin
 * states. One that is Off stays in use by its owner, its shares and the
 * groups with their own setting, so for everyone it reads as Private. */
export function useIntegrationPolicyOptions(
  scope: "everyone" | "group" = "everyone"
) {
  const t = useTranslations("admin.integrations.access");
  const stateCopy = useIntegrationStateCopy();
  return [
    {
      value: "off",
      title:
        scope === "everyone"
          ? stateCopy.everyoneLabel("off")
          : stateCopy.adminLabel("off"),
      description: t("off"),
    },
    {
      value: "available",
      title: stateCopy.adminLabel("available"),
      description: t("available"),
    },
    {
      value: "required",
      title: stateCopy.adminLabel("required"),
      description: t("required"),
    },
  ] satisfies {
    value: IntegrationAvailability;
    title: string;
    description: string;
  }[];
}

interface IntegrationAccessSettingProps {
  integration: Pick<AdminIntegration, "id" | "name" | "state">;
}

/** The access of an integration for everyone, as a text button with a menu
 * for a table row. Only an organization-wide action manager changes it. */
export default function IntegrationAccessSetting({
  integration,
}: IntegrationAccessSettingProps) {
  const t = useTranslations("admin.integrations.access");
  const refreshIntegration = useRefreshIntegration(integration.id);
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const options = useIntegrationPolicyOptions();
  const stateCopy = useIntegrationStateCopy();
  const [saving, setSaving] = useState(false);

  async function save(next: IntegrationAvailability) {
    setSaving(true);
    try {
      await setIntegrationAvailability(integration.id, {
        state: next,
        group_settings: [],
        added_user_ids: [],
        removed_user_ids: [],
      });
      toast.success(t("saved", { name: integration.name }));
    } catch (saveError) {
      toast.error(fetchErrorDetail(saveError) ?? t("saveFailed"));
    }
    try {
      await refreshIntegration();
    } finally {
      setSaving(false);
    }
  }

  const value = integration.state;
  const disabled = !isGlobalHolder || saving;
  const label = t("select", { name: integration.name });

  return (
    <Dropdown align="start" width={80} disabled={disabled}>
      <Dropdown.Trigger asChild>
        <Button
          size="md"
          prominence="tertiary"
          rightIcon={disabled ? undefined : SvgChevronDown}
          disabled={disabled}
          aria-label={label}
        >
          {stateCopy.everyoneLabel(integration.state)}
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={label}
        items={options.map((option) => ({
          kind: "option" as const,
          value: option.value,
          title: option.title,
          description: option.description,
        }))}
        value={value}
        onSelect={(option) => {
          const next = AVAILABILITIES.find((state) => state === option.value);
          if (next && next !== value) void save(next);
        }}
      />
    </Dropdown>
  );
}

interface AudienceCardProps {
  value: "off" | "available";
  onChange: (value: "off" | "available") => void;
  disabled: boolean;
}

/** Who can use a new integration: only its owner, or every member. The
 * same words as the access on the integration page. */
export function AudienceCard({ value, onChange, disabled }: AudienceCardProps) {
  const t = useTranslations("admin.integrations.access");
  const stateCopy = useIntegrationStateCopy();
  return (
    <Card padding={4}>
      <InputVertical title={t("title")} description={t(`audience.${value}`)}>
        <InputChoice
          label={t("title")}
          value={value}
          disabled={disabled}
          options={[
            { value: "off", label: stateCopy.adminLabel("off") },
            { value: "available", label: stateCopy.adminLabel("available") },
          ]}
          onValueChange={onChange}
        />
      </InputVertical>
    </Card>
  );
}
