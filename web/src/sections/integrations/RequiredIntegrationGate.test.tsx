import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import RequiredIntegrationGate from "@/sections/integrations/RequiredIntegrationGate";
import { integrationInstallState } from "@/lib/customize/integrations";
import type { MemberIntegration } from "@/lib/integrations/types";
import { useRequiredGateBypass } from "@/lib/integrations/requiredGate";
import { logout } from "@/lib/users/svc";
import messages from "@/i18n/messages/en.json";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

const copy = messages.integrations.requiredGate;
let mockIsAdmin = false;
let mockSignedIn = true;

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: mockSignedIn ? { id: "user-1", is_anonymous_user: false } : null,
    isAdmin: mockIsAdmin,
  }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ logoUrl: null }),
}));

const required = makeMemberIntegration({
  id: 1,
  name: "Reports API",
  description: "Weekly reports",
  auth_method: "api_key",
  credential_fields: [{ key: "token", label: "Token", secret: true }],
  access: makeAccess({ installation_policy: "REQUIRED" }),
});
const connected: MemberIntegration = {
  ...required,
  status: { state: "connected", reason: null },
  access: makeAccess({ installation_policy: "REQUIRED", state: "on" }),
};

afterEach(() => {
  jest.restoreAllMocks();
  mockIsAdmin = false;
  mockSignedIn = true;
  useRequiredGateBypass.getState().clear();
});

function gateDialog() {
  return screen.queryByRole("dialog", { name: copy.title });
}

function progress(connected: number, total: number) {
  return copy.progress
    .replace("{connected}", String(connected))
    .replace("{total}", String(total));
}

test("a member continues only after each required integration connects", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  let list = [required];
  mockFetch({
    "/api/integrations": () => list,
    "PUT /api/integrations/1/connection": () => {
      list = [connected];
      return { state: "connected", reason: null };
    },
  });

  render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  const next = within(gate).getByRole("button", { name: copy.continue });
  expect(next).toBeDisabled();
  expect(within(gate).getByText(copy.description)).toBeInTheDocument();
  expect(within(gate).getByText(progress(0, 1))).toBeInTheDocument();

  await user.click(
    within(gate).getByRole("button", { name: "Connect Reports API" })
  );
  const modal = await screen.findByRole("dialog", {
    name: /^Connect Reports API/,
  });
  const token = within(modal).getByLabelText(/Token/);
  await waitFor(() => expect(token).toHaveFocus());
  await user.keyboard("secret{Enter}");

  await waitFor(() => expect(next).toBeEnabled());
  expect(within(gate).getByText(copy.connected)).toBeInTheDocument();
  expect(within(gate).getByText(progress(1, 1))).toBeInTheDocument();
  await waitFor(() => expect(next).toHaveFocus());
  expect(within(gate).getByText("Reports API")).toBeInTheDocument();

  await user.click(next);
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: copy.title })
    ).not.toBeInTheDocument()
  );
});

test("a row that stops being required without a connection leaves the gate", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const other = makeMemberIntegration({
    id: 2,
    name: "Billing API",
    access: makeAccess({ installation_policy: "REQUIRED" }),
  });
  const nowAvailable: MemberIntegration = {
    ...other,
    access: makeAccess({ installation_policy: "AVAILABLE" }),
  };
  let list = [required, other];
  mockFetch({
    "/api/integrations": () => list,
    "PUT /api/integrations/1/connection": () => {
      list = [connected, nowAvailable];
      return { state: "connected", reason: null };
    },
  });

  render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  expect(within(gate).getByText("Billing API")).toBeInTheDocument();
  await user.click(
    within(gate).getByRole("button", { name: "Connect Reports API" })
  );
  const modal = await screen.findByRole("dialog", {
    name: /^Connect Reports API/,
  });
  await user.type(within(modal).getByLabelText(/Token/), "secret");
  await user.click(within(modal).getByRole("button", { name: "Connect" }));

  const next = within(gate).getByRole("button", { name: copy.continue });
  await waitFor(() => expect(next).toBeEnabled());
  expect(within(gate).queryByText("Billing API")).not.toBeInTheDocument();
  expect(within(gate).getAllByText(copy.connected)).toHaveLength(1);
});

