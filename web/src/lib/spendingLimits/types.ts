import type { SpendingLimitView } from "@onyx-ai/shared/api";

export enum Period {
  DAILY = "DAILY",
  WEEKLY = "WEEKLY",
  MONTHLY = "MONTHLY",
}

export const PERIODS = [Period.DAILY, Period.WEEKLY, Period.MONTHLY];

export enum LimitAction {
  BLOCK = "BLOCK",
  ALERT_ONLY = "ALERT_ONLY",
}

export type {
  GroupSpendingLimitCards,
  GroupSpendingLimits,
  SpendingLimitCard,
  SpendingLimitRequest,
  SpendingLimitsResponse,
  SpendingLimitView as SpendingLimit,
} from "@onyx-ai/shared/api";

export function spendingLimitModelIds(
  limit: SpendingLimitView
): readonly number[] {
  return (
    limit.model_configuration_ids ??
    (limit.model_configuration_id === null
      ? []
      : [limit.model_configuration_id])
  );
}

export type CardPath =
  | "workspace/pool"
  | "workspace/per-user"
  | `groups/${number}/pool`
  | `groups/${number}/per-member`;
