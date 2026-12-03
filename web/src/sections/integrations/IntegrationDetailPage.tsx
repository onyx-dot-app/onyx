"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Badge, Button } from "@opal/components";
import { SvgPlug, SvgShare } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { isNotFoundError } from "@/lib/fetcher";
import { useAdminIntegration } from "@/lib/integrations/hooks";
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
              onChanged={() => mutate()}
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
      actions={data && status ? actions(data, status) : undefined}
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

  function actions(
    integration: NonNullable<typeof data>,
    badge: NonNullable<typeof status>
  ) {
    return [
      ...(badge.color !== "success"
        ? [<Badge key="status" size={6} {...badge} />]
        : []),
      // Shares need a private integration; the settings need an
      // organization-wide manager.
      ...(integration.can_manage &&
      (integration.installation_policy === "NOT_AVAILABLE" || isGlobalHolder)
        ? [
            <Button
              key="share"
              prominence="secondary"
              icon={SvgShare}
              onClick={() => setSharing(true)}
            >
              {menuCopy("share")}
            </Button>,
          ]
        : []),
      <IntegrationAdminMenu
        placement="header"
        key="menu"
        integration={integration}
        onDeleted={() =>
          navigation.go(ADMIN_ROUTES.INTEGRATIONS.path, { replace: true })
        }
      />,
    ];
  }
}
