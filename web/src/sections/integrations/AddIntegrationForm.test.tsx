import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { SvgLink } from "@opal/icons";
import AddIntegrationForm, {
  type AddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import {
  mcpDetected,
  mcpRegistrationUnavailable,
  mcpSignIn,
} from "@/sections/integrations/signIn";
import messages from "@/i18n/messages/en.json";
import type { PlaygroundCaps } from "@/lib/playground/caps";
import { MCPTransportType } from "@/lib/mcp/types";
import {
  makeDetail,
  makeProbe,
  mockFetch as mockFetchRoutes,
  mockProbe,
  optionStarting,
  requestBody,
} from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import { FetchError } from "@/lib/fetcher";

const copy = messages.admin.integrations;
const add = copy.add;
let mockGlobalHolder = true;
let mockManager = true;

/** The MCP setup step loads the catalog to suggest a known server. */
function mockFetch(routes: Parameters<typeof mockFetchRoutes>[0]) {
  return mockFetchRoutes({ "/api/integrations/catalog": [], ...routes });
}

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
let mockGroups: { id: number; name: string }[] = [];
jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: () => ({ data: mockGroups }),
}));
let mockUsers: { id: string; email: string }[] = [];
jest.mock("@/hooks/useShareableUsers", () => ({
  __esModule: true,
  default: () => ({ data: mockUsers }),
}));
let mockCaps: PlaygroundCaps = {};
jest.mock("@/lib/playground/hooks", () => ({
  ...jest.requireActual("@/lib/playground/hooks"),
  usePlaygroundCaps: () => ({ caps: mockCaps, isLoading: false }),
}));

const OAUTH_PROBE = makeProbe({}, { transport: MCPTransportType.SSE });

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
  mockGroups = [];
  mockUsers = [];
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
  await connect(user, urlLabel, url);
  await rename(user, name);
}

async function connect(
  user: ReturnType<typeof setupUser>,
  urlLabel: string,
  url: string
): Promise<void> {
  // Waits for the form, and pastes rather than types: each typed key
  // re-renders the form, which under CI load ran past Jest's 5 s limit.
  await user.click(await screen.findByRole("textbox", { name: urlLabel }));
  await user.paste(url);
  await user.click(screen.getByRole("button", { name: add.continue }));
  await continueWithName(user);
}

/** Continue under the name and description, once a check passed with a
 * name: it shows the other sections. */
async function continueWithName(
  user: ReturnType<typeof setupUser>
): Promise<void> {
  await waitFor(() =>
    expect(screen.queryByRole("status", { name: add.detecting })).toBeNull()
  );
  const name = screen.queryByRole("textbox", { name: add.name.title });
  const next = screen.queryByRole("button", { name: add.continue });
  if (name && next && (name as HTMLInputElement).value.trim())
    await user.click(next);
}

/** The name shows after a check passes, filled in from what Onyx found. A
 * check that stops at the URL leaves it hidden, or locked, and alone. */
async function rename(
  user: ReturnType<typeof setupUser>,
  name: string
): Promise<void> {
  await waitFor(() =>
    expect(screen.queryByRole("status", { name: add.detecting })).toBeNull()
  );
  const field = screen.queryByRole("textbox", { name: add.name.title });
  if (!field || field.closest("fieldset:disabled")) return;
  await user.clear(field);
  await user.click(field);
  await user.paste(name);
  await continueWithName(user);
}

/** Checks the URL again after an edit, once the sections show, and waits
 * for the check to end. */
async function checkAgain(user: ReturnType<typeof setupUser>): Promise<void> {
  await user.click(screen.getByRole("button", { name: add.checkAgain }));
  await waitFor(() =>
    expect(screen.queryByRole("status", { name: add.detecting })).toBeNull()
  );
}

async function submit(user: ReturnType<typeof setupUser>): Promise<void> {
  await user.click(await screen.findByRole("button", { name: /^Add$/ }));
}

/** The sections after the URL show from the first check that passes,
 * with Add; an edit of the URL after it locks them until a new check. */
function expectLocked(locked: boolean): void {
  const name = screen.queryByRole("textbox", { name: add.name.title });
  const addButton = screen.queryByRole("button", { name: /^Add$/ });
  if (locked) {
    if (name) expect(name).toBeDisabled();
    if (addButton) expect(addButton).toBeDisabled();
  } else {
    expect(name).toBeEnabled();
    expect(addButton).toBeEnabled();
  }
}

/** Replaces the URL, after its pencil once a check passed, which locks the
 * other sections until Check Again checks it. */
async function editUrl(
  user: ReturnType<typeof setupUser>,
  label: string,
  url: string
): Promise<void> {
  const edit = screen.queryByRole("button", { name: add.editUrl });
  if (edit) await user.click(edit);
  const field = screen.getByRole("textbox", { name: label });
  await user.clear(field);
  await user.click(field);
  await user.paste(url);
}

/** Checks the checked URL again: its pencil, then Enter. */
async function checkSameUrlAgain(
  user: ReturnType<typeof setupUser>,
  label: string
): Promise<void> {
  await user.click(screen.getByRole("button", { name: add.editUrl }));
  await user.type(screen.getByRole("textbox", { name: label }), "{Enter}");
  await waitFor(() =>
    expect(screen.queryByRole("status", { name: add.detecting })).toBeNull()
  );
}

/** The Advanced fold at the end of the form. */
function advancedFold(): HTMLElement {
  return screen.getByRole("button", { name: `Expand ${add.advanced}` });
}

/** Waits for the sign-in that the check found, marked Recommended. */
async function findRecommended(): Promise<void> {
  expect(
    (await screen.findAllByText(copy.signIn.recommended)).length
  ).toBeGreaterThan(0);
}

const METHOD = copy.signIn.method.title;

/** The sign-in method select, which shows the chosen method. */
const SHARE = messages.chat.modals.share;
/** A menu's open list carries its label too: match only the trigger. */
const TRIGGER = { selector: ":not([role=listbox])" };

/** The scope menu of Access: Only those invited (Restricted) or Anyone in
 * your organization. */
const scopeOf = (name: string) => `Access of ${name}`;
/** The level for everyone, beside the scope while it is not Restricted. */
const levelOf = (name: string) => `Access of ${name} for everyone`;

/** The access for everyone, as Restricted, Available or Required. */
function accessValue(name: string): string {
  if (
    screen.getByLabelText(scopeOf(name), TRIGGER).textContent ===
    SHARE.scope.invitedOnly.label
  )
    return "Restricted";
  return screen.getByLabelText(levelOf(name), TRIGGER).textContent ?? "";
}

/** Sets the access for everyone through the scope and level menus. */
async function setAccess(
  user: ReturnType<typeof setupUser>,
  name: string,
  value: "Restricted" | "Available" | "Required"
): Promise<void> {
  if (value === "Restricted") {
    await user.click(screen.getByRole("button", { name: scopeOf(name) }));
    await user.click(
      screen.getByRole("option", { name: SHARE.scope.invitedOnly.label })
    );
    return;
  }
  if (!screen.queryByRole("button", { name: levelOf(name) })) {
    await user.click(screen.getByRole("button", { name: scopeOf(name) }));
    await user.click(
      screen.getByRole("option", { name: SHARE.scope.organization.label })
    );
  }
  if (accessValue(name) === value) return;
  await user.click(screen.getByRole("button", { name: levelOf(name) }));
  await user.click(
    screen.getByRole("option", { name: new RegExp(`^${value}`) })
  );
}

const rowMenu = (name: string) => `Setting for ${name}`;

function methodField(): HTMLElement {
  return screen.getByRole("combobox", { name: METHOD });
}

/** Picks the sign-in method, then whose account Onyx uses when asked. */
async function chooseSignIn(
  user: ReturnType<typeof setupUser>,
  method: string,
  account?: string
): Promise<void> {
  if ((methodField() as HTMLInputElement).value !== method) {
    await user.click(methodField());
    await user.click(optionStarting(method));
  }
  if (account) await user.click(screen.getByRole("tab", { name: account }));
}

