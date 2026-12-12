import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberAction,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import { useSWRConfig } from "swr";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import type {
  IntegrationSharesView,
  MemberIntegration,
} from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";

const copy = messages.customize.integrationPage;
const menuCopy = messages.integrations.menu;
const stateCopy = messages.customize.catalog.state;
const shareCopy = messages.integrations.share;
const AUTHORIZATION_URL = "https://linear.app/oauth/authorize?state=attempt-1";
const mockLoadPage = jest.fn();
let mockGlobalHolder = false;

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  loadPage: (url: string) => mockLoadPage(url),
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockGlobalHolder,
    isScopedManager: false,
  }),
}));

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

function open(
  integration: MemberIntegration,
  extra: Record<string, unknown> = {}
) {
  window.history.replaceState(
    null,
    "",
    `/app/customize/integrations/${integration.id}`
  );
  const fetchMock = mockFetch({
    "/api/integrations": [integration],
    ...extra,
  });
  render(<CustomizeIntegrationPage integrationId={integration.id} />);
  return fetchMock;
}

const connected = { state: "connected", reason: null } as const;

afterEach(() => {
  jest.restoreAllMocks();
  mockLoadPage.mockClear();
  mockGlobalHolder = false;
});

test("shows the status, Install and the admin setting of each action", async () => {
  open(makeMemberIntegration(), {
    "/api/action-policies/integration/1": {
      users_can_save_always_allow: false,
      actions: [
        makeMemberAction({
          key: "create_issue",
          display_name: "Create issue",
          effective_admin_policy: "blocked",
        }),
        makeMemberAction({
          id: 2,
          key: "list_issues",
          display_name: "List issues",
          effective_admin_policy: "allow",
        }),
        makeMemberAction({
          id: 3,
          key: "update_issue",
          display_name: "Update issue",
          effective_admin_policy: "ask",
        }),
      ],
    },
  });
  expect(
    await screen.findByRole("button", { name: "Install Linear" })
  ).toBeVisible();
  expect(screen.queryByText("Not installed")).not.toBeInTheDocument();
  expect(screen.queryByText(/Not connected/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Install Linear" })).toBeVisible();

  await user().click(
    await screen.findByRole("tab", { name: copy.tabs.actions })
  );
  expect(await screen.findByText("List issues")).toBeVisible();
  const pressed = (name: string) =>
    within(screen.getByRole("group", { name: `How ${name} runs` }))
      .getAllByRole("button")
      .filter((button) => button.getAttribute("aria-pressed") === "true")
      .map((button) => button.getAttribute("aria-label"));
  expect(pressed("List issues")).toEqual(["Allow"]);
  expect(pressed("Update issue")).toEqual(["Ask"]);
  expect(screen.queryByText("Create issue")).not.toBeInTheDocument();
  expect(screen.getByText("1 action is blocked by your admin.")).toBeVisible();
  expect(screen.queryByRole("switch")).not.toBeInTheDocument();
});

test("an integration the user cannot see says it is not available, under the list's crumb", async () => {
  window.history.replaceState(null, "", "/app/customize/integrations/9");
  mockFetch({ "/api/integrations": [makeMemberIntegration()] });
  render(<CustomizeIntegrationPage integrationId={9} />);
  expect(
    await screen.findByText(
      "This integration is not available to you, or it was removed."
    )
  ).toBeVisible();
  expect(
    screen.getByRole("link", { name: messages.customize.tabs.integrations })
  ).toHaveAttribute("href", "/app/customize/integrations");
});

test("the Actions tab shows only for an integration with actions", async () => {
  open(makeMemberIntegration(), {
    "/api/action-policies/integration/1": {
      users_can_save_always_allow: false,
      actions: [],
    },
  });
  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toBeVisible();
  await waitFor(() =>
    expect(
      screen.queryByRole("tab", { name: copy.tabs.actions })
    ).not.toBeInTheDocument()
  );
});

test("the Actions tab shows its error and Retry when the actions fail to load", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/1?tab=actions"
  );
  mockFetch({
    "/api/integrations": [makeMemberIntegration()],
    "/api/action-policies/integration/1": () =>
      new Response("{}", { status: 500 }),
  });
  render(<CustomizeIntegrationPage integrationId={1} />);

  expect(
    await screen.findByRole("tab", { name: copy.tabs.actions })
  ).toBeVisible();
  expect(
    await screen.findByText(messages.plugins.member.alwaysAllow.loadFailed)
  ).toBeVisible();
  expect(
    screen.getByRole("button", {
      name: messages.plugins.member.alwaysAllow.retry.label,
    })
  ).toBeVisible();
});

