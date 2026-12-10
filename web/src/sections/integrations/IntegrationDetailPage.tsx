"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Badge, Button } from "@opal/components";
import { SvgShare } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { isNotFoundError } from "@/lib/fetcher";
import { useAdminIntegration } from "@/lib/integrations/hooks";
import {
  integrationDetailHref,
  parseIntegrationTab,
  type IntegrationDetailTab,
} from "@/lib/integrations/utils";
import CustomizePanel, {
  type DetailTab,
} from "@/sections/customize/CustomizePanel";
import {
  useIntegrationLabels,
  useIntegrationStateCopy,
} from "@/sections/integrations/integrationLabels";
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
  const stateCopy = useIntegrationStateCopy();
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
        data && (
          <>
            <Badge
              size={6}
              {...stateCopy.adminBadge(
                data.setup_reason !== null ? "needs_setup" : data.state
              )}
              tooltip={
                stateCopy.serviceMessage({
                  reason: data.setup_reason,
                  message: data.message,
                }) ??
                stateCopy.adminReason(data) ??
                undefined
              }
            />
            {data.can_manage && (data.state === "off" || isGlobalHolder) && (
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