describe("MCP server", () => {
  test("a server that the catalog knows links to its catalog setup", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    mockFetch({
      "/api/admin/integrations": [],
      // Only the fields that the suggestion reads.
      "/api/integrations/catalog": [
        {
          key: "linear",
          name: "Linear",
          can_set_up: true,
          can_set_up_personally: true,
          products: [{ url: "https://mcp.linear.app/mcp" }],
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

  test("a server URL with its own query is not the catalog server", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    mockFetch({
      "/api/admin/integrations": [],
      "/api/integrations/catalog": [
        {
          key: "linear",
          name: "Linear",
          can_set_up: true,
          products: [{ url: "https://mcp.linear.app/mcp" }],
        },
      ],
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Linear",
      add.mcp.url.title,
      "https://MCP.linear.app/mcp?workspace=acme"
    );

    expect(
      await screen.findByRole("textbox", { name: add.mcp.url.title })
    ).toHaveValue("https://mcp.linear.app/mcp?workspace=acme");
    expect(
      screen.queryByText(add.useCatalogTitle.replace("{name}", "Linear"))
    ).toBeNull();
  });

  test.each([
    ["a member who is no manager", false, "Only you can use it."],
    ["an admin", true, "Only you can use it. You can share it later."],
  ])(
    "%s on Customize adds their own integration and signs in, through the member routes",
    async (_, admin, personal) => {
      mockGlobalHolder = mockManager = admin;
      mockProbe.mockResolvedValue(OAUTH_PROBE);
      const tab = {
        closed: false,
        close: jest.fn(),
        location: { href: "" },
        sessionStorage: { setItem: jest.fn() },
      };
      const opened = jest
        .spyOn(window, "open")
        .mockImplementation(() => tab as never);
      const fetchMock = mockFetch({
        "POST /api/integrations": makeDetail({ id: 14 }),
        "/api/integrations": [],
        "/api/action-policies/integration/14": {
          users_can_save_always_allow: false,
          actions: [],
        },
        "POST /api/integrations/14/oauth/start": {
          authorization_url: "https://mcp.example.com/authorize",
        },
      });
      const { user } = open({ kind: "mcp_server" }, "customize");
      await fillConnect(
        user,
        "Docs",
        add.mcp.url.title,
        "https://mcp.example.com/mcp"
      );
      await findRecommended();
      // The page description says what to enter, then who can use it.
      expect(
        screen.getByText(`${add.modal.mcp_server.description} ${personal}`)
      ).toBeVisible();
      // Only the user's own sign-in: organization credentials are set up in
      // the Admin panel, also by an admin.
      await user.click(methodField());
      expect(screen.getAllByRole("option")).toHaveLength(3);
      for (const method of ["No sign-in", "API key", "OAuth"])
        expect(optionStarting(method)).toBeInTheDocument();
      await user.keyboard("{Escape}");
      expect(
        screen.queryByRole("tablist", { name: copy.signIn.account.title })
      ).not.toBeInTheDocument();
      expect(screen.queryByText(copy.access.title)).not.toBeInTheDocument();
      expect(methodField()).toHaveValue("OAuth");
      await submit(user);
      await waitFor(() =>
        expect(
          requestBody(fetchMock, "POST", "/api/integrations/14/oauth/start")
        ).toEqual({
          organization: false,
          return_path: "/app/customize/integrations/14",
        })
      );
      expect(opened).toHaveBeenCalledWith("about:blank", "_blank");
      const body = requestBody(fetchMock, "POST", "/api/integrations");
      expect(body).toMatchObject({
        name: "Docs",
        auth_mode: "individual",
        auth_method: "oauth2",
      });
      expect(body).not.toHaveProperty("state");
      expect(
        fetchMock.mock.calls.some(([input]) =>
          String(input).includes("/api/admin")
        )
      ).toBe(false);
    }
  );

  test("on Customize, the user's own key is saved with the add as their connection", async () => {
    mockGlobalHolder = mockManager = false;
    mockProbe.mockResolvedValue({
      kind: "auth_unknown",
      transport: "STREAMABLE_HTTP",
    });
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
    // A server that asks for a key: the user's own key.
    await screen.findByText(add.mcp.probe.authUnknown);
    expect(methodField()).toHaveValue("API key");
    await user.type(
      screen.getByLabelText(copy.signIn.personalKeyTitle),
      "my-key"
    );
    await submit(user);
    await waitFor(() =>
      expect(requestBody(fetchMock, "POST", "/api/integrations")).toMatchObject(
        {
          auth_mode: "individual",
          auth_method: "api_key",
          user_fields: { api_key: "my-key" },
          organization_fields: null,
        }
      )
    );
    await waitFor(() =>
      expect(window.location.pathname).toBe("/app/customize/integrations/14")
    );
  });

  test("on Customize, a refused personal key shows under the key field", async () => {
    mockGlobalHolder = mockManager = false;
    mockProbe.mockResolvedValue({
      kind: "auth_unknown",
      transport: "STREAMABLE_HTTP",
    });
    mockFetch({
      "POST /api/integrations": new Response(
        JSON.stringify({
          detail: "Docs refused the key. Check it and try again.",
          error_code: "CREDENTIAL_INVALID",
        }),
        { status: 400 }
      ),
      "/api/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" }, "customize");
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await screen.findByText(add.mcp.probe.authUnknown);
    await user.type(
      screen.getByLabelText(copy.signIn.personalKeyTitle),
      "wrong"
    );
    await submit(user);

    expect(await screen.findByText(copy.signIn.keyRefused)).toBeVisible();
    expect(
      screen.queryByText("Docs refused the key. Check it and try again.")
    ).not.toBeInTheDocument();
  });

  test("on Customize, the OAuth client block is the admin's", async () => {
    mockGlobalHolder = mockManager = false;
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    mockFetch({ "/api/integrations": [] });
    const { user } = open({ kind: "mcp_server" }, "customize");
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await findRecommended();
    expect(methodField()).toHaveValue("OAuth");
    expect(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    ).toBeVisible();
  });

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
    await findRecommended();
    expect(methodField()).toHaveValue("OAuth");
    expect(screen.getByRole("tab", { name: "Each User" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await user.click(methodField());
    expect(optionStarting("OAuth")).toHaveTextContent(copy.signIn.recommended);
    await user.keyboard("{Escape}");
    // The check found registration, so the client select recommends it.
    await user.click(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    );
    expect(optionStarting("Register automatically")).toHaveTextContent(
      copy.signIn.recommended
    );
    await user.keyboard("{Escape}");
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
    // The admin's own account is not connected yet, so no test runs.
    expect(window.location.search).not.toContain("test=");
  });

  test("an add with no sign-in opens the page that tests the connection", async () => {
    mockProbe.mockResolvedValue({
      ...OAUTH_PROBE,
      kind: "public",
      server_name: "Docs",
    });
    mockFetch({
      "POST /api/admin/integrations": makeDetail({
        id: 12,
        setup_reason: null,
      }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await submit(user);

    await waitFor(() =>
      expect(window.location.pathname + window.location.search).toBe(
        "/admin/integrations/12?tab=actions&test=1"
      )
    );
  });

  test("names the server from the resource name when Onyx cannot tell its sign-in", async () => {
    mockProbe.mockResolvedValue({
      kind: "auth_unknown",
      transport: null,
      resource_name: "Acme Tickets",
    });
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.acme.com/mcp");

    expect(
      await screen.findByRole("textbox", { name: add.name.title })
    ).toHaveValue("Acme Tickets");
  });

  test("a failed check of an edited URL keeps the setup, and Escape returns to the checked URL", async () => {
    mockProbe.mockResolvedValueOnce(OAUTH_PROBE).mockResolvedValueOnce({
      kind: "unreachable",
      reason: "connection_failed",
    });
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();

    await editUrl(user, add.mcp.url.title, "https://down.example.com/mcp");
    await user.keyboard("{Enter}");
    expect(
      await screen.findByText(add.mcp.probe.unreachable)
    ).toBeInTheDocument();
    const url = screen.getByRole("textbox", { name: add.mcp.url.title });
    expect(url).toHaveValue("https://down.example.com/mcp");
    expectLocked(true);

    await user.keyboard("{Escape}");
    expect(url).toHaveValue("https://mcp.example.com/mcp");
    expect(url).toHaveAttribute("readonly");
    expect(screen.queryByText(add.mcp.probe.unreachable)).toBeNull();
    expectLocked(false);
  });

  test("leaving an edited URL checks it", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();

    await editUrl(user, add.mcp.url.title, "https://mcp.example.com/v2");
    await user.click(
      screen.getByRole("textbox", { name: add.description.title })
    );

    await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(2));
    expect(mockProbe.mock.calls[1]?.[0]).toBe("https://mcp.example.com/v2");
    await waitFor(() => expectLocked(false));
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
    await findRecommended();

    await user.click(methodField());
    await user.click(optionStarting("OAuth"));
    const eachUser = screen.getByRole("tab", { name: "Each User" });
    await user.click(eachUser);
    expect(methodField()).toHaveValue("OAuth");
    expect(eachUser).toHaveAttribute("aria-selected", "true");
    expect(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    ).toHaveValue("Register automatically");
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
    await findRecommended();

    await user.click(methodField());
    expect(optionStarting("OAuth")).toBeInTheDocument();
    expect(() => optionStarting("Pass-through")).toThrow();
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
    await findRecommended();

    // Client credentials are one sign-in by Onyx for everyone.
    await chooseSignIn(user, "OAuth", "Machine to Machine");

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
    await user.click(advancedFold());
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

  test("an unreachable server stays on the URL with its error and no Detected mark", async () => {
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

    expectLocked(true);
    expect(screen.queryByText(copy.signIn.recommended)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: add.continue })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: add.continue }));
    await continueWithName(user);

    await findRecommended();
    expect(mockProbe).toHaveBeenCalledTimes(2);
  });

  test("a server with no detected transport does not keep the last one", async () => {
    mockProbe
      .mockResolvedValueOnce(OAUTH_PROBE)
      .mockResolvedValueOnce({ kind: "auth_unknown", transport: null });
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
    await findRecommended();
    await editUrl(user, add.mcp.url.title, "https://other.example.com/mcp");
    await checkAgain(user);
    await screen.findByText(add.mcp.probe.authUnknown);
    await chooseSignIn(user, "No sign-in");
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
    mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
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
    await continueWithName(user);
    await screen.findByText(add.mcp.probe.authUnknown);
    await chooseSignIn(user, "No sign-in");
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({ config: { transport: "SSE" } })
    );
  });

  test("the same URL checked again keeps the sign-in and transport", async () => {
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
    await findRecommended();
    await chooseSignIn(user, "No sign-in");
    await user.click(advancedFold());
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
    await checkSameUrlAgain(user, add.mcp.url.title);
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
    // Enter checks the same URL again.
    expect(mockProbe).toHaveBeenCalledTimes(2);
  });

  test("shows only the URL until a check passes, then the other sections with the URL read-only", async () => {
    let answer: (probe: unknown) => void = () => {};
    mockProbe.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      })
    );
    const { user } = open({ kind: "mcp_server" });
    const url = await screen.findByRole("textbox", { name: add.mcp.url.title });
    expect(
      screen.queryByRole("textbox", { name: add.name.title })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("combobox", { name: METHOD })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: new RegExp(`^Expand ${add.advanced}`),
      })
    ).not.toBeInTheDocument();
    // The form opens on the URL, and Add waits for a setup to add.
    expect(url).toHaveFocus();
    expect(screen.queryByRole("button", { name: /^Add$/ })).toBeNull();

    await user.click(screen.getByRole("button", { name: add.continue }));
    expect(screen.getByText(add.mcp.url.error)).toBeInTheDocument();
    expect(mockProbe).not.toHaveBeenCalled();

    // Enter in the URL field checks it, with a spinner in the field.
    await user.click(url);
    await user.paste("https://mcp.example.com/mcp");
    await user.keyboard("{Enter}");
    expect(mockProbe).toHaveBeenCalledTimes(1);
    expect(
      screen.getByRole("status", { name: add.detecting })
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: add.continue })).toBeDisabled();

    await act(async () => answer(OAUTH_PROBE));
    // Step 2: the name and description, with Continue at the end of the card.
    const name = await screen.findByRole("textbox", { name: add.name.title });
    expect(name).toBeEnabled();
    expect(
      screen.getByRole("textbox", { name: add.description.title })
    ).toBeEnabled();
    expect(url).toHaveAttribute("readonly");
    expect(screen.getByRole("button", { name: add.editUrl })).toBeEnabled();
    expect(screen.getByRole("button", { name: add.continue })).toBeEnabled();
    expect(screen.queryByRole("combobox", { name: METHOD })).toBeNull();
    expect(
      screen.queryByRole("region", { name: copy.access.title })
    ).toBeNull();
    expect(
      screen.queryByRole("button", {
        name: new RegExp(`^Expand ${add.advanced}`),
      })
    ).toBeNull();
    expect(screen.queryByRole("button", { name: /^Add$/ })).toBeNull();

    // Step 3: Continue shows the rest and focuses the sign-in.
    await user.click(screen.getByRole("button", { name: add.continue }));
    await findRecommended();
    expectLocked(false);
    expect(methodField()).toHaveFocus();
    expect(methodField()).toHaveValue("OAuth");
    expect(screen.getByRole("tab", { name: "Each User" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(
      screen.getByRole("region", { name: copy.access.title })
    ).toBeVisible();
    expect(advancedFold()).toBeVisible();
    expect(
      screen.queryByRole("button", { name: add.continue })
    ).not.toBeInTheDocument();
  });

  test("Continue under the name needs a name, and Enter in the name continues", async () => {
    mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
    const { user } = open({ kind: "mcp_server" });
    // An IP address suggests no name.
    await connect(user, add.mcp.url.title, "https://10.0.0.5/mcp");
    const name = await screen.findByRole("textbox", { name: add.name.title });
    expect(name).toHaveValue("");

    await user.click(screen.getByRole("button", { name: add.continue }));
    expect(screen.getByText(add.name.required)).toBeVisible();
    expect(name).toHaveFocus();
    expect(screen.queryByRole("combobox", { name: METHOD })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Add$/ })).toBeNull();

    await user.type(name, "Internal{Enter}");
    expect(await screen.findByRole("combobox", { name: METHOD })).toHaveFocus();
    expect(screen.getByRole("button", { name: /^Add$/ })).toBeEnabled();
  });

  test("Enter that picks an IME candidate in the name does not continue", async () => {
    mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://10.0.0.5/mcp");
    const name = await screen.findByRole("textbox", { name: add.name.title });
    await user.type(name, "Internal");

    fireEvent.keyDown(name, { key: "Enter", isComposing: true });

    expect(screen.queryByRole("combobox", { name: METHOD })).toBeNull();
  });

  test("a URL check after Continue keeps the sections, and the name changes with no second Continue", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();

    await editUrl(user, add.mcp.url.title, "https://mcp.example.com/v2");
    expect(methodField()).toBeInTheDocument();
    expectLocked(true);
    await user.keyboard("{Enter}");
    await waitFor(() => expectLocked(false));
    expect(methodField()).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: add.continue })).toBeNull();

    await rename(user, "Docs v2");
    expect(screen.getByRole("button", { name: /^Add$/ })).toBeEnabled();
  });

  test("an edited URL locks the sections with their drafts until a check passes", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();
    const description = screen.getByRole("textbox", {
      name: add.description.title,
    });
    await user.click(description);
    await user.paste("Team docs");

    // The pencil alone locks nothing.
    await user.click(screen.getByRole("button", { name: add.editUrl }));
    const url = screen.getByRole("textbox", { name: add.mcp.url.title });
    expect(url).not.toHaveAttribute("readonly");
    expect(url).toHaveFocus();
    expectLocked(false);

    await user.type(url, "/v2");
    expectLocked(true);
    expect(screen.getByRole("textbox", { name: add.name.title })).toBeVisible();
    expect(description).toHaveValue("Team docs");
    expect(screen.queryByText(copy.signIn.recommended)).not.toBeInTheDocument();

    // Escape drops the edit and unlocks the sections.
    await user.keyboard("{Escape}");
    expect(url).toHaveValue("https://mcp.example.com/mcp");
    expectLocked(false);

    await user.click(screen.getByRole("button", { name: add.editUrl }));
    await user.type(url, "/v2");
    await user.keyboard("{Enter}");
    await findRecommended();
    expect(mockProbe).toHaveBeenCalledTimes(2);
    expectLocked(false);
    expect(
      screen.getByRole("textbox", { name: add.description.title })
    ).toHaveValue("Team docs");
  });

  test("Check Again keeps a sign-in that the user typed, also when the new probe finds another method", async () => {
    mockProbe.mockResolvedValueOnce(OAUTH_PROBE).mockResolvedValueOnce({
      kind: "auth_unknown",
      transport: null,
    });
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();
    await chooseSignIn(user, "OAuth", "Organization");

    await editUrl(user, add.mcp.url.title, "https://other.example.com/mcp");
    await checkAgain(user);

    expect(mockProbe).toHaveBeenCalledTimes(2);
    expect(methodField()).toHaveValue("OAuth");
    expect(screen.getByRole("tab", { name: "Organization" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
  });

  test("a different server clears the typed client secret and keeps the client ID", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();
    await chooseSignIn(user, "OAuth", "Machine to Machine");
    await user.type(
      screen.getByRole("textbox", { name: copy.signIn.oauth.clientId }),
      "client-1"
    );
    await user.type(
      screen.getByLabelText(copy.signIn.oauth.clientSecret),
      "secret-1"
    );

    await editUrl(user, add.mcp.url.title, "https://other.example.com/mcp");
    await checkAgain(user);

    expect(
      screen.getByRole("textbox", { name: copy.signIn.oauth.clientId })
    ).toHaveValue("client-1");
    expect(screen.getByLabelText(copy.signIn.oauth.clientSecret)).toHaveValue(
      ""
    );
  });

  test("Check Again applies a new method that the probe finds when the user typed no sign-in", async () => {
    mockProbe.mockResolvedValueOnce(OAUTH_PROBE).mockResolvedValueOnce({
      kind: "auth_unknown",
      transport: null,
    });
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();
    expect(methodField()).toHaveValue("OAuth");

    await editUrl(user, add.mcp.url.title, "https://other.example.com/mcp");
    await checkAgain(user);

    expect(methodField()).toHaveValue("API key");
  });

  test("Check Again of the same URL checks it again and shows the spinner for a moment", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://mcp.example.com/mcp");
    await findRecommended();

    await user.click(screen.getByRole("button", { name: add.editUrl }));
    // The URL did not change: Enter checks it again.
    await user.keyboard("{Enter}");
    expect(mockProbe).toHaveBeenCalledTimes(2);
    // The probe answers at once; after its answer settles, the spinner
    // still shows.
    for (let tick = 0; tick < 5; tick++) await act(async () => {});
    expect(
      screen.getByRole("status", { name: add.detecting })
    ).toBeInTheDocument();
    await waitFor(() => expectLocked(false));
  });

  test("the page title stays the title of the type after the check and a typed name", async () => {
    mockProbe.mockResolvedValue({
      kind: "public",
      transport: "STREAMABLE_HTTP",
      tool_count: 2,
      server_name: "Docs Server",
    });
    open({
      kind: "prefill",
      prefill: {
        name: "Docs",
        serverUrl: "https://docs.example.com/mcp",
        transport: "STREAMABLE_HTTP",
      },
    });
    const { user } = { user: setupUser() };
    const title = add.modal.mcp_server.title;
    expect(
      await screen.findByRole("heading", { level: 1, name: title })
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByRole("textbox", { name: add.name.title })
      ).toBeEnabled()
    );
    await rename(user, "Team Docs");
    expect(
      screen.getByRole("heading", { level: 1, name: title })
    ).toBeInTheDocument();
  });

  test("Cancel asks first when the form has data, and leaves at once when it is empty", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user, onClose } = open({ kind: "mcp_server" });
    await user.click(await screen.findByRole("button", { name: add.cancel }));
    expect(onClose).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("textbox", { name: add.mcp.url.title }));
    await user.paste("https://mcp.example.com/mcp");
    await user.click(screen.getByRole("button", { name: add.cancel }));
    const unsaved = messages.chat.modals.unsavedChanges;
    expect(await screen.findByText(unsaved.body.description)).toBeVisible();
    await user.click(
      screen.getByRole("button", { name: unsaved.cancelButton.label })
    );
    expect(onClose).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: add.cancel }));
    await user.click(
      await screen.findByRole("button", { name: unsaved.discardButton.label })
    );
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  test("the Advanced section is the last section, after Access, and holds the published endpoints of a registered client", async () => {
    mockProbe.mockResolvedValue(OAUTH_PROBE);
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await findRecommended();
    const access = screen.getByRole("button", { name: scopeOf("Docs") });
    const advanced = screen.getByRole("region", { name: add.advanced });
    expect(
      access.compareDocumentPosition(advanced) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    const sections = screen
      .getAllByRole("region")
      .filter((region) => region.hasAttribute("data-detail-section"));
    expect(sections.at(-1)).toBe(advanced);
    // The sign-in has no fold of its own.
    expect(
      within(
        screen.getByRole("region", { name: copy.signIn.title })
      ).queryByRole("button", { name: /^Expand/ })
    ).not.toBeInTheDocument();

    await user.click(advancedFold());
    expect(
      within(advanced).getByRole("textbox", {
        name: copy.signIn.oauth.authorizationUrl,
      })
    ).toHaveAttribute("readonly");
    expect(
      within(advanced).getByRole("combobox", {
        name: add.mcp.transport.title,
      })
    ).toHaveValue(add.mcp.transport.sse);
  });

  test("an entered OAuth client gets its scopes in the Advanced section", async () => {
    mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Docs",
      add.mcp.url.title,
      "https://mcp.example.com/mcp"
    );
    await chooseSignIn(user, "OAuth", "Each User");
    await user.click(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    );
    await user.click(optionStarting("Enter all details"));
    await user.click(advancedFold());
    expect(
      within(screen.getByRole("region", { name: add.advanced })).getByRole(
        "textbox",
        { name: copy.signIn.oauth.scopes.title }
      )
    ).toBeVisible();
  });

  test.each([
    [
      "a resource name",
      { resource_name: "Acme Docs" },
      "https://mcp.acme.io/mcp",
      "Acme Docs",
    ],
    ["no resource name", {}, "https://mcp.acme.io/mcp", "acme.io"],
    ["an IP address", {}, "http://10.0.0.5:8000/mcp", ""],
    ["localhost", {}, "http://localhost:8000/mcp", ""],
  ])(
    "an OAuth server with %s suggests its name",
    async (_case, extra, url, name) => {
      mockProbe.mockResolvedValue({ ...OAUTH_PROBE, ...extra });
      const { user } = open({ kind: "mcp_server" });
      await connect(user, add.mcp.url.title, url);
      expect(
        await screen.findByRole("textbox", { name: add.name.title })
      ).toHaveValue(name);
    }
  );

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
    await findRecommended();
    await user.click(advancedFold());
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
    await continueWithName(user);
    await findRecommended();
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
    // The endpoints show in their own card, with the fields of Configuration.
    expect(
      await screen.findByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("https://pets.example.com/api/v3");
    expect(
      screen.getByRole("textbox", { name: "Path for endpoint 2" })
    ).toHaveValue("/pets");
    expect(
      screen.getByRole("textbox", { name: "Name for endpoint 2" })
    ).toHaveValue("Add a pet");
    await submit(user);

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

  test("shows each endpoint of a spec as a row to edit, and Add sends the edit", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "https://pets.example.com",
        endpoints: ["GET /pets?limit&page List pets", "DELETE /pets/{petId} "],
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
      "https://pets.example.com/openapi.json"
    );

    const name = await screen.findByRole("textbox", {
      name: "Name for endpoint 1",
    });
    expect(name).toHaveValue("List pets");
    expect(
      screen.getByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("/pets?limit&page");
    expect(
      screen.queryByText(add.detected.skippedTitle)
    ).not.toBeInTheDocument();
    await user.clear(name);
    await user.type(name, "Find pets");
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          endpoints: [
            "GET /pets?limit&page Find pets",
            "DELETE /pets/{petId} ",
          ],
          operations: null,
        },
      })
    );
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
    expectLocked(true);
    expect(screen.getByRole("button", { name: add.continue })).toBeEnabled();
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
    [
      "no server",
      "",
      "https://pets.example.com/api/v2/",
      "https://pets.example.com/api/v2",
      true,
    ],
    [
      "no server, under the spec file's URL",
      "",
      "https://pets.example.com/specs/openapi.json",
      "https://pets.example.com",
      true,
    ],
    [
      "a relative server",
      "/api/v3",
      "https://pets.example.com/api/v3/openapi.json",
      "https://pets.example.com/api/v3",
      true,
    ],
    [
      "an absolute server",
      "https://prod.example.com",
      "https://pets.example.com/specs/openapi.json",
      "https://prod.example.com",
      false,
    ],
  ])(
    "an uploaded spec with %s takes the API's server URL as its base URL",
    async (_case, specBaseUrl, url, base, guessed) => {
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
      await user.click(
        await screen.findByRole("textbox", { name: add.api.url.title })
      );
      await user.paste(url);
      const spec = Object.assign(
        new File(["{}"], "openapi.json", { type: "application/json" }),
        { text: async () => "{}" }
      );
      await user.upload(screen.getByLabelText(add.api.upload.label), spec);
      await continueWithName(user);
      const baseUrl = await screen.findByRole("textbox", {
        name: add.rest.baseUrl.title,
      });
      expect(baseUrl).toHaveValue(base);
      if (guessed)
        expect(screen.getByText(add.rest.baseUrl.guessed)).toBeVisible();
      else expect(screen.queryByText(add.rest.baseUrl.guessed)).toBeNull();
      await rename(user, "Pets");
      await submit(user);

      await waitFor(() =>
        expect(
          requestBody(fetchMock, "POST", "/api/admin/integrations")
        ).toMatchObject({
          config: { shape: "openapi", base_url: base },
        })
      );
    }
  );

  test("the same URL checked again keeps an edited base URL", async () => {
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
    await checkSameUrlAgain(user, add.api.url.title);

    expect(
      await screen.findByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("https://staging.pets.example.com");
    // Enter checks the same URL again.
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  test("an uploaded spec is checked at once, and a bad URL typed after it shows the URL error", async () => {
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
    // The spec goes on by itself: no Continue click on the URL.
    await rename(user, "Prod API");
    await waitFor(() => expectLocked(false));
    expect(
      screen.getByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("https://prod.example.com");

    await user.click(screen.getByRole("button", { name: add.editUrl }));
    await user.type(
      screen.getByRole("textbox", { name: add.api.url.title }),
      "api.example.com/v2"
    );
    await checkAgain(user);

    expect(screen.getByText(add.api.url.error)).toBeInTheDocument();
    expectLocked(true);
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
    await submit(user);
    expect(
      await screen.findByText(add.rest.baseUrl.required)
    ).toBeInTheDocument();
    await user.type(baseUrl, "https://staging.pets.example.com/v1/");
    await submit(user);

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
    await submit(user);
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
    await submit(user);
    expect(
      await screen.findByText(add.rest.endpoints.required)
    ).toBeInTheDocument();
    await user.type(
      screen.getByRole("textbox", { name: "Path for endpoint 1" }),
      "/invoices?status"
    );
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 1" }),
      "List invoices"
    );
    await user.click(
      screen.getByRole("button", { name: add.rest.endpoints.add })
    );
    await user.click(
      screen.getByRole("combobox", { name: "Method for endpoint 2" })
    );
    await user.click(await screen.findByRole("option", { name: "POST" }));
    await user.type(
      screen.getByRole("textbox", { name: "Path for endpoint 2" }),
      "/invoices"
    );
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 2" }),
      "Create an invoice"
    );
    await submit(user);

    await waitFor(() =>
      expect(requestBody(fetchMock, "POST", "/api/admin/integrations")).toEqual(
        {
          name: "Billing",
          description: null,
          auth_mode: "none",
          auth_method: null,
          header_template: null,
          oauth_client: null,
          group_settings: [],
          added_user_ids: [],
          organization_fields: null,
          user_fields: null,
          config: {
            shape: "openapi",
            openapi_document: null,
            base_url: "https://billing.example.com",
            endpoints: [
              "GET /invoices?status List invoices",
              "POST /invoices Create an invoice",
            ],
            operations: null,
          },
        }
      )
    );
  });

  test("a URL that Onyx cannot reach stays on the URL, with endpoints by hand second", async () => {
    const detail = "Onyx could not connect to the spec URL.";
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(JSON.stringify({ error_code: "BAD_GATEWAY", detail }), {
          status: 502,
        }),
      "POST /api/admin/integrations": makeDetail({ id: 15 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://billing.internal/");

    expect(
      await screen.findByText(add.detected.unreachable)
    ).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expectLocked(true);
    expect(
      screen.queryByRole("textbox", { name: "Path for endpoint 1" })
    ).not.toBeInTheDocument();
    // The two ways on without the URL look alike.
    expect(
      screen.getByRole("button", { name: add.detected.addByHand })
    ).toHaveAttribute("data-interactive-prominence", "tertiary");
    expect(
      screen.getByRole("button", { name: add.api.upload.label })
    ).toHaveAttribute("data-interactive-prominence", "tertiary");

    await user.click(
      screen.getByRole("button", { name: add.detected.addByHand })
    );
    await continueWithName(user);
    expect(
      await screen.findByText(add.detected.restUnreachable)
    ).toBeInTheDocument();
    expect(
      screen.queryByText(detail, { exact: false })
    ).not.toBeInTheDocument();
    await rename(user, "Billing");
    await user.type(
      screen.getByRole("textbox", { name: "Path for endpoint 1" }),
      "/invoices"
    );
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 1" }),
      "List invoices"
    );
    await submit(user);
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

  test("Continue checks an unreachable URL again after an edit", async () => {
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
    await connect(
      user,
      add.api.url.title,
      "https://billing.example.com/graphql"
    );
    await screen.findByText(add.detected.unreachable);

    reachable = true;
    await editUrl(
      user,
      add.api.url.title,
      "https://billing.example.com/graphql"
    );
    await user.click(screen.getByRole("button", { name: add.continue }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    expect(
      screen.queryByText(add.detected.unreachable)
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: add.detected.addByHand })
    ).not.toBeInTheDocument();
  });

  test("the same URL checked again after a warning keeps the endpoints", async () => {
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
    await connect(user, add.api.url.title, "https://billing.internal/");
    await user.click(
      await screen.findByRole("button", { name: add.detected.addByHand })
    );
    await continueWithName(user);
    await user.type(
      await screen.findByRole("textbox", { name: "Path for endpoint 1" }),
      "/invoices"
    );
    await user.type(
      screen.getByRole("textbox", { name: "Name for endpoint 1" }),
      "List invoices"
    );

    await user.type(
      screen.getByRole("textbox", { name: add.name.title }),
      " API"
    );
    await checkSameUrlAgain(user, add.api.url.title);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await user.click(
      await screen.findByRole("button", { name: add.detected.addByHand })
    );
    await continueWithName(user);
    expect(
      await screen.findByRole("textbox", { name: "Path for endpoint 1" })
    ).toHaveValue("/invoices");
    expect(
      screen.getByRole("textbox", { name: "Name for endpoint 1" })
    ).toHaveValue("List invoices");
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
      screen.getByRole("textbox", { name: "Path for endpoint 1" })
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

  /** An import of a spec with more endpoints than the Add flow lists. */
  function largeSpec(keys: string[], lines = keys.map((key) => `${key} Run`)) {
    return {
      shape: "openapi",
      openapi_document: "{}",
      base_url: "https://cloud.example.com/api",
      endpoints: lines,
      operation_keys: keys,
      skipped: [],
      title: "Onyx Cloud",
    };
  }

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
        ...largeSpec(keys, lines),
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
    await connect(user, add.api.url.title, "https://x.example.com");

    expect(
      await screen.findByRole("textbox", { name: add.name.title })
    ).toHaveValue("Onyx Cloud");
    expect(methodField()).toHaveValue("API key");
    expect(screen.getByRole("tab", { name: "Organization" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await user.click(methodField());
    expect(optionStarting("API key")).toHaveTextContent(
      copy.signIn.recommended
    );
    await user.keyboard("{Escape}");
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

  test("the same API checked again keeps the typed key and the chosen operations", async () => {
    const keys = Array.from({ length: 31 }, (_, i) => `GET /items/${i}`);
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        ...largeSpec(keys),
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
    await connect(user, add.api.url.title, "https://x.example.com");
    const rows = await screen.findAllByRole("checkbox", { name: "Select row" });
    await user.click(rows[0]!);
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("secret");

    await checkSameUrlAgain(user, add.api.url.title);

    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveValue("secret");
    expect(screen.getByText("30 items selected")).toBeInTheDocument();
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        organization_fields: { api_key: "secret" },
        config: { operations: keys.slice(1) },
      })
    );
  });

  test("a spec from the URL shows read-only in the endpoints card, with Replace", async () => {
    mockFetch({
      "POST /api/integrations/openapi": {
        ...largeSpec(["GET /items"]),
        spec_url: "https://x.example.com/openapi.json",
      },
    });
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://x.example.com");

    const spec = await screen.findByRole("textbox", {
      name: add.rest.import.chosenTitle,
    });
    expect(spec).toHaveValue("https://x.example.com/openapi.json");
    expect(spec).toHaveAttribute("readonly");
    expect(
      screen.queryByRole("textbox", { name: add.rest.import.url })
    ).toBeNull();

    await user.click(
      screen.getByRole("button", { name: add.rest.import.replace })
    );
    expect(
      screen.getByRole("textbox", { name: add.rest.import.url })
    ).toBeVisible();
    expect(
      screen.queryByRole("textbox", { name: add.rest.import.chosenTitle })
    ).toBeNull();
  });

  test("a large spec with no endpoint selected asks for one on Add", async () => {
    const keys = Array.from({ length: 31 }, (_, i) => `POST /items/${i}`);
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": largeSpec(keys),
      "POST /api/admin/integrations": makeDetail({ id: 16 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://x.example.com");
    await submit(user);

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
      "POST /api/integrations/openapi": largeSpec(keys),
      "POST /api/admin/integrations": () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://x.example.com");
    await submit(user);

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

  test("a new URL checks again and keeps the sign-in that the user chose", async () => {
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
    await waitFor(() => expectLocked(false));
    await chooseSignIn(user, "No sign-in");
    await chooseSignIn(user, "API key", "Organization");

    // The new spec calls the same server, but it is a new detection.
    await editUrl(
      user,
      add.api.url.title,
      "https://pets.example.com/v2/openapi.json"
    );
    await checkAgain(user);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await waitFor(() => expectLocked(false));
    expect(methodField()).toHaveValue("API key");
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

  test("a GraphQL endpoint shows its schema in the GraphQL fields", async () => {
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
      await screen.findByRole("textbox", { name: add.graphql.schema.title })
    ).toHaveValue(schema);
    expect(
      screen.getByRole("textbox", { name: add.graphql.endpointUrl.title })
    ).toHaveValue("https://api.example.com/graphql");
    // A public endpoint needs no key, so Add works at once.
    expect(methodField()).toHaveValue("No sign-in");
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        auth_mode: "none",
        organization_fields: null,
        config: {
          shape: "graphql",
          endpoint_url: "https://api.example.com/graphql",
          graphql_schema: schema,
        },
      })
    );
  });

  test("a base URL that Onyx guessed is flagged until it is edited", async () => {
    mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "",
        endpoints: ["GET /pets List pets"],
        skipped: [],
        spec_url: "https://api.example.com/docs/openapi.json",
      },
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Pets",
      add.api.url.title,
      "https://api.example.com/docs/openapi.json"
    );
    const field = await screen.findByRole("textbox", {
      name: add.rest.baseUrl.title,
    });
    expect(field).toHaveValue("https://api.example.com");
    expect(screen.getByText(add.rest.baseUrl.guessed)).toBeInTheDocument();
    await user.type(field, "/v1");
    expect(
      screen.queryByText(add.rest.baseUrl.guessed)
    ).not.toBeInTheDocument();
  });

  test("a server variable left in the base URL asks for a real value", async () => {
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": {
        shape: "openapi",
        openapi_document: "{}",
        base_url: "http://127.0.0.1:{port}/var2",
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
    const hint = add.rest.baseUrl.variable.replace("{variable}", "{port}");
    expect(await screen.findByText(hint)).toBeInTheDocument();
    await submit(user);
    expect(await screen.findByText(hint)).toBeInTheDocument();
    expect(
      screen.queryByText(add.rest.baseUrl.required)
    ).not.toBeInTheDocument();
    expect(() =>
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toThrow();
  });

  test("a spec file URL over the size limit does not become the base URL", async () => {
    mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(
          JSON.stringify({
            error_code: "PAYLOAD_TOO_LARGE",
            detail: "The spec is larger than 5 MB.",
          }),
          { status: 413 }
        ),
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Billing",
      add.api.url.title,
      "https://billing.example.com/huge/openapi.json"
    );
    expect(
      await screen.findByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("");
  });

  test("a URL that answers 404 asks to fix it, with endpoints by hand second", async () => {
    mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(
          JSON.stringify({
            error_code: "INVALID_INPUT",
            detail: "The spec URL answered with HTTP 404.",
            answer_status: 404,
          }),
          { status: 400 }
        ),
      "POST /api/integrations/graphql": () => failure(400),
    });
    const { user } = open({ kind: "api" });
    await connect(
      user,
      add.api.url.title,
      "https://billing.example.com/nothing/here"
    );

    expect(await screen.findByText(add.detected.notFound)).toBeInTheDocument();
    expect(screen.queryByText(add.detected.rest)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("textbox", { name: "Path for endpoint 1" })
    ).not.toBeInTheDocument();
    // The two ways on without the URL look alike.
    expect(
      screen.getByRole("button", { name: add.detected.addByHand })
    ).toHaveAttribute("data-interactive-prominence", "tertiary");
    expect(
      screen.getByRole("button", { name: add.api.upload.label })
    ).toHaveAttribute("data-interactive-prominence", "tertiary");

    await user.click(
      screen.getByRole("button", { name: add.detected.addByHand })
    );
    await continueWithName(user);
    expect(
      await screen.findByRole("textbox", { name: "Path for endpoint 1" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: add.rest.baseUrl.title })
    ).toHaveValue("https://billing.example.com");
    expect(screen.getByText(add.detected.restNotFound)).toBeInTheDocument();
  });

  test("a URL that Onyx's network rules block keeps the reason after endpoints by hand", async () => {
    const detail =
      "Onyx cannot fetch the spec: Access to hostname 'billing.internal' is not allowed.";
    mockFetch({
      "POST /api/integrations/openapi": () =>
        new Response(
          JSON.stringify({ error_code: "BAD_GATEWAY", detail, blocked: true }),
          { status: 502 }
        ),
    });
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://billing.internal/");
    await user.click(
      await screen.findByRole("button", { name: add.detected.addByHand })
    );
    await continueWithName(user);

    expect(
      await screen.findByText(
        add.detected.restBlocked.replace("{detail}", detail)
      )
    ).toBeInTheDocument();
  });

  test("a GraphQL endpoint that answers an error is GraphQL, with Try again and the schema upload", async () => {
    const endpoint = "https://api.example.com/err/graphql";
    const detail =
      "The API answered with an error: Ticket service unavailable.";
    let answers = 0;
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () =>
        ++answers === 1
          ? new Response(
              JSON.stringify({
                error_code: "INVALID_INPUT",
                detail,
                graphql_error: true,
              }),
              { status: 400 }
            )
          : {
              shape: "graphql",
              endpoint_url: endpoint,
              graphql_schema: "type Query { tickets: Int }",
            },
    });
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, endpoint);

    expect(await screen.findByText(detail)).toBeInTheDocument();
    expect(screen.queryByText(add.detected.rest)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("textbox", { name: "Path for endpoint 1" })
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: add.graphql.schema.title })
    ).toHaveValue("");

    await user.click(
      screen.getByRole("button", { name: add.detected.tryAgain })
    );
    await waitFor(() =>
      expect(
        screen.getByRole("textbox", { name: add.graphql.schema.title })
      ).toHaveValue("type Query { tickets: Int }")
    );
    expect(screen.queryByText(detail)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  /** Mocks a GraphQL endpoint whose first introspection answers an error
   * and whose later ones answer `schema`. */
  function mockGraphqlError(schema = "type Query { tickets: Int }") {
    let answers = 0;
    return mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": (init?: RequestInit) =>
        ++answers === 1
          ? new Response(
              JSON.stringify({
                error_code: "INVALID_INPUT",
                detail: "The API answered with an error: Down.",
                graphql_error: true,
              }),
              { status: 400 }
            )
          : {
              shape: "graphql",
              endpoint_url: JSON.parse(String(init?.body)).endpoint_url,
              graphql_schema: schema,
            },
      "POST /api/admin/integrations": makeDetail({ id: 16 }),
      "/api/admin/integrations": [],
    });
  }

  function introspections(fetchMock: jest.SpyInstance): unknown[] {
    return fetchMock.mock.calls
      .filter(([input]) => String(input) === "/api/integrations/graphql")
      .map(([, init]) => JSON.parse(String(init?.body)));
  }

  test("Try again checks the endpoint URL as the user edited it", async () => {
    const fixed = "https://api.example.com/v2/graphql";
    const fetchMock = mockGraphqlError();
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://api.example.com/graphql");
    await screen.findByText("The API answered with an error: Down.");
    const endpoint = screen.getByRole("textbox", {
      name: add.graphql.endpointUrl.title,
    });
    await user.clear(endpoint);
    await user.type(endpoint, fixed);

    await user.click(
      screen.getByRole("button", { name: add.detected.tryAgain })
    );

    await waitFor(() =>
      expect(
        screen.getByRole("textbox", { name: add.graphql.schema.title })
      ).toHaveValue("type Query { tickets: Int }")
    );
    expect(introspections(fetchMock).at(-1)).toEqual({ endpoint_url: fixed });
    expect(
      screen.getByRole("textbox", { name: add.graphql.endpointUrl.title })
    ).toHaveValue(fixed);
  });

  test("a GraphQL error loads the schema with the shared key on Add", async () => {
    const endpoint = "https://api.example.com/graphql";
    const fetchMock = mockGraphqlError();
    const { user } = open({ kind: "api" });
    await fillConnect(user, "Tickets", add.api.url.title, endpoint);
    await screen.findByText("The API answered with an error: Down.");
    await chooseSignIn(user, "API key", "Organization");
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("tk-1");
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          shape: "graphql",
          endpoint_url: endpoint,
          graphql_schema: "type Query { tickets: Int }",
        },
      })
    );
    expect(introspections(fetchMock).at(-1)).toEqual({
      endpoint_url: endpoint,
      header_template: { Authorization: "Bearer {api_key}" },
      fields: { api_key: "tk-1" },
    });
  });

  test("an uploaded GraphQL schema keeps the upload to replace it", async () => {
    mockGraphqlError();
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://api.example.com/graphql");
    await screen.findByText("The API answered with an error: Down.");

    await user.upload(
      document.querySelector<HTMLInputElement>('input[accept^=".graphql"]')!,
      new File(["type Query { a: Int }"], "schema.graphql")
    );

    await waitFor(() =>
      expect(
        screen.getByRole("textbox", { name: add.graphql.schema.title })
      ).toHaveValue("type Query { a: Int }")
    );
    // The upload stays, to replace the schema.
    expect(
      document.querySelector('input[accept^=".graphql"]')
    ).toBeInTheDocument();
    expect(
      screen.queryByText("The API answered with an error: Down.")
    ).not.toBeInTheDocument();
  });

  test("a cleared GraphQL schema is not sent on Add", async () => {
    const fetchMock = mockGraphqlError();
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    await screen.findByText("The API answered with an error: Down.");
    await user.upload(
      document.querySelector<HTMLInputElement>('input[accept^=".graphql"]')!,
      new File(["type Query { a: Int }"], "schema.graphql")
    );
    const schemaField = await screen.findByRole("textbox", {
      name: add.graphql.schema.title,
    });
    await waitFor(() =>
      expect(schemaField).toHaveValue("type Query { a: Int }")
    );

    await user.clear(schemaField);
    await submit(user);

    expect(
      await screen.findByText(add.graphql.schema.required)
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([input, init]) =>
          String(input) === "/api/admin/integrations" && init?.method === "POST"
      )
    ).toBe(false);
  });

  test("a cleared GraphQL schema with one key for everyone loads it with the key on Add", async () => {
    const fetchMock = mockGraphqlError();
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    await screen.findByText("The API answered with an error: Down.");
    await chooseSignIn(user, "API key", "Organization");
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("tk-1");
    await user.upload(
      document.querySelector<HTMLInputElement>('input[accept^=".graphql"]')!,
      new File(["type Query { a: Int }"], "schema.graphql")
    );
    const schemaField = await screen.findByRole("textbox", {
      name: add.graphql.schema.title,
    });
    await waitFor(() =>
      expect(schemaField).toHaveValue("type Query { a: Int }")
    );

    await user.clear(schemaField);
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: { graphql_schema: "type Query { tickets: Int }" },
      })
    );
    expect(introspections(fetchMock).at(-1)).toMatchObject({
      fields: { api_key: "tk-1" },
    });
  });

  test("Add waits while a replacement GraphQL schema file is read", async () => {
    mockGraphqlError();
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "Tickets",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    await screen.findByText("The API answered with an error: Down.");
    const input = () =>
      document.querySelector<HTMLInputElement>('input[accept^=".graphql"]')!;
    await user.upload(
      input(),
      new File(["type Query { a: Int }"], "schema.graphql")
    );
    await waitFor(() =>
      expect(
        screen.getByRole("textbox", { name: add.graphql.schema.title })
      ).toHaveValue("type Query { a: Int }")
    );
    expect(screen.getByRole("button", { name: /^Add$/ })).toBeEnabled();

    // The read of the next file does not end.
    jest
      .spyOn(FileReader.prototype, "readAsText")
      .mockImplementation(() => undefined);
    await user.upload(
      input(),
      new File(["type Query { b: Int }"], "other.graphql")
    );

    expect(screen.getByRole("button", { name: /^Add$/ })).toBeDisabled();
  });

  test("a pasted GraphQL schema over the size limit is not taken", async () => {
    mockGraphqlError();
    const { user } = open({ kind: "api" });
    await connect(user, add.api.url.title, "https://api.example.com/graphql");
    await screen.findByText("The API answered with an error: Down.");

    act(() =>
      screen.getByRole("button", { name: add.graphql.schema.upload }).focus()
    );
    await user.paste(`type Query { a: Int }${" ".repeat(6 * 1024 * 1024)}`);

    expect(await screen.findByText(add.api.tooLarge)).toBeInTheDocument();
    expect(
      screen.getByText("The API answered with an error: Down.")
    ).toBeInTheDocument();
  });

  test("a GraphQL API that needs a key says why Add needs a schema when each user adds a key", async () => {
    mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () =>
        new Response(
          JSON.stringify({
            error_code: "INVALID_INPUT",
            detail: add.detected.graphqlNeedsKey,
            needs_key: true,
          }),
          { status: 400 }
        ),
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "GitHub",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    await screen.findByText(add.detected.graphqlNeedsKey);
    await chooseSignIn(user, "API key", "Each User");
    await submit(user);

    // That option has no key field, so the copy names the one that has.
    expect(
      await screen.findByText(
        add.graphql.schema.needsSharedKey.replace("{option}", "Organization")
      )
    ).toBeInTheDocument();
    expect(
      screen.queryByText(add.graphql.schema.required)
    ).not.toBeInTheDocument();
  });

  test("on Customize, a GraphQL API that needs a key asks for the user's own key, not one key now", async () => {
    mockGlobalHolder = mockManager = false;
    mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () =>
        new Response(
          JSON.stringify({
            error_code: "INVALID_INPUT",
            detail: add.detected.graphqlNeedsKey,
            needs_key: true,
          }),
          { status: 400 }
        ),
      "/api/integrations": [],
    });
    const { user } = open({ kind: "api" }, "customize");
    await fillConnect(
      user,
      "GitHub",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    await screen.findByText(add.detected.graphqlNeedsKey);
    await chooseSignIn(user, "No sign-in");
    await submit(user);

    expect(
      await screen.findByText(add.graphql.schema.needsOwnKey)
    ).toBeInTheDocument();
    expect(
      screen.queryByText(add.graphql.schema.needsKey)
    ).not.toBeInTheDocument();
  });

  test("a GraphQL API that needs a key loads its schema with the key on Add", async () => {
    const endpoint = "https://api.example.com/graphql";
    const schema = "type Query { viewer: String }";
    let introspections = 0;
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () =>
        ++introspections === 1
          ? new Response(
              JSON.stringify({
                error_code: "INVALID_INPUT",
                detail: add.detected.graphqlNeedsKey,
                needs_key: true,
              }),
              { status: 400 }
            )
          : {
              shape: "graphql",
              endpoint_url: endpoint,
              graphql_schema: schema,
            },
      "POST /api/admin/integrations": makeDetail({ id: 16 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(user, "GitHub", add.api.url.title, endpoint);

    expect(
      await screen.findByText(add.detected.graphqlNeedsKey)
    ).toBeInTheDocument();
    expect(screen.queryByText(add.detected.rest)).not.toBeInTheDocument();
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("ghp-1");
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        config: {
          shape: "graphql",
          endpoint_url: endpoint,
          graphql_schema: schema,
        },
        organization_fields: { api_key: "ghp-1" },
      })
    );
    const withKey = fetchMock.mock.calls.filter(
      ([input]) => String(input) === "/api/integrations/graphql"
    )[1];
    expect(JSON.parse(String(withKey?.[1]?.body))).toEqual({
      endpoint_url: endpoint,
      header_template: { Authorization: "Bearer {api_key}" },
      fields: { api_key: "ghp-1" },
    });
  });

  test("a GraphQL API that refuses the key while Onyx loads its schema shows the error under the key field", async () => {
    const refusal = "The endpoint refused the key. Check the key.";
    let introspections = 0;
    const fetchMock = mockFetch({
      "POST /api/integrations/openapi": () => failure(400),
      "POST /api/integrations/graphql": () =>
        new Response(
          JSON.stringify(
            ++introspections === 1
              ? {
                  error_code: "INVALID_INPUT",
                  detail: add.detected.graphqlNeedsKey,
                  needs_key: true,
                }
              : { error_code: "CREDENTIAL_INVALID", detail: refusal }
          ),
          { status: 400 }
        ),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "api" });
    await fillConnect(
      user,
      "GitHub",
      add.api.url.title,
      "https://api.example.com/graphql"
    );
    await screen.findByText(add.detected.graphqlNeedsKey);
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("wrong");
    await submit(user);

    expect(await screen.findByText(copy.signIn.keyRefused)).toBeVisible();
    // Not at the foot of the page, far from the key.
    expect(screen.queryByText(refusal)).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(
        ([input, init]) =>
          String(input) === "/api/admin/integrations" && init?.method === "POST"
      )
    ).toBe(false);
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

  async function expectNoOffer(name: string) {
    expect(
      await screen.findByRole("textbox", { name: add.name.title })
    ).toHaveValue(name);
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
    await continueWithName(user);

    await editUrl(user, add.mcp.url.title, "https://other.example.com/mcp");
    await checkAgain(user);
    await findRecommended();

    expect(
      screen.queryByRole("button", { name: "Use GitHub" })
    ).not.toBeInTheDocument();
  });

  test("a server of an unknown brand offers nothing", async () => {
    mockGitHub();
    openPrefill("context7", "https://mcp.context7.com/mcp");
    await expectNoOffer("context7");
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
    await user.click(
      screen.getByRole("textbox", {
        name: kind === "api" ? add.api.url.title : add.mcp.url.title,
      })
    );
    await user.paste(url);
    await user.click(screen.getByRole("button", { name: add.continue }));
    await continueWithName(user);
    return { user, fetchMock };
  }

  async function pickSharedKey(user: ReturnType<typeof setupUser>) {
    await continueWithName(user);
    await waitFor(() => expectLocked(false));
    await chooseSignIn(user, "API key", "Organization");
  }

  test("Add with a missing field focuses the first one", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await pickSharedKey(user);
    await submit(user);
    expect(await screen.findByText(copy.signIn.keyRequired)).toBeVisible();
    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveFocus();

    const name = screen.getByRole("textbox", { name: add.name.title });
    await user.clear(name);
    await submit(user);
    expect(await screen.findByText(add.name.required)).toBeVisible();
    expect(name).toHaveFocus();
  });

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
    await pickSharedKey(user);
    await submit(user);
    expect(await screen.findByText(copy.signIn.keyRequired)).toBeVisible();
    // One label for the key on Add, on the card and in the dialog.
    expect(screen.getByLabelText("API Key")).toBeVisible();
    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveAttribute(
      "aria-required",
      "true"
    );
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    await setAccess(user, "Pet Store", "Restricted");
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

  test("Add offers Required, except for one OAuth account that signs in after Add", async () => {
    const { user, fetchMock } = await review(
      "mcp_server",
      "https://docs.example.com/mcp"
    );
    await waitFor(() => expectLocked(false));
    await setAccess(user, "Docs Server", "Required");
    expect(accessValue("Docs Server")).toBe("Required");

    await chooseSignIn(user, "OAuth", "Organization");
    // The organization account connects after Add, so Add refuses Required.
    expect(accessValue("Docs Server")).toBe("Available");
    await user.click(
      screen.getByRole("button", { name: levelOf("Docs Server") })
    );
    const required = screen.getByRole("option", { name: /^Required/ });
    expect(required).toHaveAttribute("aria-disabled", "true");
    await user.hover(required);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      copy.access.requiredAfterSetup
    );
    await user.keyboard("{Escape}");

    await pickSharedKey(user);
    expect(accessValue("Docs Server")).toBe("Required");
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({ state: "required" })
    );
  });

  test("Access on Add has the Groups and Users of Configuration, with no Save, and Add sends them", async () => {
    mockGroups = [{ id: 3, name: "Sales" }];
    mockUsers = [{ id: "u2", email: "ana@example.com" }];
    const { user, fetchMock } = await review(
      "mcp_server",
      "https://docs.example.com/mcp"
    );
    await waitFor(() => expectLocked(false));
    const section = within(
      screen.getByRole("region", { name: copy.access.title })
    );
    await user.type(section.getByPlaceholderText(copy.access.add), "Sales");
    await user.click(await screen.findByRole("option", { name: /^Sales/ }));
    expect(
      section.getByRole("button", { name: rowMenu("Sales") })
    ).toHaveTextContent("Available");
    await setAccess(user, "Docs Server", "Restricted");
    await user.type(section.getByPlaceholderText(copy.access.add), "ana");
    await user.click(
      await screen.findByRole("option", { name: /ana@example.com/ })
    );
    expect(section.getByText("ana@example.com")).toBeVisible();
    // The values go with Add, so the section has no Save or Cancel.
    expect(section.queryByRole("button", { name: /^Save/ })).toBeNull();
    expect(section.queryByRole("button", { name: /^Cancel/ })).toBeNull();

    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        state: "off",
        group_settings: [{ group_id: 3, state: "available" }],
        added_user_ids: ["u2"],
      })
    );
  });

  test("a group at Required on Add waits for the setup, as the organization access does", async () => {
    mockGroups = [{ id: 3, name: "Sales" }];
    const { user } = await review("mcp_server", "https://docs.example.com/mcp");
    await waitFor(() => expectLocked(false));
    const section = within(
      screen.getByRole("region", { name: copy.access.title })
    );
    await user.type(section.getByPlaceholderText(copy.access.add), "Sales");
    await user.click(await screen.findByRole("option", { name: /^Sales/ }));
    await user.click(section.getByRole("button", { name: rowMenu("Sales") }));
    await user.click(screen.getByRole("option", { name: /^Required/ }));
    expect(
      section.getByRole("button", { name: rowMenu("Sales") })
    ).toHaveTextContent("Required");

    await chooseSignIn(user, "OAuth", "Organization");
    // The organization account connects after Add.
    expect(
      section.getByRole("button", { name: rowMenu("Sales") })
    ).toHaveTextContent("Available");
    await user.click(section.getByRole("button", { name: rowMenu("Sales") }));
    expect(screen.getByRole("option", { name: /^Required/ })).toHaveAttribute(
      "aria-disabled",
      "true"
    );
    await user.keyboard("{Escape}");

    // Add goes on to the consent of the organization account.
    jest.spyOn(window, "open").mockImplementation(
      () =>
        ({
          closed: false,
          close: jest.fn(),
          location: { href: "" },
          sessionStorage: { setItem: jest.fn() },
        }) as never
    );
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 21 }),
      "POST /api/integrations/21/oauth/start": {
        authorization_url: "https://idp.example.com/authorize",
      },
      "/api/admin/integrations": [],
      "/api/integrations": [],
    });
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({ group_settings: [{ group_id: 3, state: "available" }] })
    );
  });

  test("a scoped manager's Add shows its starting access read-only, with Groups and Users", async () => {
    mockGlobalHolder = false;
    mockGroups = [{ id: 3, name: "Sales" }];
    mockUsers = [{ id: "u2", email: "ana@example.com" }];
    const { user, fetchMock } = await review(
      "mcp_server",
      "https://docs.example.com/mcp"
    );
    await waitFor(() => expectLocked(false));
    const section = within(
      screen.getByRole("region", { name: copy.access.title })
    );
    // The access for everyone reads as text, with no menu.
    expect(accessValue("Docs Server")).toBe("Restricted");
    expect(
      section.queryByRole("button", { name: scopeOf("Docs Server") })
    ).toBeNull();
    await user.type(section.getByPlaceholderText(copy.access.add), "Sales");
    await user.click(await screen.findByRole("option", { name: /^Sales/ }));
    await user.type(section.getByPlaceholderText(copy.access.add), "ana");
    await user.click(
      await screen.findByRole("option", { name: /ana@example.com/ })
    );

    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        group_settings: [{ group_id: 3, state: "available" }],
        added_user_ids: ["u2"],
      })
    );
    expect(
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).not.toHaveProperty("state");
  });

  test("a refused shared key shows under the key field", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await pickSharedKey(user);
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("wrong");
    mockFetch({
      "POST /api/admin/integrations": new Response(
        JSON.stringify({
          detail: "Pet Store refused the key. Check it and try again.",
          error_code: "CREDENTIAL_INVALID",
        }),
        { status: 400 }
      ),
      "/api/admin/integrations": [],
    });
    await submit(user);

    expect(await screen.findByText(copy.signIn.keyRefused)).toBeVisible();
    // Not at the foot of the page, far from the key.
    expect(
      screen.queryByText("Pet Store refused the key. Check it and try again.")
    ).not.toBeInTheDocument();
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("2");
    expect(screen.queryByText(copy.signIn.keyRefused)).not.toBeInTheDocument();
  });

  test("a refusal goes with the key when the base URL changes to another API", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await pickSharedKey(user);
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("wrong");
    mockFetch({
      "POST /api/admin/integrations": new Response(
        JSON.stringify({
          detail: "Pet Store refused the key. Check it and try again.",
          error_code: "CREDENTIAL_INVALID",
        }),
        { status: 400 }
      ),
      "/api/admin/integrations": [],
    });
    await submit(user);
    expect(await screen.findByText(copy.signIn.keyRefused)).toBeVisible();

    const baseUrl = screen.getByRole("textbox", {
      name: add.rest.baseUrl.title,
    });
    await user.clear(baseUrl);
    await user.type(baseUrl, "https://other.example.com");

    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveValue("");
    expect(screen.queryByText(copy.signIn.keyRefused)).not.toBeInTheDocument();
  });

  test("an MCP URL edited after its check is checked again before Add", async () => {
    const { user, fetchMock } = await review(
      "mcp_server",
      "https://docs.example.com/mcp"
    );
    await waitFor(() => expectLocked(false));
    await editUrl(user, add.mcp.url.title, "https://other.example.com/mcp");
    expectLocked(true);
    mockProbe.mockResolvedValue({ ...OAUTH_PROBE, transport: null });
    await checkAgain(user);

    await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(2));
    expect(mockProbe.mock.calls[1]?.[0]).toBe("https://other.example.com/mcp");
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
    mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
    mockFetch({ "/api/admin/integrations": [] });
    const { user } = open({ kind: "mcp_server" });
    await user.click(screen.getByRole("textbox", { name: add.mcp.url.title }));
    await user.paste("https://mcp.example.com/mcp");
    await user.click(screen.getByRole("button", { name: add.continue }));
    await pickSharedKey(user);
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    await checkSameUrlAgain(user, add.mcp.url.title);

    await waitFor(() => expectLocked(false));
    expect(screen.getByLabelText(copy.signIn.keyTitle)).toHaveValue("sk-123");
  });

  test("a shared key does not follow an MCP URL that changed and changed back", async () => {
    mockProbe.mockResolvedValue({ kind: "auth_unknown", transport: null });
    const fetchMock = mockFetch({ "/api/admin/integrations": [] });
    const { user } = open({ kind: "mcp_server" });
    await user.click(screen.getByRole("textbox", { name: add.mcp.url.title }));
    await user.paste("https://a.example.com/mcp");
    await user.click(screen.getByRole("button", { name: add.continue }));
    await pickSharedKey(user);
    const key = () => screen.getByLabelText(copy.signIn.keyTitle);
    await user.click(key());
    await user.paste("sk-a");

    await editUrl(user, add.mcp.url.title, "https://b.example.com/mcp");
    await checkAgain(user);
    await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(2));
    await pickSharedKey(user);
    expect(key()).toHaveValue("");
    await user.click(key());
    await user.paste("sk-b");

    await editUrl(user, add.mcp.url.title, "https://a.example.com/mcp");
    await checkAgain(user);
    await waitFor(() => expect(mockProbe).toHaveBeenCalledTimes(3));
    await pickSharedKey(user);
    expect(key()).toHaveValue("");
    await submit(user);
    expect(await screen.findByText(copy.signIn.keyRequired)).toBeVisible();
    expect(() =>
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toThrow();
  });

  test("a shared key does not go to an edited Base URL or a new check", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await pickSharedKey(user);
    const key = () => screen.getByLabelText(copy.signIn.keyTitle);
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-123");
    const baseUrl = screen.getByRole("textbox", {
      name: add.rest.baseUrl.title,
    });
    // The same API: the key stays.
    await user.type(baseUrl, " ");
    expect(key()).toHaveValue("sk-123");
    await user.type(baseUrl, "{Backspace}/v1");
    await user.click(key());
    await user.paste("sk-123");
    await user.type(baseUrl, "/");
    expect(key()).toHaveValue("sk-123");
    await user.clear(baseUrl);
    await user.click(baseUrl);
    await user.paste("https://other.example.com");
    expect(key()).toHaveValue("");

    await user.click(key());
    await user.paste("sk-123");
    await editUrl(user, add.api.url.title, "https://other.example.com/o.json");
    await checkAgain(user);
    await pickSharedKey(user);
    expect(key()).toHaveValue("");
  });

  test("a new URL check keeps the Send As choice that the user made", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await pickSharedKey(user);
    const sendAs = () =>
      screen.getByRole("combobox", { name: copy.signIn.sendAsTitle });
    await user.click(sendAs());
    await user.click(
      await screen.findByRole("option", { name: "Authorization (no prefix)" })
    );
    expect(sendAs()).toHaveValue("Authorization (no prefix)");

    await editUrl(user, add.api.url.title, "https://other.example.com/o.json");
    await checkAgain(user);
    expect(sendAs()).toHaveValue("Authorization (no prefix)");
  });

  test("literal braces in a header are not a credential field", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await pickSharedKey(user);
    await user.click(
      screen.getByRole("combobox", { name: copy.signIn.sendAsTitle })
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

  test("a custom header needs a name and stays custom when named Authorization-Token", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await pickSharedKey(user);
    await user.click(
      screen.getByRole("combobox", { name: copy.signIn.sendAsTitle })
    );
    await user.click(
      await screen.findByRole("option", { name: "Custom header" })
    );
    await submit(user);
    expect(
      await screen.findByText(copy.signIn.header.name.error)
    ).toBeVisible();
    expect(
      screen.getByRole("textbox", { name: copy.signIn.header.name.title })
    ).toHaveAttribute("aria-required", "true");

    await user.type(
      screen.getByRole("textbox", { name: copy.signIn.header.name.title }),
      "Authorization-Token"
    );
    expect(
      screen.getByRole("textbox", { name: copy.signIn.header.name.title })
    ).toHaveValue("Authorization-Token");
  });

  test("an edit of the key clears the error of a refused Add", async () => {
    const { user, fetchMock } = await review(
      "api",
      "https://pets.example.com/o.json"
    );
    await pickSharedKey(user);
    fetchMock.mockImplementation(
      async () =>
        new Response(JSON.stringify({ detail: "The key is wrong." }), {
          status: 400,
        })
    );
    await user.click(screen.getByLabelText(copy.signIn.keyTitle));
    await user.paste("sk-bad");
    await submit(user);
    expect(await screen.findByText("The key is wrong.")).toBeVisible();

    await user.type(screen.getByLabelText(copy.signIn.keyTitle), "2");
    expect(screen.queryByText("The key is wrong.")).toBeNull();
  });

  test("a refused Add with no detail shows the plain create error", async () => {
    const { user, fetchMock } = await review(
      "api",
      "https://pets.example.com/o.json"
    );
    fetchMock.mockImplementation(
      async () => new Response("{}", { status: 500 })
    );
    await submit(user);
    const error = await screen.findByText(copy.add.createFailed);
    expect(error).toBeVisible();
    // The error shows in the Sign-in section, above Access.
    expect(
      error.compareDocumentPosition(
        screen.getByLabelText(scopeOf("Pet Store"), TRIGGER)
      ) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      methodField().compareDocumentPosition(error) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  test("OAuth on a custom API shows the redirect URI and every field of its app", async () => {
    const { user } = await review("api", "https://pets.example.com/o.json");
    await waitFor(() => expectLocked(false));
    await chooseSignIn(user, "OAuth", "Each User");
    expect(
      screen.getByLabelText(copy.catalog.steps.redirectUri)
    ).toHaveDisplayValue(/\/oauth-config\/callback$/);
    for (const label of ["authorizationUrl", "tokenUrl", "clientId"] as const)
      expect(screen.getByLabelText(copy.signIn.oauth[label])).toBeVisible();
  });
});

describe("MCP sign-in from the probe", () => {
  test.each([
    [
      "a public server",
      {
        kind: "public",
        transport: MCPTransportType.SSE,
        tool_count: 1,
        server_name: "",
      },
      "none",
    ],
    ["OAuth that Onyx found", makeProbe({}), "oauth"],
    [
      "OAuth whose sign-in server does not answer",
      makeProbe({
        status: "unreachable",
        supports_automatic_registration: null,
        authorization_endpoint: null,
        token_endpoint: null,
      }),
      undefined,
    ],
    [
      "a server that needs an unknown sign-in",
      { kind: "auth_unknown", transport: null },
      undefined,
    ],
    ["a server that only an admin can check", { kind: "forbidden" }, undefined],
  ] as const)(
    "recommends a method only for what %s shows",
    (_case, probe, option) => {
      expect(mcpDetected(probe)).toBe(option);
    }
  );

  test.each([
    [makeProbe({}), undefined],
    [makeProbe({ supports_automatic_registration: false }), "unsupported"],
    [
      makeProbe({
        status: "unreachable",
        supports_automatic_registration: null,
      }),
      "noAnswer",
    ],
    [{ kind: "auth_unknown", transport: null } as const, undefined],
  ] as const)(
    "knows when automatic registration cannot work",
    (probe, reason) => {
      expect(mcpRegistrationUnavailable(probe)).toBe(reason);
    }
  );

  test("fills in only https endpoints", () => {
    const draft = mcpSignIn(
      makeProbe({
        supports_automatic_registration: false,
        authorization_endpoint: "http://vendor.example.com/authorize",
        token_endpoint: "https://vendor.example.com/token",
      })
    );
    expect(draft).toMatchObject({
      client: "own",
      authorizationUrl: "",
      tokenUrl: "https://vendor.example.com/token",
    });
  });
});

test.each([
  ["a user who can add", true, add.mcp.probe.forbidden],
  ["a user who cannot add", false, add.mcp.probe.forbiddenCannotAdd],
])(
  "a server that only an admin can check tells %s whether they can still add it",
  async (_, canAdd, message) => {
    mockGlobalHolder = canAdd;
    mockManager = canAdd;
    mockProbe.mockRejectedValue(new FetchError("Forbidden", 403, null));
    const { user } = open({ kind: "mcp_server" });
    await connect(user, add.mcp.url.title, "https://vendor.example.com/mcp");
    expect(await screen.findByText(message)).toBeVisible();
  }
);

describe("OAuth client of an MCP server", () => {
  const NO_REGISTRATION = {
    ...OAUTH_PROBE,
    discovery: {
      ...OAUTH_PROBE.discovery,
      supports_automatic_registration: false,
      authorization_endpoint: "http://vendor.example.com/authorize",
      token_endpoint: "http://vendor.example.com/token",
    },
  };

  /** Picks "Enter all details", the client with every endpoint by hand. */
  async function enterAllDetails(user: ReturnType<typeof setupUser>) {
    await user.click(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    );
    await user.click(
      screen.getByRole("option", { name: /^Enter all details/ })
    );
  }

  test("a server with metadata and no registration adds the own client at its endpoints", async () => {
    const { user, fetchMock } = await check({
      ...OAUTH_PROBE,
      discovery: {
        ...OAUTH_PROBE.discovery,
        supports_automatic_registration: false,
        token_endpoint_auth_method: "client_secret_basic",
      },
    });
    expect(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    ).toHaveValue("Enter client ID and secret");
    await user.click(
      screen.getByRole("textbox", { name: copy.signIn.oauth.clientId })
    );
    await user.paste("client-1");
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        oauth_client: {
          provider_mode: "discovery",
          authorization_url: "",
          token_url: "",
          token_endpoint_auth_method: null,
          client_id: "client-1",
        },
      })
    );
  });

  test("a server with no metadata starts at every detail by hand", async () => {
    await check({
      ...OAUTH_PROBE,
      discovery: {
        ...OAUTH_PROBE.discovery,
        status: "unreachable",
        supports_automatic_registration: null,
      },
    });
    expect(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    ).toHaveValue("Enter all details");
  });

  async function check(probe: object) {
    mockProbe.mockResolvedValue(probe);
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({ id: 12 }),
      "/api/admin/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" });
    await fillConnect(
      user,
      "Vendor",
      add.mcp.url.title,
      "https://vendor.example.com/mcp"
    );
    await waitFor(() => expectLocked(false));
    return { user, fetchMock };
  }

  test("discovery fills in the client authentication, and the admin can change it", async () => {
    const { user, fetchMock } = await check({
      ...OAUTH_PROBE,
      discovery: {
        ...OAUTH_PROBE.discovery,
        supports_automatic_registration: false,
        token_endpoint_auth_method: "client_secret_basic",
      },
    });
    await enterAllDetails(user);
    await user.click(advancedFold());
    const clientAuthentication = screen.getByRole("combobox", {
      name: copy.signIn.oauth.clientAuthentication.title,
    });
    expect(clientAuthentication).toHaveValue(
      copy.signIn.oauth.clientAuthentication.basic
    );
    await user.click(
      screen.getByRole("textbox", { name: copy.signIn.oauth.clientId })
    );
    await user.paste("client-1");
    await user.click(clientAuthentication);
    await user.click(
      screen.getByRole("option", {
        name: copy.signIn.oauth.clientAuthentication.body,
      })
    );
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        oauth_client: {
          provider_mode: "manual",
          token_endpoint_auth_method: "client_secret_post",
        },
      })
    );
  });

  test("an http endpoint is not filled in, and a typed one shows the https error", async () => {
    const { user, fetchMock } = await check(NO_REGISTRATION);
    await enterAllDetails(user);
    const authorizationUrl = screen.getByRole("textbox", {
      name: copy.signIn.oauth.authorizationUrl,
    });
    expect(authorizationUrl).toHaveValue("");
    expect(
      screen.getByRole("textbox", { name: copy.signIn.oauth.tokenUrl })
    ).toHaveValue("");

    await user.click(authorizationUrl);
    await user.paste("http://vendor.example.com/authorize");
    expect(screen.getByText(copy.signIn.oauth.httpsError)).toBeInTheDocument();
    await user.click(
      screen.getByRole("textbox", { name: copy.signIn.oauth.tokenUrl })
    );
    await user.paste("https://vendor.example.com/token");
    await user.click(
      screen.getByRole("textbox", { name: copy.signIn.oauth.clientId })
    );
    await user.paste("client-1");
    await submit(user);
    expect(() =>
      requestBody(fetchMock, "POST", "/api/admin/integrations")
    ).toThrow();

    await user.clear(authorizationUrl);
    await user.click(authorizationUrl);
    await user.paste("https://vendor.example.com/authorize");
    expect(screen.queryByText(copy.signIn.oauth.httpsError)).toBeNull();
    await submit(user);
    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        oauth_client: {
          provider_mode: "manual",
          authorization_url: "https://vendor.example.com/authorize",
        },
      })
    );
  });

  test("a sign-in server with no client registration turns off the automatic choice", async () => {
    const { user } = await check(NO_REGISTRATION);
    await user.click(
      screen.getByRole("combobox", {
        name: copy.signIn.oauth.providerMode.title,
      })
    );
    const automatic = await screen.findByRole("option", {
      name: /^Register automatically/,
    });
    expect(automatic).toHaveAttribute("aria-disabled", "true");
    expect(automatic).toHaveTextContent(
      copy.signIn.oauth.providerMode.unsupported
    );
  });

  test("a sign-in server that does not answer recommends Enter all details, with no notice", async () => {
    await check({
      ...OAUTH_PROBE,
      discovery: {
        status: "unreachable",
        supports_automatic_registration: null,
        supports_client_metadata: null,
        authorization_endpoint: null,
        token_endpoint: null,
      },
    });
    // No notice: the client select recommends Enter all details.
    expect(screen.queryByText(/does not answer/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Check the URL/)).not.toBeInTheDocument();
    const client = screen.getByRole("combobox", {
      name: copy.signIn.oauth.providerMode.title,
    });
    expect(client).toHaveValue("Enter all details");
    expect(client.closest(".opal-input")).toHaveTextContent(
      copy.signIn.recommended
    );
  });

  test("an unknown sign-in marks no method as Recommended", async () => {
    await check({ kind: "auth_unknown", transport: null });
    expect(screen.getByText(add.mcp.probe.authUnknown)).toBeInTheDocument();
    expect(screen.queryByText(copy.signIn.recommended)).not.toBeInTheDocument();
  });
});

