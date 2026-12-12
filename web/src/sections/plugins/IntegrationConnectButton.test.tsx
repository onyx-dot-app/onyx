import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

const SSO_REASON =
  "This integration uses your single sign-on. Sign out of Onyx and sign in again with SSO to use it.";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app/customize/integrations/1",
}));

afterEach(() => jest.restoreAllMocks());

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

test("Connect of a user's own OAuth sign-in only signs in", async () => {
  const opened = jest
    .spyOn(window, "open")
    .mockImplementation(
      () =>
        ({ closed: false, close: jest.fn(), location: { href: "" } }) as never
    );
  const fetchMock = mockFetch({});
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        access: makeAccess({ reason: "turned_off", user_enabled: false }),
      })}
      returnPath="/app/customize/integrations/1"
    />
  );
  const connect = screen.getByRole("button", { name: "Connect Linear" });

  await user().click(connect);

  // A popup blocker allows only a tab opened inside the click.
  expect(opened).toHaveBeenCalled();
  await waitFor(() => expect(connect).toBeEnabled());
  expect(
    fetchMock.mock.calls.some(([url]) => String(url).endsWith("/enabled"))
  ).toBe(false);
});

test("Connect of a user's own API key opens the form, and a cancel returns focus", async () => {
  const fetchMock = mockFetch({});
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        auth_method: "api_key",
        credential_fields: [{ key: "token", label: "API Token", secret: true }],
        access: makeAccess({ reason: "turned_off", user_enabled: false }),
      })}
      returnPath="/app/customize/integrations/1"
    />
  );
  const connect = screen.getByRole("button", { name: "Connect Linear" });

  await user().click(connect);
  await screen.findByRole("dialog");
  await user().keyboard("{Escape}");

  await waitFor(() => expect(connect).toHaveFocus());
  expect(
    fetchMock.mock.calls.some(([url]) => String(url).endsWith("/enabled"))
  ).toBe(false);
});

test("an integration that is not available shows the reason and no button", () => {
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        access: makeAccess({ state: "not_available", reason: "not_set_up" }),
      })}
      returnPath="/app/customize/integrations/1"
    />
  );
  expect(screen.getByText("Ask your admin to set this up.")).toBeVisible();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("a user who manages it gets Set up only when setup fixes the state", () => {
  const { unmount } = render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        access: makeAccess({
          state: "not_available",
          reason: "missing_client",
          can_manage: true,
        }),
      })}
      returnPath="/app/customize/integrations/1"
    />
  );
  expect(screen.getByRole("button", { name: "Set up Linear" })).toBeVisible();
  unmount();

  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        access: makeAccess({
          state: "not_available",
          reason: "no_access",
          can_manage: true,
        }),
      })}
      returnPath="/app/customize/integrations/1"
    />
  );
  expect(screen.getByText("Ask your admin for access.")).toBeVisible();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("Connect shows a loader until the integration is on", async () => {
  let finish: () => void = () => {};
  mockFetch({
    "PUT /api/integrations/1/enabled": () =>
      new Promise((resolve) => {
        finish = () =>
          resolve(
            makeMemberIntegration({
              status: {
                state: "connected",
                reason: null,
                uses_organization_connection: false,
              },
              access: makeAccess({ state: "connected", reason: null }),
            })
          );
      }),
    "/api/integrations": [],
    "/api/integrations/catalog": [],
  });
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        auth_mode: "none",
        auth_method: null,
        access: makeAccess({ reason: "turned_off", user_enabled: false }),
      })}
      returnPath="/app/customize/integrations/1"
    />
  );
  const connect = screen.getByRole("button", { name: "Connect Linear" });
  expect(within(connect).queryByRole("status")).not.toBeInTheDocument();

  await user().click(connect);

  expect(within(connect).getByRole("status")).toBeVisible();
  expect(connect).toBeDisabled();
  finish();
  await waitFor(() =>
    expect(within(connect).queryByRole("status")).not.toBeInTheDocument()
  );
});

