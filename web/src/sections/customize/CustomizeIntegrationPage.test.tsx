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
  CatalogIntegrationView,
  MemberIntegration,
} from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";

const copy = messages.customize.integrationPage;
const stateCopy = messages.customize.catalog.state;
const connectionCopy = messages.plugins.member.connection;
const AUTHORIZATION_URL = "https://linear.app/oauth/authorize?state=attempt-1";
const mockLoadPage = jest.fn();
let mockGlobalHolder = false;
let mockCreator = true;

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
  usePermissionAuthority: (permission: string) => ({
    isGlobalHolder:
      mockGlobalHolder || (permission === "create:integrations" && mockCreator),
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

const connected = {
  state: "connected",
  reason: null,
  uses_organization_connection: false,
} as const;

afterEach(() => {
  jest.restoreAllMocks();
  mockLoadPage.mockClear();
  mockGlobalHolder = false;
  mockCreator = true;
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
test.each([
  [true, true, false, true],
  [false, true, false, false],
  [true, false, false, false],
  [true, false, true, false],
  [true, true, true, true],
])(
  "Delete shows on the user's own private integration while the member route accepts it (private %s, can add %s, manages %s)",
  async (privateToYou, canAdd, manages, shown) => {
    mockCreator = canAdd;
    const integration = makeMemberIntegration({
      created_by_you: true,
      private_to_you: privateToYou,
    });
    // Customize is personal setup: a manager deletes on the member route too.
    const route = `/api/integrations/${integration.id}`;
    const fetchMock = open(
      {
        ...integration,
        access: { ...integration.access, can_manage: manages },
      },
      { [`DELETE ${route}`]: null }
    );
    await screen.findAllByText("Linear");
    const deleteButton = screen.queryByRole("button", { name: "Delete" });
    expect(deleteButton !== null).toBe(shown);
    if (!deleteButton) return;
    const u = user();
    await u.click(deleteButton);
    const dialog = within(await screen.findByRole("dialog"));
    await u.click(dialog.getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([url, init]) => String(url) === route && init?.method === "DELETE"
        )
      ).toBe(true)
    );
  }
);

test("Disconnect and the Delete icon button in the header have one size and different styles", async () => {
  open(
    makeMemberIntegration({
      created_by_you: true,
      private_to_you: true,
      status: connected,
      access: makeAccess({ state: "connected", reason: null }),
    })
  );
  const disconnect = await screen.findByRole("button", {
    name: "Disconnect Linear",
  });
  const remove = screen.getByRole("button", { name: "Delete" });
  const height = (button: HTMLElement) =>
    Array.from(button.classList).filter((name) => name.startsWith("h-"));
  expect(height(disconnect)).toEqual(height(remove));
  expect(disconnect).toHaveAttribute("data-interactive-variant", "default");
  expect(remove).toHaveAttribute("data-interactive-prominence", "tertiary");
  expect(remove).toHaveTextContent("");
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
    {
      "PUT /api/integrations/1/enabled": makeMemberIntegration({
        auth_mode: "shared",
        status: connected,
        access: makeAccess({ state: "connected", reason: null }),
      }),
    }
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
test("an integration with no access shows the reason, and no actions", async () => {
  open(
    makeMemberIntegration({
      access: makeAccess({
        state: "not_available",
        reason: "no_access",
        user_enabled: false,
      }),
    })
  );
  expect(await screen.findByText("Ask your admin for access.")).toBeVisible();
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
    })
  );
  const description = await screen.findByText("Tracks issues.");
  expect(description).toBeVisible();
  expect(screen.getByText(messages.customize.detail.description)).toBeVisible();
  // The facts show at once, with no Advanced fold, and the header holds no
  // second copy of the description.
  expect(screen.getByText(copy.overview.type)).toBeVisible();
  expect(screen.getAllByText("Tracks issues.")).toHaveLength(1);
  expect(
    screen.queryByRole("button", { name: "Advanced" })
  ).not.toBeInTheDocument();
});

test("Overview of an integration with no description says so, and hides the server from a user who did not add it", async () => {
  open(makeMemberIntegration({ description: null, created_by_you: false }));
  expect(
    await screen.findByText(messages.customize.detail.noDescription)
  ).toBeVisible();
  expect(screen.queryByText(/mcp\.linear\.app/)).not.toBeInTheDocument();
  expect(screen.queryByText(copy.overview.url)).not.toBeInTheDocument();
});

test("Overview shows the server to the user who added the integration", async () => {
  const integration = makeMemberIntegration({
    description: null,
    created_by_you: true,
    private_to_you: true,
  });
  open(integration);
  expect(await screen.findByText(copy.overview.url)).toBeVisible();
  expect(screen.getByText("https://mcp.linear.app/mcp")).toBeVisible();
});

test("Overview of a catalog integration names no product and no server", async () => {
  const product = {
    url: "https://mcp.example.com/mcp",
    default_on: true,
    allowed: true,
    reason: null,
  };
  open(
    makeMemberIntegration({
      id: 4,
      name: "Google",
      server_url: null,
      catalog_key: "google",
      products: [{ key: "gmail", name: "Gmail" }],
    }),
    {
      // The catalog entry has more products than the integration has on.
      "/api/integrations/catalog": [
        {
          key: "google",
          name: "Google",
          description: "",
          category: "productivity",
          needs_oauth_client: true,
          onyx_client_available: false,
          redirect_uri: "https://onyx.example.com/oauth/callback",
          console_url: null,
          apis_to_enable: [],
          setup_steps: [],
          enable_command: null,
          can_set_up: false,
          can_set_up_personally: false,
          products: [
            { ...product, key: "drive", name: "Google Drive" },
            { ...product, key: "gmail", name: "Gmail" },
          ],
        } satisfies CatalogIntegrationView,
      ],
    }
  );

  expect(await screen.findByText(copy.overview.type)).toBeVisible();
  expect(screen.queryByText("Gmail")).not.toBeInTheDocument();
  expect(screen.queryByText(/Google Drive/)).not.toBeInTheDocument();
  expect(screen.queryByText(copy.overview.url)).not.toBeInTheDocument();
});

test("an Onyx login without a working Onyx sign-in says to sign in with SSO, as an error, with no Connect", async () => {
  const sso =
    "This integration uses your single sign-on. Sign out of Onyx and sign in again with SSO to use it.";
  const serverReason =
    "Sign in to Onyx with single sign-on to use this integration.";
  open(
    makeMemberIntegration({
      auth_mode: "individual",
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
    }),
    {
      "/api/action-policies/integration/1": {
        users_can_save_always_allow: false,
        actions: [],
      },
    }
  );
  expect(await screen.findByText(sso)).toHaveClass("text-status-error-05");
  expect(screen.queryByText(serverReason)).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Connect Linear" })
  ).not.toBeInTheDocument();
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
      status: {
        state: "needs_reconnect",
        reason: null,
        uses_organization_connection: false,
      },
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
      status: {
        state: "needs_reconnect",
        reason: "The token expired.",
        uses_organization_connection: false,
      },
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
      status: {
        state: "needs_reconnect",
        reason: "The token expired.",
        uses_organization_connection: false,
      },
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
    name: messages.integrations.accessMode.yourAccount.label,
  });
  expect(triggers).toHaveLength(1);
  act(() => triggers[0]?.focus());
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    messages.integrations.accessMode.yourAccount.tooltip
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

