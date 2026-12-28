import type {
  GroupSpendingLimitsResponse,
  SpendingLimitView,
} from "@onyx-ai/shared/api";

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

export const LIMIT_ACTIONS = [LimitAction.BLOCK, LimitAction.ALERT_ONLY];

export type {
  GroupSpendingLimits,
  GroupSpendingLimitsResponse,
  SpendingLimitCard,
  SpendingLimitCardUpdate,
  SpendingLimitExpectation,
  SpendingLimitRequest,
  SpendingLimitsResponse,
  SpendingLimitUpdate,
  SpendingLimitView as SpendingLimit,
} from "@onyx-ai/shared/api";

/** A group's two cards, as both the admin listing and the group's own
 *  route return them. */
export type GroupSpendingLimitCards = Pick<
  GroupSpendingLimitsResponse,
  "pool" | "per_member"
>;

/** Empty for a limit on all models. */
export const spendingLimitModelIds = (
  limit: SpendingLimitView
): readonly number[] => limit.model_configuration_ids ?? [];

export type CardPath =
  | "workspace/pool"
  | "workspace/per-user"
  | `groups/${number}/pool`
  | `groups/${number}/per-member`;
