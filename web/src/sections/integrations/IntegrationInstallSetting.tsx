"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Dropdown, InputSingleSelect } from "@opal/components";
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
  integration: Pick<
    AdminIntegration,
    "id" | "name" | "installation_policy" | "needs_setup"
  >;
  /** A borderless text button with a menu, for a table row. A page form
   * keeps the boxed select. @default false */
  quiet?: boolean;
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

/** The company install setting of an integration. Only an organization-wide
 * action manager changes it. Not available keeps the integration private:
 * only its owner and its shares use it. */
export default function IntegrationInstallSetting({
  integration,
  quiet = false,
}: IntegrationInstallSettingProps) {
  const t = useTranslations("admin.integrations.installation");
  const { mutate } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const policyCopy = useInstallationPolicyCopy();
  const policyOptions = useIntegrationPolicyOptions();
  const [saving, setSaving] = useState(false);
  const policy = integration.installation_policy;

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

  const value = integration.needs_setup ? "NOT_AVAILABLE" : policy;
  const disabled = !isGlobalHolder || saving || integration.needs_setup;
  const pick = (picked: string) => {
    const next = INSTALLATION_POLICIES.find((option) => option === picked);
    if (next && next !== policy) void save(next);
  };
  const label = t("select", { name: integration.name });

  if (quiet)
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
          onSelect={(option) => pick(option.value)}
        />
      </Dropdown>
    );

  return (
    <InputSingleSelect
      placeholder={label}
      value={value}
      disabled={disabled}
      options={policyOptions}
      onValueChange={pick}
    />
  );
}
