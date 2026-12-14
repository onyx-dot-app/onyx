import { render, screen } from "@tests/setup/test-utils";
import GroupSpendingLimitsSection from "@/views/admin/GroupsPage/GroupSpendingLimitsSection";
import { PlaygroundRestrictedFeature } from "@/lib/playground/types";

// The notice renders as Opal markdown. Under Jest, react-markdown's default
// export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

const mockLimits = jest.fn();
let mockRestrictions: PlaygroundRestrictedFeature[] = [];
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ playground_restrictions: mockRestrictions }),
}));
jest.mock("@/lib/spendingLimits/hooks", () => ({
  useGroupSpendingLimits: (groupId: number | null) => {
    mockLimits(groupId);
    return { data: undefined, error: undefined, mutate: jest.fn() };
  },
  useModelOptions: () => [],
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({ isGlobalHolder: true }),
}));
jest.mock("@/lib/tiers/hooks", () => ({
  usePlans: () => ({ enterprise: { tag: "Enterprise Plan" } }),
}));

beforeEach(() => {
  mockLimits.mockClear();
});

test("on the playground the budgets give way to why, with no plan tag", () => {
  mockRestrictions = [PlaygroundRestrictedFeature.SPENDING_LIMITS];
  render(
    <GroupSpendingLimitsSection
      groupId={7}
      disabled={false}
      disabledTooltip=""
    />
  );

  expect(
    screen.getByText(/Onyx sets the playground's limits/)
  ).toBeInTheDocument();
  expect(screen.queryByText("Enterprise Plan")).not.toBeInTheDocument();
  // Nothing is fetched for budgets that cannot be set.
  expect(mockLimits).toHaveBeenCalledWith(null);
});

test("elsewhere the group's budgets load", () => {
  mockRestrictions = [];
  render(
    <GroupSpendingLimitsSection
      groupId={7}
      disabled={false}
      disabledTooltip=""
    />
  );

  expect(mockLimits).toHaveBeenCalledWith(7);
  expect(
    screen.queryByText(/Onyx sets the playground's limits/)
  ).not.toBeInTheDocument();
});
