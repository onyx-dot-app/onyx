"use client";

import { useLocale, useTranslations } from "next-intl";
import type { DateRange } from "@opal/components";
import { useSystemUsage } from "@/lib/usage/hooks";
import { useUsageExport } from "@/lib/usage/userUsage";
import { formatCost } from "@/lib/utils";
import UsageStats from "@/sections/usage/UsageStats";

interface UsageTotalsProps {
  timeRange?: DateRange;
}

/**
 * The spend of the period, and its two parts. The Users section and the
 * System section each show one part only, so this is the one place that adds
 * them.
 */
export default function UsageTotals({ timeRange }: UsageTotalsProps) {
  const t = useTranslations("admin.usageTotals");
  const locale = useLocale();
  const users = useUsageExport(timeRange);
  const system = useSystemUsage(timeRange);

  // Each section reports its own failure. A total of one part is not a total.
  if (users.error || system.error) return null;

  const userCents = (users.usage?.users ?? []).reduce(
    (sum, user) => sum + user.totals.cost_cents,
    0
  );
  const systemCents = (system.usage?.categories ?? []).reduce(
    (sum, category) =>
      sum +
      category.records.reduce((part, record) => part + record.cost_cents, 0),
    0
  );

  return (
    <UsageStats
      loading={users.isLoading || system.isLoading}
      stats={[
        {
          label: t("spend.label"),
          value: formatCost(userCents + systemCents, locale),
          detail: t("spend.detail"),
        },
        {
          label: t("users.label"),
          value: formatCost(userCents, locale),
          detail: t("users.detail"),
        },
        {
          label: t("system.label"),
          value: formatCost(systemCents, locale),
          detail: t("system.detail"),
        },
      ]}
    />
  );
}
