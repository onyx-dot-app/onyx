"use client";

import React, { useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Card, Text, useCreateModal } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import type { DateRange } from "@opal/components";
import { formatCalendarDay } from "@/lib/dateUtils";
import { useUsageExport } from "@/lib/usage/userUsage";
import { formatCost, formatTokens } from "@/lib/utils";
import { LoadFailed } from "@/lib/common/components";
import SpendByUserTable from "@/sections/usage/SpendByUserTable";
import UsageStats from "@/sections/usage/UsageStats";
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
  const locale = useLocale();
  const { usage, isLoading, error } = useUsageExport(timeRange);
  const [selectedEmail, setSelectedEmail] = useState<string | null>(null);
  // `selectedEmail` stays set on close so the modal can animate out.
  const detailModal = useCreateModal();

  const users = usage?.users ?? [];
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
  const topSpender = users.reduce<(typeof users)[number] | null>(
    (top, user) =>
      user.totals.cost_cents > 0 &&
      (top === null || user.totals.cost_cents > top.totals.cost_cents)
        ? user
        : top,
    null
  );

  return (
    <Section alignItems="stretch" gap={8} height="fit">
      <Section alignItems="stretch" gap={3} height="fit">
        <Content
          font="heading-section"
          headingLevel={2}
          title={t("panel.title")}
          description={t("panel.description")}
        />
        {error ? (
          <LoadFailed item={t("panel.title")} fillPage={false} />
        ) : (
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
                label: t("summary.activeUsers.label"),
                value: formatTokens(activeUsers, locale),
                detail: t("summary.activeUsers.detail", {
                  count: users.length,
                }),
              },
              {
                label: t("summary.topSpender.label"),
                value: topSpender
                  ? formatCost(topSpender.totals.cost_cents, locale)
                  : "—",
                detail: topSpender?.email ?? t("summary.topSpender.noSpend"),
              },
            ]}
          />
        )}
      </Section>

      {!error && (
        <Section alignItems="stretch" gap={3} height="fit">
          <Content
            font="heading-section"
            headingLevel={2}
            title={t("users.title")}
            description={t("users.description")}
          />
          {!usage ? (
            <PageLoader />
          ) : users.length === 0 ? (
            <Card border="solid" rounding={4} padding={3}>
              <Text as="p" font="main-ui-body" color="text-03">
                {t("users.empty.description")}
              </Text>
            </Card>
          ) : (
            <SpendByUserTable
              users={users}
              onSelectUser={(email) => {
                setSelectedEmail(email);
                detailModal.toggle(true);
              }}
            />
          )}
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
