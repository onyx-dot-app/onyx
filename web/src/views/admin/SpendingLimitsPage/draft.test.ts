import {
  LimitAction,
  Period,
  type SpendingLimit,
} from "@/lib/spendingLimits/types";
import {
  MAX_TOKEN_BUDGET_THOUSANDS,
  draftError,
  draftRequest,
  freePeriod,
  sharesBucket,
  newDraft,
  toDraft,
} from "@/views/admin/SpendingLimitsPage/draft";

function limit(overrides: Partial<SpendingLimit>): SpendingLimit {
  return {
    id: 1,
    period: Period.DAILY,
    model_configuration_ids: [],
    model_names: [],
    token_budget: null,
    cost_budget_cents: 500,
    action: LimitAction.BLOCK,
    threshold_percent: null,
    reset_at: "2026-11-01T00:00:00+00:00",
    used_tokens: null,
    used_cost_cents: null,
    ...overrides,
  };
}

const allModelsDaily = limit({ id: 1 });
const opusMonthly = limit({
  id: 2,
  period: Period.MONTHLY,
  model_configuration_ids: [7],
  model_names: ["Opus"],
  cost_budget_cents: null,
  token_budget: 100,
});
const alert = limit({
  id: 3,
  action: LimitAction.ALERT_ONLY,
  cost_budget_cents: null,
  threshold_percent: 80,
});
const card = [allModelsDaily, opusMonthly, alert];

test("a stored limit round-trips through its draft", () => {
  expect(toDraft(allModelsDaily).costDollars).toBe(5);
  expect(draftRequest(toDraft(opusMonthly))).toEqual({
    period: Period.MONTHLY,
    model_configuration_ids: [7],
    token_budget: 100,
    cost_budget_cents: null,
    action: LimitAction.BLOCK,
    threshold_percent: null,
  });
});

test("a new limit covers all models on the first free period", () => {
  const draft = newDraft(card);

  expect(draft.modelConfigurationIds).toEqual([]);
  expect(draft.period).toBe(Period.WEEKLY);
  expect(draftError(draft, card)).toBe("budgetRequired");
  expect(draftError({ ...draft, costDollars: 1 }, card)).toBeUndefined();
});

test("validation flags budgets the API would reject, and allows both budgets", () => {
  const draft = newDraft(card);

  expect(draftError({ ...draft, costDollars: 1e-9 }, card)).toBe(
    "costOutOfRange"
  );
  expect(draftError({ ...draft, costDollars: 0.004 }, card)).toBeUndefined();
  expect(
    draftError(
      { ...draft, tokenThousands: MAX_TOKEN_BUDGET_THOUSANDS + 1 },
      card
    )
  ).toBe("tokensOutOfRange");
  expect(
    draftError({ ...draft, costDollars: 1, tokenThousands: 1 }, card)
  ).toBeUndefined();
});

test("a duplicate is reported before a missing budget", () => {
  expect(draftError({ ...newDraft([]), period: Period.DAILY }, card)).toBe(
    "duplicate"
  );
});

test("validation flags a reused model set and period, in any order, but not an alert's", () => {
  const shared = limit({ id: 4, model_configuration_ids: [7, 8] });
  const reversed = {
    ...toDraft(shared),
    saved: null,
    modelConfigurationIds: [8, 7],
  };

  expect(draftError(reversed, [shared])).toBe("duplicate");
  expect(
    draftError({ ...reversed, modelConfigurationIds: [8, 9] }, [shared])
  ).toBeUndefined();
  expect(draftRequest(reversed).model_configuration_ids).toEqual([7, 8]);
  expect(
    draftError({ ...toDraft(allModelsDaily), saved: null }, [alert])
  ).toBeUndefined();
});