test("the member installs an integration", async () => {
  const fetchMock = open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({
        state: "turn_on",
        user_choice: null,
        user_enabled: false,
      }),
    }),
    { "PUT /api/integrations/1/enabled": makeMemberIntegration() }
  );
  await user().click(
    await screen.findByRole("button", { name: "Install Linear" })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", "/api/integrations/1/enabled")
    ).toEqual({ enabled: true })
  );
});

test("a Required integration cannot be uninstalled; its menu offers Disconnect", async () => {
  open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({ state: "on", installation_policy: "REQUIRED" }),
    })
  );
  expect(await screen.findByText(stateCopy.required)).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Uninstall Linear" })
  ).not.toBeInTheDocument();
  await user().click(
    screen.getByRole("button", {
      name: menuCopy.label.replace("{name}", "Linear"),
    })
  );
  expect(
    await screen.findByRole("menuitem", { name: menuCopy.disconnect })
  ).toBeVisible();
});

test("a member who calls with the organization account sees the shared account and no Disconnect", async () => {
  open(
    makeMemberIntegration({
      auth_method: "api_key",
      status: { ...connected, uses_organization_connection: true },
      access: makeAccess({
        state: "on",
        installation_policy: "REQUIRED",
        user_choice: null,
      }),
    })
  );
  const accessMode = messages.integrations.accessMode;
  expect(
    await screen.findByText(
      messages.customize.integrations.row.status.forOrganization
    )
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: accessMode.shared.label })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: accessMode.individual.label })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", {
      name: menuCopy.label.replace("{name}", "Linear"),
    })
  ).not.toBeInTheDocument();
});

test("an integration that waits for setup is not Required yet", async () => {
  open(
    makeMemberIntegration({
      status: { state: "not_set_up", reason: null },
      access: makeAccess({ installation_policy: "REQUIRED", can_manage: true }),
    })
  );
  expect(
    await screen.findByText(messages.customize.integrations.row.status.notSetUp)
  ).toBeVisible();
  expect(screen.queryByText(stateCopy.required)).not.toBeInTheDocument();
});

test("an integration with no access shows the reason and the owner", async () => {
  open(
    makeMemberIntegration({
      access: makeAccess({
        state: "no_access",
        user_enabled: false,
        owner_email: "ana@example.com",
        shared_with_everyone: false,
      }),
    })
  );
  expect(
    await screen.findByText(
      "No access: ana@example.com has not shared it with you."
    )
  ).toBeVisible();
  expect(
    screen.getByText(messages.customize.integrations.row.status.off)
  ).toBeVisible();
  expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("heading", {
      name: messages.plugins.member.alwaysAllow.title,
    })
  ).not.toBeInTheDocument();
});

test("Overview shows the description beside the facts, as a skill page does", async () => {
  open(
    makeMemberIntegration({
      description: "Tracks issues.",
      access: makeAccess({
        owner_email: "ana@example.com",
        shared_with_everyone: false,
      }),
    })
  );
  const description = await screen.findByText("Tracks issues.");
  expect(description).toBeVisible();
  expect(screen.getByText(messages.customize.detail.description)).toBeVisible();
  // The facts show at once, with no Advanced fold, and the header holds no
  // second copy of the description.
  expect(screen.getByText(copy.overview.type)).toBeVisible();
  expect(screen.getByText(copy.overview.owner)).toBeVisible();
  expect(screen.getByText("ana@example.com")).toBeVisible();
  expect(screen.getAllByText("Tracks issues.")).toHaveLength(1);
  expect(
    screen.queryByRole("button", { name: "Advanced" })
  ).not.toBeInTheDocument();
});

