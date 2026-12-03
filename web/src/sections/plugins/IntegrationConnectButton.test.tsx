import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app/customize/integrations/1",
}));

afterEach(() => jest.restoreAllMocks());

test("the sign-in tab opens before the work that runs before sign-in", async () => {
  const order: string[] = [];
  jest.spyOn(window, "open").mockImplementation(() => {
    order.push("open");
    return { closed: false, close: jest.fn(), location: { href: "" } } as never;
  });
  mockFetch({});
  const onBeforeConnect = jest.fn(async () => {
    order.push("before");
  });
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration()}
      returnPath="/app/customize/integrations/1"
      label={{ text: "Install", ariaLabel: "Install Linear" }}
      onBeforeConnect={onBeforeConnect}
    />
  );

  await setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never }).click(
    screen.getByRole("button", { name: "Install Linear" })
  );

  // A popup blocker allows only a tab opened inside the click.
  await waitFor(() => expect(onBeforeConnect).toHaveBeenCalled());
  expect(order).toEqual(["open", "before"]);
});
