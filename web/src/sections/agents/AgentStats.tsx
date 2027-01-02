"use client";

import { useState } from "react";
import useSWR from "swr";
import { useLocale, useTranslations } from "next-intl";
import { Card, DateRange, InputDateRangePicker, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { AssistantStatsResponse } from "@onyx-ai/shared/api";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  AnalyticsChart,
  chartSeries,
  resolveChartState,
} from "@/sections/usage/AnalyticsChart";

interface SummaryMetricProps {
  label: string;
  value: number;
}

function SummaryMetric({ label, value }: SummaryMetricProps) {
  const locale = useLocale();
  return (
    <Section
      flexDirection="column"
      justifyContent="start"
      alignItems="stretch"
      gap={0.125}
      width="full"
      height="fit"
    >
      <Text as="p" font="secondary-body" color="text-03">
        {label}
      </Text>
      <Text as="p" font="heading-section">
        {value.toLocaleString(locale)}
      </Text>
    </Section>
  );
}

type ChosenRange = NonNullable<DateRange>;

function lastThirtyDays(): ChosenRange {
  const to = new Date();
  const from = new Date(to);
  from.setDate(from.getDate() - 30);
  return { from, to };
}

interface AgentStatsProps {
  agentId: number;
}

/** An agent's messages and unique users per day, in a date range that the
 * user picks. The Activity tab of the agent's page. */
export default function AgentStats({ agentId }: AgentStatsProps) {
  const t = useTranslations("admin");
  const [dateRange, setDateRange] = useState<ChosenRange>(lastThirtyDays);
  const { data, error, isLoading } = useSWR<AssistantStatsResponse, Error>(
    SWR_KEYS.agentStats(agentId, dateRange.from, dateRange.to),
    errorHandlingFetcher
  );

  const state = resolveChartState({
    isLoading,
    error,
    errorMessage:
      error instanceof FetchError && error.status === 403
        ? t("agentStats.permissionDenied.message")
        : t("agentStats.fetchFailed.message"),
    emptyMessage: t("agentStats.empty.message"),
    series: [
      chartSeries(
        t("analytics.agentChart.series.messages.label"),
        data?.daily_stats,
        (entry) => entry.total_messages
      ),
      chartSeries(
        t("analytics.agentChart.series.uniqueUsers.label"),
        data?.daily_stats,
        (entry) => entry.total_unique_users
      ),
    ],
  });

  return (
    <Section
      flexDirection="column"
      justifyContent="start"
      alignItems="stretch"
      gap={1}
      width="full"
      height="fit"
    >
      <Section flexDirection="row" justifyContent="end" height="auto">
        <InputDateRangePicker
          value={dateRange}
          // A cleared range keeps the last one, so the chart always has days.
          onValueChange={(next) => next && setDateRange(next)}
        />
      </Section>
      <Card border="solid" rounding={4} padding={4}>
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="stretch"
          gap={0.5}
          width="full"
          height="fit"
        >
          <SummaryMetric
            label={t("agentStats.totalMessages.label")}
            value={data?.total_messages ?? 0}
          />
          <SummaryMetric
            label={t("agentStats.totalUniqueUsers.label")}
            value={data?.total_unique_users ?? 0}
          />
        </Section>
      </Card>

      <AnalyticsChart
        title={t("agentStats.chart.title")}
        description={t("agentStats.chart.description")}
        timeRange={dateRange}
        state={state}
      />
    </Section>
  );
}
