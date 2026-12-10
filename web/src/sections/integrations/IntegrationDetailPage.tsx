"use client";

import { useTranslations } from "next-intl";
import { Badge } from "@opal/components";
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
            {/* The Overview's access shows the state once the setup is done. */}
            {data.setup_reason !== null && (
              <Badge
                size={6}
                {...stateCopy.adminBadge("needs_setup")}
                tooltip={
                  stateCopy.serviceMessage({
                    reason: data.setup_reason,
                    message: data.message,
                  }) ??
                  stateCopy.adminReason(data) ??
                  undefined
                }
              />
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
    />
  );
}
