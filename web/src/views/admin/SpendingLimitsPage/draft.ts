import {
  LimitAction,
  PERIODS,
  spendingLimitModelIds,
  type SpendingLimit,
  type SpendingLimitRequest,
} from "@/lib/spendingLimits/types";

const CENTS_PER_DOLLAR = 100;
/** The API's largest token budget, in thousands of tokens. */
export const MAX_TOKEN_BUDGET_THOUSANDS = 1_000_000_000;

/** One limit being edited, in the units the inputs show: dollars and
 *  thousands of tokens. `saved` is the stored limit it started from. */
export interface DraftLimit {
  period: SpendingLimit["period"];
  /** BLOCK stops usage; ALERT_ONLY notifies admins and usage continues. */
  action: LimitAction;
  /** Empty for a limit on all models. */
  modelConfigurationIds: readonly number[];
  costDollars: number | null;
  tokenThousands: number | null;
  saved: SpendingLimit | null;
}

export type DraftLimitError =
  | "budgetRequired"
  | "costOutOfRange"
  | "tokensOutOfRange"
  | "duplicate"
  | "unpriced";

export function toDraft(limit: SpendingLimit): DraftLimit {
  return {
    period: limit.period,
    action:
      limit.action === LimitAction.ALERT_ONLY
        ? LimitAction.ALERT_ONLY
        : LimitAction.BLOCK,
    modelConfigurationIds: spendingLimitModelIds(limit),
    costDollars:
      limit.cost_budget_cents === null
        ? null
        : limit.cost_budget_cents / CENTS_PER_DOLLAR,
    tokenThousands: limit.token_budget,
    saved: limit,
  };
}

const isBlock = (limit: SpendingLimit) => limit.action === LimitAction.BLOCK;

/** A new all-models limit on the first period no other all-models limit
 *  uses. */
export function newDraft(others: SpendingLimit[]): DraftLimit {
  const taken = new Set(
    others
      .filter((l) => isBlock(l) && spendingLimitModelIds(l).length === 0)
      .map((l) => l.period)
  );
  return {
    period: PERIODS.find((p) => !taken.has(p)) ?? PERIODS[0]!,
    action: LimitAction.BLOCK,
    modelConfigurationIds: [],
    costDollars: null,
    tokenThousands: null,
    saved: null,
  };
}

function bucket(ids: readonly number[], period: string): string {
  return `${[...ids].sort((a, b) => a - b).join(",")}:${period}`;
}

const savedBucket = (limit: SpendingLimit) =>
  bucket(spendingLimitModelIds(limit), limit.period);

/** A card holds one limit per models, period and action; a percentage alert
 *  set through the API is a different kind. */
const sameKind = (limit: SpendingLimit, action: LimitAction) =>
  limit.action === action && limit.threshold_percent === null;

/** Whether the draft has the limit's models and period, so the limit's usage
 *  and reset apply to it. Pass the limit as it is now: another admin can
 *  change it after the draft opens. */
export function sharesBucket(
  draft: DraftLimit,
  limit: SpendingLimit | undefined
): boolean {
  return (
    limit !== undefined &&
    bucket(draft.modelConfigurationIds, draft.period) === savedBucket(limit)
  );
}

/** The cents to send. An unedited budget goes back exactly as stored, so
 *  fractional cents survive a save. */
function costCents(draft: DraftLimit): number | null {
  if (draft.costDollars === null) return null;
  const saved = draft.saved?.cost_budget_cents ?? null;
  if (saved !== null && draft.costDollars === saved / CENTS_PER_DOLLAR) {
    return saved;
  }
  // Keep the micro-cents the field accepts: a sub-cent budget stays exact.
  return Math.round(draft.costDollars * CENTS_PER_DOLLAR * 1e6) / 1e6;
}

/** The draft's models that Onyx has no price for. A cost budget on them can
 *  never be reached. */
export function unpricedModels(
  draft: DraftLimit,
  unpricedModelIds: readonly number[]
): number[] {
  if (draft.costDollars === null) return [];
  // A change that keeps the saved cost budget and its models needs no price:
  // the server takes it, so an admin can still adjust the token budget.
  const saved = draft.saved;
  if (
    saved !== null &&
    costCents(draft) === saved.cost_budget_cents &&
    bucket(draft.modelConfigurationIds, "") ===
      bucket(spendingLimitModelIds(saved), "")
  ) {
    return [];
  }
  return draft.modelConfigurationIds.filter((id) =>
    unpricedModelIds.includes(id)
  );
}

/** Why the API would reject the draft beside the card's other limits. */
export function draftError(
  draft: DraftLimit,
  others: SpendingLimit[],
  unpricedModelIds: readonly number[] = []
): DraftLimitError | undefined {
  const own = bucket(draft.modelConfigurationIds, draft.period);
  if (others.some((l) => sameKind(l, draft.action) && savedBucket(l) === own)) {
    return "duplicate";
  }
  const cents = costCents(draft);
  const tokens = draft.tokenThousands;
  if (cents === null && tokens === null) return "budgetRequired";
  if (cents !== null && cents <= 0) return "costOutOfRange";
  if (tokens !== null && (tokens < 1 || tokens > MAX_TOKEN_BUDGET_THOUSANDS)) {
    return "tokensOutOfRange";
  }
  if (unpricedModels(draft, unpricedModelIds).length > 0) return "unpriced";
  return undefined;
}

export function draftRequest(draft: DraftLimit): SpendingLimitRequest {
  return {
    period: draft.period,
    model_configuration_ids: [...draft.modelConfigurationIds].sort(
      (a, b) => a - b
    ),
    token_budget: draft.tokenThousands,
    cost_budget_cents: costCents(draft),
    action: draft.action,
    threshold_percent: null,
  };
}
