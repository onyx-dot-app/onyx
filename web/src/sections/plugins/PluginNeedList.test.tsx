import { SeedContext } from "@/lib/dev/hooks";
import { integrations, skills } from "@/lib/dev/catalogExamples";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import type {
  IntegrationAccess,
  MemberIntegration,
} from "@/lib/integrations/types";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import type { PluginNeedView } from "@onyx-ai/shared/api";
import PluginNeedList from "@/sections/plugins/PluginNeedList";

const authority = { isGlobalHolder: false, isScopedManager: false };

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => authority,
}));
const mockConnectWithOAuth = jest.fn(
  async (_start: unknown, _returnPath: string) => "connected"
);
jest.mock("@/lib/integrations/connect", () => ({
  ...jest.requireActual("@/lib/integrations/connect"),
  connectWithOAuth: (start: unknown, returnPath: string) =>
    mockConnectWithOAuth(start, returnPath),
}));

beforeEach(() => {
  window.history.replaceState(null, "", "/app/customize/plugins/p1");
});

afterEach(() => {
  jest.restoreAllMocks();
  authority.isGlobalHolder = false;
  authority.isScopedManager = false;
});

function need(
  name: string,
  overrides: Partial<PluginNeedView> = {}
): PluginNeedView {
  return {
    kind: "mcp",
    name,
    url: `https://example.com/${name}`,
    transport: "http",
    url_problem: null,
    supported: true,
    state: "not_available",
    reason: "not_set_up",
    integration_id: null,
    catalog_key: null,
    can_set_up: false,
    can_set_up_personally: false,
    ...overrides,
  };
}

const LOCAL_SERVER = {
  url: null,
  transport: "stdio",
  supported: false,
  reason: "not_supported",
} as const;

function integration(
  id: number,
  access: Partial<IntegrationAccess>
): MemberIntegration {
  return makeMemberIntegration({
    id,
    name: `Integration ${id}`,
    auth_mode: "none",
    auth_method: null,
    status: {
      state: "connected",
      reason: null,
      uses_organization_connection: false,
    },
    access: makeAccess(access),
  });
}

const NOT_CONNECTED = {
  state: "not_connected",
  reason: "never_connected",
} as const;

test("each need shows its state and the one action the member can take", async () => {
  mockFetch({
    "/api/integrations": [
      integration(7, { state: "not_available", reason: "no_access" }),
      integration(8, { reason: "turned_off", user_enabled: false }),
    ],
  });
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("github", {
          integration_id: 7,
          state: "not_available",
          reason: "no_access",
        }),
        need("linear"),
        need("local", LOCAL_SERVER),
        need("docs", { integration_id: 8, ...NOT_CONNECTED }),
        need("Notion", { catalog_key: "notion" }),
      ]}
    />
  );
  expect(
    await screen.findByRole("columnheader", { name: "State" })
  ).toBeInTheDocument();
  const github = screen.getByRole("row", { name: "Open github" });
  expect(within(github).getByText("Not available")).toBeInTheDocument();
  expect(
    await within(github).findByText("Ask your admin for access.")
  ).toBeInTheDocument();
  expect(within(github).queryByRole("button")).not.toBeInTheDocument();
  const linear = screen.getByRole("row", { name: /^linear / });
  expect(within(linear).getByText("Not available")).toBeInTheDocument();
  expect(
    within(linear).getByText("Ask your admin to set this up.")
  ).toBeInTheDocument();
  expect(within(linear).queryByRole("button")).not.toBeInTheDocument();
  const local = screen.getByRole("row", { name: /^local / });
  expect(within(local).getByText("Not available")).toBeInTheDocument();
  expect(
    within(local).getByText("Onyx cannot use this server.")
  ).toBeInTheDocument();
  const docs = screen.getByRole("row", { name: "Open docs" });
  expect(await within(docs).findByText("Not connected")).toBeInTheDocument();
  expect(
    within(docs).getByRole("button", { name: "Connect Integration 8" })
  ).toBeInTheDocument();
  const notion = screen.getByRole("row", { name: /^Notion / });
  expect(within(notion).getByText("Not available")).toBeInTheDocument();
  expect(
    within(notion).getByText("Ask your admin to set this up.")
  ).toBeInTheDocument();
  expect(within(notion).queryByRole("button")).not.toBeInTheDocument();
});

