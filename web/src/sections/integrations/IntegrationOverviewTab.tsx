"use client";

import { useTranslations } from "next-intl";
import { Button, MessageCard, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { AdminIntegrationDetail } from "@/lib/integrations/types";
import type { IntegrationConfigurationSection } from "@/lib/integrations/utils";
import {
  useIntegrationLabels,
  useIntegrationStateCopy,
} from "@/sections/integrations/integrationLabels";
import IntegrationDetailsSections from "@/sections/integrations/IntegrationDetailsSections";
import IntegrationSection, {
  IntegrationColumns,
  IntegrationSectionRow,
} from "@/sections/integrations/IntegrationSection";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import LinkedServerUrls from "@/sections/integrations/LinkedServerUrls";

interface IntegrationOverviewTabProps {
  integration: AdminIntegrationDetail;
  onOpenConfiguration: (section: IntegrationConfigurationSection) => void;
}

/** What the integration is: what its setup still needs, its URL,
 * description and endpoints, which a manager edits in place, beside its
 * facts, with links to the Configuration sections that change them. */
export default function IntegrationOverviewTab({
  integration,
  onOpenConfiguration,
}: IntegrationOverviewTabProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const access = useTranslations("admin.integrations.access");
  const organizationCopy = useTranslations(
    "admin.integrations.detail.configuration.organization"
  );
  const labels = useIntegrationLabels();
  const stateCopy = useIntegrationStateCopy();
  const organizationState =
    integration.auth_mode === "shared" && integration.auth_method !== null
      ? (integration.organization_status?.state ?? "not_set_up")
      : null;
  // Each pencil opens the Configuration section that changes the fact.
  const edit = (section: IntegrationConfigurationSection, label: string) =>
    integration.can_manage
      ? { label, onClick: () => onOpenConfiguration(section) }
      : undefined;

  return (
    <Section gap={4} alignItems="stretch" height="auto">
      {!integration.can_manage && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("readOnly")}
        </Text>
      )}
      {integration.setup_reason !== null && (
        <MessageCard
          variant="warning"
          title={stateCopy.adminLabel(stateCopy.adminSetupState(integration))}
          description={stateCopy.adminReason(integration) ?? undefined}
          rightChildren={
            integration.can_manage && (
              <Button
                prominence="secondary"
                onClick={() =>
                  onOpenConfiguration(
                    integration.setup_reason === "tools_not_loaded" &&
                      integration.config.shape === "mcp_server" &&
                      !integration.config.catalog_key
                      ? "advanced"
                      : "signIn"
                  )
                }
              >
                {t("openConfiguration")}
              </Button>
            )
          }
        />
      )}
      <IntegrationColumns
        main={
          <IntegrationDetailsSections integration={integration} own={false} />
        }
        facts={
          <IntegrationSection title={t("facts")}>
            <IntegrationSectionRow label={t("type")}>
              <Text font="main-ui-body">{labels.shape(integration)}</Text>
            </IntegrationSectionRow>
            <IntegrationSectionRow
              label={t("signIn")}
              edit={edit("signIn", t("editSignIn"))}
            >
              <Text font="main-ui-body">{labels.signIn(integration)}</Text>
            </IntegrationSectionRow>
            {organizationState !== null && (
              // The words of the organization account row in Sign-in.
              <IntegrationSectionRow label={organizationCopy("title")}>
                <Text font="main-ui-body">
                  {stateCopy.organizationLabel(organizationState)}
                </Text>
              </IntegrationSectionRow>
            )}
            <IntegrationSectionRow
              label={access("title")}
              edit={edit("access", access("edit"))}
            >
              <Text font="main-ui-body">
                {access("summary", {
                  state: stateCopy.adminLabel(integration.state),
                  groups: integration.group_settings.length,
                  users: integration.user_grants.length,
                })}
              </Text>
            </IntegrationSectionRow>
            {integration.created_by_email && (
              <IntegrationSectionRow label={t("createdBy")}>
                {/* An email breaks at any letter in a narrow column. */}
                <Text font="main-ui-body" maxLines={1} overflowTooltip>
                  {integration.created_by_email}
                </Text>
              </IntegrationSectionRow>
            )}
          </IntegrationSection>
        }
      />
      <UsedByPlugins integrationId={integration.id} panel="admin" />
      <LinkedServerUrls integration={integration} />
    </Section>
  );
}
