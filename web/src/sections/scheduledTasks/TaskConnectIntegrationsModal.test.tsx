import { render, screen } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";
import TaskConnectIntegrationsModal from "@/sections/scheduledTasks/TaskConnectIntegrationsModal";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app/scheduled-tasks/new",
  useSearchParams: () => new URLSearchParams(),
}));

afterEach(() => jest.restoreAllMocks());

test("lists only the integrations that Connect can fix", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ id: 1, name: "Linear" }),
      makeMemberIntegration({
        id: 2,
        name: "Wiki",
        auth_method: "onyx_login",
        status: {
          state: "not_connected",
          reason: "Sign in to Onyx with single sign-on to use Wiki.",
        },
      }),
    ],
  });
  render(
    <TaskConnectIntegrationsModal
      listedIds={new Set()}
      onReady={() => {}}
      onClose={() => {}}
    />
  );

  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeVisible();
  expect(screen.queryByText("Wiki")).not.toBeInTheDocument();
});
