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

// ── Overview ─────────────────────────────────────────────────────────────────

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
    await screen.findByRole("button", { name: "Install Linear" })
  ).toBeVisible();
  expect(screen.queryByText("Not installed")).not.toBeInTheDocument();
  expect(screen.queryByText(/Not connected/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Install Linear" })).toBeVisible();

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

test("an integration the user cannot see shows the error state", async () => {
  window.history.replaceState(null, "", "/app/customize/integrations/9");
  mockFetch({ "/api/integrations": [makeMemberIntegration()] });
  render(<CustomizeIntegrationPage integrationId={9} />);
  expect(await screen.findByText(copy.loadFailed)).toBeVisible();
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
  expect(await screen.findByText(copy.access.required)).toBeVisible();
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

// ── Connection ───────────────────────────────────────────────────────────────

test("Uninstall shows after the API key form connects", async () => {
  const integration = makeMemberIntegration({
    id: 2,
    name: "Reports API",
    auth_method: "api_key",
    credential_fields: [{ key: "token", label: "API Token", secret: true }],
  });
  let state: MemberIntegration["status"]["state"] = "not_connected";
  open(integration, {
    "/api/integrations": () => [
      { ...integration, status: { state, reason: null } },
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
  expect(screen.queryByRole("tab")).not.toBeInTheDocument();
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
    // The server reports sign_in once the attempt turned the integration on.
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

test.each(["connected", "needs_reconnect"] as const)(
  "a turned off integration keeps Disconnect in its menu for a %s connection",
  async (state) => {
    const fetchMock = open(
      makeMemberIntegration({
        status: { state, reason: null },
        access: makeAccess({ state: "turned_off" }),
      }),
      { "DELETE /api/integrations/1/connection": { state: "not_connected" } }
    );
    expect(await screen.findByText("Turned off by an admin.")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Reconnect Linear" })
    ).not.toBeInTheDocument();
    await user().click(
      screen.getByRole("button", {
        name: menuCopy.label.replace("{name}", "Linear"),
      })
    );
    await user().click(
      await screen.findByRole("menuitem", { name: menuCopy.disconnect })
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
  }
);

test("an expired sign-in shows its reason, Install signs in again, and Uninstall stays", async () => {
  open(
    makeMemberIntegration({
      status: { state: "needs_reconnect", reason: "The token expired." },
    })
  );
  expect(await screen.findByText("The token expired.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Install Linear" })).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Uninstall Linear" })
  ).toBeVisible();
});

test("a broken Onyx login asks the member to sign in again, not the admin", async () => {
  open(
    makeMemberIntegration({
      auth_method: "onyx_login",
      status: {
        state: "needs_reconnect",
        reason: "Sign in to Onyx again to use Linear.",
      },
    })
  );
  expect(
    await screen.findByText("Sign in to Onyx again to use Linear.")
  ).toBeVisible();
  expect(
    screen.queryByText(messages.plugins.member.connection.askAdmin)
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Uninstall Linear" })
  ).toBeVisible();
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

// ── Share and publish ────────────────────────────────────────────────────────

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

// ── Capabilities ─────────────────────────────────────────────────────────────

function refused() {
  return new Response(
    JSON.stringify({
      error_code: "CREDENTIAL_INVALID",
      detail: "Linear refused the sign-in.",
    }),
    { status: 400 }
  );
}

test("a saved personal key that the server refuses offers Reconnect", async () => {
  // Onyx still holds the key as connected; only the server refuses it.
  open(
    makeMemberIntegration({
      auth_method: "api_key",
      credential_fields: [{ key: "api_key", label: "API Key", secret: true }],
      status: connected,
      access: makeAccess({ state: "on" }),
    }),
    {
      "/api/action-policies/integration/1": {
        users_can_save_always_allow: false,
        actions: [],
      },
      "/api/integrations/1/mcp-capabilities": refused,
    }
  );

  const region = await screen.findByRole("region", { name: "Capabilities" });
  expect(
    await within(region).findByRole("button", { name: "Reconnect Linear" })
  ).toBeInTheDocument();
});

test("a refused organization account asks the member to go to an admin", async () => {
  open(
    makeMemberIntegration({
      auth_mode: "shared",
      auth_method: "api_key",
      status: connected,
      access: makeAccess({ state: "on" }),
    }),
    {
      "/api/action-policies/integration/1": {
        users_can_save_always_allow: false,
        actions: [],
      },
      "/api/integrations/1/mcp-capabilities": refused,
    }
  );

  const region = await screen.findByRole("region", { name: "Capabilities" });
  expect(
    await within(region).findByText(
      messages.integrations.capabilities.states.connect.askAdmin
    )
  ).toBeInTheDocument();
  expect(within(region).queryByRole("button")).not.toBeInTheDocument();
});

test("a refused Onyx login tells the member to sign in to Onyx again", async () => {
  open(
    makeMemberIntegration({
      auth_method: "onyx_login",
      status: connected,
      access: makeAccess({ state: "on" }),
    }),
    {
      "/api/action-policies/integration/1": {
        users_can_save_always_allow: false,
        actions: [],
      },
      "/api/integrations/1/mcp-capabilities": refused,
    }
  );

  const region = await screen.findByRole("region", { name: "Capabilities" });
  expect(
    await within(region).findByText(
      messages.integrations.capabilities.states.connect.signInAgain.replace(
        "{server}",
        "Linear"
      )
    )
  ).toBeInTheDocument();
});

test.each([
  ["on", true],
  ["turn_on", false],
] as const)(
  "the paperclip hint follows the chat menu (access %s)",
  async (state, hinted) => {
    open(
      makeMemberIntegration({
        auth_mode: "shared",
        status: connected,
        access: makeAccess({ state }),
      }),
      {
        "/api/action-policies/integration/1": {
          users_can_save_always_allow: false,
          actions: [],
        },
        "/api/integrations/1/mcp-capabilities": {
          integration_id: 1,
          integration_name: "Linear",
          resources: [
            {
              uri: "docs://guide",
              name: "guide",
              title: "Guide",
              description: null,
              mime_type: "text/plain",
            },
          ],
          resource_templates: [],
          prompts: [],
          completions: false,
          protocol_version: "2026-07-28",
        },
      }
    );

    const region = await screen.findByRole("region", { name: "Capabilities" });
    expect(await within(region).findByText("Guide")).toBeInTheDocument();
    expect(within(region).queryByText(/click the paperclip/) !== null).toBe(
      hinted
    );
  }
);