test("a manager's integration has Disconnect as its button and Edit in its menu, to the admin page", async () => {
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
  await user().click(
    screen.getByRole("button", {
      name: messages.admin.integrations.detail.overview.menu,
    })
  );
  expect(
    await screen.findByRole("menuitem", {
      name: messages.customize.detail.edit,
    })
  ).toHaveAttribute("href", "/admin/integrations/1");
});

test.each([
  ["a member", false],
  // The owner changes a private integration here, on the member routes.
  ["the owner of a private integration", true],
])(
  "the page of %s who does not manage the integration has no menu",
  async (_, privateToYou) => {
    open(
      makeMemberIntegration({
        created_by_you: privateToYou,
        private_to_you: privateToYou,
        access: makeAccess({ can_manage: false }),
      })
    );
    await screen.findAllByText("Linear");
    expect(
      screen.queryByRole("button", {
        name: messages.admin.integrations.detail.overview.menu,
      })
    ).not.toBeInTheDocument();
  }
);

test("a manager who owns a private integration gets Delete and Edit", async () => {
  mockGlobalHolder = true;
  open(
    makeMemberIntegration({
      created_by_you: true,
      private_to_you: true,
      access: makeAccess({ can_manage: true }),
    }),
    { "/api/admin/integrations": [] }
  );
  expect(await screen.findByRole("button", { name: "Delete" })).toBeVisible();
  await user().click(
    screen.getByRole("button", {
      name: messages.admin.integrations.detail.overview.menu,
    })
  );
  expect(
    await screen.findByRole("menuitem", {
      name: messages.customize.detail.edit,
    })
  ).toHaveAttribute("href", "/admin/integrations/1");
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

test.each([
  ["a manager's integration given to others", true, true],
  ["an organization integration the user manages", false, true],
  ["an integration an admin shared", false, false],
])(
  "Customize offers no description edit on %s",
  async (_, createdByYou, manages) => {
    open(
      makeMemberIntegration({
        description: null,
        created_by_you: createdByYou,
        private_to_you: false,
        access: makeAccess({ can_manage: manages }),
      })
    );
    expect(
      await screen.findByText(messages.customize.detail.noDescription)
    ).toBeVisible();
    expect(
      screen.queryByRole("button", {
        name: messages.customize.detail.addDescription,
      })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: messages.customize.detail.editDescription,
      })
    ).not.toBeInTheDocument();
  }
);

