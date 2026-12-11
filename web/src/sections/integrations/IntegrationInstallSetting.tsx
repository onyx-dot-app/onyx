"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Dropdown } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import { toast } from "@opal/layouts";
import { setIntegrationInstallationPolicy } from "@/lib/integrations/svc";
import type { AdminIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  useInstallationPolicyCopy,
  usePolicyOptions,
} from "@/lib/skills/hooks";
import { INSTALLATION_POLICIES } from "@/lib/skills/installationPolicy";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";

interface IntegrationInstallSettingProps {
  integration: Pick<AdminIntegration, "id" | "name" | "installation_policy">;
}

/** The install setting choices of an integration. One that is Not
 * available stays in use by its owner, its shares and the groups with their
 * own setting. */
export function useIntegrationPolicyOptions() {
  const t = useTranslations("admin.integrations.installation");
  return usePolicyOptions().map((option) =>
    option.value === "NOT_AVAILABLE"
      ? { ...option, description: t("notAvailable") }
      : option.value === "REQUIRED"
        ? { ...option, description: t("required") }
        : option
  );
}

/** The company install setting of an integration, as a text button with a
 * menu for a table row. Only an organization-wide action manager changes it. */
export default function IntegrationInstallSetting({
  integration,
}: IntegrationInstallSettingProps) {
  const t = useTranslations("admin.integrations.installation");
  const { mutate } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const policyCopy = useInstallationPolicyCopy();
  const policyOptions = useIntegrationPolicyOptions();
  const [saving, setSaving] = useState(false);

  async function save(next: AdminIntegration["installation_policy"]) {
    setSaving(true);
    try {
      await setIntegrationInstallationPolicy(integration.id, next);
      toast.success(
        t("saved", { name: integration.name, policy: policyCopy.label(next) })
      );
    } catch (saveError) {
      toast.error(
        saveError instanceof Error ? saveError.message : t("saveFailed")
      );
    }
    try {
      await Promise.all([
        mutate(SWR_KEYS.adminIntegrations),
        mutate(SWR_KEYS.adminIntegration(integration.id)),
        mutate(SWR_KEYS.integrations),
      ]);
    } finally {
      setSaving(false);
    }
  }

  // One that needs setup keeps its setting on show. The server accepts only
  // a lower one until the setup is finished, and says so.
  const value = integration.installation_policy;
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
          {policyCopy.label(value)}
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={label}
        items={policyOptions.map((option) => ({
          kind: "option" as const,
          value: option.value,
          title: option.title,
          description: option.description,
        }))}
        value={value}
        onSelect={(option) => {
          const next = INSTALLATION_POLICIES.find(
            (policy) => policy === option.value
          );
          if (next && next !== integration.installation_policy) void save(next);
        }}
      />
    </Dropdown>
  );
}
