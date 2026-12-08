"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import { toast } from "@opal/layouts";
import { setIntegrationAvailability } from "@/lib/integrations/svc";
import type {
  AdminIntegration,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import {
  useIntegrationAvailabilityOptions,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import {
  integrationAvailability,
  isIntegrationAvailability,
} from "@/lib/integrations/utils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useSWRConfig } from "swr";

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
