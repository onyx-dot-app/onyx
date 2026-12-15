import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import PlaygroundRestrictedPage from "@/sections/admin/PlaygroundRestrictedPage";
import { PlaygroundRestrictedFeature } from "@/lib/playground/types";
import { useSettings } from "@/lib/settings/hooks";
import type { SalesHandoff } from "@/lib/playground-sales/types";
import {
  ASK_ADMIN_HANDOFF,
  NO_HANDOFF,
  panelHandoff,
} from "@tests/setup/salesHandoffTestUtils";

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: jest.fn(),
}));

const mockOpenPanel = jest.fn();
let mockHandoff: SalesHandoff = NO_HANDOFF;
jest.mock("@/lib/playground-sales/hooks", () => ({
  useSalesHandoff: () => mockHandoff,
}));

beforeEach(() => {
  mockHandoff = panelHandoff(mockOpenPanel);
});

// The notice renders as Opal markdown. Under Jest, react-markdown's default
// export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

const mockUseSettings = useSettings as jest.MockedFunction<typeof useSettings>;

function stubRestrictions(
  restrictions: PlaygroundRestrictedFeature[],
  arrived = true
) {
  mockUseSettings.mockReturnValue({
    isLoading: !arrived,
    playground_restrictions: arrived ? restrictions : undefined,
  } as ReturnType<typeof useSettings>);
}

function Page() {
  return (
    <div>
      <button type="button">Add provider</button>
      <div role="button" tabIndex={0} data-testid="provider-card">
        OpenAI
      </div>
    </div>
  );
}

test("a restricted page shows the notice and disables its controls", async () => {
  stubRestrictions([PlaygroundRestrictedFeature.SSO]);
  render(
    <PlaygroundRestrictedPage featureKey={PlaygroundRestrictedFeature.SSO}>
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(screen.getByText("Playground Limit")).toBeInTheDocument();
  expect(
    screen.getByText(
      "This is an Enterprise feature. It is not available on the playground. Your own Onyx has it."
    )
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add provider" })).toBeDisabled();
  // The notice sits outside the read-only region, so its button works.
  await userEvent.click(screen.getByRole("button", { name: "Talk to sales" }));
  expect(mockOpenPanel).toHaveBeenCalled();
  // Inert covers what a disabled fieldset does not: a focusable card with a
  // key handler cannot take focus, so its editor cannot open.
  expect(screen.getByTestId("provider-card").closest("[inert]")).not.toBeNull();
});

test("a member reads the way to their admin and gets no button", () => {
  mockHandoff = ASK_ADMIN_HANDOFF;
  stubRestrictions([PlaygroundRestrictedFeature.SSO]);
  render(
    <PlaygroundRestrictedPage featureKey={PlaygroundRestrictedFeature.SSO}>
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(
    screen.getByText(/Your own Onyx has it\. Contact your admin\.$/)
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Talk to sales" })).toBeNull();
});

test("a switched-off feature says it is off on the playground", () => {
  stubRestrictions([PlaygroundRestrictedFeature.SERVICE_ACCOUNT_KEYS]);
  render(
    <PlaygroundRestrictedPage
      featureKey={PlaygroundRestrictedFeature.SERVICE_ACCOUNT_KEYS}
    >
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(screen.getByText("Playground Limit")).toBeInTheDocument();
  expect(
    screen.getByText(/switched off on the playground/)
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add provider" })).toBeDisabled();
});

test("an unrestricted page renders as it is", () => {
  stubRestrictions([PlaygroundRestrictedFeature.SSO]);
  render(
    <PlaygroundRestrictedPage featureKey={PlaygroundRestrictedFeature.SCIM}>
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(screen.queryByText("Playground Limit")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add provider" })).toBeEnabled();
  expect(screen.getByTestId("provider-card").closest("[inert]")).toBeNull();
});

test("a page with a feature key waits for the core settings before it is live", () => {
  stubRestrictions([], false);
  render(
    <PlaygroundRestrictedPage featureKey={PlaygroundRestrictedFeature.SSO}>
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(screen.queryByRole("button", { name: "Add provider" })).toBeNull();
  expect(screen.queryByText("Playground Limit")).not.toBeInTheDocument();
});

test("a branding outage does not hold a page whose core settings loaded", () => {
  mockUseSettings.mockReturnValue({
    error: new Error("branding unavailable"),
    playground_restrictions: [PlaygroundRestrictedFeature.SSO],
  } as ReturnType<typeof useSettings>);
  render(
    <PlaygroundRestrictedPage featureKey={PlaygroundRestrictedFeature.SSO}>
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(screen.getByText("Playground Limit")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add provider" })).toBeDisabled();
});

test("a page without a feature key renders while the settings load", () => {
  stubRestrictions([], false);
  render(
    <PlaygroundRestrictedPage featureKey={undefined}>
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(screen.getByRole("button", { name: "Add provider" })).toBeEnabled();
});

test("a page without a feature key renders as it is on the playground", () => {
  stubRestrictions([
    PlaygroundRestrictedFeature.SSO,
    PlaygroundRestrictedFeature.SCIM,
  ]);
  render(
    <PlaygroundRestrictedPage featureKey={undefined}>
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(screen.queryByText("Playground Limit")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add provider" })).toBeEnabled();
});

test("Spending Limits says Onyx sets the playground's limits", () => {
  stubRestrictions([PlaygroundRestrictedFeature.SPENDING_LIMITS]);
  render(
    <PlaygroundRestrictedPage
      featureKey={PlaygroundRestrictedFeature.SPENDING_LIMITS}
    >
      <Page />
    </PlaygroundRestrictedPage>
  );

  expect(
    screen.getByText(/Onyx sets the playground's limits/)
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Add provider" })).toBeDisabled();
});
