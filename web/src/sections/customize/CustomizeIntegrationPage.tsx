"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Fold, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgChevronDown, SvgChevronRight, SvgPlug } from "@opal/icons";
import { richNodes } from "@opal/utils";
import { integrationGroup } from "@/lib/customize/integrations";
import {
  useMemberActionPolicies,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import UsedByPlugins from "@/sections/plugins/UsedByPlugins";
import { FactsCard } from "@/sections/customize/CustomizeDetailLayout";
import type { MemberIntegration } from "@/lib/integrations/types";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import CustomizePanel, {
  PanelSection,
} from "@/sections/customize/CustomizePanel";
import McpCapabilities from "@/sections/integrations/McpCapabilities";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import { integrationHref } from "@/lib/customize/paths";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useSWRConfig } from "swr";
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
      actions={integration && <IntegrationActions integration={integration} />}
    >
      {integration && <IntegrationPanelBody integration={integration} />}
    </CustomizePanel>
  );
}

interface IntegrationPanelProps {
  integration: MemberIntegration;
}

function IntegrationPanelBody({ integration }: IntegrationPanelProps) {
  const t = useTranslations("customize.integrationPage");
  const labels = useIntegrationLabels();
  const [advanced, setAdvanced] = useState(false);

  return (
    <>
      {integration.access.state !== "no_access" && (
        <AlwaysAllowList integrationId={integration.id} />
      )}
      {integration.shape === "mcp_server" &&
        MCP_READABLE_STATES.has(integration.access.state) && (
          <McpPanelSection integration={integration} />
        )}
      <UsedByPlugins integrationId={integration.id} panel="customize" />
      <Section gap={2} alignItems="stretch" height="auto">
        <Section alignItems="start" height="auto">
          <Button
            size="sm"
            prominence="tertiary"
            icon={advanced ? SvgChevronDown : SvgChevronRight}
            aria-expanded={advanced}
            onClick={() => setAdvanced(!advanced)}
          >
            {t("advanced")}
          </Button>
        </Section>
        <Fold open={advanced}>
          <FactsCard
            facts={[
              { label: t("overview.type"), value: labels.shape(integration) },
              {
                label: t("overview.signIn"),
                value: richNodes(<AccessMode integration={integration} />),
              },
              {
                label: t("overview.owner"),
                value:
                  integration.access.owner_email ?? t("overview.organization"),
              },
            ]}
          />
        </Fold>
      </Section>
    </>
  );
}

// The states in which the user has a connection that reads the server. In
// sign_in, the header's control signs in first.
const MCP_READABLE_STATES: ReadonlySet<MemberIntegration["access"]["state"]> =
  new Set(["turn_on", "on"]);

function McpPanelSection({ integration }: IntegrationPanelProps) {
  const t = useTranslations("customize.integrationPage");
  const tCapabilities = useTranslations("integrations.capabilities");
  const { mutate } = useSWRConfig();
  // The always-allow list loads the same actions.
  const { data } = useMemberActionPolicies(integration.id);
  // The server can refuse a sign-in that Onyx still holds; only the user
  // replaces a personal one.
  const personal = integration.auth_mode === "individual";
  return (
    <PanelSection title={t("capabilities")}>
      <McpCapabilities
        integrationId={integration.id}
        serverName={integration.name}
        scope="member"
        toolCount={data?.actions.length ?? null}
        connectAction={
          personal ? (
            <IntegrationConnectButton
              integration={integration}
              returnPath={integrationHref(integration.id)}
              reconnect
              onConnected={() =>
                void mutate(SWR_KEYS.integrationMcpCapabilities(integration.id))
              }
            />
          ) : undefined
        }
        connectDescription={
          personal ? undefined : tCapabilities("states.connect.askAdmin")
        }
      />
    </PanelSection>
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
