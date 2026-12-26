"use client";

import { COST_PRECISION } from "@/views/admin/SpendingLimitsPage/draft";
import type { SelectOption } from "@opal/components";
import { useFormatter, useTranslations } from "next-intl";
import {
  spendingLimitModelIds,
  type SpendingLimit,
} from "@/lib/spendingLimits/types";

const CENTS_PER_DOLLAR = 100;
const TOKENS_PER_THOUSAND = 1000;
/** Model names a label lists before it counts the rest. */
const NAMED_MODELS = 2;

export function limitModels(
  ids: readonly number[],
  saved: SpendingLimit | null,
  modelOptions: SelectOption[]
): SelectOption[] {
  const savedModels = saved ? spendingLimitModelIds(saved) : [];
  return ids.map((id) => {
    const value = String(id);
    return (
      modelOptions.find((option) => option.value === value) ?? {
        value,
        title: saved?.model_names?.[savedModels.indexOf(id)] ?? value,
      }
    );
  });
}

interface ModelsLabel {
  title: string;
  /** Every model name, when the title leaves some out. */
  full?: string;
}

/** "All Models", "A and B", or "A, B and 8 more models". */
export function useModelsLabel(modelOptions: SelectOption[]) {
  const t = useTranslations("admin.spendingLimits.card");
  const format = useFormatter();
  return function label(limit: SpendingLimit): ModelsLabel {
    const ids = spendingLimitModelIds(limit);
    if (ids.length === 0) return { title: t("allModels") };
    const names = limitModels(ids, limit, modelOptions).map((m) => m.title);
    if (names.length <= NAMED_MODELS) return { title: format.list(names) };
    return {
      title: t("someModels", {
        models: format.list(names.slice(0, NAMED_MODELS), { type: "unit" }),
        count: names.length - NAMED_MODELS,
      }),
      full: format.list(names),
    };
  };
}

/** Formats a cent amount as USD, preserving sub-cent precision when present. */
export function formatUsdCents(
  format: ReturnType<typeof useFormatter>,
  cents: number,
  { stripWholeZeroCents = true }: { stripWholeZeroCents?: boolean } = {}
): string {
  const wholeDollars = cents % CENTS_PER_DOLLAR === 0;
  const wholeCents = Math.abs(cents - Math.round(cents)) < 1e-9;
  return format.number(cents / CENTS_PER_DOLLAR, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: stripWholeZeroCents && wholeDollars ? 0 : 2,
    maximumFractionDigits: wholeCents ? 2 : COST_PRECISION,
  });
}

/** Renders a limit as "$200 or 100K tokens / week", with the amounts in
 *  bold. A nested Text would pad each amount, so they are spans. */
export function useLimitSummary() {
  const t = useTranslations("admin.spendingLimits.card.summary");
  const format = useFormatter();
  return function summarize(limit: SpendingLimit): React.ReactNode {
    const cost = limit.cost_budget_cents;
    const tokens = limit.token_budget;
    return t.rich(
      cost !== null && tokens !== null
        ? "both"
        : cost !== null
          ? "cost"
          : "tokens",
      {
        cost: cost === null ? "" : formatUsdCents(format, cost),
        tokens:
          tokens === null
            ? ""
            : format.number(tokens * TOKENS_PER_THOUSAND, {
                notation: "compact",
              }),
        period: t(`period.${limit.period}`),
        b: (chunks) => (
          <span className="font-secondary-action text-text-03">{chunks}</span>
        ),
      }
    );
  };
}