test("Overview shows the ready-made app's description when the integration has none", async () => {
  open(makeMemberIntegration({ description: null, preset_id: "LINEAR" }));
  expect(
    await screen.findByText(
      messages.customize.integrations.presetDescriptions.LINEAR
    )
  ).toBeVisible();
});

test("Overview of a custom integration with no description shows its kind and host", async () => {
  open(makeMemberIntegration({ description: null }));
  expect(await screen.findByText("MCP · mcp.linear.app")).toBeVisible();
});

test.each([
  {
    who: "You for the user's own integration of the organization",
    access: { is_owner: true, shared_with_everyone: true },
    owner: copy.overview.you,
  },
  {
    who: "Organization for an integration of the organization",
    access: { shared_with_everyone: true },
    owner: copy.overview.organization,
  },
  {
    who: "no owner when the server hides it",
    access: {
      state: "no_access",
      owner_email: null,
      shared_with_everyone: false,
    },
    owner: null,
  },
] as const)("Overview names as owner $who", async ({ access, owner }) => {
  open(makeMemberIntegration({ access: makeAccess(access) }));
  await screen.findByText(copy.overview.type);
  if (owner === null) {
    expect(screen.queryByText(copy.overview.owner)).not.toBeInTheDocument();
    expect(
      screen.queryByText(copy.overview.organization)
    ).not.toBeInTheDocument();
  } else {
    expect(screen.getByText(copy.overview.owner)).toBeVisible();
    expect(screen.getByText(owner)).toBeVisible();
  }
});

test("Uninstall shows after the API key form connects", async () => {
  const integration = makeMemberIntegration({
    id: 2,
    name: "Reports API",
    auth_method: "api_key",
    credential_fields: [{ key: "token", label: "API Token", secret: true }],
  });
  let state: MemberIntegration["status"]["state"] = "not_connected";
  open(integration, {
    // The server reports the integration on once the user is signed in.
    "/api/integrations": () => [
      {
        ...integration,
        status: { state, reason: null },
        access: makeAccess({
          state: state === "connected" ? "on" : "sign_in",
        }),
      },
    ],
    "PUT /api/integrations/2/enabled": integration,
    "PUT /api/integrations/2/connection": () => {
      state = "connected";
      return { state, reason: null };
    },
  });
  const u = user();
  const connect = await screen.findByRole("button", {
    name: "Install Reports API",
  });
  await u.click(connect);
  const dialog = await screen.findByRole("dialog");
  await u.type(within(dialog).getByLabelText("API Token"), "secret-1");
  await u.click(
    within(dialog).getByRole("button", {
      name: messages.plugins.member.credentials.submit.label,
    })
  );
  expect(
    await screen.findByRole("button", { name: "Uninstall Reports API" })
  ).toBeVisible();
});

test("a cancel after a list refresh still rolls back the install", async () => {
  let refresh: () => Promise<unknown> = async () => undefined;
  function Refresher() {
    const { mutate } = useSWRConfig();
    refresh = () => mutate("/api/integrations");
    return null;
  }
  const integration = makeMemberIntegration({
    id: 2,
    name: "Reports API",
    auth_method: "api_key",
    credential_fields: [{ key: "token", label: "API Token", secret: true }],
    status: { state: "not_connected", reason: null },
    access: makeAccess({ state: "turn_on", user_enabled: false }),
  });
  let enabled = false;
  window.history.replaceState(null, "", "/app/customize/integrations/2");
  const fetchMock = mockFetch({
    "/api/integrations": () => [
      enabled
        ? {
            ...integration,
            access: makeAccess({ state: "sign_in", user_enabled: true }),
          }
        : integration,
    ],
    "PUT /api/integrations/2/enabled": (init?: RequestInit) => {
      enabled = JSON.parse(String(init?.body)).enabled;
      return integration;
    },
  });
  render(
    <>
      <CustomizeIntegrationPage integrationId={2} />
      <Refresher />
    </>
  );
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: "Install Reports API" })
  );
  await screen.findByRole("dialog");
  await act(async () => {
    await refresh();
  });
  await u.keyboard("{Escape}");

  await waitFor(() => expect(enabled).toBe(false));
  expect(
    fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/enabled"))
  ).toHaveLength(2);
});

