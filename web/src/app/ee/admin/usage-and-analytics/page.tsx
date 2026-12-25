"use client";

import type { Route } from "next";
import { useId, useState } from "react";
import { useTranslations } from "next-intl";
import { InputDateRangePicker, MessageCard, Tabs } from "@opal/components";
import { Section, SettingsLayouts } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useSettings } from "@/lib/settings/hooks";
import { useTimeRange, useUsageReportBuilding } from "@/lib/usage/hooks";
import { USAGE_TABS, parseUsageTab, type UsageTab } from "@/lib/usage/tabs";
import PerUserUsagePanel from "@/views/admin/PerUserUsagePanel";
import SystemUsagePanel from "@/views/admin/SystemUsagePanel";
import {
  FeedbackChart,
  SlackChannelChart,
  UsageChart,
} from "@/views/admin/UsageAndAnalyticsPage/AnalyticsCharts";
import { PersonaMessagesChart } from "@/views/admin/UsageAndAnalyticsPage/PersonaMessagesChart";
import UsageReports from "@/views/admin/UsageAndAnalyticsPage/UsageReports";

const route = ADMIN_ROUTES.USAGE;

export default function UsagePage() {
  const t = useTranslations("admin.usage");
  const adminRouteTitle = useAdminRouteTitle();
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const [timeRange, setTimeRange] = useTimeRange();
  const { is_playground } = useSettings();
  const [tab, setTab] = useState<UsageTab>(() =>
    parseUsageTab(searchParams.get("tab"))
  );
  const tabsId = useId();
  // The Reports tab shows its own jobs. On the other tabs, the tab's spinner
  // says that a report builds.
  const reportBuilding = useUsageReportBuilding(tab !== "reports");

  // A shallow replace keeps the tab across a reload without a router navigation, which would refetch the page's data.
  function selectTab(value: string) {
    const next = parseUsageTab(value);
    setTab(next);
    const query = new URLSearchParams(searchParams.toString());
    query.set("tab", next);
    // SAFETY: a query-only href keeps this page's path.
    navigation.go(`?${query.toString()}` as Route, {
      replace: true,
      shallow: true,
    });
  }

  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("page.description")}
        actions={[
          <InputDateRangePicker
            key="primary"
            value={timeRange}
            onValueChange={(value) => {
              if (!value) return;
              setTimeRange((previous) => ({
                ...value,
                selectValue: previous.selectValue,
              }));
            }}
            size="sm"
            // Reports pick their own period.
            disabled={tab === "reports"}
          />,
        ]}
      >
        <Tabs variant="contained" value={tab} onValueChange={selectTab}>
          <Tabs.List>
            {USAGE_TABS.map((id) => (
              <Tabs.Trigger
                key={id}
                value={id}
                icon={
                  id === "reports" && reportBuilding ? IconLoader : undefined
                }
                // The panel lives in the page body, outside this Tabs root.
                id={`${tabsId}-tab-${id}`}
                aria-controls={`${tabsId}-panel-${id}`}
              >
                {t(`tabs.${id}.title`)}
              </Tabs.Trigger>
            ))}
          </Tabs.List>
        </Tabs>
      </SettingsLayouts.Header>
      <SettingsLayouts.Body paddingTop={2}>
        <div
          role="tabpanel"
          id={`${tabsId}-panel-${tab}`}
          aria-labelledby={`${tabsId}-tab-${tab}`}
        >
          <Section gap={8} alignItems="stretch" height="auto">
            {tab === "usage" && (
              <>
                {is_playground && (
                  <MessageCard
                    variant="info"
                    title={t("playgroundNote.title")}
                    description={t("playgroundNote.description")}
                  />
                )}
                <PerUserUsagePanel timeRange={timeRange} />
                <SystemUsagePanel timeRange={timeRange} />
              </>
            )}
            {tab === "analytics" && (
              <>
                <UsageChart timeRange={timeRange} />
                <FeedbackChart timeRange={timeRange} />
                <SlackChannelChart timeRange={timeRange} />
                <PersonaMessagesChart timeRange={timeRange} />
              </>
            )}
            {tab === "reports" && <UsageReports />}
          </Section>
        </div>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
