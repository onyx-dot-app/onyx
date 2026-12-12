"use client";

import { useEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { Badge, Button } from "@opal/components";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { isNotFoundError } from "@/lib/fetcher";
import { useAdminIntegration } from "@/lib/integrations/hooks";
import {
  CONNECTION_TEST_PARAM,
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
import useConnectionTest from "@/sections/integrations/useConnectionTest";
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
  const tab = parseIntegrationTab(searchParams.get("tab"));
  const connectionTest = useConnectionTest(integrationId);

  async function runTest() {
    await connectionTest.run();
    // A test of an MCP server loads its tools again.
    await mutate();
  }

  // Add opens the page with the test param: the page runs the test once and
  // drops the param, so a reload does not call the service again.
  const testRequested = searchParams.get(CONNECTION_TEST_PARAM) !== null;
  // React runs mount effects twice in development; the ref keeps one test.
  const testStarted = useRef(false);
  useEffect(() => {
    if (!testRequested || testStarted.current) return;
    testStarted.current = true;
    navigation.go(integrationDetailHref(integrationId, tab), {
      replace: true,
      scroll: false,
    });
    void runTest();
  }, [testRequested]);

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
      tab={tab}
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
            {data.can_manage && (
              <Button
                prominence="secondary"
                disabled={connectionTest.running !== null}
                onClick={() => void runTest()}
              >
                {t("testRun")}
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
    />
  );
}