test("a member who never signed in sees only Install", async () => {
  open(
    makeMemberIntegration({
      status: { state: "not_connected", reason: null },
    })
  );
  expect(
    await screen.findByRole("button", { name: "Install Linear" })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Uninstall Linear" })
  ).not.toBeInTheDocument();
});

test("closing the sign-in of an installed integration leaves it installed", async () => {
  const fetchMock = open(
    makeMemberIntegration({
      id: 2,
      name: "Reports API",
      auth_method: "api_key",
      credential_fields: [{ key: "token", label: "API Token", secret: true }],
      status: { state: "needs_reconnect", reason: null },
    }),
    { "PUT /api/integrations/2/enabled": {} }
  );
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: "Install Reports API" })
  );
  await screen.findByRole("dialog");
  await u.keyboard("{Escape}");
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
  );

  expect(
    fetchMock.mock.calls.some(([url]) => String(url).endsWith("/enabled"))
  ).toBe(false);
});

test("an expired sign-in says so in the status line, with its reason on hover, and only Install", async () => {
  open(
    makeMemberIntegration({
      status: { state: "needs_reconnect", reason: "The token expired." },
    })
  );
  const expired = await screen.findByText("Sign-in expired");
  const line = expired.closest("p") as HTMLElement;
  expect(line).toHaveTextContent("Sign-in expired · Install to sign in");
  // The server's reason is a tooltip, not a line under the title.
  expect(screen.queryByText("The token expired.")).not.toBeInTheDocument();
  await user().hover(
    within(line).getByRole("button", { name: "Why sign-in expired" })
  );
  expect(
    (await screen.findAllByText("The token expired.")).length
  ).toBeGreaterThan(0);
  expect(screen.getByRole("button", { name: "Install Linear" })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Uninstall Linear" })
  ).not.toBeInTheDocument();
});

test("an expired organization sign-in keeps Uninstall and waits for an admin", async () => {
  open(
    makeMemberIntegration({
      auth_mode: "shared",
      status: { state: "needs_reconnect", reason: "The token expired." },
    })
  );
  expect(
    await screen.findByRole("button", { name: "Uninstall Linear" })
  ).toBeVisible();
  expect(screen.getByText(/Waiting for an admin/)).toBeVisible();
  expect(screen.queryByText(/Install to sign in/)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Install Linear" })
  ).not.toBeInTheDocument();
});

test("an expired organization sign-in the member has not turned on offers Install and waits for an admin", async () => {
  open(
    makeMemberIntegration({
      auth_mode: "shared",
      status: { state: "needs_reconnect", reason: "The token expired." },
      access: makeAccess({ state: "turn_on" }),
    })
  );
  expect(
    await screen.findByRole("button", { name: "Install Linear" })
  ).toBeVisible();
  const line = screen.getByText("Sign-in expired").closest("p") as HTMLElement;
  expect(line).toHaveTextContent("Sign-in expired · Waiting for an admin");
  expect(screen.queryByText(/Install to sign in/)).not.toBeInTheDocument();
});

