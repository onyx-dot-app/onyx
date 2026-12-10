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
import {
  makeDetail,
  mockFetch,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberAction,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import CustomizeIntegrationPage from "@/sections/customize/CustomizeIntegrationPage";
import type {
  IntegrationSharesView,
  McpApp,
  MemberIntegration,
} from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";

const copy = messages.customize.integrationPage;
const menuCopy = messages.integrations.menu;
const stateCopy = messages.customize.catalog.state;
const connectionCopy = messages.plugins.member.connection;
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

test("shows the status, Connect and the admin setting of each action", async () => {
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
          key: "list_issues",
          display_name: "List issues",
          effective_admin_policy: "allow",
        }),
        makeMemberAction({
          key: "update_issue",
          display_name: "Update issue",
          effective_admin_policy: "ask",
        }),
      ],
    },
  });
  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeVisible();
  expect(screen.getByText("Not connected")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Disconnect Linear" })
  ).not.toBeInTheDocument();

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

test("Connect turns on an integration that needs no sign-in", async () => {
  const fetchMock = open(
    makeMemberIntegration({
      auth_mode: "shared",
      status: connected,
      access: makeAccess({ user_choice: null, user_enabled: false }),
    }),
    { "PUT /api/integrations/1/enabled": makeMemberIntegration() }
  );
  const success = jest.spyOn(toast, "success");
  await user().click(
    await screen.findByRole("button", { name: "Connect Linear" })
  );
  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", "/api/integrations/1/enabled")
    ).toEqual({ enabled: true })
  );
  await waitFor(() =>
    expect(success).toHaveBeenCalledWith(
      connectionCopy.connected.replace("{name}", "Linear")
    )
  );
});
test("a connected Required integration shows its badge and no Disconnect", async () => {
  open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({ state: "connected", reason: null, required: true }),
    })
  );
  expect(await screen.findByText(stateCopy.required)).toBeVisible();
  expect(screen.getByText("Connected")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Disconnect Linear" })
  ).not.toBeInTheDocument();
});
test("an integration that is not available shows the reason and no Connect", async () => {
  open(
    makeMemberIntegration({
      auth_mode: "shared",
      access: makeAccess({
        state: "not_available",
        reason: "not_set_up",
        user_enabled: false,
      }),
    })
  );
  expect(await screen.findByText("Not available")).toBeVisible();
  expect(screen.getByText("Ask your admin to set this up.")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Connect Linear" })
  ).not.toBeInTheDocument();
});
test("an integration with no access shows the reason and the owner, and no actions", async () => {
  open(
    makeMemberIntegration({
      access: makeAccess({
        state: "not_available",
        reason: "no_access",
        user_enabled: false,
        owner_email: "ana@example.com",
        shared_with_everyone: false,
      }),
    })
  );
  expect(await screen.findByText("Ask your admin for access.")).toBeVisible();
  expect(screen.getByText("ana@example.com")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Connect Linear" })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("tab", { name: copy.tabs.actions })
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
      state: "not_available",
      reason: "no_access",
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

test("Overview of an app of the catalog lists its products, not a server URL", async () => {
  const product = {
    url: "https://mcp.example.com/mcp",
    default_on: true,
    allowed: true,
    reason: null,
  };
  open(makeMemberIntegration({ id: 4, name: "Google", server_url: null }), {
    "/api/integrations/mcp-apps": [
      {
        key: "google",
        name: "Google",
        description: "",
        needs_oauth_client: true,
        onyx_client_available: false,
        redirect_uri: "https://onyx.example.com/oauth/callback",
        console_url: null,
        setup_steps: [],
        apis_to_enable: [],
        enable_command: null,
        access: { state: "not_connected", reason: "never_connected" },
        can_set_up: false,
        integration_id: 4,
        products: [
          { ...product, key: "drive", name: "Google Drive" },
          { ...product, key: "gmail", name: "Gmail" },
        ],
      } satisfies McpApp,
    ],
  });

  expect(await screen.findByText(copy.overview.products)).toBeVisible();
  expect(screen.getByText("Google Drive and Gmail")).toBeVisible();
  expect(screen.queryByText(copy.overview.url)).not.toBeInTheDocument();
});

test("Disconnect shows after the API key form connects", async () => {
  const integration = makeMemberIntegration({
    id: 2,
    name: "Reports API",
    auth_method: "api_key",
    credential_fields: [{ key: "token", label: "API Token", secret: true }],
  });
  let state: MemberIntegration["status"]["state"] = "not_connected";
  open(integration, {
    // The server reports the integration connected once the user signs in.
    "/api/integrations": () => [
      {
        ...integration,
        status: { state, reason: null },
        access: makeAccess(
          state === "connected" ? { state, reason: null } : {}
        ),
      },
    ],
    "PUT /api/integrations/2/connection": () => {
      state = "connected";
      return { state, reason: null };
    },
  });
  const u = user();
  const connect = await screen.findByRole("button", {
    name: "Connect Reports API",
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
    await screen.findByRole("button", { name: "Disconnect Reports API" })
  ).toBeVisible();
});
test("closing the API key form of an integration that is on leaves it on", async () => {
  const fetchMock = open(
    makeMemberIntegration({
      id: 2,
      name: "Reports API",
      auth_method: "api_key",
      credential_fields: [{ key: "token", label: "API Token", secret: true }],
      status: { state: "needs_reconnect", reason: null },
      access: makeAccess({ reason: "sign_in_expired" }),
    }),
    { "PUT /api/integrations/2/enabled": {} }
  );
  const u = user();
  await u.click(
    await screen.findByRole("button", { name: "Connect Reports API" })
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

test("an expired sign-in shows its reason and Connect", async () => {
  open(
    makeMemberIntegration({
      status: { state: "needs_reconnect", reason: "The token expired." },
      access: makeAccess({ reason: "sign_in_expired" }),
    })
  );
  expect(await screen.findByText("Your sign-in expired.")).toBeVisible();
  expect(screen.getByText("Not connected")).toBeVisible();
  expect(screen.getByRole("button", { name: "Connect Linear" })).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Disconnect Linear" })
  ).not.toBeInTheDocument();
});

test("a revoked sign-in shows the service's words from a named button", async () => {
  open(
    makeMemberIntegration({
      access: makeAccess({
        reason: "sign_in_revoked",
        message: "The token was revoked.",
      }),
    })
  );
  const line = (await screen.findByText("Your sign-in was revoked."))
    .parentElement;
  if (!line) throw new Error("No reason line");
  const trigger = within(line).getByRole("button", {
    name: "The token was revoked.",
  });
  act(() => trigger.focus());
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "The token was revoked."
  );
});
test("an organization sign-in that an admin must fix shows the reason and no Connect", async () => {
  open(
    makeMemberIntegration({
      auth_mode: "shared",
      status: { state: "needs_reconnect", reason: "The token expired." },
      access: makeAccess({
        state: "not_available",
        reason: "organization_not_connected",
      }),
    })
  );
  expect(await screen.findByText("Ask your admin to fix this.")).toBeVisible();
  expect(screen.getByText("Not available")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: /^(Connect|Disconnect) Linear$/ })
  ).not.toBeInTheDocument();
});
test("a Required integration that needs the user's sign-in keeps its badge and offers Connect", async () => {
  open(makeMemberIntegration({ access: makeAccess({ required: true }) }));
  expect(await screen.findByText(stateCopy.required)).toBeVisible();
  expect(screen.getByText("Not connected")).toBeVisible();
  expect(screen.getByRole("button", { name: "Connect Linear" })).toBeVisible();
});
test("the access mode shows once, in the Sign-in fact, with its tip", async () => {
  open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({ state: "connected", reason: null }),
    })
  );
  const line = (await screen.findByText("Connected")).closest("p");
  if (!line) throw new Error("No status line");
  expect(line).toHaveTextContent(/^Connected$/);
  const triggers = screen.getAllByRole("button", {
    name: messages.integrations.accessMode.individual.label,
  });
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
    await screen.findByRole("button", { name: "Connect Linear" })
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
    ).toEqual({ actions: { create_issue: "allow" } })
  );
});

