"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Badge, Button } from "@opal/components";
import { SvgPlug, SvgShare } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { integrationHref } from "@/lib/customize/paths";
import type { AdminIntegrationDetail } from "@/lib/integrations/types";
import { isNotFoundError } from "@/lib/fetcher";
import {
  useAdminIntegration,
  useMemberIntegrations,
  useRefreshMcpCapabilities,
} from "@/lib/integrations/hooks";
import {
  integrationDetailHref,
  parseIntegrationTab,
  type IntegrationDetailTab,
} from "@/lib/integrations/utils";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import { useIntegrationLabels } from "@/sections/integrations/integrationLabels";
import IntegrationOverviewTab from "@/sections/integrations/IntegrationOverviewTab";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import IntegrationConfigurationTab from "@/sections/integrations/IntegrationConfigurationTab";
import IntegrationActionsTab from "@/sections/integrations/IntegrationActionsTab";
import McpCapabilities from "@/sections/integrations/McpCapabilities";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import ShareIntegrationModal from "@/sections/plugins/ShareIntegrationModal";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";

interface IntegrationDetailPageProps {
  integrationId: number;
}

export default function IntegrationDetailPage({
  integrationId,
}: IntegrationDetailPageProps) {
  const listCrumb = useListCrumb("integrations");
  const t = useTranslations("admin.integrations.detail");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const labels = useIntegrationLabels();
  const { data, error, isLoading, mutate } = useAdminIntegration(integrationId);
  const menuCopy = useTranslations("integrations.menu");
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const [sharing, setSharing] = useState(false);
  const isMcp = data?.config.shape === "mcp_server";
  const refreshCapabilities = useRefreshMcpCapabilities();

  function selectTab(next: IntegrationDetailTab) {
    navigation.go(integrationDetailHref(integrationId, next), {
      replace: true,
      scroll: false,
    });
  }

  const status = data ? labels.status(data) : null;

  const tabs: DetailTab<IntegrationDetailTab>[] | null = data
    ? [
        {
          value: "overview",
          label: t("tabs.overview"),
          keepMounted: true,
          content: <IntegrationOverviewTab integration={data} />,
        },
        {
          value: "configuration",
          label: t("tabs.configuration"),
          keepMounted: true,
          content: (
            <IntegrationConfigurationTab
              key={`${data.id}:${data.auth_mode}:${data.auth_method ?? ""}`}
              integration={data}
              onChanged={() => {
                // A new key or account can keep the same saved state.
                void refreshCapabilities(integrationId);
                return mutate();
              }}
            />
          ),
        },
        {
          value: "actions",
          label: t("tabs.actions"),
          keepMounted: true,
          content: (
            <IntegrationActionsTab
              integration={data}
              onOpenConfiguration={() => selectTab("configuration")}
            />
          ),
        },
        ...(isMcp
          ? [
              {
                value: "capabilities" as const,
                label: t("tabs.capabilities"),
                content: (
                  <CapabilitiesTab
                    integration={data}
                    onOpenConfiguration={() => selectTab("configuration")}
                  />
                ),
              },
            ]
          : []),
      ]
    : null;

  return (
    <CustomizePanel
      trail={[listCrumb]}
      icon={
        data
          ? integrationLogo({
              ...data,
              server_url:
                data.config.shape === "mcp_server"
                  ? data.config.server_url
                  : null,
            })
          : SvgPlug
      }
      title={data?.name ?? t("title")}
      description={data ? labels.shape(data) : undefined}
      loading={isLoading}
      error={
        error
          ? isNotFoundError(error)
            ? t("notFound")
            : t("loadFailed")
          : false
      }
      tabs={tabs}
      tab={parseIntegrationTab(searchParams.get("tab"))}
      onTabChange={selectTab}
      actions={
        data &&
        status && (
          <>
            {status.color !== "success" && <Badge size={6} {...status} />}
            {/* Shares need a private integration; the settings need an
                organization-wide manager. */}
            {data.can_manage &&
              (data.installation_policy === "NOT_AVAILABLE" ||
                isGlobalHolder) && (
                <Button
                  prominence="secondary"
                  icon={SvgShare}
                  onClick={() => setSharing(true)}
                >
                  {menuCopy("share")}
                </Button>
              )}
            <IntegrationAdminMenu
              placement="header"
              integration={data}
              onDeleted={() =>
                navigation.go(ADMIN_ROUTES.INTEGRATIONS.path, { replace: true })
              }
            />
          </>
        )
      }
    >
      {sharing && data && (
        <ShareIntegrationModal
          integration={data}
          organization={data}
          onClose={() => setSharing(false)}
          onSaved={() => setSharing(false)}
        />
      )}
    </CustomizePanel>
  );
}

// The member states in which the integration page offers the user a sign-in.
const CAN_CONNECT_STATES: ReadonlySet<string> = new Set([
  "turn_on",
  "sign_in",
  "on",
]);

interface CapabilitiesTabProps {
  integration: AdminIntegrationDetail;
  onOpenConfiguration: () => void;
}

/** The Capabilities tab, with the way to connect that fits the viewer. */
function CapabilitiesTab({
  integration,
  onOpenConfiguration,
}: CapabilitiesTabProps) {
  const t = useTranslations("admin.integrations.detail");
  const tCapabilities = useTranslations("integrations.capabilities");
  const navigation = useNavigation();
  const individual = integration.auth_mode === "individual";
  // On a server where each user signs in, the viewer connects their own
  // account on the member page, which only some viewers can use.
  const { data: memberIntegrations, error: memberError } =
    useMemberIntegrations(individual);
  const member = memberIntegrations?.find((item) => item.id === integration.id);
  const memberState = member?.access.state;
  // When the member list fails, the member page says what the viewer can do.
  const canConnect =
    memberError !== undefined ||
    (memberState !== undefined && CAN_CONNECT_STATES.has(memberState));

  let connectAction: React.ReactNode = (
    <Button prominence="secondary" onClick={onOpenConfiguration}>
      {t("capabilitiesConnect")}
    </Button>
  );
  let connectDescription: string | undefined;
  if (individual) {
    connectAction = canConnect ? (
      <Button
        prominence="secondary"
        {...navigation.linkTo(integrationHref(integration.id))}
      >
        {t("actions.connectFirst.openIntegration")}
      </Button>
    ) : undefined;
    // Until the member list loads, the viewer's access is not known.
    connectDescription =
      canConnect || memberIntegrations === undefined
        ? undefined
        : memberState === "turned_off"
          ? tCapabilities("states.connect.turnedOff", {
              server: integration.name,
            })
          : tCapabilities("states.connect.noAccess", {
              server: integration.name,
            });
  }

  return (
    <McpCapabilities
      integrationId={integration.id}
      serverName={integration.name}
      scope="admin"
      version={[
        integration.config.shape === "mcp_server"
          ? integration.config.server_url
          : "",
        integration.auth_mode,
        integration.auth_method ?? "",
        integration.organization_status?.state ?? "",
      ].join("|")}
      connectAction={connectAction}
      connectDescription={connectDescription}
    />
  );
}