test("an admin continues without connecting, and nothing is stored for a reload", async () => {
  mockIsAdmin = true;
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const other = makeMemberIntegration({
    id: 2,
    name: "Billing API",
    access: makeAccess({ installation_policy: "REQUIRED" }),
  });
  let list = [required];
  const fetchMock = mockFetch({ "/api/integrations": () => list });

  const { unmount } = render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  expect(within(gate).getByText(copy.adminDescription)).toBeInTheDocument();
  expect(within(gate).queryByText(copy.description)).not.toBeInTheDocument();
  await user.click(within(gate).getByRole("button", { name: copy.continue }));
  await waitFor(() => expect(gateDialog()).not.toBeInTheDocument());
  // A reload starts with empty memory, so only storage could hide the gate.
  expect(window.sessionStorage).toHaveLength(0);
  expect(window.localStorage).toHaveLength(0);

  // Another page of the app in the same load keeps the choice.
  unmount();
  const calls = fetchMock.mock.calls.length;
  render(<RequiredIntegrationGate />);
  await waitFor(() =>
    expect(fetchMock.mock.calls.length).toBeGreaterThan(calls)
  );
  expect(gateDialog()).not.toBeInTheDocument();

  // The choice names its integrations, so a new Required one blocks.
  unmount();
  list = [required, other];
  render(<RequiredIntegrationGate />);
  const returned = await screen.findByRole("dialog", { name: copy.title });
  expect(within(returned).getByText("Reports API")).toBeInTheDocument();
  expect(within(returned).getByText("Billing API")).toBeInTheDocument();
});

test("an admin who connected everything sees the gate again after a disconnect", async () => {
  mockIsAdmin = true;
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  let list = [required];
  mockFetch({
    "/api/integrations": () => list,
    "PUT /api/integrations/1/connection": () => {
      list = [connected];
      return { state: "connected", reason: null };
    },
  });

  const { unmount } = render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  await user.click(
    within(gate).getByRole("button", { name: "Connect Reports API" })
  );
  const modal = await screen.findByRole("dialog", {
    name: /^Connect Reports API/,
  });
  await user.type(within(modal).getByLabelText(/Token/), "secret");
  await user.click(within(modal).getByRole("button", { name: "Connect" }));
  await within(gate).findByText(copy.connected);
  await user.click(within(gate).getByRole("button", { name: copy.continue }));
  await waitFor(() => expect(gateDialog()).not.toBeInTheDocument());

  unmount();
  list = [required];
  render(<RequiredIntegrationGate />);
  expect(
    await screen.findByRole("dialog", { name: copy.title })
  ).toBeInTheDocument();
});

test("an admin's choice ends when a covered integration stops blocking", async () => {
  mockIsAdmin = true;
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  let list = [required];
  mockFetch({ "/api/integrations": () => list });

  const { unmount } = render(<RequiredIntegrationGate />);
  const gate = await screen.findByRole("dialog", { name: copy.title });
  await user.click(within(gate).getByRole("button", { name: copy.continue }));
  await waitFor(() => expect(gateDialog()).not.toBeInTheDocument());

  unmount();
  list = [connected];
  render(<RequiredIntegrationGate />);
  await waitFor(() =>
    expect(useRequiredGateBypass.getState().integrationIds.size).toBe(0)
  );

  unmount();
  list = [required];
  render(<RequiredIntegrationGate />);
  expect(
    await screen.findByRole("dialog", { name: copy.title })
  ).toBeInTheDocument();
});

test("signing out forgets the admin's choice", async () => {
  useRequiredGateBypass.getState().bypass("user-1", [1]);
  mockFetch({ "POST /auth/logout": () => ({}) });

  await logout();

  expect(useRequiredGateBypass.getState().userId).toBeNull();
  expect(useRequiredGateBypass.getState().integrationIds.size).toBe(0);
});

test("a session that ends with no sign out forgets the admin's choice", () => {
  useRequiredGateBypass.getState().bypass("user-1", [required.id]);
  mockSignedIn = false;
  render(<RequiredIntegrationGate />);

  expect(useRequiredGateBypass.getState().userId).toBeNull();
});

test("a member is blocked even with a stored admin choice", async () => {
  useRequiredGateBypass.getState().bypass("user-1", [required.id]);
  mockFetch({ "/api/integrations": [required] });
  render(<RequiredIntegrationGate />);

  expect(await screen.findByRole("dialog", { name: copy.title })).toBeVisible();
  expect(screen.getByRole("button", { name: copy.continue })).toBeDisabled();
});