const ownPrivate = makeMemberIntegration({
  status: connected,
  access: makeAccess({
    state: "connected",
    reason: null,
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

test("an integration of everyone has Disconnect as its button and no menu", async () => {
  open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({
        state: "connected",
        reason: null,
        can_manage: true,
      }),
    })
  );
  expect(
    await screen.findByRole("button", { name: "Disconnect Linear" })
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
    "PUT /api/admin/integrations/1/availability": makeDetail(),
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
      requestBody(fetchMock, "PUT", "/api/admin/integrations/1/availability")
    ).toEqual({ state: "available" })
  );
  await waitFor(() =>
    expect(success).toHaveBeenCalledWith(
      menuCopy.publish.done.replace("{name}", "Linear")
    )
  );
});

test("Disconnect sends one request that turns the integration off and removes the user's sign-in", async () => {
  const fetchMock = open(
    makeMemberIntegration({
      status: connected,
      access: makeAccess({ state: "connected", reason: null }),
    }),
    {
      "DELETE /api/integrations/1/connection": makeMemberIntegration(),
    }
  );
  await user().click(
    await screen.findByRole("button", { name: "Disconnect Linear" })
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
  expect(fetchMock).not.toHaveBeenCalledWith(
    "/api/integrations/1/enabled",
    expect.anything()
  );
});