describe("description on creation", () => {
  test("sends trimmed description when adding an MCP server", async () => {
    mockProbe.mockResolvedValue({
      kind: "public",
      transport: "STREAMABLE_HTTP",
      tool_count: 2,
    });
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({
        id: 31,
        name: "Docs MCP",
        description: "Search internal engineering docs.",
      }),
      "/api/admin/integrations": [],
      "/api/integrations": [],
    });
    const { user } = open({ kind: "mcp_server" });

    await user.click(
      await screen.findByRole("textbox", { name: add.mcp.url.title })
    );
    await user.paste("https://mcp.example.com/mcp");
    await user.click(screen.getByRole("button", { name: add.continue }));
    // The name and the description are on the review.
    await rename(user, "Docs MCP");
    await user.click(
      await screen.findByRole("textbox", { name: add.description.title })
    );
    await user.paste("  Search internal engineering docs.  ");
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        name: "Docs MCP",
        description: "Search internal engineering docs.",
      })
    );
  });

  test("shows description on the review for a prefilled MCP server", async () => {
    mockProbe.mockResolvedValue({
      kind: "public",
      transport: "STREAMABLE_HTTP",
      tool_count: 1,
    });
    const fetchMock = mockFetch({
      "POST /api/admin/integrations": makeDetail({
        id: 33,
        name: "Prefilled MCP",
        description: "Connected from plugin requirements.",
      }),
      "/api/admin/integrations": [],
      "/api/integrations": [],
    });
    const { user } = open({
      kind: "prefill",
      prefill: {
        name: "Prefilled MCP",
        serverUrl: "https://mcp.example.com/prefilled",
        transport: "STREAMABLE_HTTP",
      },
    });

    await user.click(
      await screen.findByRole("textbox", { name: add.description.title })
    );
    await user.paste("Connected from plugin requirements.");
    await continueWithName(user);
    await submit(user);

    await waitFor(() =>
      expect(
        requestBody(fetchMock, "POST", "/api/admin/integrations")
      ).toMatchObject({
        name: "Prefilled MCP",
        description: "Connected from plugin requirements.",
      })
    );
  });
});
