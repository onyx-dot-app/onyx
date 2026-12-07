"use client";

import { useState } from "react";
import { useSWRConfig } from "swr";
import { useTranslations } from "next-intl";
import { Button, SelectButton, Spacer } from "@opal/components";
import { Content, Section, SettingsLayouts, toast } from "@opal/layouts";
import { SvgPanelRight, SvgRefreshCw } from "@opal/icons";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  refreshClusterStatus,
  useClusterStatus,
} from "@/lib/service-status/hooks";
import ClusterSummaryCard from "@/views/admin/ServiceStatusPage/ClusterSummaryCard";
import DataNodesList from "@/views/admin/ServiceStatusPage/DataNodesList";
import IndexesList from "@/views/admin/ServiceStatusPage/IndexesList";
import IssuesPanel, {
  hasVisibleIssues,
} from "@/views/admin/ServiceStatusPage/IssuesPanel";
import SearchActivityCard from "@/views/admin/ServiceStatusPage/SearchActivityCard";
import PanelPageBody from "@/views/admin/connectors/shared/PanelPageBody";

const route = ADMIN_ROUTES.SERVICE_STATUS;

const PANEL_BESIDE = "@min-[51rem]:w-100 @min-[51rem]:shrink-0";

export default function ServiceStatusPage() {
  const t = useTranslations("admin.serviceStatus");
  const adminRouteTitle = useAdminRouteTitle();
  const { data, error, mutate } = useClusterStatus();
  const { mutate: mutateSwr } = useSWRConfig();
  const [refreshing, setRefreshing] = useState(false);
  const [panelOpen, setPanelOpen] = useState<boolean | null>(null);
  const showPanel = panelOpen ?? (data ? hasVisibleIssues(data.issues) : false);

  async function refresh() {
    setRefreshing(true);
    try {
      await Promise.all([
        mutate(refreshClusterStatus(), { revalidate: false }),
        mutateSwr(SWR_KEYS.serviceStatusSearches),
      ]);
    } catch {
      toast.error(t("page.refreshFailed"));
    } finally {
      setRefreshing(false);
    }
  }

  return (
    <SettingsLayouts.Root
      width="xl"
      narrowGutters
      loading={!data && !error}
      error={error && !data ? t("page.loadFailed") : false}
    >
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("page.description")}
        divider
        actions={[
          <Button
            key="refresh"
            prominence="secondary"
            icon={SvgRefreshCw}
            disabled={refreshing}
            onClick={refresh}
          >
            {t("page.refresh")}
          </Button>,
        ]}
      />
      {!data ? (
        <SettingsLayouts.Body />
      ) : (
        <PanelPageBody
          panel={
            showPanel && (
              <Section
                alignItems="stretch"
                width="full"
                height="fit"
                className={PANEL_BESIDE}
              >
                <IssuesPanel />
              </Section>
            )
          }
        >
          <Section gap={2} alignItems="stretch" height="fit">
            <Section
              flexDirection="row"
              justifyContent="between"
              alignItems="center"
              width="full"
            >
              <Content
                font="main-content-emphasis"
                title={t("cluster.title")}
              />
              <SelectButton
                icon={SvgPanelRight}
                size="md"
                state={showPanel ? "selected" : "empty"}
                tooltip={t("issues.title")}
                aria-label={t("issues.title")}
                onClick={() => setPanelOpen(!showPanel)}
              />
            </Section>
            <ClusterSummaryCard />
            <SearchActivityCard />
            <Spacer rem={0.5} />
            <DataNodesList />
            <Spacer rem={0.5} />
            <IndexesList />
          </Section>
        </PanelPageBody>
      )}
    </SettingsLayouts.Root>
  );
}