test("a manager saves the description of their own private integration on the member route", async () => {
  const detailCopyCommon = messages.customize.detail;
  mockGlobalHolder = true;
  let stored = makeMemberIntegration({
    description: null,
    created_by_you: true,
    private_to_you: true,
    access: makeAccess({ can_manage: true }),
  });
  const fetchMock = open(stored, {
    "/api/integrations": () => [stored],
    "/api/admin/integrations": () => [],
    "PATCH /api/integrations/1": (init?: RequestInit) => {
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
  await u.type(
    screen.getByRole("textbox", { name: detailCopyCommon.description }),
    "Mine"
  );
  await u.click(screen.getByRole("button", { name: detailCopyCommon.save }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/integrations/1")).toEqual({
      description: "Mine",
    })
  );
  expect(
    fetchMock.mock.calls.some(
      ([url, init]) =>
        String(url).includes("/api/admin/") && init?.method === "PATCH"
    )
  ).toBe(false);
});

test.each([
  [
    "an admin shared it",
    true,
    false,
    "An admin shared this integration, so only an admin can change it.",
  ],
  [
    "the user cannot add integrations now",
    false,
    false,
    "You cannot add integrations now, so only an admin can change this integration.",
  ],
  [
    "a manager gave it to others",
    true,
    true,
    "This integration is given to other users. Change it in the Admin panel.",
  ],
])(
  "the user's own integration that they cannot change here says why: %s",
  async (_, canAdd, manages, note) => {
    mockCreator = canAdd;
    open(
      makeMemberIntegration({
        created_by_you: true,
        private_to_you: false,
        access: makeAccess({ can_manage: manages }),
      })
    );
    expect(await screen.findByText(note)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Delete" })
    ).not.toBeInTheDocument();
  }
);

test("the user's own private integration shows no note", async () => {
  open(makeMemberIntegration({ created_by_you: true, private_to_you: true }));
  await screen.findAllByText("Linear");
  expect(
    screen.queryByText(/only an admin can change/)
  ).not.toBeInTheDocument();
});

test("keeps a description draft across a tab switch", async () => {
  const detailCopy = messages.customize.detail;
  open(
    makeMemberIntegration({
      description: null,
      created_by_you: true,
      private_to_you: true,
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
    created_by_you: true,
    private_to_you: true,
  });
  let saved = false;
  open(stored, {
    "/api/integrations": () =>
      saved ? new Response(null, { status: 500 }) : [stored],
    "PATCH /api/integrations/1": () => {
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

test("the Actions tab shows after the first Connect, with no reload", async () => {
  let on = false;
  const integration = makeMemberIntegration({
    auth_mode: "none",
    auth_method: null,
    access: makeAccess({ user_choice: null, user_enabled: false }),
  });
  const now = () =>
    on
      ? {
          ...integration,
          status: connected,
          access: makeAccess({ state: "connected", reason: null }),
        }
      : integration;
  open(integration, {
    "/api/integrations": () => [now()],
    "PUT /api/integrations/1/enabled": () => {
      on = true;
      return now();
    },
    // The server lists the actions once the integration is on.
    "/api/action-policies/integration/1": () => ({
      users_can_save_always_allow: false,
      actions: on ? [makeMemberAction({ display_name: "List issues" })] : [],
    }),
  });
  await user().click(
    await screen.findByRole("button", { name: "Connect Linear" })
  );
  expect(
    await screen.findByRole("tab", { name: copy.tabs.actions })
  ).toBeVisible();
});

test("a key that the service refuses shows under the key field, and the form stays open", async () => {
  const integration = makeMemberIntegration({
    auth_method: "api_key",
    credential_fields: [{ key: "token", label: "API Token", secret: true }],
  });
  open(integration, {
    "PUT /api/integrations/1/connection": () =>
      new Response(JSON.stringify({ detail: "The service refused the key." }), {
        status: 400,
      }),
  });
  const failed = jest.spyOn(toast, "error");
  const u = user();
  await u.click(await screen.findByRole("button", { name: "Connect Linear" }));
  const dialog = await screen.findByRole("dialog");
  await u.type(within(dialog).getByLabelText("API Token"), "wrong");
  await u.click(
    within(dialog).getByRole("button", {
      name: messages.plugins.member.credentials.submit.label,
    })
  );
  expect(
    await within(dialog).findByText("The service refused the key.")
  ).toBeVisible();
  expect(screen.getByRole("dialog")).toBeVisible();
  expect(failed).not.toHaveBeenCalled();
});

test("a failed connect with no key field shows the error in the dialog", async () => {
  open(
    makeMemberIntegration({ auth_method: "api_key", credential_fields: [] }),
    {
      "PUT /api/integrations/1/connection": () =>
        new Response(JSON.stringify({ detail: "Linear did not answer." }), {
          status: 502,
        }),
    }
  );
  const u = user();
  await u.click(await screen.findByRole("button", { name: "Connect Linear" }));
  const dialog = await screen.findByRole("dialog");
  await u.click(
    within(dialog).getByRole("button", {
      name: messages.plugins.member.credentials.submit.label,
    })
  );

  expect(
    await within(dialog).findByText("Linear did not answer.")
  ).toBeVisible();
});

test.each([
  ["api_key", messages.integrations.accessMode.yourKey.label],
  ["oauth2", messages.integrations.accessMode.yourAccount.label],
] as const)(
  "a personal sign-in with %s says whose credential it uses",
  async (method, label) => {
    open(
      makeMemberIntegration({
        auth_method: method,
        created_by_you: true,
        private_to_you: true,
      })
    );
    expect(await screen.findByRole("button", { name: label })).toBeVisible();
  }
);

test("the user's own private integration has a Configuration tab that saves on the member route", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/1?tab=configuration"
  );
  const integration = makeMemberIntegration({
    created_by_you: true,
    private_to_you: true,
  });
  const fetchMock = mockFetch({
    "/api/integrations": [integration],
    "/api/action-policies/integration/1": {
      users_can_save_always_allow: false,
      actions: [],
    },
    "/api/integrations/1/configuration": makeDetail({
      can_manage: false,
      oauth_client: null,
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    "PATCH /api/integrations/1": makeDetail({ name: "My Linear" }),
  });
  render(<CustomizeIntegrationPage integrationId={1} />);
  const configuration = messages.admin.integrations.detail.configuration;

  const name = await screen.findByRole("textbox", { name: "Name" });
  // Organization settings stay in the Admin panel.
  expect(
    screen.queryByRole("switch", { name: configuration.alwaysAllow.title })
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("radio", { name: /everyone|organization|machine/i })
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("radio", { name: "Sign in with OAuth" })
  ).toHaveAttribute("aria-checked", "true");

  const u = user();
  await u.clear(name);
  await u.type(name, "My Linear");
  await u.click(screen.getByRole("button", { name: "Save the name" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/integrations/1")).toEqual({
      name: "My Linear",
    })
  );
  expect(
    fetchMock.mock.calls.some(([url]) => String(url).includes("/admin/"))
  ).toBe(false);
});

test("the Apps card of the user's own catalog integration saves on the member route", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/1?tab=configuration"
  );
  const url = (key: string) => `https://${key}mcp.googleapis.com/mcp/v1`;
  const fetchMock = mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ created_by_you: true, private_to_you: true }),
    ],
    "/api/action-policies/integration/1": {
      users_can_save_always_allow: false,
      actions: [],
    },
    "/api/integrations/catalog": [
      {
        key: "google_workspace",
        name: "Google Workspace",
        description: "",
        category: "productivity",
        needs_oauth_client: true,
        onyx_client_available: true,
        redirect_uri: "https://onyx.example.com/oauth/callback",
        console_url: null,
        apis_to_enable: [],
        setup_steps: [],
        enable_command: null,
        can_set_up: true,
        can_set_up_personally: true,
        products: ["gmail", "docs"].map((key) => ({
          key,
          name: key === "gmail" ? "Gmail" : "Docs",
          url: url(key),
          default_on: true,
          allowed: true,
          reason: null,
        })),
      } satisfies CatalogIntegrationView,
    ],
    "/api/integrations/1/configuration": makeDetail({
      can_manage: false,
      name: "Google Workspace",
      auth_mode: "individual",
      auth_method: "oauth2",
      oauth_client: null,
      config: {
        shape: "mcp_server",
        server_url: url("gmail"),
        transport: "STREAMABLE_HTTP",
        sends_chat_file_ids: false,
        catalog_key: "google_workspace",
        products: ["gmail", "docs"].map((key) => ({
          key,
          name: key === "gmail" ? "Gmail" : "Docs",
          url: url(key),
          enabled: key === "gmail",
          mcp_server_id: key === "gmail" ? 1 : null,
          allowed: true,
          reason: null,
        })),
        uses_onyx_client: false,
      },
    }),
    "PATCH /api/integrations/1": makeDetail({ oauth_client: null }),
  });
  render(<CustomizeIntegrationPage integrationId={1} />);
  const u = user();

  await u.click(await screen.findByRole("button", { name: /1 app/ }));
  await u.click(screen.getByRole("checkbox", { name: "Docs" }));
  await u.click(screen.getByRole("button", { name: "Save the apps" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/integrations/1")).toEqual({
      config: {
        shape: "mcp_server",
        catalog_key: "google_workspace",
        transport: "STREAMABLE_HTTP",
        products: [{ key: "docs", enabled: true }],
      },
    })
  );
  expect(
    fetchMock.mock.calls.some(([url]) => String(url).includes("/admin/"))
  ).toBe(false);
});

test("a sign-in change on the user's own integration says to connect after the save, and confirms the disconnect", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/1?tab=configuration"
  );
  const fetchMock = mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ created_by_you: true, private_to_you: true }),
    ],
    "/api/action-policies/integration/1": {
      users_can_save_always_allow: false,
      actions: [],
    },
    "/api/integrations/1/configuration": makeDetail({
      can_manage: false,
      oauth_client: null,
      auth_mode: "individual",
      auth_method: "oauth2",
    }),
    "PATCH /api/integrations/1": makeDetail({
      auth_mode: "individual",
      auth_method: "api_key",
    }),
  });
  render(<CustomizeIntegrationPage integrationId={1} />);
  const configuration = messages.admin.integrations.detail.configuration;

  const u = user();
  await u.click(await screen.findByRole("radio", { name: "Your API key" }));
  expect(screen.getByText("Save, then connect with your key.")).toBeVisible();
  expect(
    screen.queryByText("You paste your own key now. Onyx uses it only for you.")
  ).not.toBeInTheDocument();
  await u.click(screen.getByRole("button", { name: "Save the sign-in" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(
    dialog.getByText(
      "Onyx disconnects your Linear account. Connect again after you save."
    )
  ).toBeVisible();
  expect(
    fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
  ).toBe(false);
  await u.click(
    dialog.getByRole("button", { name: configuration.signIn.confirm.submit })
  );
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/integrations/1")).toEqual(
      expect.objectContaining({ auth_method: "api_key" })
    )
  );
});

