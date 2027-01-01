"use client";

import React, { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { useCreateModal } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent } from "@opal/types";
import type { DateRange } from "@opal/components";
import { formatCalendarDay } from "@/lib/dateUtils";
import { useUsageSummary } from "@/lib/usage/userUsage";
import { formatCost, formatTokens } from "@/lib/utils";
import { LoadFailed } from "@/lib/common/components";
import { UserAvatar } from "@/lib/users/components";
import { topSpend } from "@/lib/usage/utils";
import UsageStats from "@/sections/usage/UsageStats";
import UsageTable, { type UsageTableRow } from "@/sections/usage/UsageTable";
import UserUsageDetailModal from "@/sections/usage/UserUsageDetailModal";

function formatDate(value: string, locale: string): string {
  return formatCalendarDay(value, locale, { withYear: true });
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
  const { usage, isLoading, error } = useUsageSummary(timeRange);
  const [selectedEmail, setSelectedEmail] = useState<string | null>(null);
  // `selectedEmail` stays set on close so the modal can animate out.
  const detailModal = useCreateModal();

  const users = usage?.users ?? [];
  // Memoized so the table's columns stay the same between renders.
  const userAvatar = useMemo(() => {
    const identities = new Map(
      usage?.users.map((user) => [user.email, user.user ?? user])
    );
    return (row: UsageTableRow): IconFunctionComponent =>
      (props) => (
        <UserAvatar
          user={identities.get(row.id) ?? { email: row.id }}
          size={props.size}
        />
      );
  }, [usage]);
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
  const topModel = topSpend(records, (record) => record.model)?.key ?? null;
  const busiestDay =
    topSpend(usage?.days ?? [], (spend) => spend.day)?.key ?? null;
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
            avatar
            icon={userAvatar}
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
        {usage && selectedUser && (
          <UserUsageDetailModal
            user={selectedUser}
            start={usage.start}
            end={usage.end}
            periodLabel={`${formatDate(usage.start, locale)} – ${formatDate(usage.end, locale)}`}
            onOpenChange={(open) => {
              if (!open) detailModal.toggle(false);
            }}
          />
        )}
      </detailModal.Provider>
    </Section>
  );
}