test("a need on a product that is off in its integration says so under its name", async () => {
  mockFetch({
    "/api/integrations": [integration(3, { state: "connected", reason: null })],
  });
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("Google", {
          integration_id: 3,
          state: "connected",
          reason: "product_off",
        }),
      ]}
    />
  );
  const row = await screen.findByRole("row", { name: "Open Google" });
  expect(
    await within(row).findByText("A product that this plugin uses is off.")
  ).toBeInTheDocument();
  expect(within(row).getByText("Connected")).toBeInTheDocument();
  expect(within(row).queryByRole("button")).not.toBeInTheDocument();
});

test("Set up of a product that is off opens the configuration of its integration", async () => {
  authority.isGlobalHolder = true;
  mockFetch({
    "/api/integrations": [integration(3, { state: "connected", reason: null })],
  });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("Google", {
          integration_id: 3,
          state: "connected",
          reason: "product_off",
          can_set_up: true,
        }),
      ]}
    />
  );
  await user.click(
    await screen.findByRole("button", { name: "Set up Google" })
  );
  await waitFor(() =>
    expect(`${window.location.pathname}${window.location.search}`).toBe(
      "/admin/integrations/3?tab=configuration"
    )
  );
});

test("a need whose URL Onyx dropped gives the reason", async () => {
  mockFetch({ "/api/integrations": [] });
  render(
    <PluginNeedList
      interactive={false}
      needs={[
        need("vars", {
          ...LOCAL_SERVER,
          transport: "http",
          url_problem: "variable",
        }),
        need("keyed", {
          ...LOCAL_SERVER,
          transport: "http",
          url_problem: "credential",
        }),
      ]}
    />
  );
  expect(
    await screen.findByText(
      "The URL uses a variable. Onyx does not fill in variables."
    )
  ).toBeInTheDocument();
  expect(
    screen.getByText("The URL has a credential in it. Onyx does not keep it.")
  ).toBeInTheDocument();
  expect(screen.queryByText("No server URL")).not.toBeInTheDocument();
});

test("a cut integration URL shows in full in a tooltip", async () => {
  jest.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(100);
  mockFetch({ "/api/integrations": [] });
  const url = "https://mcp.example.com/a/very/long/path/to/the/server";
  render(
    <PluginNeedList interactive={false} needs={[need("long", { url })]} />
  );

  await setupUser().hover(await screen.findByText(url));
  expect(await screen.findByRole("tooltip")).toHaveTextContent(url);
});

test("a user who manages integrations sets up a missing server with its name and URL", async () => {
  authority.isGlobalHolder = true;
  mockFetch({ "/api/integrations": [] });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("linear", { can_set_up: true })]}
    />
  );
  await user.click(
    await screen.findByRole("button", { name: "Set up linear" })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/new")
  );
  const params = new URLSearchParams(window.location.search);
  expect(params.get("server_url")).toBe("https://example.com/linear");
  expect(params.get("owner")).toBeNull();
});

test("a group manager sets up a missing server on the admin page too", async () => {
  authority.isScopedManager = true;
  mockFetch({ "/api/integrations": [] });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("linear", { can_set_up: true })]}
    />
  );
  await user.click(
    await screen.findByRole("button", { name: "Set up linear" })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/new")
  );
});

test("Set up of a need on an integration that the member list leaves out opens that integration", async () => {
  authority.isGlobalHolder = true;
  mockFetch({ "/api/integrations": [] });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("linear", {
          integration_id: 4,
          state: "not_available",
          reason: "missing_client",
          can_set_up: true,
        }),
      ]}
    />
  );
  await user.click(
    await screen.findByRole("button", { name: "Set up linear" })
  );
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/4")
  );
});

