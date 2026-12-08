"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, type SelectOption } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import { toast } from "@opal/layouts";
import { setIntegrationAvailability } from "@/lib/integrations/svc";
import type {
  AdminIntegration,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import { useRefreshIntegrationLists } from "@/lib/integrations/hooks";
import {
  integrationAvailability,
  isIntegrationAvailability,
} from "@/lib/integrations/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { usePolicyOptions } from "@/lib/skills/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import { useSWRConfig } from "swr";

type AvailabilitySubject = Pick<
  AdminIntegration,
  "enabled" | "installation_policy" | "needs_setup"
>;

/** The availability choices of an integration: Off, then the install
 * settings. Only an organization-wide action manager changes the install
 * setting, and not before the setup is finished; Off and the saved setting
 * stay open to each manager. */
export function useIntegrationAvailabilityOptions(
  integration: AvailabilitySubject | undefined
): SelectOption[] {
  const t = useTranslations("admin.integrations");
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const lockReason = integration?.needs_setup
    ? t("installation.needsSetup")
    : isGlobalHolder
      ? null
      : t("installation.globalOnly");
  return [
    {
      value: "OFF",
      title: t("status.off"),
      description: t("installation.off"),
    },
    ...usePolicyOptions().map((option) => ({
      ...option,
      description:
        option.value === "NOT_AVAILABLE"
          ? t("installation.notAvailable")
          : option.value === "REQUIRED"
            ? t("installation.required")
            : option.description,
      ...(lockReason !== null &&
        option.value !== integration?.installation_policy && {
          disabled: true,
          tooltip: lockReason,
        }),
    })),
  ];
}

interface IntegrationAvailabilitySettingProps {
  integration: Pick<
    AdminIntegration,
    | "id"
    | "name"
    | "enabled"
    | "installation_policy"
    | "needs_setup"
    | "can_manage"
  >;
}

/** The availability of an integration as a text button with a menu, for a
 * table row or a page header. */
export default function IntegrationAvailabilitySetting({
  integration,
}: IntegrationAvailabilitySettingProps) {
  const t = useTranslations("admin.integrations.installation");
  const { mutate } = useSWRConfig();
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const options = useIntegrationAvailabilityOptions(integration);
  const [saving, setSaving] = useState(false);
  const value = integrationAvailability(integration);

  async function save(next: IntegrationAvailability) {
    setSaving(true);
    try {
      await setIntegrationAvailability(integration, next);
      toast.success(
        t("saved", {
          name: integration.name,
          policy:
            options.find((option) => option.value === next)?.title ?? next,
        })
      );
    } catch (saveError) {
      toast.error(
        saveError instanceof Error ? saveError.message : t("saveFailed")
      );
    }
    try {
      await Promise.all([
        refreshIntegrationLists(),
        mutate(SWR_KEYS.adminIntegration(integration.id)),
      ]);
    } finally {
      setSaving(false);
    }
  }

  const disabled = !integration.can_manage || saving;
  const label = t("select", { name: integration.name });
  const current =
    options.find((option) => option.value === value)?.title ?? value;

  return (
    <Dropdown align="start" width={80} disabled={disabled}>
      <Dropdown.Trigger asChild>
        <Button
          size="md"
          prominence="tertiary"
          rightIcon={disabled ? undefined : SvgChevronDown}
          disabled={disabled}
          // The name keeps the visible value, so voice control can use it.
          aria-label={t("current", { name: integration.name, policy: current })}
        >
          {current}
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={label}
        items={options.map((option) => ({
          ...option,
          kind: "option" as const,
        }))}
        value={value}
        onSelect={(option) => {
          if (isIntegrationAvailability(option.value) && option.value !== value)
            void save(option.value);
        }}
      />
    </Dropdown>
  );
}