test("an integration that is not the user's own private one has no Configuration tab", async () => {
  open(makeMemberIntegration({ created_by_you: true, private_to_you: false }), {
    "/api/action-policies/integration/1": {
      users_can_save_always_allow: false,
      actions: [],
    },
  });
  expect(
    await screen.findByRole("tab", { name: copy.tabs.overview })
  ).toBeVisible();
  expect(
    screen.queryByRole("tab", { name: copy.tabs.configuration })
  ).not.toBeInTheDocument();
});

function openOwnConfiguration(
  savedSignIn: Record<string, unknown>,
  patched: Record<string, unknown>
) {
  window.history.replaceState(
    null,
    "",
    "/app/customize/integrations/1?tab=configuration"
  );
  const fetchMock = mockFetch({
    "/api/integrations": [
      makeMemberIntegration({ created_by_you: true, private_to_you: true }),
    ],
    "/api/action-policies/integration/1": {
      users_can_save_always_allow: false,
      actions: [],
    },
    "/api/integrations/1/configuration": makeDetail({
      can_manage: false,
      oauth_client: null,
      ...savedSignIn,
    }),
    "PATCH /api/integrations/1": makeDetail({ oauth_client: null, ...patched }),
  });
  render(<CustomizeIntegrationPage integrationId={1} />);
  return fetchMock;
}

