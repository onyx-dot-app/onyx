"use client";

import type { UsageExportRecord, UsageSummaryUser } from "@onyx-ai/shared/api";
import { useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Button,
  MessageCard,
  Modal,
  ProgressBar,
  Text,
  Tooltip,
} from "@opal/components";
import { SvgX } from "@opal/icons";
import { Section } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import type { IconFunctionComponent } from "@opal/types";
import { formatCalendarDay } from "@/lib/dateUtils";
import { getModelIcon } from "@/lib/languageModels/utils";
import { useUserUsageDetail } from "@/lib/usage/userUsage";
import { formatCost, formatTokens } from "@/lib/utils";

const MAX_DAILY_COLUMNS = 62;
const UNLABELED_FLOW = "other";
const NO_RECORDS: UsageExportRecord[] = [];

interface BreakdownSlice {
  label: string;
  cost_cents: number;
  tokens: number;
}

function sliceBy(
  records: UsageExportRecord[],
  key: (record: UsageExportRecord) => string
): BreakdownSlice[] {
  const byLabel = new Map<string, BreakdownSlice>();
  for (const record of records) {
    const label = key(record);
    const slice = byLabel.get(label) ?? {
      label,
      cost_cents: 0,
      tokens: 0,
    };
    slice.cost_cents += record.cost_cents;
    slice.tokens += record.input_tokens + record.output_tokens;
    byLabel.set(label, slice);
  }
  return Array.from(byLabel.values()).sort(
    (a, b) => b.cost_cents - a.cost_cents
  );
}

interface DailySpend {
  day: string;
  cost_cents: number;
}

function dailySpend(records: UsageExportRecord[]): DailySpend[] {
  const byDay = new Map<string, number>();
  for (const record of records) {
    byDay.set(record.day, (byDay.get(record.day) ?? 0) + record.cost_cents);
  }
  const days = Array.from(byDay.keys()).sort();
  if (days.length === 0) return [];
  const filled: DailySpend[] = [];
  const first = days[0]!;
  const last = days[days.length - 1]!;
  const cursor = new Date(`${first}T00:00:00Z`);
  const end = new Date(`${last}T00:00:00Z`);
  while (cursor <= end && filled.length < MAX_DAILY_COLUMNS + 1) {
    const day = cursor.toISOString().slice(0, 10);
    filled.push({ day, cost_cents: byDay.get(day) ?? 0 });
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }
  return filled;
}

function StatCell({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5 px-3 first:ps-0 last:pe-0">
      <Text font="secondary-body" color="text-03" wordWrap="whitespace-nowrap">
        {label}
      </Text>
      <span className="tabular-nums">
        <Text font="main-content-emphasis" wordWrap="whitespace-nowrap">
          {value}
        </Text>
      </span>
    </div>
  );
}

interface BreakdownListProps {
  title: string;
  slices: BreakdownSlice[];
  totalCostCents: number;
  getIcon?: (slice: BreakdownSlice) => IconFunctionComponent;
}

function BreakdownList({
  title,
  slices,
  totalCostCents,
  getIcon,
}: BreakdownListProps) {
  const t = useTranslations("admin.usage");

  if (slices.length === 0) return null;
  return (
    <Section
      flexDirection="column"
      justifyContent="start"
      alignItems="stretch"
      gap={2}
      width="full"
      height="fit"
    >
      <Text font="main-ui-action" color="text-04">
        {title}
      </Text>
      <Section
        flexDirection="column"
        justifyContent="start"
        alignItems="stretch"
        gap={2.5}
        width="full"
        height="fit"
      >
        {slices.map((slice) => {
          const share =
            totalCostCents > 0 ? slice.cost_cents / totalCostCents : 0;
          const Icon = getIcon?.(slice);
          return (
            <Section
              key={slice.label}
              flexDirection="column"
              justifyContent="start"
              alignItems="stretch"
              gap={1}
              width="full"
              height="fit"
            >
              {/* items-baseline has no Section equivalent, kept as a raw div */}
              <div className="flex items-baseline justify-between gap-3">
                <span className="flex min-w-0 items-center gap-1.5">
                  {Icon && <Icon size={16} className="shrink-0" />}
                  <span className="min-w-0 truncate">
                    <Text
                      font="main-ui-body"
                      color="text-05"
                      wordWrap="whitespace-nowrap"
                    >
                      {slice.label}
                    </Text>
                  </span>
                </span>
                <span className="shrink-0 tabular-nums">
                  <Text font="main-ui-body" color="text-05">
                    {formatCost(slice.cost_cents)}
                  </Text>
                  <Text font="secondary-body" color="text-03">
                    {t("detail.breakdown.slice.summary", {
                      percent: (share * 100).toFixed(share >= 0.1 ? 0 : 1),
                      tokens: formatTokens(slice.tokens),
                    })}
                  </Text>
                </span>
              </div>
              <ProgressBar
                value={slice.cost_cents}
                max={totalCostCents}
                aria-label={t("detail.breakdown.slice.ariaLabel", {
                  label: slice.label,
                })}
              />
            </Section>
          );
        })}
      </Section>
    </Section>
  );
}

