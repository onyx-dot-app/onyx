import React from "react";
import { useLocale } from "next-intl";
import { Card, EmptyMessageCard, MessageCard, Text } from "@opal/components";
import { SvgX } from "@opal/icons";
import { Section } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import type { RichStr } from "@opal/types";
import AreaChart from "@/refresh-components/AreaChart";
import { formatCalendarDay } from "@/lib/dateUtils";
import { getDatesList } from "@/lib/usage/utils";
import { DateRange } from "@opal/components";
import { ChartSeries, ChartState } from "@/sections/usage/interfaces";

const CHART_BODY_HEIGHT = 20;

function formatDay(dateStr: string, locale: string): string {
  const [year, month, day] = dateStr.split("-").map(Number);
  if (year === undefined || month === undefined || day === undefined) {
    return dateStr;
  }
  return formatCalendarDay(dateStr, locale);
}

/** Keeps the underlying failure in the console when a chart shows its error card. */
export function useLoggedChartError(label: string, error: unknown): void {
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- logs a failed analytics request to the console
  React.useEffect(() => {
    if (error) console.error(`${label} analytics request failed:`, error);
  }, [label, error]);
}

export function chartSeries<T extends { date: string }>(
  label: string,
  data: T[] | undefined,
  value: (entry: T) => number
): ChartSeries {
  const entries = data ?? [];
  const byDate = new Map(entries.map((entry) => [entry.date, entry]));
  const dates = entries.map((entry) => entry.date).sort();

  return {
    label,
    isEmpty: entries.length === 0,
    firstDate: dates[0],
    valueForDate: (date) => {
      const entry = byDate.get(date);
      return entry === undefined ? 0 : value(entry);
    },
  };
}

interface ResolveChartStateArgs {
  isLoading: boolean;
  error: unknown;
  series: ChartSeries[];
  errorMessage: string;
  emptyMessage: string;
}

export function resolveChartState({
  isLoading,
  error,
  series,
  errorMessage,
  emptyMessage,
}: ResolveChartStateArgs): ChartState {
  if (error) return { status: "error", message: errorMessage };
  if (isLoading) return { status: "loading" };
  if (series.every((entry) => entry.isEmpty)) {
    return { status: "empty", message: emptyMessage };
  }
  return { status: "ready", series };
}

/** Days the chart shows. A ready chart always has `earliest`, so the clock
 *  fallback only guards the type. */
function chartDates(
  timeRange: DateRange,
  earliest: string | undefined
): string[] {
  return getDatesList(
    timeRange?.from ?? new Date(earliest ?? Date.now()),
    timeRange?.to
  );
}

interface ChartBodyProps {
  state: ChartState;
  timeRange: DateRange;
  stacked: boolean;
  allowDecimals: boolean;
  xAxisFormatter: (value: string) => string;
  yAxisFormatter?: (value: number) => string;
}

function ChartBody({
  state,
  timeRange,
  stacked,
  allowDecimals,
  xAxisFormatter,
  yAxisFormatter,
}: ChartBodyProps) {
  if (state.status === "error") {
    return <MessageCard variant="error" icon={SvgX} title={state.message} />;
  }

  if (state.status === "loading") {
    return (
      <Section
        flexDirection="column"
        justifyContent="center"
        alignItems="center"
        height={CHART_BODY_HEIGHT}
        width="full"
      >
        <PageLoader />
      </Section>
    );
  }

  if (state.status === "empty") {
    return <EmptyMessageCard sizePreset="main-ui" title={state.message} />;
  }

  const earliest = state.series
    .map((entry) => entry.firstDate)
    .filter((date): date is string => date !== undefined)
    .sort()[0];
  const dateRange = chartDates(timeRange, earliest);

  return (
    <AreaChart
      data={dateRange.map((date) =>
        state.series.reduce<Record<string, string | number>>(
          (row, entry) => {
            row[entry.label] = entry.valueForDate(date);
            return row;
          },
          { Day: date }
        )
      )}
      categories={state.series.map((entry) => entry.label)}
      index="Day"
      yAxisWidth={60}
      stacked={stacked}
      allowDecimals={allowDecimals}
      xAxisFormatter={xAxisFormatter}
      {...(yAxisFormatter && { yAxisFormatter })}
    />
  );
}

interface AnalyticsChartProps {
  title: string | RichStr;
  description: string | RichStr;
  timeRange: DateRange;
  state: ChartState;
  headerChildren?: React.ReactNode;
  stacked?: boolean;
  allowDecimals?: boolean;
  xAxisFormatter?: (value: string) => string;
  yAxisFormatter?: (value: number) => string;
}

export function AnalyticsChart({
  title,
  description,
  timeRange,
  state,
  headerChildren,
  stacked = false,
  allowDecimals = true,
  xAxisFormatter,
  yAxisFormatter,
}: AnalyticsChartProps) {
  const locale = useLocale();
  const formatXAxis =
    xAxisFormatter ?? ((value: string) => formatDay(value, locale));
  return (
    <Card border="solid" rounding={4} padding={6}>
      <Section
        flexDirection="column"
        justifyContent="start"
        alignItems="stretch"
        gap={0.5}
        width="full"
        height="fit"
      >
        {/* sm:flex-row / sm:items-center / sm:justify-between have no Section equivalent, kept as a raw div */}
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <Section
            flexDirection="column"
            justifyContent="start"
            alignItems="stretch"
            gap={0.125}
            width="full"
            height="fit"
          >
            <Text font="heading-section">{title}</Text>
            <Text font="secondary-body" color="text-03">
              {description}
            </Text>
          </Section>
          {headerChildren}
        </div>
        <ChartBody
          state={state}
          timeRange={timeRange}
          stacked={stacked}
          allowDecimals={allowDecimals}
          xAxisFormatter={formatXAxis}
          {...(yAxisFormatter && { yAxisFormatter })}
        />
      </Section>
    </Card>
  );
}
