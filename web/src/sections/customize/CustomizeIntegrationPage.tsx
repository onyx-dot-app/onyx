"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Badge, Button, Fold, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgChevronDown, SvgChevronRight, SvgPlug } from "@opal/icons";
import { richNodes } from "@opal/utils";
import { integrationGroup } from "@/lib/customize/integrations";
import { integrationHref } from "@/lib/customize/paths";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import {
  FactsCard,
  type DetailFact,
} from "@/sections/customize/CustomizeDetailLayout";
import type { MemberIntegration } from "@/lib/integrations/types";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useIntegrationLabels } from "@/sections/integrations/integrationLabels";
import {
  AccessMode,
  canUninstall,
  hasOwnConnection,
  InstallButton,
  IntegrationMenu,
  IntegrationStatus,
  UninstallButton,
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
      description={integration?.description ?? undefined}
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
      actions={integration && <MainAction integration={integration} />}
    >
      {integration && <IntegrationPanelBody integration={integration} />}
    </CustomizePanel>
  );
}

interface MainActionProps {
  integration: MemberIntegration;
}

function MainAction({ integration }: MainActionProps) {
  const group = integrationGroup(integration);
  const returnPath = integrationHref(integration.id);
  return (
    <>
      {group === "available" && (
        <InstallButton integration={integration} returnPath={returnPath} />
      )}
      {/* An expired sign-in keeps Uninstall beside Install. */}
      {(group === "on" || hasOwnConnection(integration)) &&
        canUninstall(integration) && (
          <UninstallButton integration={integration} />
        )}
      <IntegrationMenu integration={integration} />
    </>
  );
}

interface IntegrationPanelBodyProps {
  integration: MemberIntegration;
}

function IntegrationPanelBody({ integration }: IntegrationPanelBodyProps) {
  const t = useTranslations("customize.integrationPage");
  const labels = useIntegrationLabels();
  const facts: DetailFact[] = [
    { label: t("overview.type"), value: labels.shape(integration) },
    {
      label: t("overview.signIn"),
      value: richNodes(<AccessMode integration={integration} />),
    },
    {
      label: t("overview.owner"),
      value: integration.access.owner_email ?? t("overview.organization"),
    },
  ];

  return (
    <>
      {integration.access.state !== "no_access" && (
        <AlwaysAllowList integrationId={integration.id} />
      )}
      <UsedByPlugins integrationId={integration.id} panel="customize" />
      <AdvancedSection facts={facts} />
    </>
  );
}

interface IntegrationPanelStatusProps {
  integration: MemberIntegration;
}

function IntegrationPanelStatus({ integration }: IntegrationPanelStatusProps) {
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

interface AdvancedSectionProps {
  facts: DetailFact[];
}

function AdvancedSection({ facts }: AdvancedSectionProps) {
  const t = useTranslations("customize.integrationPage");
  const [open, setOpen] = useState(false);
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Section alignItems="start" height="auto">
        <Button
          size="sm"
          prominence="tertiary"
          icon={open ? SvgChevronDown : SvgChevronRight}
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {t("advanced")}
        </Button>
      </Section>
      <Fold open={open}>
        <FactsCard facts={facts} />
      </Fold>
    </Section>
  );
}
