import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import RequiredIntegrationGate from "@/sections/integrations/RequiredIntegrationGate";
import type { MemberIntegration } from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

const copy = messages.integrations.requiredGate;
const CONNECTED = "Connected";
let mockIsAdmin = false;

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: "user-1", is_anonymous_user: false },
    isAdmin: mockIsAdmin,
    permissions: [],
    adminCapabilities: [],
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
  access: makeAccess({ installation_policy: "REQUIRED", required: true }),
});
const connected: MemberIntegration = {
  ...required,
  status: {
    state: "connected",
    reason: null,
    uses_organization_connection: false,
  },
  access: makeAccess({
    installation_policy: "REQUIRED",
    required: true,
    state: "connected",
    reason: null,
  }),
};

afterEach(() => {
  jest.restoreAllMocks();
  mockIsAdmin = false;
});

const APP = "The app";

/** The gate around a stand-in for the app. */
function Gate() {
  return (
    <RequiredIntegrationGate>
      <p data-main-container="">{APP}</p>
    </RequiredIntegrationGate>
  );
}

function progress(connected: number, total: number) {
  return copy.progress
    .replace("{connected}", String(connected))
    .replace("{total}", String(total));
}

test("the gate shows in place of the app, and the app comes back after Continue", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  let list = [required];
  mockFetch({
    "/api/integrations": () => list,
    "PUT /api/integrations/1/connection": () => {
      list = [connected];
      return { state: "connected", reason: null };
    },
  });

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
  expect(screen.queryByText(APP)).not.toBeInTheDocument();

  await user.click(
    within(gate).getByRole("button", { name: "Connect Reports API" })
  );
  const modal = await screen.findByRole("dialog", {
    name: /^Connect Reports API/,
  });
  // No content area is in the document, so the key form centers on the screen.
  expect(document.querySelector("[data-main-container]")).toBeNull();
  await user.type(within(modal).getByLabelText(/Token/), "secret{Enter}");

  const next = within(gate).getByRole("button", { name: copy.continue });
  await waitFor(() => expect(next).toBeEnabled());
  expect(screen.queryByText(APP)).not.toBeInTheDocument();
  await user.click(next);
  expect(await screen.findByText(APP)).toBeInTheDocument();
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
});

test("the gate takes the focus from the app that it replaces", async () => {
  mockFetch({ "/api/integrations": [required] });

  render(
    <RequiredIntegrationGate>
      <input aria-label="Message" />
    </RequiredIntegrationGate>
  );
  screen.getByLabelText("Message").focus();

  const gate = await screen.findByRole("main", { name: copy.title });
  await waitFor(() =>
    expect(gate).toContainElement(document.activeElement as HTMLElement)
  );
});

test("the app shows while no integration blocks", async () => {
  const fetchMock = mockFetch({ "/api/integrations": [connected] });

  render(<Gate />);

  expect(screen.getByText(APP)).toBeInTheDocument();
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
  expect(screen.getByText(APP)).toBeInTheDocument();
});

test("a required Onyx login that only a new Onyx sign-in fixes does not block the app", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": [
      {
        ...required,
        auth_method: "onyx_login",
        status: {
          state: "needs_reconnect",
          reason: "Sign in to Onyx again to use Reports API.",
        },
        access: { ...required.access, reason: "sign_in_expired" },
      },
    ],
  });

  render(<Gate />);

  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
  expect(screen.getByText(APP)).toBeInTheDocument();
});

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

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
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
  expect(within(gate).getByText(CONNECTED)).toBeInTheDocument();
  expect(within(gate).getByText(progress(1, 1))).toBeInTheDocument();
  await waitFor(() => expect(next).toHaveFocus());
  expect(within(gate).getByText("Reports API")).toBeInTheDocument();

  await user.click(next);
  await waitFor(() =>
    expect(
      screen.queryByRole("main", { name: copy.title })
    ).not.toBeInTheDocument()
  );
});