test("an unsaved Configuration draft stays across a tab change", async () => {
  openOwnConfiguration({ auth_mode: "individual", auth_method: "api_key" }, {});
  const u = user();
  const name = await screen.findByRole("textbox", { name: "Name" });
  await u.clear(name);
  await u.type(name, "Draft name");

  await u.click(screen.getByRole("tab", { name: copy.tabs.overview }));
  await u.click(screen.getByRole("tab", { name: copy.tabs.configuration }));

  expect(screen.getByRole("textbox", { name: "Name" })).toHaveValue(
    "Draft name"
  );
});

test("a change to No sign-in says that Onyx deletes the saved key, not to connect again", async () => {
  openOwnConfiguration(
    { auth_mode: "individual", auth_method: "api_key" },
    { auth_mode: "none", auth_method: null }
  );
  const u = user();
  await u.click(await screen.findByRole("radio", { name: "No sign-in" }));
  await u.click(screen.getByRole("button", { name: "Save the sign-in" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(
    dialog.getByText(
      "Onyx deletes your saved key or sign-in. It then calls Linear with no sign-in."
    )
  ).toBeVisible();
  expect(dialog.queryByText(/Connect again/)).not.toBeInTheDocument();
});

test("a change from No sign-in to Your API key says to connect with the key now", async () => {
  const saved = jest.spyOn(toast, "success");
  const fetchMock = openOwnConfiguration(
    { auth_mode: "none", auth_method: null },
    { auth_mode: "individual", auth_method: "api_key" }
  );
  const u = user();
  await u.click(await screen.findByRole("radio", { name: "Your API key" }));
  await u.click(screen.getByRole("button", { name: "Save the sign-in" }));
  await waitFor(() =>
    expect(requestBody(fetchMock, "PATCH", "/api/integrations/1")).toEqual(
      expect.objectContaining({ auth_method: "api_key" })
    )
  );
  await waitFor(() =>
    expect(saved).toHaveBeenCalledWith("Saved. Connect with your key now.")
  );
});
