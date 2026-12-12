import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { SvgLink } from "@opal/icons";
import AddIntegrationForm, {
  type AddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import messages from "@/i18n/messages/en.json";
import type { PlaygroundCaps } from "@/lib/playground/caps";
import {
  makeDetail,
  mockFetch as mockFetchRoutes,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";

const copy = messages.admin.integrations;
const add = copy.add;
let mockGlobalHolder = true;
let mockManager = true;

/** The MCP setup step loads the catalog to suggest a known server. */
function mockFetch(routes: Parameters<typeof mockFetchRoutes>[0]) {
  return mockFetchRoutes({ "/api/integrations/catalog": [], ...routes });
}
const mockProbe = jest.fn();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockGlobalHolder,
    isScopedManager: mockManager && !mockGlobalHolder,
  }),
}));
jest.mock("@/lib/mcp/svc", () => ({
  streamMCPServerProbe: (...args: unknown[]) => mockProbe(...args),
}));
let mockCaps: PlaygroundCaps = {};
jest.mock("@/lib/playground/hooks", () => ({
  ...jest.requireActual("@/lib/playground/hooks"),
  usePlaygroundCaps: () => ({ caps: mockCaps, isLoading: false }),
}));

const OAUTH_PROBE = {
  kind: "oauth",
  transport: "SSE",
  discovery: {
    status: "metadata_found",
    supports_automatic_registration: true,
    supports_client_metadata: null,
    authorization_endpoint: "https://mcp.example.com/authorize",
    token_endpoint: "https://mcp.example.com/token",
  },
};

function failure(status: number): Response {
  return new Response(JSON.stringify({ detail: "No" }), { status });
}

// The file's first render loads the form's whole module tree, about ten times
// a warm test's cost. Under CI load that pushed the first test past its 5 s
// limit, so it is paid once here instead.
beforeAll(() => {
  mockFetch({ "/api/admin/integrations": [], "/api/integrations": [] });
  const { unmount } = render(
    <AddIntegrationForm
      from="customize"
      start={{ kind: "mcp_server" }}
      onClose={() => {}}
    />
  );
  unmount();
  jest.restoreAllMocks();
});

beforeEach(() => {
  window.history.replaceState(null, "", "/admin/integrations");
  mockProbe.mockReset();
  mockFetch({});
  mockCaps = {};
  mockGlobalHolder = true;
  mockManager = true;
});
afterEach(() => jest.restoreAllMocks());

function open(
  start: AddIntegrationStart,
  from: "admin" | "customize" = "admin"
) {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const onClose = jest.fn();
  render(<AddIntegrationForm from={from} start={start} onClose={onClose} />);
  return { user, onClose };
}

async function fillConnect(
  user: ReturnType<typeof setupUser>,
  name: string,
  urlLabel: string,
  url: string
): Promise<void> {
  // Waits for the form, and pastes rather than types: each typed key
  // re-renders the form, which under CI load ran past Jest's 5 s limit.
  await user.click(await screen.findByRole("textbox", { name: urlLabel }));
  await user.paste(url);
  await user.click(screen.getByRole("button", { name: add.continue }));
  await rename(user, name);
}

/** The name is on the second screen, filled in from what Onyx found. A
 * check that stops on the first screen leaves it alone. */
async function rename(
  user: ReturnType<typeof setupUser>,
  name: string
): Promise<void> {
  const field = await screen
    .findByRole("textbox", { name: add.name.title }, { timeout: 1000 })
    .catch(() => null);
  if (!field) return;
  await user.clear(field);
  await user.click(field);
  await user.paste(name);
}

async function submit(user: ReturnType<typeof setupUser>): Promise<void> {
  await user.click(await screen.findByRole("button", { name: /^Add$/ }));
}

/** A custom API starts on one API key for everyone, which needs the key;
 * these tests add the API with no sign-in. */
async function submitWithoutSignIn(
  user: ReturnType<typeof setupUser>
): Promise<void> {
  await user.click(await screen.findByRole("radio", { name: "No sign-in" }));
  await submit(user);
}