test("an Onyx login that needs a new Onyx sign-in says how to fix it as an error, not Connect", () => {
  const serverReason = "Sign in to Onyx with single sign-on to use Linear.";
  const reason = SSO_REASON;
  const integration = makeMemberIntegration({
    auth_method: "onyx_login",
    status: {
      state: "not_connected",
      reason: serverReason,
      uses_organization_connection: false,
    },
    access: makeAccess({
      reason: "onyx_login_unavailable",
      message: serverReason,
    }),
  });
  const { rerender } = render(
    <IntegrationConnectButton
      integration={integration}
      returnPath="/app/customize/integrations/1"
    />
  );
  expect(screen.getByText(reason)).toHaveClass("text-status-error-05");
  expect(screen.queryByText(serverReason)).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();

  // A surface that shows the reason itself hides it here.
  rerender(
    <IntegrationConnectButton
      integration={integration}
      returnPath="/app/customize/integrations/1"
      hideReason
    />
  );
  expect(screen.queryByText(reason)).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("a turn-on that leaves the integration not connected fails with its reason", async () => {
  const error = jest.spyOn(toast, "error");
  const success = jest.spyOn(toast, "success");
  mockFetch({
    "PUT /api/integrations/1/enabled": makeMemberIntegration({
      auth_method: "onyx_login",
      status: {
        state: "needs_reconnect",
        reason: "Sign in to Onyx with single sign-on to use this integration.",
        uses_organization_connection: false,
      },
      access: makeAccess({ reason: "onyx_login_unavailable" }),
    }),
    "/api/integrations": [],
    "/api/integrations/catalog": [],
  });
  const onConnected = jest.fn();
  const onConnectFailed = jest.fn();
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        auth_method: "onyx_login",
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({ reason: "turned_off", user_enabled: false }),
      })}
      returnPath="/app/customize/integrations/1"
      onConnected={onConnected}
      onConnectFailed={onConnectFailed}
    />
  );

  await user().click(screen.getByRole("button", { name: "Connect Linear" }));

  await waitFor(() => expect(onConnectFailed).toHaveBeenCalled());
  expect(error).toHaveBeenCalledWith(SSO_REASON);
  expect(success).not.toHaveBeenCalled();
  expect(onConnected).not.toHaveBeenCalled();
});

test("Disconnect sends one request that turns the integration off and deletes the user's sign-in", async () => {
  const fetchMock = mockFetch({
    "DELETE /api/integrations/1/connection": makeMemberIntegration(),
  });
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({ state: "connected", reason: null }),
      })}
      returnPath="/app/customize/integrations/1"
      allowDisconnect
    />
  );

  await user().click(screen.getByRole("button", { name: "Disconnect Linear" }));

  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/integrations/1/connection",
      expect.objectContaining({ method: "DELETE" })
    )
  );
  expect(fetchMock).not.toHaveBeenCalledWith(
    "/api/integrations/1/enabled",
    expect.anything()
  );
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Disconnect Linear" })
    ).toBeEnabled()
  );
});

test("a refused Disconnect shows the server's reason", async () => {
  const reason = "Your admin made Linear Required. You cannot disconnect it.";
  const error = jest.spyOn(toast, "error");
  mockFetch({
    "DELETE /api/integrations/1/connection": new Response(
      JSON.stringify({ error_code: "INVALID_INPUT", detail: reason }),
      { status: 400 }
    ),
    "/api/integrations": [],
  });
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({ state: "connected", reason: null }),
      })}
      returnPath="/app/customize/integrations/1"
      allowDisconnect
    />
  );

  await user().click(screen.getByRole("button", { name: "Disconnect Linear" }));

  await waitFor(() => expect(error).toHaveBeenCalledWith(reason));
});

test("iconOnly shows Connect and Disconnect as icons named in a tooltip", async () => {
  const { unmount } = render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        access: makeAccess({ reason: "never_connected" }),
      })}
      returnPath="/app/customize/integrations/1"
      iconOnly
    />
  );
  const connect = screen.getByRole("button", { name: "Connect Linear" });
  expect(connect).not.toHaveTextContent("Connect");
  await user().hover(connect);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "Connect Linear"
  );
  unmount();

  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({ state: "connected", reason: null }),
      })}
      returnPath="/app/customize/integrations/1"
      allowDisconnect
      iconOnly
    />
  );
  expect(
    screen.getByRole("button", { name: "Disconnect Linear" })
  ).not.toHaveTextContent("Disconnect");
});

test("a Required integration that is connected has no Disconnect", () => {
  render(
    <IntegrationConnectButton
      integration={makeMemberIntegration({
        status: {
          state: "connected",
          reason: null,
          uses_organization_connection: false,
        },
        access: makeAccess({
          state: "connected",
          reason: null,
          required: true,
        }),
      })}
      returnPath="/app/customize/integrations/1"
      allowDisconnect
    />
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