test("a need on an integration that the member list leaves out offers Set up only when it needs setup", async () => {
  authority.isGlobalHolder = true;
  mockFetch({ "/api/integrations": [] });
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("linear", {
          integration_id: 4,
          state: "connected",
          reason: null,
          can_set_up: true,
        }),
        need("jira", {
          integration_id: 5,
          state: "not_available",
          reason: "no_access",
          can_set_up: true,
        }),
      ]}
    />
  );
  const linear = await screen.findByRole("row", { name: /^linear / });
  expect(within(linear).getByText("Connected")).toBeInTheDocument();
  expect(within(linear).queryByRole("button")).not.toBeInTheDocument();
  const jira = screen.getByRole("row", { name: /^jira / });
  expect(
    within(jira).getByText("Ask your admin for access.")
  ).toBeInTheDocument();
  expect(within(jira).queryByRole("button")).not.toBeInTheDocument();
});

test("a user who can set it up sets up a catalog entry that no integration serves", async () => {
  authority.isGlobalHolder = true;
  mockFetch({ "/api/integrations": [] });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("Slack", { catalog_key: "slack", can_set_up: true })]}
    />
  );
  const row = await screen.findByRole("row", { name: /^Slack / });
  expect(within(row).getByText("Not available")).toBeInTheDocument();
  await user.click(within(row).getByRole("button", { name: "Set up Slack" }));
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/new")
  );
  expect(new URLSearchParams(window.location.search).get("catalog")).toBe(
    "slack"
  );
});

test("a member connects a catalog entry as their own: Not connected and Connect, which opens its setup in Customize", async () => {
  mockFetch({ "/api/integrations": [] });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("Linear", {
          catalog_key: "linear",
          can_set_up: true,
          can_set_up_personally: true,
        }),
      ]}
    />
  );
  const row = await screen.findByRole("row", { name: /^Linear / });
  expect(within(row).getByText("Not connected")).toBeInTheDocument();
  expect(within(row).queryByText("Not available")).not.toBeInTheDocument();
  expect(
    within(row).queryByRole("button", { name: "Set up Linear" })
  ).not.toBeInTheDocument();
  await user.click(within(row).getByRole("button", { name: /Connect/ }));
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations/new")
  );
  expect(new URLSearchParams(window.location.search).get("catalog")).toBe(
    "linear"
  );
});

test("Connect turns the matching integration on and the row reads Connected", async () => {
  let enabled = false;
  const fetchMock = mockFetch({
    "/api/integrations": () => [
      integration(
        3,
        enabled
          ? { state: "connected", reason: null }
          : { reason: "turned_off", user_enabled: false }
      ),
    ],
    "PUT /api/integrations/3/enabled": () => {
      enabled = true;
      return integration(3, { state: "connected", reason: null });
    },
  });
  const onChanged = jest.fn();
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("search", { integration_id: 3, ...NOT_CONNECTED })]}
      onChanged={onChanged}
    />
  );
  await user.click(
    await screen.findByRole("button", { name: "Connect Integration 3" })
  );
  const row = screen.getByRole("row", { name: "Open search" });
  await waitFor(() =>
    expect(within(row).getByText("Connected")).toBeInTheDocument()
  );
  expect(within(row).queryByRole("button")).not.toBeInTheDocument();
  expect(requestBody(fetchMock, "PUT", "/api/integrations/3/enabled")).toEqual({
    enabled: true,
  });
  expect(onChanged).toHaveBeenCalledTimes(1);
});

test("a sign-in that connects tells the plugin to refresh", async () => {
  mockFetch({
    "/api/integrations": [
      {
        ...integration(5, {}),
        auth_mode: "individual",
        auth_method: "oauth2",
        status: { state: "not_connected", reason: null },
      },
    ],
  });
  const onChanged = jest.fn();
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("drive", { integration_id: 5, ...NOT_CONNECTED })]}
      onChanged={onChanged}
    />
  );
  await user.click(
    await screen.findByRole("button", { name: "Connect Integration 5" })
  );

  await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
});

test("a sign-in returns to the page as it shows, with its query", async () => {
  window.history.replaceState(
    null,
    "",
    "/app/customize/skills?section=yours&q=notes"
  );
  mockFetch({
    "/api/integrations": [
      {
        ...integration(5, NOT_CONNECTED),
        auth_mode: "individual",
        auth_method: "oauth2",
        status: { state: "not_connected", reason: null },
      },
    ],
  });
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("drive", { ...NOT_CONNECTED, integration_id: 5 })]}
      onChanged={jest.fn()}
    />
  );
  await setupUser().click(
    await screen.findByRole("button", { name: "Connect Integration 5" })
  );

  await waitFor(() =>
    expect(mockConnectWithOAuth).toHaveBeenCalledWith(
      expect.any(Function),
      "/app/customize/skills?section=yours&q=notes"
    )
  );
});

