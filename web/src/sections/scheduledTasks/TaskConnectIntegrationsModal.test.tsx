import { render, screen } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import TaskConnectIntegrationsModal from "@/sections/scheduledTasks/TaskConnectIntegrationsModal";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app/automations/new",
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
          uses_organization_connection: false,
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

test("shows the member reason, not the server's status text", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 1,
        name: "Linear",
        status: {
          state: "not_connected",
          reason: "token_expired: 401",
          uses_organization_connection: false,
        },
        access: makeAccess({ reason: "sign_in_expired" }),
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

  expect(await screen.findByText("Your sign-in expired.")).toBeVisible();
  expect(screen.getAllByText("Your sign-in expired.")).toHaveLength(1);
  expect(screen.queryByText("token_expired: 401")).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Reconnect Linear" })
  ).toBeVisible();
});