describe("MCP server", () => {
  test("a server that the catalog knows links to its catalog setup", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    mockFetch({
      "/api/admin/integrations": [],
      "/api/integrations/catalog": [
        {
          key: "linear",
          name: "Linear",
          description: "Issues, projects and cycles.",
          category: "development",
          needs_oauth_client: false,
          onyx_client_available: true,
          redirect_uri: "https://onyx.example.com/mcp/oauth/callback",
          setup_steps: [],
          enable_command: null,
          can_set_up: true,
          can_set_up_personally: true,
          products: [
            {
              key: "linear",
              name: "Linear",
              url: "https://mcp.linear.app/mcp",
              default_on: true,
              allowed: true,
              reason: null,
            },
          ],
        },
      ],
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Linear",
      add.mcp.url.title,
      "https://mcp.linear.app/mcp/"
    );

    expect(
      await screen.findByText(add.useCatalogTitle.replace("{name}", "Linear"))
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Set up Linear" }));
    expect(window.location.search).toBe("?catalog=linear");
  });

  test.each([
    ["a member who is no manager", false, "Only you can use it."],
    ["an admin", true, "Only you can use it. You can share it later."],
  ])(
    "%s on Customize adds their own integration through the member route",
    async (_, admin, personal) => {
      mockGlobalHolder = mockManager = admin;
      mockProbe.mockResolvedValue(OAUTH_PROBE);
      const fetchMock = mockFetch({
        "POST /api/integrations": makeDetail({ id: 14 }),
        "/api/integrations": [],
      });
      const { user } = open({ kind: "mcp_server" }, "customize");
      await fillConnect(
        user,
        "Docs",
        add.mcp.url.title,
        "https://mcp.example.com/mcp"
      );
      await screen.findByText(add.mcp.probe.oauth);
      expect(screen.getByText(personal)).toBeVisible();
      // The user's own integration has no organization account and no
      // access choice, also for an admin.
      expect(
        screen.queryByRole("radio", {
          name: "OAuth, one account for the organization",
        })
      ).not.toBeInTheDocument();
      expect(screen.queryByText(copy.access.title)).not.toBeInTheDocument();
      expect(
        screen.getByRole("radio", { name: "API key, one key for everyone" })
      ).toBeInTheDocument();
      await submit(user);
      await waitFor(() =>
        expect(
          requestBody(fetchMock, "POST", "/api/integrations")
        ).toMatchObject({ name: "Docs" })
      );
      expect(
        requestBody(fetchMock, "POST", "/api/integrations")
      ).not.toHaveProperty("state");
      expect(
        fetchMock.mock.calls.some(([input]) =>
          String(input).includes("/api/admin")
        )
      ).toBe(false);
    }
  );

  test("checks the server on Continue and preselects the detected sign-in", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 12 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    expect(await screen.findByText(add.mcp.probe.oauth)).toBeInTheDocument();
    const detected = screen.getByRole("radio", {
      name: "OAuth, each user signs in",
    });
    expect(detected).toHaveAttribute("aria-checked", "true");
    expect(detected).toHaveTextContent(copy.signIn.detected);
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        name: "Docs",
        description: null,
        auth_mode: "individual",
        auth_method: "oauth2",
        oauth_client: { provider_mode: "discovery" },
        config: {
          shape: "mcp_server",
          server_url: "https://mcp.example.com/mcp",
          transport: "SSE",
        },
      })
    );
    await waitFor(() =>
      expect(window.location.pathname).toBe("/admin/integrations/12")
    );
  });

  test("re-picking the preselected sign-in keeps it", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await screen.findByText(add.mcp.probe.oauth);

    const oauth = screen.getByRole("radio", {
      name: "OAuth, each user signs in",
    });
    await user.click(oauth);
    expect(oauth).toHaveAttribute("aria-checked", "true");
    expect(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    ).toHaveValue(copy.signIn.oauth.providerMode.discovery);
  });

  test("a group-scoped manager cannot pick Onyx login", async () => {
    mockGlobalHolder = false;
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await screen.findByText(add.mcp.probe.oauth);

    expect(
      screen.getByRole("radio", { name: "OAuth, each user signs in" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("radio", { name: "Onyx login" })
    ).not.toBeInTheDocument();
  });

  test("client credentials send the client for one organization sign-in", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 13 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Pendo",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await screen.findByText(add.mcp.probe.oauth);

    // Client credentials are one sign-in by Onyx for everyone.
    await user.click(
      screen.getByRole("radio", { name: "OAuth, machine to machine" })
    );

    expect(
      screen.queryByRole("textbox", {
        name: copy.signIn.oauth.authorizationUrl,
      })
    ).not.toBeInTheDocument();
    const tokenUrl = screen.getByRole("textbox", {
      name: copy.signIn.oauth.tokenUrl,
    });
    expect(tokenUrl).toHaveValue("https://mcp.example.com/token");
    await user.clear(tokenUrl);
    await user.type(tokenUrl, "https://auth.example.com/oauth/v1/token");
    await user.type(
      screen.getByRole("textbox", { name: copy.signIn.oauth.clientId }),
      "client-1"
    );
    await user.type(
      screen.getByLabelText(copy.signIn.oauth.clientSecret),
      "secret-1"
    );
    await user.type(
      screen.getByRole("textbox", { name: copy.signIn.oauth.scopes.title }),
      "mcp:tools mcp:resources"
    );
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        auth_mode: "shared",
        auth_method: "client_credentials",
        header_template: null,
        oauth_client: {
          provider_mode: "manual",
          token_url: "https://auth.example.com/oauth/v1/token",
          client_id: "client-1",
          client_secret: "secret-1",
          scopes: ["mcp:tools", "mcp:resources"],
        },
      })
    );
  });

  test("a prefilled unreachable server shows the URL it asks to check", async () => {
    mockProbe.mockResolvedValue({
      kind: "unreachable",
      reason: "connection_failed",
    });
    mockFetch({ "/api/admin/integrations": [], "/api/integrations": [] });
    open({
      kind: "prefill",
      prefill: {
        name: "qa-lookup",
        serverUrl: "https://lookup.example.com/sse",
        transport: "SSE",
      },
    });

    await screen.findByText(add.mcp.probe.unreachable);
    expect(
      screen.getByRole("textbox", { name: add.mcp.url.title })
    ).toHaveValue("https://lookup.example.com/sse");
  });

  test("Continue checks an unreachable server again after Back", async () => {
    mockProbe
      .mockResolvedValueOnce({
        kind: "unreachable",
        reason: "connection_failed",
      })
      .mockResolvedValueOnce(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await screen.findByText(add.mcp.probe.unreachable);

    await user.click(screen.getByRole("button", { name: add.back }));
    await user.click(screen.getByRole("button", { name: add.continue }));

    expect(await screen.findByText(add.mcp.probe.oauth)).toBeInTheDocument();
    expect(mockProbe).toHaveBeenCalledTimes(2);
  });

  test("a server with no detected transport does not keep the last one", async () => {
    mockProbe.mockResolvedValueOnce(OAUTH_PROBE).mockResolvedValueOnce({
      kind: "unreachable",
      reason: "connection_failed",
    });
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 12 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/sse"
    );
    await screen.findByText(add.mcp.probe.oauth);
    await user.click(screen.getByRole("button", { name: add.back }));
    const url = screen.getByRole("textbox", { name: add.mcp.url.title });
    await user.clear(url);
    await user.type(url, "https://other.example.com/mcp");
    await user.click(screen.getByRole("button", { name: add.continue }));
    await screen.findByText(add.mcp.probe.unreachable);
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          server_url: "https://other.example.com/mcp",
          transport: "STREAMABLE_HTTP",
        },
      })
    );
  });

  test("a prefilled server keeps its transport when the check finds none", async () => {
    mockProbe.mockResolvedValue({
      kind: "unreachable",
      reason: "connection_failed",
    });
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 12 }),
      "/api/admin/integrations": [],
      "/api/integrations": [],
    });
    const { user } = open({
      kind: "prefill",
      prefill: {
        name: "Docs",
        serverUrl: "https://MCP.example.com/sse",
        transport: "SSE",
        returnTo: "/app/customize/plugins/7?tab=integrations",
      },
    });
    await screen.findByText(add.mcp.probe.unreachable);
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({ config: { transport: "SSE" } })
    );
  });

  test("Back to rename keeps the sign-in and transport", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 12 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/sse"
    );
    await screen.findByText(add.mcp.probe.oauth);
    await user.click(screen.getByRole("radio", { name: "No sign-in" }));
    await user.click(
      screen.getByRole("button", { name: `Expand ${add.advanced}` })
    );
    await user.click(
      screen.getByRole("combobox", { name: add.mcp.transport.title })
    );
    await user.click(
      await screen.findByRole("option", {
        name: add.mcp.transport.streamableHttp,
      })
    );

    await user.type(
      screen.getByRole("textbox", { name: add.name.title }),
      " Server"
    );
    await user.click(screen.getByRole("button", { name: add.back }));
    await user.click(screen.getByRole("button", { name: add.continue }));
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        name: "Docs Server",
        auth_mode: "none",
        config: { transport: "STREAMABLE_HTTP" },
      })
    );
    expect(mockProbe).toHaveBeenCalledTimes(1);
  });

  test("the first screen asks only for the URL", async () => {
    const { user } = open({ kind: "mcp_server" });
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    expect(
      screen.queryByRole("textbox", { name: add.name.title })
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: add.continue }));
    expect(screen.getByText(add.mcp.url.error)).toBeInTheDocument();
    expect(mockProbe).not.toHaveBeenCalled();
  });

  test("has no owner choice under More options", async () => {
    mockGlobalHolder = true;
    mockProbe.mockResolvedValue({
      kind: "public",
      transport: "STREAMABLE_HTTP",
      tool_count: 2,
      server_name: "Docs",
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://docs.example.com/mcp"
    );
    await screen.findByText("Found 2 tools. The server needs no sign-in.");
    await user.click(
      screen.getByRole("button", { name: `Expand ${add.advanced}` })
    );
    expect(
      screen.getByRole("combobox", { name: add.mcp.transport.title })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("combobox", { name: "Owner" })
    ).not.toBeInTheDocument();
  });

  test("a deep link opened at the MCP cap checks the server once the cap clears", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    mockFetch({ "/api/admin/integrations": [], "/api/integrations": [] });
    mockCaps = { mcp_servers: { used: 5, limit: 5 } };
    const start = {
      kind: "prefill",
      prefill: {
        name: "Linear",
        serverUrl: "https://mcp.example.com/mcp",
        transport: "STREAMABLE_HTTP",
        returnTo: "/app/customize/plugins/7?tab=integrations",
      },
    } as const;
    const { rerender } = render(
      <AddIntegrationForm from="admin" start={start} onClose={jest.fn()} />
    );
    expect(
      await screen.findByText(messages.common.playground.caps.mcpServersTooltip)
    ).toBeInTheDocument();
    expect(mockProbe).not.toHaveBeenCalled();

    mockCaps = { mcp_servers: { used: 4, limit: 5 } };
    rerender(
      <AddIntegrationForm from="admin" start={start} onClose={jest.fn()} />
    );
    await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(1));
  });

  test("a custom API opened at its cap shows the cap and leaves with Cancel", async () => {
    mockCaps = { custom_apis: { used: 5, limit: 5 } };
    const { user, onClose } = open({ kind: "api" });

    expect(
      await screen.findByText(messages.common.playground.caps.customApisTooltip)
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: add.continue })
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: add.cancel }));
    expect(onClose).toHaveBeenCalled();
  });

  test("a deep link with a bad URL shows the URL error and checks nothing", async () => {
    mockFetch({ "/api/admin/integrations": [], "/api/integrations": [] });
    open({
      kind: "prefill",
      prefill: {
        name: "Linear",
        serverUrl: "not a url",
        transport: "STREAMABLE_HTTP",
        returnTo: "/app/customize/plugins/7?tab=integrations",
      },
    });
    expect(await screen.findByText(add.mcp.url.error)).toBeInTheDocument();
    expect(mockProbe).not.toHaveBeenCalled();
  });

  test("a deep link checks the server at once and returns to the plugin", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 12 }),
      "/api/admin/integrations": [],
      "/api/integrations": [],
    });
    const { user } = open({
      kind: "prefill",
      prefill: {
        name: "Linear",
        serverUrl: "https://mcp.linear.app/mcp",
        transport: "STREAMABLE_HTTP",
        returnTo: "/app/customize/plugins/7?tab=integrations",
      },
    });
    expect(await screen.findByText(add.mcp.probe.oauth)).toBeInTheDocument();
    expect(mockProbe.mock.calls[0]?.[0]).toBe("https://mcp.linear.app/mcp");
    await submit(user);
    await waitFor(() =>
      expect(window.location.pathname + window.location.search).toBe(
        "/app/customize/plugins/7?tab=integrations"
      )
    );
  });
});