test("a Required integration that needs the user's sign-in keeps its badge and offers Sign in", async () => {
  open(
    makeMemberIntegration({
      status: { state: "not_connected", reason: null },
      access: makeAccess({ state: "sign_in", installation_policy: "REQUIRED" }),
    })
  );
  expect(await screen.findByText(stateCopy.required)).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Sign in to Linear" })
  ).toBeVisible();
  const line = screen.getByText("Not signed in").closest("p") as HTMLElement;
  expect(line).toHaveTextContent("Not signed in · Sign in to use it");
  expect(
    screen.queryByRole("button", { name: /^(Install|Uninstall) Linear$/ })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(messages.customize.integrations.row.status.off)
  ).not.toBeInTheDocument();
});

test("an Onyx login without single sign-on warns, with the server's reason on hover, and keeps Uninstall", async () => {
  const reason = "Sign in to Onyx with single sign-on to use Linear.";
  open(
    makeMemberIntegration({
      auth_method: "onyx_login",
      status: { state: "not_connected", reason },
      access: makeAccess({ state: "sign_in" }),
    })
  );
  const warning = await screen.findByText("Not signed in");
  const line = warning.closest("p") as HTMLElement;
  expect(line).toHaveTextContent(
    "Not signed in · Sign in to Onyx with single sign-on"
  );
  expect(
    screen.queryByText(messages.customize.integrations.row.status.forYou)
  ).not.toBeInTheDocument();
  await user().hover(
    within(line).getByRole("button", { name: "Why not signed in" })
  );
  expect((await screen.findAllByText(reason)).length).toBeGreaterThan(0);
  expect(
    screen.getByRole("button", { name: "Uninstall Linear" })
  ).toBeVisible();
});

test("a broken Onyx login says to sign in to Onyx again, with its reason on hover, and keeps Uninstall", async () => {
  open(
    makeMemberIntegration({
      auth_method: "onyx_login",
      status: {
        state: "needs_reconnect",
        reason: "Sign in to Onyx again to use Linear.",
      },
    })
  );
  const expired = await screen.findByText("Sign-in expired");
  const line = expired.closest("p") as HTMLElement;
  expect(line).toHaveTextContent("Sign-in expired · Sign in to Onyx again");
  expect(
    screen.queryByText("Sign in to Onyx again to use Linear.")
  ).not.toBeInTheDocument();
  await user().hover(within(line).getByRole("button"));
  expect(
    (await screen.findAllByText("Sign in to Onyx again to use Linear.")).length
  ).toBeGreaterThan(0);
  expect(
    screen.queryByText(messages.plugins.member.connection.askAdmin)
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Install Linear" })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Uninstall Linear" })
  ).toBeVisible();
  expect(screen.queryByText(/Waiting for an admin/)).not.toBeInTheDocument();
});

test("an expired sign-in's reason opens from the keyboard, from a named button", async () => {
  open(
    makeMemberIntegration({
      status: { state: "needs_reconnect", reason: "The token expired." },
    })
  );
  const line = (await screen.findByText(/Install to sign in/)).closest("p");
  if (!line) throw new Error("No status line");
  const trigger = within(line).getByRole("button", {
    name: "Why sign-in expired",
  });
  act(() => trigger.focus());
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "The token expired."
  );
});

test("the access mode shows once, in the Sign-in fact, with its tip", async () => {
  open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({ state: "on" }),
    })
  );
  const line = (await screen.findByText(/Installed for you/)).closest("p");
  if (!line) throw new Error("No status line");
  expect(line).toHaveTextContent(/^Installed for you$/);
  const triggers = screen.getAllByRole("button", { name: "Your own account" });
  expect(triggers).toHaveLength(1);
  act(() => triggers[0]?.focus());
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    messages.integrations.accessMode.individual.tooltip
  );
});

test("OAuth continues in this tab when the browser blocks the new tab", async () => {
  jest.spyOn(window, "open").mockReturnValue(null);
  open(makeMemberIntegration(), {
    "PUT /api/integrations/1/enabled": makeMemberIntegration(),
    "POST /api/integrations/1/oauth/start": {
      authorization_url: AUTHORIZATION_URL,
    },
  });
  await user().click(
    await screen.findByRole("button", { name: "Install Linear" })
  );
  await waitFor(() =>
    expect(mockLoadPage).toHaveBeenCalledWith(AUTHORIZATION_URL)
  );
});