test("a failed refresh keeps the gate open", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const other = makeMemberIntegration({
    id: 2,
    name: "Billing API",
    access: makeAccess({ installation_policy: "REQUIRED" }),
  });
  let failing = false;
  const fetchMock = mockFetch({
    "/api/integrations": () =>
      failing ? new Response(null, { status: 503 }) : [required, other],
    "PUT /api/integrations/1/connection": () => {
      failing = true;
      return { state: "connected", reason: null };
    },
  });

  render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  await user.click(
    within(gate).getByRole("button", { name: "Connect Reports API" })
  );
  const modal = await screen.findByRole("dialog", {
    name: /^Connect Reports API/,
  });
  await user.type(within(modal).getByLabelText(/Token/), "secret");
  await user.click(within(modal).getByRole("button", { name: "Connect" }));

  await waitFor(() =>
    expect(
      fetchMock.mock.calls.filter(([url]) =>
        String(url).endsWith("/api/integrations")
      ).length
    ).toBeGreaterThan(1)
  );
  expect(screen.getByRole("dialog", { name: copy.title })).toBeInTheDocument();
});

test("a row that needs a reconnect says why", async () => {
  mockFetch({
    "/api/integrations": [
      {
        ...required,
        status: { state: "needs_reconnect", reason: "The key expired." },
      },
    ],
  });

  render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  expect(within(gate).getByText("The key expired.")).toBeInTheDocument();
});

test("nothing renders when no integration blocks the user", async () => {
  const notRequired = makeMemberIntegration({
    id: 2,
    access: makeAccess({ installation_policy: "DEFAULT" }),
  });
  const adminOnly = makeMemberIntegration({
    id: 3,
    auth_mode: "shared",
    access: makeAccess({ installation_policy: "REQUIRED" }),
  });
  const fetchMock = mockFetch({
    "/api/integrations": [notRequired, adminOnly],
  });

  render(<RequiredIntegrationGate />);

  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.queryByText(copy.title)).not.toBeInTheDocument();
});

test("the gate lists exactly the integrations whose card asks to sign in", async () => {
  const list = [
    makeMemberIntegration({
      id: 1,
      name: "Personal",
      access: makeAccess({ installation_policy: "REQUIRED" }),
    }),
    makeMemberIntegration({
      id: 2,
      name: "Optional",
      access: makeAccess({ installation_policy: "DEFAULT" }),
    }),
    makeMemberIntegration({
      id: 3,
      name: "Organization",
      auth_mode: "shared",
      status: { state: "needs_reconnect", reason: "Expired" },
      access: makeAccess({ installation_policy: "REQUIRED" }),
    }),
    makeMemberIntegration({
      id: 4,
      name: "Hidden",
      access: makeAccess({
        installation_policy: "REQUIRED",
        state: "no_access",
      }),
    }),
    makeMemberIntegration({
      id: 5,
      name: "Expired key",
      auth_method: "api_key",
      status: { state: "needs_reconnect", reason: "Expired" },
      access: makeAccess({ installation_policy: "REQUIRED" }),
    }),
  ];
  mockFetch({ "/api/integrations": list });

  render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  for (const integration of list)
    expect(within(gate).queryByText(integration.name) !== null).toBe(
      integrationInstallState(integration) === "requiredSignIn"
    );
  expect(within(gate).getByText("Personal")).toBeInTheDocument();
  expect(within(gate).getByText("Expired key")).toBeInTheDocument();
});

test("a failed read does not block the user", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": () => new Response(null, { status: 500 }),
  });

  render(<RequiredIntegrationGate />);

  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("a member who cancels a connect stays at the gate, with no way past it", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockFetch({ "/api/integrations": () => [required] });

  const { unmount } = render(<RequiredIntegrationGate />);

  const gate = await screen.findByRole("dialog", { name: copy.title });
  const connect = within(gate).getByRole("button", {
    name: "Connect Reports API",
  });
  await user.click(connect);
  await screen.findByRole("dialog", { name: /^Connect Reports API/ });
  await user.keyboard("{Escape}");
  await waitFor(() => expect(connect).toBeEnabled());

  expect(
    within(gate)
      .getAllByRole("button")
      .map((button) => button.textContent)
  ).toEqual(["Connect", copy.continue, copy.signOut]);
  expect(
    within(gate).getByRole("button", { name: copy.continue })
  ).toBeDisabled();
  expect(window.sessionStorage).toHaveLength(0);

  unmount();
  render(<RequiredIntegrationGate />);
  expect(
    await screen.findByRole("dialog", { name: copy.title })
  ).toBeInTheDocument();
});
