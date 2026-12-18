"use client";

import { useEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { isNotFoundError } from "@/lib/fetcher";
import {
  useAdminIntegration,
  useConnectionTest,
  useIntegrationDelete,
  useMyAccountConnection,
  useOpenConfiguration,
  useRenameIntegration,
} from "@/lib/integrations/hooks";
import {
  CONFIGURATION_SECTION_PARAM,
  CONNECTION_TEST_PARAM,
  integrationDetailHref,
  parseConfigurationSection,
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
import IntegrationConfigurationTab from "@/sections/integrations/IntegrationConfigurationTab";
import IntegrationActionsTab from "@/sections/integrations/IntegrationActionsTab";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";
import { integrationToggle } from "@/sections/customize/integrationToggle";
import { useListCrumb } from "@/sections/customize/useListCrumb";

interface IntegrationDetailPageProps {
  integrationId: number;
}

export default function IntegrationDetailPage({
  integrationId,
}: IntegrationDetailPageProps) {
  const listCrumb = useListCrumb("integrations");
  const t = useTranslations("admin.integrations.detail");
  const headerCopy = useTranslations("customize.detail.header");
  const detailCopy = useTranslations("customize.detail");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const labels = useIntegrationLabels();
  const stateCopy = useIntegrationStateCopy();
  const { data, error, isLoading } = useAdminIntegration(integrationId);
  const tab = parseIntegrationTab(searchParams.get("tab"));
  const myAccount = useMyAccountConnection(integrationId);
  const { account } = myAccount;
  const myAccountCopy = useTranslations("admin.integrations.detail.myAccount");
  const rename = useRenameIntegration(integrationId, false);
  const deletion = useIntegrationDelete({
    integration: { id: integrationId, name: data?.name ?? "" },
    onDeleted: () =>
      navigation.go(ADMIN_ROUTES.INTEGRATIONS.path, { replace: true }),
  });
  const { target, openConfiguration } = useOpenConfiguration(
    tab === "configuration",
    () => selectTab("configuration")
  );
  // A link can open one Configuration section, such as Access for Move to
  // organization: the page shows it and focuses it once the data loads.
  const requestedSection = parseConfigurationSection(
    searchParams.get(CONFIGURATION_SECTION_PARAM)
  );
  const loaded = data !== undefined;
  useEffect(() => {
    if (requestedSection && loaded) openConfiguration(requestedSection);
  }, [requestedSection, loaded]);
  // The organization account is set up in the Sign-in section.
  const connectionTest = useConnectionTest(integrationId, {
    connectAction: myAccount.connectAction,
    integration: data,
    openConfiguration: () => openConfiguration("signIn"),
  });

  // Add opens the page with the test param: the page runs the test once and
  // drops the param, so a reload does not call the service again. The test
  // waits for the integration, whose sign-in picks the words of the result.
  const testRequested = searchParams.get(CONNECTION_TEST_PARAM) !== null;
  // React runs mount effects twice in development; the ref keeps one test.
  const testStarted = useRef(false);
  useEffect(() => {
    if (!testRequested || !loaded || testStarted.current) return;
    testStarted.current = true;
    navigation.go(integrationDetailHref(integrationId, tab), {
      replace: true,
      scroll: false,
    });
    void connectionTest.run();
  }, [testRequested, loaded]);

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
              onOpenConfiguration={openConfiguration}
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
              target={target}
              active={tab === "configuration"}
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
      onTitleSave={data?.can_manage ? rename : undefined}
      description={data ? labels.shape(data) : undefined}
      loading={isLoading}
      // An integration that is gone, or never was, is not available, as on
      // every Customize page.
      notFound={
        isNotFoundError(error) &&
        detailCopy("notFoundMessage", { kind: "integration" })
      }
      error={error && !isNotFoundError(error) ? t("loadFailed") : false}
      tabs={tabs}
      tab={tab}
      onTabChange={selectTab}
      // The Overview's access shows the state once the setup is done.
      badge={
        data && data.setup_reason !== null
          ? {
              size: 6,
              ...stateCopy.adminBadge(stateCopy.adminSetupState(data)),
              tooltip:
                stateCopy.serviceMessage({
                  reason: data.setup_reason,
                  message: data.message,
                }) ??
                stateCopy.adminReason(data) ??
                undefined,
            }
          : undefined
      }
      header={
        data && {
          remove: data.can_delete
            ? {
                label: headerCopy("delete", { kind: "integration" }),
                disabled: deletion.busy,
                onClick: deletion.ask,
              }
            : undefined,
          secondary: data.can_manage
            ? {
                label: t("testConnection"),
                ariaLabel: t("testRunLabel", { name: data.name }),
                disabled: connectionTest.running !== null,
                onClick: () => void connectionTest.run(),
              }
            : undefined,
          primary: integrationToggle(account, myAccount.focusRef, {
            connect: myAccountCopy("connect"),
            disconnect: myAccountCopy("disconnect"),
          }),
        }
      }
    >
      {myAccount.disconnectModal}
      {myAccount.credentials && (
        <IntegrationCredentialsModal {...myAccount.credentials} />
      )}
      {deletion.modal}
    </CustomizePanel>
  );
}
