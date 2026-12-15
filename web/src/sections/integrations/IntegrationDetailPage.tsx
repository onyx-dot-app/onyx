"use client";

import { useEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { Badge, Button } from "@opal/components";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { isNotFoundError } from "@/lib/fetcher";
import {
  useAdminIntegration,
  useConnectionTest,
  useMyAccountConnection,
} from "@/lib/integrations/hooks";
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
import MyAccountButton from "@/sections/integrations/MyAccountButton";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";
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
  const { data, error, isLoading } = useAdminIntegration(integrationId);
  const tab = parseIntegrationTab(searchParams.get("tab"));
  const myAccount = useMyAccountConnection(integrationId);
  const connectionTest = useConnectionTest(integrationId, {
    connectAction: myAccount.connectAction,
    integration: data,
    openConfiguration,
  });
  // The organization account card is below the fold of the tab.
  const organizationCard = useRef<HTMLDivElement>(null);
  const showOrganizationCard = useRef(false);

  // Add opens the page with the test param: the page runs the test once and
  // drops the param, so a reload does not call the service again. The test
  // waits for the integration, whose sign-in picks the words of the result.
  const testRequested = searchParams.get(CONNECTION_TEST_PARAM) !== null;
  // React runs mount effects twice in development; the ref keeps one test.
  const testStarted = useRef(false);
  const loaded = data !== undefined;
  useEffect(() => {
    if (!testRequested || !loaded || testStarted.current) return;
    testStarted.current = true;
    navigation.go(integrationDetailHref(integrationId, tab), {
      replace: true,
      scroll: false,
    });
    void connectionTest.run();
  }, [testRequested, loaded]);

  useEffect(() => {
    if (tab === "configuration" && showOrganizationCard.current)
      focusOrganizationCard();
  }, [tab]);

  function focusOrganizationCard() {
    showOrganizationCard.current = false;
    const card = organizationCard.current;
    card?.scrollIntoView({ block: "start", behavior: "smooth" });
    card?.focus({ preventScroll: true });
  }

  function openConfiguration() {
    if (tab === "configuration") {
      focusOrganizationCard();
      return;
    }
    showOrganizationCard.current = true;
    selectTab("configuration");
  }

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
          content: (
            <IntegrationOverviewTab
              integration={data}
              onEditAccess={() => selectTab("configuration")}
            />
          ),
        },
        {
          value: "configuration",
          label: t("tabs.configuration"),
          keepMounted: true,
          content: (
            <IntegrationConfigurationTab
              key={data.id}
              integration={data}
              organizationCardRef={organizationCard}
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
              onOpenConfiguration={openConfiguration}
              myAccount={myAccount.connection}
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
                {...stateCopy.adminBadge(stateCopy.adminSetupState(data))}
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
            <MyAccountButton
              account={myAccount.account}
              focusRef={myAccount.focusRef}
            />
            {myAccount.credentials && (
              <IntegrationCredentialsModal {...myAccount.credentials} />
            )}
            {data.can_manage && (
              <Button
                prominence="secondary"
                disabled={connectionTest.running !== null}
                aria-label={t("testRunLabel", { name: data.name })}
                onClick={() => void connectionTest.run()}
              >
                {t("testConnection")}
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
