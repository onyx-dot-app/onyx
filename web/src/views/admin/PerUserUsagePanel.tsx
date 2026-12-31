"use client";

import React, { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { useCreateModal } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { SvgUser } from "@opal/icons";
import type { DateRange } from "@opal/components";
import { formatCalendarDay } from "@/lib/dateUtils";
import { type UsageExportRecord, useUsageExport } from "@/lib/usage/userUsage";
import { formatCost, formatTokens } from "@/lib/utils";
import { LoadFailed } from "@/lib/common/components";
import UsageStats from "@/sections/usage/UsageStats";
import UsageTable from "@/sections/usage/UsageTable";
import UserUsageDetailModal from "@/sections/usage/UserUsageDetailModal";

function formatDate(value: string, locale: string): string {
  return formatCalendarDay(value, locale, { withYear: true });
}

/** The key with the highest total spend, or null when nothing was spent. */
function topKeyBySpend(
  records: UsageExportRecord[],
  keyOf: (record: UsageExportRecord) => string
): string | null {
  const spend = new Map<string, number>();
  for (const record of records) {
    const key = keyOf(record);
    spend.set(key, (spend.get(key) ?? 0) + record.cost_cents);
  }
  let top: string | null = null;
  let topCents = 0;
  for (const [key, cents] of spend) {
    if (cents > topCents) {
      top = key;
      topCents = cents;
    }
  }
  return top;
}

interface PerUserUsagePanelProps {
  timeRange?: DateRange;
}

export default function PerUserUsagePanel({
  timeRange,
}: PerUserUsagePanelProps) {
  const t = useTranslations("admin.perUserUsage");
  const tUsage = useTranslations("admin.usage");
  const locale = useLocale();
  const { usage, isLoading, error } = useUsageExport(timeRange);
  const [selectedEmail, setSelectedEmail] = useState<string | null>(null);
  // `selectedEmail` stays set on close so the modal can animate out.
  const detailModal = useCreateModal();

  const users = usage?.users ?? [];
  const rows = useMemo(
    () =>
      usage?.users.map((user) => ({
        id: user.email,
        name: user.email,
        cost_cents: user.totals.cost_cents,
        total_tokens: user.totals.input_tokens + user.totals.output_tokens,
        input_tokens: user.totals.input_tokens,
        output_tokens: user.totals.output_tokens,
      })),
    [usage]
  );
  const selectedUser =
    users.find((user) => user.email === selectedEmail) ?? null;

  const totalCostCents = useMemo(
    () => users.reduce((total, user) => total + user.totals.cost_cents, 0),
    [users]
  );
  const totalTokens = useMemo(
    () =>
      users.reduce(
        (total, user) =>
          total + user.totals.input_tokens + user.totals.output_tokens,
        0
      ),
    [users]
  );
  const activeUsers = users.filter(
    (user) =>
      user.totals.input_tokens > 0 ||
      user.totals.output_tokens > 0 ||
      user.totals.cache_read_tokens > 0 ||
      user.totals.cost_cents > 0
  ).length;
  const cacheReadTokens = users.reduce(
    (sum, user) => sum + user.totals.cache_read_tokens,
    0
  );
  const cacheWriteTokens = users.reduce(
    (sum, user) => sum + user.totals.cache_creation_tokens,
    0
  );
  const records = users.flatMap((user) => user.records);
  const topModel = topKeyBySpend(records, (record) => record.model);
  const busiestDay = topKeyBySpend(records, (record) => record.day);
  const topSpender = users.reduce<(typeof users)[number] | null>(
    (top, user) =>
      user.totals.cost_cents > 0 &&
      (top === null || user.totals.cost_cents > top.totals.cost_cents)
        ? user
        : top,
    null
  );

  return (
    <Section alignItems="stretch" gap={3} height="fit">
      <Content
        font="heading-section"
        headingLevel={2}
        title={t("users.title")}
        description={t("users.description")}
      />
      {error ? (
        <LoadFailed item={t("users.title")} fillPage={false} />
      ) : (
        <Section alignItems="stretch" gap={4} height="fit">
          <UsageStats
            loading={isLoading}
            stats={[
              {
                label: t("summary.workspaceSpend.label"),
                value: formatCost(totalCostCents, locale),
                detail: t("summary.workspaceSpend.detail"),
              },
              {
                label: t("summary.totalTokens.label"),
                value: formatTokens(totalTokens, locale),
                detail: t("summary.totalTokens.detail"),
              },
              {
                label: t("summary.cacheReads.label"),
                value: formatTokens(cacheReadTokens, locale),
                detail: t("summary.cacheReads.detail"),
              },
              {
                label: t("summary.cacheWrites.label"),
                value: formatTokens(cacheWriteTokens, locale),
                detail: t("summary.cacheWrites.detail"),
              },
              {
                label: t("summary.activeUsers.label"),
                value: formatTokens(activeUsers, locale),
                detail: t("summary.activeUsers.detail"),
              },
              {
                label: t("summary.topSpender.label"),
                value: topSpender?.email ?? "—",
                detail: t("summary.topSpender.detail"),
              },
              {
                label: t("summary.topModel.label"),
                value: topModel ?? "—",
                detail: t("summary.topModel.detail"),
              },
              {
                label: t("summary.busiestDay.label"),
                value: busiestDay ? formatDate(busiestDay, locale) : "—",
                detail: t("summary.busiestDay.detail"),
              },
            ]}
          />
          <UsageTable
            rows={rows}
            nameHeader={tUsage("spendByUser.columns.user.header")}
            icon={() => SvgUser}
            empty={{
              title: t("users.empty.title"),
              description: t("users.empty.description"),
            }}
            search={{
              placeholder: tUsage("spendByUser.search.placeholder"),
              ariaLabel: tUsage("spendByUser.search.ariaLabel"),
              noResults: tUsage("spendByUser.empty.description"),
            }}
            onRowClick={(row) => {
              setSelectedEmail(row.id);
              detailModal.toggle(true);
            }}
            getRowLabel={(row) =>
              tUsage("spendByUser.row.ariaLabel", { email: row.id })
            }
          />
        </Section>
      )}

      <detailModal.Provider>
        {selectedUser && (
          <UserUsageDetailModal
            user={selectedUser}
            periodLabel={
              usage
                ? `${formatDate(usage.start, locale)} – ${formatDate(usage.end, locale)}`
                : undefined
            }
            onOpenChange={(open) => {
              if (!open) detailModal.toggle(false);
            }}
          />
        )}
      </detailModal.Provider>
    </Section>
  );
}
