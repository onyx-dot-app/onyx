"use client";

import { useFormatter, useTranslations } from "next-intl";
import { MessageCard, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { useSaveIntegrationDescription } from "@/lib/integrations/hooks";
import type { AdminIntegrationDetail } from "@/lib/integrations/types";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import {
  useIntegrationLabels,
  useIntegrationStateCopy,
} from "@/sections/integrations/integrationLabels";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import LinkedServerUrls from "@/sections/integrations/LinkedServerUrls";
import IntegrationAccessSection from "@/sections/integrations/IntegrationAccessSection";

interface IntegrationOverviewTabProps {
  integration: AdminIntegrationDetail;
}

/** The description beside the facts of the integration, who gets it, and
 * the plugins that use it. A user who manages it changes who gets it here. */
export default function IntegrationOverviewTab({
  integration,
}: IntegrationOverviewTabProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const labels = useIntegrationLabels();
  const access = useTranslations("admin.integrations.access");
  const stateCopy = useIntegrationStateCopy();
  const groupCopy = useTranslations("skills.groups");
  const format = useFormatter();
  const saveDescription = useSaveIntegrationDescription(integration.id);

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
          ...(integration.created_by_email
            ? [{ label: t("createdBy"), value: integration.created_by_email }]
            : []),
          ...(integration.can_manage
            ? []
            : [
                {
                  label: access("title"),
                  value: stateCopy.adminLabel(integration.state),
                },
              ]),
          ...(!integration.can_manage && integration.group_settings.length > 0
            ? [
                {
                  label: groupCopy("title"),
                  value: format.list(
                    integration.group_settings.map((setting) =>
                      groupCopy("entry", {
                        name: setting.group_name,
                        policy: stateCopy.adminLabel(setting.state),
                      })
                    )
                  ),
                },
              ]
            : []),
          ...(!integration.can_manage && integration.user_grants.length > 0
            ? [
                {
                  label: access("users.title"),
                  value: format.list(
                    integration.user_grants.map((user) => user.email)
                  ),
                },
              ]
            : []),
          ...(integration.setup_reason !== null
            ? [
                {
                  label: t("needsSetup"),
                  value: stateCopy.adminReason(integration) ?? "",
                },
              ]
            : []),
        ]}
      />
      {integration.can_manage && (
        <IntegrationAccessSection integration={integration} />
      )}
      <UsedByPlugins integrationId={integration.id} panel="admin" />
      <LinkedServerUrls integration={integration} />
    </Section>
  );
}
