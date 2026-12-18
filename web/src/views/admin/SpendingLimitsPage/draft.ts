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
  | "duplicate";

export function toDraft(limit: SpendingLimit): DraftLimit {
  return {
    period: limit.period,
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

/** The card's current copy of a saved limit. Every save replaces the card's
 *  rows with new ids, so a limit is found by id, then by its models and
 *  period. */
export function findSaved(
  limits: SpendingLimit[],
  saved: SpendingLimit
): SpendingLimit | undefined {
  return (
    limits.find((l) => l.id === saved.id) ??
    limits.find((l) => isBlock(l) && savedBucket(l) === savedBucket(saved))
  );
}

/** Whether the draft keeps its saved models and period, so the saved usage
 *  and reset still apply. */
export function keepsSavedBucket(draft: DraftLimit): boolean {
  return (
    draft.saved !== null &&
    bucket(draft.modelConfigurationIds, draft.period) ===
      savedBucket(draft.saved)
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
  return Math.round(draft.costDollars * CENTS_PER_DOLLAR);
}

/** Why the API would reject the draft beside the card's other limits. */
export function draftError(
  draft: DraftLimit,
  others: SpendingLimit[]
): DraftLimitError | undefined {
  const own = bucket(draft.modelConfigurationIds, draft.period);
  if (others.some((l) => isBlock(l) && savedBucket(l) === own)) {
    return "duplicate";
  }
  const cents = costCents(draft);
  const tokens = draft.tokenThousands;
  // One budget per limit. A limit saved with both through the API keeps both.
  const savedBoth =
    draft.saved?.cost_budget_cents != null && draft.saved.token_budget != null;
  if (
    (cents === null) === (tokens === null) &&
    !(savedBoth && cents !== null)
  ) {
    return "budgetRequired";
  }
  if (cents !== null && cents <= 0) return "costOutOfRange";
  if (tokens !== null && (tokens < 1 || tokens > MAX_TOKEN_BUDGET_THOUSANDS)) {
    return "tokensOutOfRange";
  }
  return undefined;
}

function modelSelection(ids: readonly number[]) {
  return {
    model_configuration_ids: [...ids].sort((a, b) => a - b),
    model_configuration_id: ids.length === 1 ? ids[0] : undefined,
  };
}

/** A stored limit, sent back unchanged. */
export function toRequest(limit: SpendingLimit): SpendingLimitRequest {
  return {
    period: limit.period,
    ...modelSelection(spendingLimitModelIds(limit)),
    token_budget: limit.token_budget,
    cost_budget_cents: limit.cost_budget_cents,
    action: limit.action,
    threshold_percent: limit.threshold_percent,
  };
}

export function draftRequest(draft: DraftLimit): SpendingLimitRequest {
  return {
    period: draft.period,
    ...modelSelection(draft.modelConfigurationIds),
    token_budget: draft.tokenThousands,
    cost_budget_cents: costCents(draft),
    action: LimitAction.BLOCK,
    threshold_percent: null,
  };
}