test("a row that stops being required without a connection leaves the gate", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const other = makeMemberIntegration({
    id: 2,
    name: "Billing API",
    access: makeAccess({ installation_policy: "REQUIRED", required: true }),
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

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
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
  expect(within(gate).getAllByText(CONNECTED)).toHaveLength(1);
});

test("an admin has no way past the gate, and has a link to the Admin Panel", async () => {
  mockIsAdmin = true;
  mockFetch({ "/api/integrations": [required] });

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
  expect(within(gate).getByText(copy.adminDescription)).toBeInTheDocument();
  expect(
    within(gate).getByRole("button", { name: copy.continue })
  ).toBeDisabled();
  expect(
    within(gate).getByRole("link", { name: copy.adminPanel })
  ).toHaveAttribute("href", "/admin/integrations");
});

test("a member has no link to the Admin Panel", async () => {
  mockFetch({ "/api/integrations": [required] });

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
  expect(
    within(gate).queryByRole("link", { name: copy.adminPanel })
  ).not.toBeInTheDocument();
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

  const { unmount } = render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
  await user.click(
    within(gate).getByRole("button", { name: "Connect Reports API" })
  );
  const modal = await screen.findByRole("dialog", {
    name: /^Connect Reports API/,
  });
  await user.type(within(modal).getByLabelText(/Token/), "secret");
  await user.click(within(modal).getByRole("button", { name: "Connect" }));
  await within(gate).findByText(CONNECTED);
  await user.click(within(gate).getByRole("button", { name: copy.continue }));
  await waitFor(() =>
    expect(
      screen.queryByRole("main", { name: copy.title })
    ).not.toBeInTheDocument()
  );

  unmount();
  list = [required];
  render(<Gate />);
  expect(
    await screen.findByRole("main", { name: copy.title })
  ).toBeInTheDocument();
});

test("a failed refresh keeps the gate open", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const other = makeMemberIntegration({
    id: 2,
    name: "Billing API",
    access: makeAccess({ installation_policy: "REQUIRED", required: true }),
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

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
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
  expect(screen.getByRole("main", { name: copy.title })).toBeInTheDocument();
});

test("a row whose sign-in expired says why", async () => {
  mockFetch({
    "/api/integrations": [
      {
        ...required,
        status: { state: "needs_reconnect", reason: "The key expired." },
        access: { ...required.access, reason: "sign_in_expired" },
      },
    ],
  });

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
  expect(within(gate).getByText("Your sign-in expired.")).toBeInTheDocument();
  expect(
    within(gate).getByRole("button", { name: "Reconnect Reports API" })
  ).toBeInTheDocument();
});

test("nothing renders when no integration blocks the user", async () => {
  const notRequired = makeMemberIntegration({ id: 2 });
  const requiredConnected = makeMemberIntegration({
    id: 3,
    auth_mode: "shared",
    access: makeAccess({
      installation_policy: "REQUIRED",
      required: true,
      state: "connected",
      reason: null,
    }),
  });
  const fetchMock = mockFetch({
    "/api/integrations": [notRequired, requiredConnected],
  });

  render(<Gate />);

  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
  expect(screen.queryByText(copy.title)).not.toBeInTheDocument();
});

test("the gate lists each required integration that the user can connect", async () => {
  mockFetch({
    "/api/integrations": [
      makeMemberIntegration({
        id: 1,
        name: "Personal",
        access: makeAccess({ installation_policy: "REQUIRED", required: true }),
      }),
      makeMemberIntegration({ id: 2, name: "Optional" }),
      makeMemberIntegration({
        id: 3,
        name: "Organization",
        auth_mode: "shared",
        access: makeAccess({
          installation_policy: "REQUIRED",
          required: true,
          state: "connected",
          reason: null,
        }),
      }),
      makeMemberIntegration({
        id: 4,
        name: "Hidden",
        access: makeAccess({
          installation_policy: "REQUIRED",
          required: true,
          state: "not_available",
          reason: "organization_not_connected",
        }),
      }),
      makeMemberIntegration({
        id: 5,
        name: "Expired key",
        auth_method: "api_key",
        status: {
          state: "needs_reconnect",
          reason: "Expired",
          uses_organization_connection: false,
        },
        access: makeAccess({
          installation_policy: "REQUIRED",
          required: true,
          reason: "sign_in_expired",
        }),
      }),
    ],
  });

  render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
  expect(
    within(gate)
      .getAllByRole("group")
      .map((row) => row.getAttribute("aria-label"))
  ).toEqual(["Personal", "Expired key"]);
});

test("a failed read does not block the user", async () => {
  const fetchMock = mockFetch({
    "/api/integrations": () => new Response(null, { status: 500 }),
  });

  render(<Gate />);

  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
});

test("a member who cancels a connect stays at the gate, with no way past it", async () => {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  mockFetch({ "/api/integrations": () => [required] });

  const { unmount } = render(<Gate />);

  const gate = await screen.findByRole("main", { name: copy.title });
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
  render(<Gate />);
  expect(
    await screen.findByRole("main", { name: copy.title })
  ).toBeInTheDocument();
});