function DailySpendStrip({ days }: { days: DailySpend[] }) {
  const t = useTranslations("admin.usage");
  const locale = useLocale();
  const max = Math.max(...days.map((day) => day.cost_cents));
  if (days.length < 2 || max <= 0 || days.length > MAX_DAILY_COLUMNS) {
    return null;
  }
  return (
    <Section
      flexDirection="column"
      justifyContent="start"
      alignItems="stretch"
      gap={1}
      width="full"
      height="fit"
    >
      <Text font="main-ui-action" color="text-04">
        {t("detail.dailySpend.title")}
      </Text>
      <Section
        role="img"
        aria-label={t("detail.dailySpend.chart.ariaLabel", {
          days: days
            .map((day) =>
              t("detail.dailySpend.day.ariaLabel", {
                day: formatCalendarDay(day.day, locale),
                cost: formatCost(day.cost_cents),
              })
            )
            .join("; "),
        })}
        flexDirection="row"
        justifyContent="start"
        alignItems="end"
        gap={0.5}
        width="full"
        height={3.5}
      >
        {days.map((day) => (
          <Tooltip
            key={day.day}
            tooltip={t("detail.dailySpend.day.tooltip", {
              day: formatCalendarDay(day.day, locale),
              cost: formatCost(day.cost_cents),
            })}
            side="top"
            delayDuration={0}
          >
            {/* Full-height hit target so quiet days are hoverable too; flex-1 participates in the parent Section's own layout so it stays a raw div. */}
            <div className="flex h-full flex-1 items-end">
              <div
                className="w-full rounded-t-[2px] bg-theme-blue-05"
                style={{
                  height:
                    day.cost_cents > 0
                      ? `${Math.max((day.cost_cents / max) * 100, 4)}%`
                      : "2px",
                  opacity: day.cost_cents > 0 ? 1 : 0.25,
                }}
              />
            </div>
          </Tooltip>
        ))}
      </Section>
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="stretch"
        gap={0}
        width="full"
        height="fit"
      >
        <Text font="secondary-body" color="text-03">
          {formatCalendarDay(days[0]!.day, locale)}
        </Text>
        <Text font="secondary-body" color="text-03">
          {formatCalendarDay(days[days.length - 1]!.day, locale)}
        </Text>
      </Section>
    </Section>
  );
}

export interface UserUsageDetailModalProps {
  user: UsageSummaryUser;
  start: string;
  end: string;
  periodLabel?: string;
  onOpenChange: (open: boolean) => void;
}

export default function UserUsageDetailModal({
  user,
  start,
  end,
  periodLabel,
  onOpenChange,
}: UserUsageDetailModalProps) {
  const t = useTranslations("admin.usage");
  const tPanel = useTranslations("admin.perUserUsage");
  const { detail, isLoading, error } = useUserUsageDetail(user, start, end);
  const records = detail?.records ?? NO_RECORDS;
  const byModel = useMemo(
    () => sliceBy(records, (record) => record.model),
    [records]
  );
  const byFlow = useMemo(
    () => sliceBy(records, (record) => record.flow || UNLABELED_FLOW),
    [records]
  );
  const byProvider = useMemo(
    () => sliceBy(records, (record) => record.provider || UNLABELED_FLOW),
    [records]
  );
  const days = useMemo(() => dailySpend(records), [records]);

  // The records can be newer than the summary, so the totals come with them.
  const totals = detail?.totals ?? user.totals;

  return (
    <Modal open onOpenChange={onOpenChange}>
      <Modal.Content width="md" height="fit">
        <Modal.Header
          title={user.email}
          description={periodLabel}
          onClose={() => onOpenChange(false)}
        />
        <Modal.Body>
          <Section alignItems="stretch" height="auto" gap={6}>
            <div className="flex flex-wrap gap-2">
              <div className="basis-1/2 sm:basis-1/4">
                <StatCell
                  label={t("detail.stats.spend.label")}
                  value={formatCost(totals.cost_cents)}
                />
              </div>
              <div className="basis-1/2 sm:basis-1/4">
                <StatCell
                  label={t("detail.stats.inputTokens.label")}
                  value={formatTokens(totals.input_tokens)}
                />
              </div>
              <div className="basis-1/2 sm:basis-1/4">
                <StatCell
                  label={t("detail.stats.outputTokens.label")}
                  value={formatTokens(totals.output_tokens)}
                />
              </div>
              <div className="basis-1/2 sm:basis-1/4">
                <StatCell
                  label={t("detail.stats.cacheReads.label")}
                  value={formatTokens(totals.cache_read_tokens)}
                />
              </div>
              <div className="basis-1/2 sm:basis-1/4">
                <StatCell
                  label={t("detail.stats.cacheWrites.label")}
                  value={formatTokens(totals.cache_creation_tokens)}
                />
              </div>
            </div>

            {isLoading && <PageLoader />}
            {error && (
              <MessageCard
                variant="error"
                icon={SvgX}
                title={tPanel("panel.error.title")}
              />
            )}
            <DailySpendStrip days={days} />
            <BreakdownList
              title={t("detail.breakdown.byModel.title")}
              slices={byModel}
              totalCostCents={totals.cost_cents}
              getIcon={(slice) => getModelIcon("", slice.label)}
            />
            <BreakdownList
              title={t("detail.breakdown.byFlow.title")}
              slices={byFlow}
              totalCostCents={totals.cost_cents}
            />
            <BreakdownList
              title={t("detail.breakdown.byProvider.title")}
              slices={byProvider}
              totalCostCents={totals.cost_cents}
              getIcon={(slice) => getModelIcon(slice.label)}
            />

            {!isLoading && !error && byModel.length === 0 && (
              <Text font="main-ui-body" color="text-03">
                {t("detail.empty.description")}
              </Text>
            )}
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" onClick={() => onOpenChange(false)}>
            {t("detail.done.label")}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