test("each action offers Allow, Ask and Blocked", async () => {
  const policies = {
    users_can_save_always_allow: true,
    actions: [
      makeMemberAction(),
      makeMemberAction({
        id: 2,
        key: "list_issues",
        display_name: "List issues",
        read_only: true,
        effective_admin_policy: "allow",
      }),
    ],
  };
  const fetchMock = open(
    makeMemberIntegration({
      status: connected,
      users_can_save_always_allow: true,
    }),
    {
      "/api/action-policies/integration/1": policies,
      "PUT /api/action-policies/integration/1": {
        ...policies,
        actions: [
          { ...policies.actions[0], user_policy: "allow" },
          policies.actions[1],
        ],
      },
    }
  );
  await user().click(
    await screen.findByRole("tab", { name: copy.tabs.actions })
  );
  const choice = await screen.findByRole("group", {
    name: "How Create issue runs",
  });
  const allowed = screen.getByRole("group", { name: "How List issues runs" });
  for (const button of within(allowed).getAllByRole("button"))
    expect(button).toBeEnabled();
  await user().click(within(choice).getByRole("button", { name: "Allow" }));
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", "/api/action-policies/integration/1")
    ).toEqual({ actions: { 1: "allow" } })
  );
});

const ownPrivate = makeMemberIntegration({
  status: connected,
  access: makeAccess({
    state: "on",
    installation_policy: "NOT_AVAILABLE",
    owner_email: "me@example.com",
    is_owner: true,
    can_manage: true,
    shared_with_everyone: false,
  }),
});

async function openMenu() {
  await user().click(
    await screen.findByRole("button", {
      name: menuCopy.label.replace("{name}", "Linear"),
    })
  );
}

test("the owner shares a private integration with no permission choice", async () => {
  let stored: IntegrationSharesView = {
    integration_id: 1,
    user_shares: [{ user_id: "u2", email: "ana@example.com" }],
    group_shares: [],
  };
  const fetchMock = open(ownPrivate, {
    "/api/integrations/1/access": () => stored,
    "PUT /api/integrations/1/access": () => {
      stored = { integration_id: 1, user_shares: [], group_shares: [] };
      return stored;
    },
    "/api/users/shareable": [],
    "/api/settings": {},
  });
  const u = user();
  await openMenu();
  await u.click(await screen.findByRole("menuitem", { name: menuCopy.share }));
  const dialog = await screen.findByRole("dialog");
  await u.click(
    await within(dialog).findByRole("button", {
      name: "Remove ana@example.com",
    })
  );
  expect(within(dialog).queryByRole("combobox", { name: /permission/i })).toBe(
    null
  );
  await u.click(
    within(dialog).getByRole("button", { name: shareCopy.submit.label })
  );
  await waitFor(() =>
    expect(requestBody(fetchMock, "PUT", "/api/integrations/1/access")).toEqual(
      { user_ids: [], group_ids: [] }
    )
  );
});

test("an integration of everyone has Uninstall as its button and no menu", async () => {
  open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({ state: "on", can_manage: true }),
    })
  );
  expect(
    await screen.findByRole("button", { name: "Uninstall Linear" })
  ).toBeVisible();
  expect(
    screen.queryByRole("button", {
      name: menuCopy.label.replace("{name}", "Linear"),
    })
  ).not.toBeInTheDocument();
});

test("an organization-wide action manager publishes after the confirmation", async () => {
  mockGlobalHolder = true;
  const fetchMock = open(ownPrivate, {
    "PUT /api/admin/integrations/1/installation-policy": {
      installation_policy: "AVAILABLE",
    },
  });
  const success = jest.spyOn(toast, "success");
  const u = user();
  await openMenu();
  await u.click(
    await screen.findByRole("menuitem", { name: menuCopy.publish.label })
  );
  const dialog = await screen.findByRole("dialog");
  await u.click(
    within(dialog).getByRole("button", { name: menuCopy.publish.label })
  );
  await waitFor(() =>
    expect(
      requestBody(
        fetchMock,
        "PUT",
        "/api/admin/integrations/1/installation-policy"
      )
    ).toEqual({ installation_policy: "AVAILABLE" })
  );
  await waitFor(() =>
    expect(success).toHaveBeenCalledWith(
      menuCopy.publish.done.replace("{name}", "Linear")
    )
  );
});