describe("Custom API", () => {
  test("a spec URL imports the spec and resolves a relative server", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "/api/v3",
        endpoints: ["GET /pets List pets", "POST /pets Add a pet"],
        skipped: [],
      },
      "POST /api/admin/integrations": makeDetail({ id: 13 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/api/v3/openapi.json"
    );
    expect(
      await screen.findByText("REST API, 2 endpoints")
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("textbox", { name: add.rest.endpoints.title })
    ).not.toBeInTheDocument();
    await submitWithoutSignIn(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        name: "Pets",
        auth_mode: "none",
        auth_method: null,
        config: {
          shape: "openapi",
          openapi_document: "{}",
          base_url: "https://pets.example.com/api/v3",
          endpoints: ["GET /pets List pets", "POST /pets Add a pet"],
        },
      })
    );
  });

  test("lists the endpoints that the import skipped", async () => {
    const skipped =
      "POST /pets/{petId}/photo: the body is application/octet-stream, and only application/json is supported";
    mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://pets.example.com",
        endpoints: ["GET /pets List pets"],
        skipped: [skipped],
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/openapi.json"
    );

    // The skipped operations fold into one section that shows their count.
    expect(await screen.findByText("1 skipped")).toBeInTheDocument();
    expect(screen.queryByText(/octet-stream/)).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", {
        name: `Expand ${add.detected.skippedTitle}`,
      })
    );
    expect(await screen.findByText("/pets/{petId}/photo")).toBeVisible();
    expect(
      screen.getByText(
        "the body is application/octet-stream, and only application/json is supported"
      )
    ).toBeVisible();
  });

  test("shows each endpoint as its summary over the method and path", async () => {
    mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://pets.example.com",
        endpoints: ["GET /pets?limit&page List pets", "DELETE /pets/{petId} "],
        skipped: [],
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/openapi.json"
    );
    await user.click(
      await screen.findByRole("button", {
        name: "Expand REST API, 2 endpoints",
      })
    );

    expect(await screen.findByText("List pets")).toBeVisible();
    expect(screen.getByText("/pets")).toBeVisible();
    expect(screen.queryByText(/limit/)).not.toBeInTheDocument();
    // With no summary, the path is the title too.
    expect(screen.getAllByText("/pets/{petId}")).toHaveLength(2);
    expect(
      screen.queryByText(add.detected.skippedTitle)
    ).not.toBeInTheDocument();
  });

  test("a spec with no actions stops at the connect step", async () => {
    const skipped =
      "POST /pets/{petId}/photo: the body is application/octet-stream, and only application/json is supported";
    mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://pets.example.com",
        endpoints: [],
        skipped: [skipped],
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/openapi.json"
    );

    expect(await screen.findByText(add.api.noActions)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^Add$/ })
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: add.continue })
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", {
        name: `Expand ${add.detected.skippedTitle}`,
      })
    );
    expect(await screen.findByText("/pets/{petId}/photo")).toBeVisible();
    expect(
      screen.getByText(
        "the body is application/octet-stream, and only application/json is supported"
      )
    ).toBeVisible();
  });

  test.each([
    ["no server", "", "https://pets.example.com/api/v2/"],
    ["a relative server", "/", "https://pets.example.com/api/v2"],
    [
      "an absolute server",
      "https://prod.example.com",
      "https://pets.example.com/api/v2",
    ],
  ])(
    "an uploaded spec with %s takes the URL as its base URL",
    async (_case, specBaseUrl, url) => {
      const fetchMock = mockFetch({
        "POST /api/integrations/openapi": {
          shape: "openapi",
          openapi_document: "{}",
          base_url: specBaseUrl,
          endpoints: ["GET /pets List pets"],
          skipped: [],
        },
        "POST /api/admin/integrations": makeDetail({ id: 15 }),
        "/api/admin/integrations": [],
      });
      const { user } = open({ kind: "api" });
      const spec = Object.assign(
        new File(["{}"], "openapi.json", { type: "application/json" }),
        { text: async () => "{}" }
      );
      await user.upload(screen.getByLabelText(add.api.upload.label), spec);
      await screen.findByText(
        add.api.upload.chosen.replace("{file}", "openapi.json")
      );
      await fillConnect(user, "Pets", add.api.url.title, url);
      const baseUrl = await screen.findByRole("textbox", {
        name: add.rest.baseUrl.title,
      });
      expect(baseUrl).toHaveValue("https://pets.example.com/api/v2");
      await submitWithoutSignIn(user);

      await waitFor(() =>
        expect(
          requestBody(fetchMock, "POST", "/api/admin/integrations")
        ).toMatchObject({
          config: {
            shape: "openapi",
            base_url: "https://pets.example.com/api/v2",
          },
        })
      );
    }
  );

  test("Back to rename keeps an edited base URL", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "",
        endpoints: ["GET /pets List pets"],
        skipped: [],
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/specs/openapi.json"
    );
    const baseUrl = await screen.findByRole("textbox", {
      name: add.rest.baseUrl.title,
    });
    await user.clear(baseUrl);
    await user.type(baseUrl, "https://staging.pets.example.com");

    await user.type(
      screen.getByRole("textbox", { name: add.name.title }),
      " API"
    );
    await user.click(screen.getByRole("button", { name: add.back }));
    await user.click(screen.getByRole("button", { name: add.continue }));

    expect(
      await screen.findByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("https://staging.pets.example.com");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("Back to a bad URL after an uploaded spec shows the URL error", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://prod.example.com",
        endpoints: ["GET /pets List pets"],
        skipped: [],
      },
    });
    const { user } = open({ kind: "api" });
    const spec = Object.assign(
      new File(["{}"], "openapi.json", { type: "application/json" }),
      { text: async () => "{}" }
    );
    await user.upload(screen.getByLabelText(add.api.upload.label), spec);
    await screen.findByText(
      add.api.upload.chosen.replace("{file}", "openapi.json")
    );
    await user.click(screen.getByRole("button", { name: add.continue }));
    await screen.findByRole("button", { name: /^Add$/ });

    await user.click(screen.getByRole("button", { name: add.back }));
    await user.type(
      screen.getByRole("textbox", { name: add.api.url.title }),
      "api.example.com/v2"
    );
    await user.click(screen.getByRole("button", { name: add.continue }));

    expect(screen.getByText(add.api.url.error)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^Add$/ })
    ).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("a spec with several servers asks which base URL to call", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "",
        endpoints: ["GET /pets List pets"],
        skipped: [],
      },
      "POST /api/admin/integrations": makeDetail({ id: 16 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/specs/openapi.json"
    );
    const baseUrl = await screen.findByRole("textbox", {
      name: add.rest.baseUrl.title,
    });
    expect(baseUrl).toHaveValue("https://pets.example.com");
    await user.clear(baseUrl);
    await submitWithoutSignIn(user);
    expect(
      await screen.findByText(add.rest.baseUrl.required)
    ).toBeInTheDocument();
    await user.type(baseUrl, "https://staging.pets.example.com/v1/");
    await submitWithoutSignIn(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          shape: "openapi",
          base_url: "https://staging.pets.example.com/v1",
        },
      })
    );
  });

  test("a server variable with no default asks for the base URL", async () => {
    mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://api.example.com/{version}",
        endpoints: ["GET /pets List pets"],
        skipped: [],
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://api.example.com/openapi.json"
    );
    expect(
      await screen.findByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("https://api.example.com/{version}");
  });

  test("a server that is not http(s) asks for the base URL", async () => {
    mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "ftp://files.example.com/api",
        endpoints: ["GET /pets List pets"],
        skipped: [],
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://api.example.com/openapi.json"
    );
    expect(
      await screen.findByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("ftp://files.example.com/api");
    await submitWithoutSignIn(user);
    expect(
      await screen.findByText(add.rest.baseUrl.required)
    ).toBeInTheDocument();
  });

  test("a spec that Onyx cannot add shows its error at the URL", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(
          JSON.stringify({
            error_code: "VALIDATION_ERROR",
            detail: "No methods found in OpenAPI schema",
          }),
          { status: 400 }
        ),
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/openapi.json"
    );

    expect(
      await screen.findByText(
        "The spec cannot be added: No methods found in OpenAPI schema"
      )
    ).toBeInTheDocument();
    // A spec that fails is not a GraphQL endpoint or a REST base URL.
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await user.type(
      screen.getByRole("textbox", { name: add.api.url.title }),
      "x"
    );
    expect(
      screen.queryByText(
        "The spec cannot be added: No methods found in OpenAPI schema"
      )
    ).not.toBeInTheDocument();
  });

  test("a URL with no spec and no GraphQL is a REST base URL", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () => failure(400),
      "POST /api/admin/integrations": makeDetail({ id: 14 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      // No path: the base URL must not end in "/".
      "https://billing.example.com"
    );
    expect(await screen.findByText(add.detected.rest)).toBeInTheDocument();
    await submitWithoutSignIn(user);
    expect(
      await screen.findByText(add.rest.endpoints.required)
    ).toBeInTheDocument();
    await user.type(
      screen.getByRole("textbox", { name: add.rest.endpoints.title }),
      "GET /invoices?status List invoices{enter}POST /invoices Create an invoice"
    );
    await submitWithoutSignIn(user);

    await waitFor(() =>
      expect(requestBody(fetchMock, "POST", "/api/admin/integrations")).toEqual(
        {
          name: "Billing",
          description: null,
          auth_mode: "none",
          auth_method: null,
          header_template: null,
          oauth_client: null,
          state: "available",
          organization_fields: null,
          config: {
            shape: "openapi",
            openapi_document: null,
            base_url: "https://billing.example.com",
            endpoints: [
              "GET /invoices?status List invoices",
              "POST /invoices Create an invoice",
            ],
          },
        }
      )
    );
  });

  test("a URL that Onyx cannot reach is a REST base URL with a warning", async () => {
    const detail =
      "The URL is blocked. An admin can allow it in SSRF Protection.";
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(JSON.stringify({ error_code: "BAD_GATEWAY", detail }), {
          status: 502,
        }),
      "POST /api/admin/integrations": makeDetail({ id: 15 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.internal/"
    );

    expect(
      await screen.findByText(
        add.detected.restUnreachable.replace("{detail}", detail)
      )
    ).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await user.type(
      screen.getByRole("textbox", { name: add.rest.endpoints.title }),
      "GET /invoices List invoices"
    );
    await submitWithoutSignIn(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          shape: "openapi",
          openapi_document: null,
          base_url: "https://billing.internal",
          endpoints: ["GET /invoices List invoices"],
        },
      })
    );
  });

  test("Continue checks an unreachable URL again after Back", async () => {
    const detail = "The URL timed out.";
    let reachable = false;
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () =>
        reachable
          ? failure(400)
          : new Response(
              JSON.stringify({ error_code: "BAD_GATEWAY", detail }),
              { status: 502 }
            ),
      "POST /api/integrations/graphql": {
        shape: "graphql",
        endpoint_url: "https://billing.example.com/graphql",
        graphql_schema: "type Query { invoices: Int }",
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.example.com/graphql"
    );
    await screen.findByText(
      add.detected.restUnreachable.replace("{detail}", detail)
    );

    reachable = true;
    await user.click(screen.getByRole("button", { name: add.back }));
    await user.click(screen.getByRole("button", { name: add.continue }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    expect(
      screen.queryByText(
        add.detected.restUnreachable.replace("{detail}", detail)
      )
    ).not.toBeInTheDocument();
  });

  test("Back to rename after a warning keeps the endpoints", async () => {
    const detail = "The URL timed out.";
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(JSON.stringify({ error_code: "BAD_GATEWAY", detail }), {
          status: 502,
        }),
      "POST /api/admin/integrations": makeDetail({ id: 15 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.internal/"
    );
    await user.type(
      await screen.findByRole("textbox", { name: add.rest.endpoints.title }),
      "GET /invoices List invoices"
    );

    await user.type(
      screen.getByRole("textbox", { name: add.name.title }),
      " API"
    );
    await user.click(screen.getByRole("button", { name: add.back }));
    await user.click(screen.getByRole("button", { name: add.continue }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(
      await screen.findByRole("textbox", { name: add.rest.endpoints.title })
    ).toHaveValue("GET /invoices List invoices");
  });

  test("a URL whose answer is over the spec size limit warns and is a REST base URL", async () => {
    const detail = "The spec is larger than 5 MB.";
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(
          JSON.stringify({ error_code: "PAYLOAD_TOO_LARGE", detail }),
          { status: 413 }
        ),
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.example.com/"
    );

    expect(
      await screen.findByText(
        add.detected.restTooLarge.replace("{detail}", detail)
      )
    ).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(
      screen.getByRole("textbox", { name: add.rest.endpoints.title })
    ).toBeInTheDocument();
  });

  test("an endpoint whose introspection fails is a REST base URL with no warning", async () => {
    const detail = "The URL did not answer in time.";
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () =>
        new Response(JSON.stringify({ error_code: "BAD_GATEWAY", detail }), {
          status: 502,
        }),
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.example.com/graphql"
    );

    // The spec GET reached the URL, so Onyx does not say it cannot reach it.
    expect(await screen.findByText(add.detected.rest)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  test("a spec prefills the name, sign-in and description, and a large one shows the picker", async () => {
    // A path with a space shows that the key comes from Onyx, not the line.
    const keys = Array.from({ length: 31 }, (_, i) =>
      i % 2 ? `POST /items/${i}` : `GET /items/${i} all`
    );
    const lines = keys.map((key, i) =>
      i % 2 ? `${key} Add` : `${key}?q Read`
    );
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://cloud.example.com/api",
        endpoints: lines,
        operation_keys: keys,
        skipped: [],
        title: "Onyx Cloud",
        description: "The Onyx API.",
        detected_sign_in: {
          auth_method: "api_key",
          header_template: { "X-Key": "{api_key}" },
          authorization_url: null,
          token_url: null,
          scopes: [],
        },
      },
      "POST /api/admin/integrations": makeDetail({ id: 15 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await user.click(
      await screen.findByRole("textbox", { name: add.api.url.title })
    );
    await user.paste("https://x.example.com");
    await user.click(screen.getByRole("button", { name: add.continue }));

    expect(
      await screen.findByRole("textbox", { name: add.name.title })
    ).toHaveValue("Onyx Cloud");
    const detected = screen.getByRole("radio", {
      name: "API key, one key for everyone",
    });
    expect(detected).toHaveAttribute("aria-checked", "true");
    expect(detected).toHaveTextContent(copy.signIn.detected);
    expect(screen.getByText("16 items selected")).toBeInTheDocument();
    // Each row shows the summary over the method and the path.
    expect(screen.getByText("/items/1")).toBeInTheDocument();
    expect(screen.getAllByText("POST").length).toBeGreaterThan(0);
    // The checkbox shows the selection; the text keeps its own colour.
    const selectedSummary = screen.getAllByText("all?q Read", {
      selector: "p",
    })[0]!;
    expect(selectedSummary.closest("tr")).toHaveAttribute("data-selected");
    expect(selectedSummary).toHaveClass("text-text-04");
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("secret");
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        name: "Onyx Cloud",
        description: "The Onyx API.",
        header_template: { "X-Key": "{api_key}" },
        config: {
          operations: keys.filter((key) => key.startsWith("GET ")),
        },
      })
    );
  });

  test("a large spec with no endpoint selected asks for one on Add", async () => {
    const keys = Array.from({ length: 31 }, (_, i) => `POST /items/${i}`);
    const lines = keys.map((key) => `${key} Add`);
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://cloud.example.com/api",
        endpoints: lines,
        operation_keys: keys,
        skipped: [],
        title: "Onyx Cloud",
      },
      "POST /api/admin/integrations": makeDetail({ id: 16 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await user.click(
      await screen.findByRole("textbox", { name: add.api.url.title })
    );
    await user.paste("https://x.example.com");
    await user.click(screen.getByRole("button", { name: add.continue }));
    await submitWithoutSignIn(user);

    expect(
      await screen.findByText(add.rest.endpoints.selectRequired)
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([input, init]) =>
          String(input) === "/api/admin/integrations" && init?.method === "POST"
      )
    ).toBe(false);
  });

  test("the endpoints cannot change while Add is pending", async () => {
    const keys = Array.from({ length: 31 }, (_, i) => `GET /items/${i}`);
    let finish: (value: Response) => void = () => {};
    mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://cloud.example.com/api",
        endpoints: keys.map((key) => `${key} Read`),
        operation_keys: keys,
        skipped: [],
        title: "Onyx Cloud",
      },
      "POST /api/admin/integrations": () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await user.click(
      await screen.findByRole("textbox", { name: add.api.url.title })
    );
    await user.paste("https://x.example.com");
    await user.click(screen.getByRole("button", { name: add.continue }));
    await submitWithoutSignIn(user);

    expect(
      await screen.findByRole("button", { name: add.adding })
    ).toBeInTheDocument();
    const row = screen.getAllByRole("checkbox", { name: "Select row" })[0]!;
    expect(row).toHaveAttribute("aria-disabled", "true");
    await user.click(row);
    expect(row).toHaveAttribute("aria-checked", "true");

    finish(new Response(null, { status: 500 }));
    await waitFor(() => expect(row).not.toHaveAttribute("aria-disabled"));
    await user.click(row);
    expect(row).toHaveAttribute("aria-checked", "false");
  });

  test("a new URL checks again and starts the setup over", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://pets.example.com",
        endpoints: ["GET /pets List pets"],
        skipped: [],
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://pets.example.com/v1/openapi.json"
    );
    await user.click(await screen.findByRole("radio", { name: "No sign-in" }));

    // The new spec calls the same server, but it is a new detection.
    await user.click(screen.getByRole("button", { name: add.back }));
    const url = screen.getByRole("textbox", { name: add.api.url.title });
    await user.clear(url);
    await user.type(url, "https://pets.example.com/v2/openapi.json");
    await user.click(screen.getByRole("button", { name: add.continue }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(
      await screen.findByRole("radio", {
        name: "API key, one key for everyone",
      })
    ).toHaveAttribute("aria-checked", "true");
  });

  test("a failed check is an error, not a REST base URL", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () => failure(500),
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.example.com"
    );

    expect(await screen.findByText(add.api.checkFailed)).toBeInTheDocument();
    expect(screen.queryByText(add.detected.rest)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);

    await user.type(screen.getByLabelText(add.api.url.title), "/v2");
    expect(screen.queryByText(add.api.checkFailed)).not.toBeInTheDocument();
  });

  test("a schema over the size limit shows the size error", async () => {
    const detail = "The schema is larger than 5 MB. Upload a smaller SDL file.";
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () =>
        new Response(JSON.stringify({ detail }), { status: 413 }),
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.example.com/graphql"
    );

    expect(
      await screen.findByText(add.api.specError.replace("{detail}", detail))
    ).toBeInTheDocument();
    expect(screen.queryByText(add.detected.rest)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  test("waits for the spec file and shows a read error", async () => {
    let finishRead: (text: string) => void = () => undefined;
    const pending = Object.assign(
      new File(["{}"], "openapi.json", { type: "application/json" }),
      {
        text: () =>
          new Promise<string>((resolve) => {
            finishRead = resolve;
          }),
      }
    );
    const { user } = open({ kind: "api" });
    await user.upload(screen.getByLabelText(add.api.upload.label), pending);
    expect(screen.getByRole("button", { name: add.continue })).toBeDisabled();
    expect(
      screen.getByRole("button", { name: add.api.upload.label })
    ).toBeDisabled();
    finishRead("{}");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: add.continue })).toBeEnabled()
    );

    await user.click(
      screen.getByRole("button", { name: add.api.upload.remove })
    );
    const broken = Object.assign(
      new File(["{}"], "openapi.json", { type: "application/json" }),
      { text: () => Promise.reject(new Error("unreadable")) }
    );
    await user.upload(screen.getByLabelText(add.api.upload.label), broken);
    expect(await screen.findByText(add.api.failed)).toBeInTheDocument();
  });

  test("a blank schema file blocks Continue until discarded", async () => {
    const fetchMock = mockFetch({});
    const { user } = open({ kind: "api" });
    await user.type(
      screen.getByRole("textbox", { name: add.api.url.title }),
      "https://api.example.com/graphql"
    );
    await user.upload(
      screen.getByLabelText(add.api.upload.label),
      Object.assign(new File([" \n"], "schema.graphql"), {
        text: async () => " \n",
      })
    );

    expect(await screen.findByText(add.api.failed)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: add.continue })).toBeDisabled();

    await user.click(
      screen.getByRole("button", { name: add.api.upload.remove })
    );
    expect(screen.queryByText(add.api.failed)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: add.continue })).toBeEnabled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("a spec file over the size limit blocks Continue until discarded", async () => {
    const read = jest.fn(() => Promise.resolve("{}"));
    const big = new File(["{}"], "openapi.json", { type: "application/json" });
    Object.defineProperties(big, {
      size: { value: 5 * 1024 * 1024 + 1 },
      text: { value: read },
    });
    const { user } = open({ kind: "api" });
    await user.type(
      screen.getByRole("textbox", { name: add.api.url.title }),
      "https://api.example.com"
    );
    await user.upload(screen.getByLabelText(add.api.upload.label), big);

    expect(await screen.findByText(add.api.tooLarge)).toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: add.continue })).toBeDisabled();

    await user.click(
      screen.getByRole("button", { name: add.api.upload.remove })
    );
    expect(screen.queryByText(add.api.tooLarge)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: add.continue })).toBeEnabled();
  });

  test("a GraphQL endpoint counts its queries and mutations", async () => {
    const schema = `"""Root"""
type Query {
  # A brace in a comment, such as }, does not end the type.
  """One ticket"""
  ticket(id: ID!, filter: Filter = {status: "open"}): Ticket
  tickets(first: Int): [Ticket!]!
}
type Mutation { ticketClose(id: ID!): Ticket }
type Ticket { id: ID! title: String! }
extend type Query { closedTickets: [Ticket!]! }`;
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": {
        shape: "graphql",
        endpoint_url: "https://api.example.com/graphql",
        graphql_schema: schema,
      },
      "POST /api/admin/integrations": makeDetail({ id: 15 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    expect(
      await screen.findByText("GraphQL API, 3 queries and 1 mutation")
    ).toBeInTheDocument();
    await submitWithoutSignIn(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          shape: "graphql",
          endpoint_url: "https://api.example.com/graphql",
          graphql_schema: schema,
        },
      })
    );
  });

  test("a GraphQL schema with deep argument nesting counts at once", async () => {
    const depth = 500_000;
    const schema = `type Query { a${"(".repeat(depth)}${")".repeat(depth)}: Int b: Int }`;
    mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": {
        shape: "graphql",
        endpoint_url: "https://api.example.com/graphql",
        graphql_schema: schema,
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    expect(
      await screen.findByText("GraphQL API, 2 queries and 0 mutations")
    ).toBeInTheDocument();
  });

  test("a GraphQL schema with a long name and no colon counts at once", async () => {
    const schema = `type Query { a: Int b: Int ${"x".repeat(100_000)} }`;
    mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": {
        shape: "graphql",
        endpoint_url: "https://api.example.com/graphql",
        graphql_schema: schema,
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    expect(
      await screen.findByText("GraphQL API, 2 queries and 0 mutations")
    ).toBeInTheDocument();
  });

  test("a GraphQL schema with unclosed headers and quotes counts at once", async () => {
    // Each line alone takes seconds with a regex that rescans after a failed
    // match.
    const schema = [
      "type Query { a: Int b: Int }",
      "type Query ".repeat(40_000),
      "schema @".repeat(40_000),
      `"${'\\"'.repeat(100_000)}`,
    ].join("\n");
    mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": {
        shape: "graphql",
        endpoint_url: "https://api.example.com/graphql",
        graphql_schema: schema,
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    expect(
      await screen.findByText("GraphQL API, 2 queries and 0 mutations")
    ).toBeInTheDocument();
  });

  test("a schema block without a mutation root counts no mutations", async () => {
    mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": {
        shape: "graphql",
        endpoint_url: "https://api.example.com/graphql",
        graphql_schema: `schema { query: Root }
type Root { ticket: Ticket }
type Mutation { ticketClose(id: ID!): Ticket }
type Ticket { id: ID! }`,
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    expect(
      await screen.findByText("GraphQL API, 1 query and 0 mutations")
    ).toBeInTheDocument();
  });

  test("asks for a URL or a spec", async () => {
    const fetchMock = mockFetch({});
    const { user } = open({ kind: "api" });
    await user.click(screen.getByRole("button", { name: add.continue }));
    expect(screen.getByText(add.api.url.error)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("Use existing", () => {
  const COPILOT_URL = "https://api.githubcopilot.com/mcp";

  /** The user's GitHub integration, plus any other mocked routes. */
  function mockGitHub(
    access: Parameters<typeof makeAccess>[0] = {},
    routes: Parameters<typeof mockFetch>[0] = {}
  ) {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    return mockFetch({
      "/api/admin/integrations": [],
      "/api/integrations": [
        makeMemberIntegration({
          id: 16,
          name: "GitHub",
          server_url: null,
          access: makeAccess({ can_manage: true, ...access }),
        }),
      ],
      ...routes,
    });
  }

  function openPrefill(name: string, serverUrl: string) {
    return open({
      kind: "prefill",
      prefill: { name, serverUrl, transport: "STREAMABLE_HTTP" },
    });
  }

  async function expectNoOffer(heading: RegExp) {
    await screen.findByRole("heading", { level: 1, name: heading });
    expect(
      screen.queryByRole("button", { name: "Use GitHub" })
    ).not.toBeInTheDocument();
  }

  test("a server of a brand the user already has offers that integration", async () => {
    const fetchMock = mockGitHub(
      {},
      { "PUT /api/admin/integrations/16/server-urls": [COPILOT_URL] }
    );
    const { user, onClose } = openPrefill("github", COPILOT_URL);

    expect(
      await screen.findByText(add.useExisting.title.replace("{name}", "GitHub"))
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use GitHub" }));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(
      requestBody(fetchMock, "PUT", "/api/admin/integrations/16/server-urls")
    ).toEqual({ url: COPILOT_URL });
  });

  test("a changed URL no longer offers to link the original one", async () => {
    mockGitHub();
    const { user } = openPrefill("github", COPILOT_URL);
    expect(
      await screen.findByRole("button", { name: "Use GitHub" })
    ).toBeVisible();

    await user.click(screen.getByRole("button", { name: add.back }));
    const url = screen.getByRole("textbox", { name: add.mcp.url.title });
    await user.clear(url);
    await user.type(url, "https://other.example.com/mcp");
    await user.click(screen.getByRole("button", { name: add.continue }));
    await screen.findByText(add.mcp.probe.oauth);

    expect(
      screen.queryByRole("button", { name: "Use GitHub" })
    ).not.toBeInTheDocument();
  });

  test("a server of an unknown brand offers nothing", async () => {
    mockGitHub();
    openPrefill("context7", "https://mcp.context7.com/mcp");
    await expectNoOffer(/context7/);
  });
});

describe("Review screen", () => {
  const SPEC = {
    shape: "openapi",
    openapi_document: '{"info": {"title": "Pet Store"}}',
    base_url: "https://pets.example.com",
    endpoints: ["GET /pets List pets"],
    skipped: [],
    title: "Pet Store",
  };

  async function review(kind: "mcp_server" | "api", url: string, spec = true) {
    mockProbe.mockResolvedValue({
      ...OAUTH_PROBE,
      kind: "public",
      server_name: "Docs Server",
    });
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => (spec ? SPEC : failure(400)),
      "POST /api/integrations/graphql": () => failure(400),
      "POST /api/admin/integrations": makeDetail({ id: 21 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind });
    await user.click(screen.getByRole("textbox"));
    await user.paste(url);
    await user.click(screen.getByRole("button", { name: add.continue }));
    return { user, fetchMock };
  }

  test.each([
    ["api", "https://pets.example.com/o.json", true, "Pet Store"],
    ["mcp_server", "https://docs.example.com/mcp", true, "Docs Server"],
    ["api", "https://api.billing.example.com", false, "billing.example.com"],
  ] as const)(
    "names a %s from what Onyx found",
    async (kind, url, spec, name) => {
      await review(kind, url, spec);
      expect(
        await screen.findByRole("textbox", { name: add.name.title })
      ).toHaveValue(name);
    }
  );

  test("Add saves the integration, the shared key and the access in one request", async () => {
    const { user, fetchMock } = await review(
      "api",
      "https://pets.example.com/o.json"
    );
    await submit(user);
    expect(await screen.findByText(copy.signIn.keyRequired)).toBeVisible();
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    await user.click(screen.getByRole("button", { name: add.onlyMe }));
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        header_template: { Authorization: "Bearer {api_key}" },
        state: "off",
        organization_fields: { api_key: "sk-123" },
      })
    );
  });

  test("an MCP URL edited on review is checked again before Add", async () => {
    const { user, fetchMock } = await review(
      "mcp_server",
      "https://docs.example.com/mcp"
    );
    const url = await screen.findByRole("textbox", { name: add.mcp.url.title });
    await user.clear(url);
    await user.click(url);
    await user.paste("https://other.example.com/mcp");
    mockProbe.mockResolvedValue({ ...OAUTH_PROBE, transport: null });
    await submit(user);

    await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(2));
    expect(mockProbe.mock.calls[1]?.[0]).toBe("https://other.example.com/mcp");
    expect(() =>
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toThrow();
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          server_url: "https://other.example.com/mcp",
          transport: "STREAMABLE_HTTP",
        },
      })
    );
  });

  test("a shared key stays when the same MCP server is checked again", async () => {
    mockProbe.mockResolvedValue({
      kind: "unreachable",
      reason: "connection_failed",
    });
    mockFetch({ "/api/admin/integrations": [] });
    const { user } = open({ kind: "mcp_server" });
    await user.click(screen.getByRole("textbox"));
    await user.paste("https://mcp.example.com/mcp");
    await user.click(screen.getByRole("button", { name: add.continue }));
    await user.click(
      await screen.findByRole("radio", { name: /one key for everyone/ })
    );
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    await user.click(screen.getByRole("button", { name: add.back }));
    await user.click(screen.getByRole("button", { name: add.continue }));

    await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(2));
    await user.click(
      await screen.findByRole("radio", { name: /one key for everyone/ })
    );
    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveValue("sk-123");
  });

  test("a shared key does not go to the API of a new check", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await user.click(await screen.findByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    await user.click(screen.getByRole("button", { name: add.back }));
    const url = screen.getByRole("textbox", { name: add.api.url.title });
    await user.clear(url);
    await user.click(url);
    await user.paste("https://other.example.com/o.json");
    await user.click(screen.getByRole("button", { name: add.continue }));

    expect(await screen.findByLabelText(copy.signIn.keyTitle)).toHaveValue("");
  });

  test("a shared key does not go to an edited Base URL", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await user.click(await screen.findByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    const baseUrl = screen.getByRole("textbox", {
      name: add.rest.baseUrl.title,
    });
    // The same API: the key stays.
    await user.type(baseUrl, " ");
    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveValue("sk-123");
    await user.clear(baseUrl);
    await user.click(baseUrl);
    await user.paste("https://other.example.com");

    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveValue("");
  });

  test("literal braces in a header are not a credential field", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await user.click(
      await screen.findByRole("combobox", { name: copy.signIn.sendAsTitle })
    );
    await user.click(
      await screen.findByRole("option", { name: "Custom header template" })
    );
    const value = screen.getByRole("textbox", {
      name: copy.signIn.header.value.title,
    });
    await user.clear(value);
    await user.click(value);
    await user.paste("{{literal}} {api_key}");

    expect(screen.getByLabelText(copy.signIn.keyTitle)).toBeVisible();
    expect(screen.queryByLabelText("{literal")).toBeNull();
    expect(screen.queryByLabelText("literal")).toBeNull();
  });

  test("a blank custom header name says why Add does nothing", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await user.click(
      await screen.findByRole("combobox", { name: copy.signIn.sendAsTitle })
    );
    await user.click(
      await screen.findByRole("option", { name: "Custom header" })
    );
    await submit(user);

    expect(
      await screen.findByText(copy.signIn.header.name.error)
    ).toBeVisible();
  });

  test("a custom header named Authorization-Token stays a custom header", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await user.click(
      await screen.findByRole("combobox", { name: copy.signIn.sendAsTitle })
    );
    await user.click(
      await screen.findByRole("option", { name: "Custom header" })
    );
    const headerName = screen.getByRole("textbox", {
      name: copy.signIn.header.name.title,
    });
    await user.type(headerName, "Authorization-Token");

    expect(
      screen.getByRole("textbox", { name: copy.signIn.header.name.title })
    ).toHaveValue("Authorization-Token");
  });

  test("an edit of the key clears the error of a refused Add", async () => {
    const { user, fetchMock } = await review(
      "api",
      "https://pets.example.com/o.json"
    );
    fetchMock.mockImplementation(
      async () =>
        new Response(JSON.stringify({ detail: "The key is wrong." }), {
          status: 400,
        })
    );
    await user.click(await screen.findByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-bad");
    await submit(user);
    expect(await screen.findByText("The key is wrong.")).toBeVisible();

    await user.type(screen.getByLabelText(copy.signIn.keyTitle), "2");
    expect(screen.queryByText("The key is wrong.")).toBeNull();
  });

  test("OAuth on a custom API shows the redirect URI and every field of its app", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await user.click(
      await screen.findByRole("radio", { name: "OAuth, each user signs in" })
    );
    expect(
      screen.getByLabelText(copy.catalog.steps.redirectUri)
    ).toHaveTextContent("/oauth-config/callback");
    for (const label of ["authorizationUrl", "tokenUrl", "clientId"] as const)
      expect(screen.getByLabelText(copy.signIn.oauth[label])).toBeVisible();
  });
});
