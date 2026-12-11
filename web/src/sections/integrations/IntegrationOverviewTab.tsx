"use client";

import { useFormatter, useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { MessageCard, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { updateIntegration } from "@/lib/integrations/svc";
import type { AdminIntegrationDetail } from "@/lib/integrations/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import { useIntegrationLabels } from "@/sections/integrations/integrationLabels";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import LinkedServerUrls from "@/sections/integrations/LinkedServerUrls";

interface IntegrationOverviewTabProps {
  integration: AdminIntegrationDetail;
  onChanged: () => Promise<AdminIntegrationDetail | undefined>;
}

/** The description beside the facts of the integration and the plugins
 * that use it. The header's Share holds its install setting and group
 * settings. */
export default function IntegrationOverviewTab({
  integration,
  onChanged,
}: IntegrationOverviewTabProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const labels = useIntegrationLabels();
  const installation = useTranslations("admin.integrations.installation");
  const groupCopy = useTranslations("skills.groups");
  const policyCopy = useInstallationPolicyCopy();
  const format = useFormatter();
  const { mutate } = useSWRConfig();

  async function saveDescription(next: string | null) {
    try {
      await updateIntegration(integration.id, { description: next });
      await Promise.all([
        mutate(SWR_KEYS.adminIntegrations),
        mutate(SWR_KEYS.integrations),
        onChanged(),
      ]);
      toast.success(t("descriptionSaved"));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("saveFailed"));
      throw error;
    }
  }

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {integration.config.shape === "custom" && (
        <MessageCard
          variant="warning"
          title={t("urlPatternApp.title")}
          description={t("urlPatternApp.description")}
          bottomChildren={
            <div className="px-2">
              {integration.config.upstream_url_patterns.map((pattern) => (
                <Text key={pattern} as="p" font="secondary-mono">
                  {pattern}
                </Text>
              ))}
            </div>
          }
        />
      )}
      {!integration.can_manage && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("readOnly")}
        </Text>
      )}
      <DetailOverview
        description={{
          text: integration.description,
          edit: integration.can_manage
            ? {
                placeholder: t("descriptionPlaceholder"),
                onSave: saveDescription,
              }
            : undefined,
        }}
        facts={[
          { label: t("signIn"), value: labels.signIn(integration) },
          ...(integration.created_by_email &&
          integration.created_by_email !== integration.access.owner_email
            ? [{ label: t("createdBy"), value: integration.created_by_email }]
            : []),
          ...(integration.access.owner_email
            ? [{ label: t("owner"), value: integration.access.owner_email }]
            : []),
          {
            label: installation("title"),
            value: policyCopy.label(integration.installation_policy),
          },
          ...(integration.group_settings.length > 0
            ? [
                {
                  label: groupCopy("title"),
                  value: format.list(
                    integration.group_settings.map((setting) =>
                      groupCopy("entry", {
                        name: setting.group_name,
                        policy: policyCopy.label(setting.installation_policy),
                      })
                    )
                  ),
                },
              ]
            : []),
          ...(integration.needs_setup
            ? [
                {
                  label: t("needsSetup"),
                  value: integration.setup_reason ?? t("needsSetupDefault"),
                },
              ]
            : []),
        ]}
      />
      <UsedByPlugins integrationId={integration.id} panel="admin" />
      <LinkedServerUrls integration={integration} />
    </Section>
  );
}