test("Uninstall turns the integration off and removes the user's sign-in", async () => {
  const fetchMock = open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({ state: "on" }),
    }),
    {
      "PUT /api/integrations/1/enabled": makeMemberIntegration(),
      "DELETE /api/integrations/1/connection": { state: "not_connected" },
    }
  );
  await user().click(
    await screen.findByRole("button", { name: "Uninstall Linear" })
  );
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([url, init]) =>
          String(url).endsWith("/api/integrations/1/connection") &&
          init?.method === "DELETE"
      )
    ).toBe(true)
  );
  expect(requestBody(fetchMock, "PUT", "/api/integrations/1/enabled")).toEqual({
    enabled: false,
  });
});

test("lets a manager edit the integration description on Customize Overview", async () => {
  const detailCopyCommon = messages.customize.detail;
  let stored = makeMemberIntegration({
    description: null,
    access: makeAccess({ is_owner: true, can_manage: true }),
  });
  const fetchMock = open(stored, {
    "/api/integrations": () => [stored],
    "/api/admin/integrations": () => [],
    "PATCH /api/admin/integrations/1": (init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        description: string | null;
      };
      stored = { ...stored, description: body.description };
      return stored;
    },
  });
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: detailCopyCommon.addDescription })
  );
  const input = screen.getByRole("textbox", {
    name: detailCopyCommon.description,
  });
  expect(input).toHaveValue("");
  await u.type(input, "Team ticket tracker");
  await u.click(screen.getByRole("button", { name: detailCopyCommon.save }));
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PATCH", "/api/admin/integrations/1")
    ).toEqual({
      description: "Team ticket tracker",
    })
  );
  expect(await screen.findByText("Team ticket tracker")).toBeInTheDocument();
});

test("keeps a description draft across a tab switch", async () => {
  const detailCopy = messages.customize.detail;
  open(
    makeMemberIntegration({
      description: null,
      access: makeAccess({ is_owner: true, can_manage: true }),
    }),
    {
      "/api/action-policies/integration/1": {
        users_can_save_always_allow: false,
        actions: [makeMemberAction()],
      },
    }
  );
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: detailCopy.addDescription })
  );
  await u.type(
    screen.getByRole("textbox", { name: detailCopy.description }),
    "Team ticket tracker"
  );
  await u.click(await screen.findByRole("tab", { name: copy.tabs.actions }));
  await u.click(screen.getByRole("tab", { name: copy.tabs.overview }));
  expect(
    screen.getByRole("textbox", { name: detailCopy.description })
  ).toHaveValue("Team ticket tracker");
});

test("the next edit starts from the saved description when the refresh fails", async () => {
  const detailCopy = messages.customize.detail;
  const stored = makeMemberIntegration({
    description: null,
    access: makeAccess({ is_owner: true, can_manage: true }),
  });
  let saved = false;
  open(stored, {
    "/api/integrations": () =>
      saved ? new Response(null, { status: 500 }) : [stored],
    "PATCH /api/admin/integrations/1": () => {
      saved = true;
      return { ...stored, description: "Team ticket tracker" };
    },
  });
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: detailCopy.addDescription })
  );
  await u.type(
    screen.getByRole("textbox", { name: detailCopy.description }),
    "Team ticket tracker"
  );
  await u.click(screen.getByRole("button", { name: detailCopy.save }));
  await u.click(
    await screen.findByRole("button", { name: detailCopy.editDescription })
  );
  expect(
    screen.getByRole("textbox", { name: detailCopy.description })
  ).toHaveValue("Team ticket tracker");
});
