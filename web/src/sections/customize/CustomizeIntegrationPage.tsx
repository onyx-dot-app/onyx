"use client";

import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgPlug } from "@opal/icons";
import { richNodes } from "@opal/utils";
import { integrationGroup } from "@/lib/customize/integrations";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import { DetailOverview } from "@/sections/customize/CustomizeDetailLayout";
import type { MemberIntegration } from "@/lib/integrations/types";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useIntegrationLabels } from "@/sections/integrations/integrationLabels";
import {
  AccessMode,
  IntegrationActions,
  IntegrationStatus,
  useIntegrationStateReason,
} from "@/sections/customize/IntegrationAccessControls";
import AlwaysAllowList from "@/sections/plugins/AlwaysAllowList";
import { useListCrumb } from "@/sections/customize/useListCrumb";

interface CustomizeIntegrationPageProps {
  integrationId: number;
}

export default function CustomizeIntegrationPage({
  integrationId,
}: CustomizeIntegrationPageProps) {
  const t = useTranslations("customize.integrationPage");
  const listCrumb = useListCrumb("integrations");
  const { data, error, isLoading } = useMemberIntegrations();
  const integration = data?.find((item) => item.id === integrationId);

  return (
    <CustomizePanel
      trail={[listCrumb]}
      icon={integration ? integrationLogo(integration) : SvgPlug}
      title={integration?.name ?? t("title")}
      badge={
        integration?.access.installation_policy === "REQUIRED"
          ? { title: t("access.required"), color: "info" }
          : undefined
      }
      url={integration?.server_url ?? undefined}
      loading={isLoading}
      error={error || (data && !integration) ? t("loadFailed") : false}
      status={
        integration && <IntegrationPanelStatus integration={integration} />
      }
      actions={integration && <IntegrationActions integration={integration} />}
    >
      {integration && <IntegrationPanelBody integration={integration} />}
    </CustomizePanel>
  );
}

interface IntegrationPanelProps {
  integration: MemberIntegration;
}

/** The description beside the facts, as on a skill or plugin page, then
 * the tools that run without asking and the plugins that use it. */
function IntegrationPanelBody({ integration }: IntegrationPanelProps) {
  const t = useTranslations("customize.integrationPage");
  const overviewCopy = useTranslations("customize.skillPage.overview");
  const labels = useIntegrationLabels();

  return (
    <>
      <DetailOverview
        description={{
          label: overviewCopy("description"),
          text: integration.description || overviewCopy("noDescription"),
        }}
        facts={[
          { label: t("overview.type"), value: labels.shape(integration) },
          {
            label: t("overview.signIn"),
            value: richNodes(<AccessMode integration={integration} />),
          },
          {
            label: t("overview.owner"),
            value: integration.access.owner_email ?? t("overview.organization"),
          },
        ]}
      />
      {integration.access.state !== "no_access" && (
        <AlwaysAllowList integrationId={integration.id} />
      )}
      <UsedByPlugins integrationId={integration.id} panel="customize" />
    </>
  );
}

function IntegrationPanelStatus({ integration }: IntegrationPanelProps) {
  const stateReason = useIntegrationStateReason();
  const reason =
    stateReason(integration) ??
    (integration.status.state === "needs_reconnect"
      ? integration.status.reason
      : null);
  const showState =
    integrationGroup(integration) !== "available" ||
    integration.status.state === "not_set_up";
  if (!showState && !reason) return null;
  return (
    <Section gap={0.5} alignItems="start" height="auto">
      {showState && (
        <Text as="p" font="main-ui-body" color="text-03">
          {richNodes(<IntegrationStatus integration={integration} />)}
        </Text>
      )}
      {reason && (
        <Text as="p" font="secondary-body" color="text-03">
          {reason}
        </Text>
      )}
    </Section>
  );
}
