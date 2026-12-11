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
      onBeforeConnect={onBeforeConnect}
    />
  );

  await setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never }).click(
    screen.getByRole("button", { name: "Connect Linear" })
  );

  // A popup blocker allows only a tab opened inside the click.
  await waitFor(() => expect(onBeforeConnect).toHaveBeenCalled());
  expect(order).toEqual(["open", "before"]);
});

test("a retry waits for the rollback of a cancelled sign-in", async () => {
  mockFetch({});
  let finish: () => void = () => {};
  const onConnectFailed = jest.fn(
    () =>
      new Promise<void>((resolve) => {
        finish = resolve;
      })
  );
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        auth_method: "api_key",
        credential_fields: [{ key: "token", label: "API Token", secret: true }],
      })}
      returnPath="/app/customize/integrations/1"
      onConnectFailed={onConnectFailed}
    />
  );
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const connect = screen.getByRole("button", { name: "Connect Linear" });

  await user.click(connect);
  await screen.findByRole("dialog");
  await user.keyboard("{Escape}");

  await waitFor(() => expect(onConnectFailed).toHaveBeenCalled());
  expect(connect).toBeDisabled();
  finish();
  await waitFor(() => expect(connect).toBeEnabled());
  await waitFor(() => expect(connect).toHaveFocus());
});
