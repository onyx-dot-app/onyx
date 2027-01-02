"use client";

import { useCallback, useState } from "react";
import { useSWRConfig } from "swr";
import { useTranslations } from "next-intl";
import { Button, MessageCard, SelectButton, Spacer } from "@opal/components";
import { Content, Section, SettingsLayouts, toast } from "@opal/layouts";
import { SvgPanelRight, SvgRefreshCw } from "@opal/icons";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  refreshClusterStatus,
  refreshWorkerStatus,
  useClusterStatus,
} from "@/lib/service-status/hooks";
import ClusterSummaryCard from "@/views/admin/ServiceStatusPage/ClusterSummaryCard";
import DataNodesList from "@/views/admin/ServiceStatusPage/DataNodesList";
import IndexesList from "@/views/admin/ServiceStatusPage/IndexesList";
import IssuesPanel, {
  hasVisibleIssues,
} from "@/views/admin/ServiceStatusPage/IssuesPanel";
import SandboxSection from "@/views/admin/ServiceStatusPage/SandboxSection";
import SearchActivityCard from "@/views/admin/ServiceStatusPage/SearchActivityCard";
import WorkersSection, {
  workersDisabled,
} from "@/views/admin/ServiceStatusPage/WorkersSection";
import PanelPageBody from "@/views/admin/connectors/shared/PanelPageBody";

const route = ADMIN_ROUTES.SERVICE_STATUS;

const PANEL_BESIDE = "@min-[51rem]:w-100 @min-[51rem]:shrink-0";

export default function ServiceStatusPage() {
  const t = useTranslations("admin.serviceStatus");
  const adminRouteTitle = useAdminRouteTitle();
  const { data, error, mutate } = useClusterStatus();
  const { mutate: mutateSwr } = useSWRConfig();
  const [refreshing, setRefreshing] = useState(false);
  // A failed Refresh does not set the workers hook's error, so the section
  // gets it from here until a later read succeeds.
  const [workersRefreshFailed, setWorkersRefreshFailed] = useState(false);
  const clearWorkersRefreshFailed = useCallback(
    () => setWorkersRefreshFailed(false),
    []
  );
  // Unset until the admin toggles it: the panel then shows when an issue
  // shows, not counting dismissed warnings.
  const [panelOpen, setPanelOpen] = useState<boolean | null>(null);
  const showPanel = panelOpen ?? (data ? hasVisibleIssues(data.issues) : false);

  async function refresh() {
    setRefreshing(true);
    try {
      // The charts card, the workers and the sandbox fetch their own data;
      // refresh them with the cluster.
      // The flag is set when the workers' read settles, so a later poll can
      // clear it while the other reads still run.
      const workers = mutateSwr(
        SWR_KEYS.serviceStatusWorkers,
        refreshWorkerStatus(),
        { revalidate: false }
      ).then(
        () => setWorkersRefreshFailed(false),
        (reason: unknown) => {
          if (workersDisabled(reason)) return;
          setWorkersRefreshFailed(true);
          throw reason;
        }
      );
      const results = await Promise.allSettled([
        mutate(refreshClusterStatus(), { revalidate: false }),
        mutateSwr(SWR_KEYS.serviceStatusSearches),
        mutateSwr(SWR_KEYS.sandboxStatus),
        workers,
      ]);
      if (results.some((result) => result.status === "rejected")) {
        toast.error(t("page.refreshFailed"));
      }
    } finally {
      setRefreshing(false);
    }
  }

  return (
    <SettingsLayouts.Root width="xl" narrowGutters loading={!data && !error}>
      <SettingsLayouts.Header
        width={showPanel ? undefined : "sm"}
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
        // Shows the loader. When the first cluster read fails, the workers
        // and the sandbox still show: they do not need the search cluster.
        <SettingsLayouts.Body>
          {error && (
            <Section gap={2} alignItems="stretch" height="fit">
              <MessageCard variant="error" title={t("page.loadFailed")} />
              <Spacer rem={0.5} />
              <WorkersSection
                refreshFailed={workersRefreshFailed}
                onRead={clearWorkersRefreshFailed}
              />
              <Spacer rem={0.5} />
              <SandboxSection />
            </Section>
          )}
        </SettingsLayouts.Body>
      ) : (
        <PanelPageBody
          panel={
            showPanel && (
              // Beside the column, the panel's 400px width from PanelPageBody's
              // stack point; stacked, the full width. It is a short card, so
              // it does not stretch or scroll like the Activities panel.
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
                variant="select-heavy"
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
            <Spacer rem={0.5} />
            <WorkersSection
              refreshFailed={workersRefreshFailed}
              onRead={clearWorkersRefreshFailed}
            />
            <Spacer rem={0.5} />
            <SandboxSection />
          </Section>
        </PanelPageBody>
      )}
    </SettingsLayouts.Root>
  );
}