test("an edited cost keeps its sub-cent amount", () => {
  const draft = toDraft(limit({ cost_budget_cents: 12.345 }));

  expect(draftRequest(draft).cost_budget_cents).toBe(12.345);
  expect(draftRequest({ ...draft, costDollars: 0.126 }).cost_budget_cents).toBe(
    12.6
  );
  expect(draftRequest({ ...draft, costDollars: 0.085 }).cost_budget_cents).toBe(
    8.5
  );
  expect(
    draftRequest({ ...draft, costDollars: 0.00002 }).cost_budget_cents
  ).toBe(0.002);
});

test("usage applies only while the models and period stay the same", () => {
  const draft = toDraft(opusMonthly);

  expect(sharesBucket(draft, opusMonthly)).toBe(true);
  expect(sharesBucket({ ...draft, period: Period.DAILY }, opusMonthly)).toBe(
    false
  );
  expect(sharesBucket(newDraft(card), undefined)).toBe(false);
  // Another admin changed the limit to daily after the draft opened.
  expect(sharesBucket(draft, { ...opusMonthly, period: Period.DAILY })).toBe(
    false
  );
});

test("a cost budget needs a price for every chosen model; a token budget does not", () => {
  const draft = toDraft(opusMonthly);
  const unpriced = [7];

  expect(draftError(draft, [], unpriced)).toBeUndefined();
  expect(draftError({ ...draft, costDollars: 1 }, [], unpriced)).toBe(
    "unpriced"
  );
  expect(
    draftError(
      { ...draft, costDollars: 1, modelConfigurationIds: [] },
      [],
      unpriced
    )
  ).toBeUndefined();
});

test("a token change keeps a saved cost budget on a model that lost its price", () => {
  const both = toDraft({ ...opusMonthly, cost_budget_cents: 500 });
  const unpriced = [7];

  expect(draftError({ ...both, tokenThousands: 50 }, [], unpriced)).toBe(
    undefined
  );
  expect(draftError({ ...both, costDollars: 4 }, [], unpriced)).toBe(
    "unpriced"
  );
});

test("an alert and a block limit can share models and period, but two alerts cannot", () => {
  const savedAlert = limit({
    id: 5,
    action: LimitAction.ALERT_ONLY,
    cost_budget_cents: 300,
  });
  const block = { ...toDraft(allModelsDaily), saved: null };
  const newAlert = { ...block, action: LimitAction.ALERT_ONLY };

  expect(draftError(block, [savedAlert])).toBeUndefined();
  expect(draftError(newAlert, [allModelsDaily])).toBeUndefined();
  expect(draftError(newAlert, [savedAlert])).toBe("duplicate");
  expect(draftError(newAlert, [alert])).toBeUndefined();
  expect(toDraft(savedAlert).action).toBe(LimitAction.ALERT_ONLY);
  expect(draftRequest(newAlert).action).toBe(LimitAction.ALERT_ONLY);
});

test("the free period follows the draft's models and action", () => {
  const plain = { threshold_percent: null };
  const cardWithOpus = [
    allModelsDaily,
    limit({
      id: 4,
      ...plain,
      model_configuration_ids: [7],
      period: Period.WEEKLY,
    }),
    limit({ id: 5, ...plain, action: LimitAction.ALERT_ONLY }),
  ];

  expect(freePeriod([7], LimitAction.BLOCK, cardWithOpus)).toBe(Period.DAILY);
  expect(freePeriod([], LimitAction.BLOCK, cardWithOpus)).toBe(Period.WEEKLY);
  expect(freePeriod([], LimitAction.ALERT_ONLY, cardWithOpus)).toBe(
    Period.WEEKLY
  );
  expect(freePeriod([], LimitAction.ALERT_ONLY, [allModelsDaily])).toBe(
    Period.DAILY
  );
});

test("a cost keeps every decimal the input takes", () => {
  const draft = { ...newDraft([]), costDollars: 1.239 };

  expect(draftRequest(draft).cost_budget_cents).toBe(123.9);
  expect(
    draftRequest({ ...draft, costDollars: 0.00000001 }).cost_budget_cents
  ).toBe(0.000001);
});