test("on Admin, a row of an integration that the viewer can set up opens its admin page", async () => {
  window.history.replaceState(null, "", "/admin/plugins/p1");
  mockFetch({ "/api/integrations": [] });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("github", {
          integration_id: 7,
          ...NOT_CONNECTED,
          can_set_up: true,
        }),
      ]}
    />
  );
  await user.click(await screen.findByRole("row", { name: "Open github" }));
  await waitFor(() =>
    expect(window.location.pathname).toBe("/admin/integrations/7")
  );
});

test("on Customize, a row of the member's integration opens its member page", async () => {
  mockFetch({ "/api/integrations": [integration(7, NOT_CONNECTED)] });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("github", { integration_id: 7, ...NOT_CONNECTED })]}
    />
  );
  await user.click(await screen.findByRole("row", { name: "Open github" }));
  await waitFor(() =>
    expect(window.location.pathname).toBe("/app/customize/integrations/7")
  );
});

test("a manager who may set a catalog entry up as their own connects it, as From Onyx offers", async () => {
  authority.isGlobalHolder = true;
  mockFetch({ "/api/integrations": [] });
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("Linear", {
          catalog_key: "linear",
          can_set_up: true,
          can_set_up_personally: true,
        }),
      ]}
    />
  );
  const row = await screen.findByRole("row", { name: /^Linear / });
  expect(within(row).getByText("Not connected")).toBeInTheDocument();
  expect(
    within(row).getByRole("button", { name: /Connect/ })
  ).toBeInTheDocument();
  expect(
    within(row).queryByRole("button", { name: "Set up Linear" })
  ).not.toBeInTheDocument();
});

test("a row with no integration to open is not clickable", async () => {
  window.history.replaceState(null, "", "/admin/plugins/p1");
  mockFetch({ "/api/integrations": [] });
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[
        need("Notion", { catalog_key: "notion", can_set_up: true }),
        need("linear", { can_set_up: true }),
      ]}
    />
  );
  await screen.findByRole("button", { name: "Set up linear" });
  expect(screen.queryByRole("row", { name: /^Open / })).not.toBeInTheDocument();
  for (const name of [/^Notion/, /^linear/])
    expect(screen.getByRole("row", { name })).toHaveAttribute(
      "data-passive",
      "true"
    );
});

test("Connect in a row connects without opening the integration", async () => {
  let enabled = false;
  const fetchMock = mockFetch({
    "/api/integrations": () => [
      integration(
        3,
        enabled
          ? { state: "connected", reason: null }
          : { reason: "turned_off", user_enabled: false }
      ),
    ],
    "PUT /api/integrations/3/enabled": () => {
      enabled = true;
      return integration(3, { state: "connected", reason: null });
    },
  });
  const user = setupUser();
  render(
    <PluginNeedList
      interactive
      openRows
      needs={[need("search", { integration_id: 3, ...NOT_CONNECTED })]}
    />
  );
  await user.click(
    await screen.findByRole("button", { name: "Connect Integration 3" })
  );
  const row = screen.getByRole("row", { name: "Open search" });
  await waitFor(() =>
    expect(within(row).getByText("Connected")).toBeInTheDocument()
  );
  expect(requestBody(fetchMock, "PUT", "/api/integrations/3/enabled")).toEqual({
    enabled: true,
  });
  expect(window.location.pathname).toBe("/app/customize/plugins/p1");
});

test("demo plugin needs open example integrations without starting a real connection", async () => {
  mockFetch({ "/api/integrations": [] });
  const research = skills.find((s) => s.name === "Research desk")!;
  render(
    <SeedContext.Provider value={{ integrations }}>
      <PluginNeedList interactive openRows needs={research.plugin!.needs} />
    </SeedContext.Provider>
  );
  const row = await screen.findByRole("row", { name: "Open Studio files" });
  expect(
    within(row).getByRole("button", { name: "Connect Studio files" })
  ).toBeDisabled();
});
