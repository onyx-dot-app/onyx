"use client";

import { useTranslations } from "next-intl";
import { LinkButton, Text } from "@opal/components";
import { richNodes } from "@opal/utils";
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

interface IntegrationOverviewTabProps {
  integration: AdminIntegrationDetail;
  /** Opens the Configuration tab, which holds the access. */
  onEditAccess: () => void;
}

/** The description beside the facts of the integration, a summary of who
 * gets it, and the plugins that use it. */
export default function IntegrationOverviewTab({
  integration,
  onEditAccess,
}: IntegrationOverviewTabProps) {
  const t = useTranslations("admin.integrations.detail.overview");
  const labels = useIntegrationLabels();
  const access = useTranslations("admin.integrations.access");
  const stateCopy = useIntegrationStateCopy();
  const saveDescription = useSaveIntegrationDescription(integration.id);

  return (
    <Section gap={4} alignItems="stretch" height="auto">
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
            ? [
                // An email breaks at any letter in a narrow column.
                {
                  label: t("createdBy"),
                  value: integration.created_by_email,
                  oneLine: true,
                },
              ]
            : []),
          {
            label: access("title"),
            value: richNodes(
              <Section
                flexDirection="row"
                justifyContent="start"
                alignItems="center"
                gap={1}
                height="auto"
              >
                <Text font="main-ui-body" color="text-04">
                  {access("summary", {
                    state: stateCopy.adminLabel(integration.state),
                    groups: integration.group_settings.length,
                    users: integration.user_grants.length,
                  })}
                </Text>
                {integration.can_manage && (
                  <LinkButton external={false} onClick={onEditAccess}>
                    {access("edit")}
                  </LinkButton>
                )}
              </Section>
            ),
          },
          ...(integration.setup_reason !== null
            ? [
                {
                  label: stateCopy.adminLabel(
                    stateCopy.adminSetupState(integration)
                  ),
                  value: stateCopy.adminReason(integration) ?? "",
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
