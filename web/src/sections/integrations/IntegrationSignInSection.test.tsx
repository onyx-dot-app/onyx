import {
  copy,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import {
  makeDetail,
  makeProbe,
  mockFetch,
} from "@tests/setup/integrationTestUtils";
import messages from "@/i18n/messages/en.json";
import IntegrationSignInSection from "@/sections/integrations/IntegrationSignInSection";
import IntegrationAdvancedSection from "@/sections/integrations/IntegrationAdvancedSection";
import { useState } from "react";
import {
  DEFAULT_SIGN_IN,
  signInDraftFromDetail,
  signInPayload,
  type McpProbe,
  type SignInDraft,
} from "@/sections/integrations/signIn";
import type {
  AdminIntegrationDetail,
  CatalogIntegrationView,
} from "@/lib/integrations/types";
import { MCPTransportType } from "@/lib/mcp/types";

let mockGlobalHolder = true;
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockGlobalHolder,
    isScopedManager: false,
  }),
}));

const signIn = messages.admin.integrations.signIn;
const probeCopy = messages.admin.integrations.add.mcp.probe;
const RECOMMENDED = signIn.recommended;
const ADVANCED = messages.admin.integrations.add.advanced;
const organization =
  messages.admin.integrations.detail.configuration.organization;
const METHOD = signIn.method.title;
const ACCOUNT = signIn.account.title;
const CLIENT = signIn.oauth.providerMode.title;
const OWN = "Enter client ID and secret";

const OAUTH_EACH_USER: SignInDraft = {
  ...DEFAULT_SIGN_IN,
  authMode: "individual",
  authMethod: "oauth2",
  client: "discovery",
};

const OAUTH_PROBE = makeProbe({ token_endpoint_auth_method: null });

type Props = Parameters<typeof IntegrationSignInSection>[0];

function renderSection(props: Partial<Props> = {}) {
  const onChange = jest.fn();
  const view = render(
    <IntegrationSignInSection
      draft={OAUTH_EACH_USER}
      onChange={onChange}
      shape="mcp_server"
      showErrors={false}
      disabled={false}
      {...props}
    />
  );
  return { ...view, onChange };
}

async function optionTitles(combobox: string): Promise<string[]> {
  await setupUser().click(screen.getByRole("combobox", { name: combobox }));
  const titles = screen
    .getAllByRole("option")
    .map((option) => option.textContent ?? "");
  await setupUser().keyboard("{Escape}");
  return titles;
}

/** The field around a closed select, which holds its right-side badges. */
function selectField(name: string): HTMLElement {
  const field = screen.getByRole("combobox", { name }).closest(".opal-input");
  if (!(field instanceof HTMLElement)) throw new Error(`No field ${name}`);
  return field;
}

function accountNames(): string[] {
  return within(screen.getByRole("tablist", { name: ACCOUNT }))
    .getAllByRole("tab")
    .map((tab) => tab.textContent ?? "");
}

beforeEach(() => {
  mockGlobalHolder = true;
});

describe("levels", () => {
  test("an MCP server offers every method, account and client", async () => {
    renderSection();

    expect(screen.getByRole("region", { name: signIn.title })).toBeVisible();
    const methods = await optionTitles(METHOD);
    expect(methods.map((title) => title.split("Onyx")[0])).toEqual([
      "No sign-in",
      "API key",
      "OAuth",
      "Pass-through (",
    ]);
    expect(accountNames()).toEqual([
      "Each User",
      "Organization",
      "Machine to Machine",
    ]);
    const clients = await optionTitles(CLIENT);
    ["Register automatically", OWN, "Enter all details"].forEach(
      (title, index) => expect(clients[index]).toMatch(new RegExp(`^${title}`))
    );
  });

  test("an API has no machine to machine and only entered clients", () => {
    renderSection({
      shape: "openapi",
      draft: { ...OAUTH_EACH_USER, client: "manual" },
    });

    expect(accountNames()).toEqual(["Each User", "Organization"]);
    expect(screen.queryByRole("combobox", { name: CLIENT })).toBeNull();
    expect(
      screen.getByRole("textbox", { name: signIn.oauth.authorizationUrl })
    ).toBeVisible();
  });

  test("only an organization-wide manager gets pass-through", async () => {
    mockGlobalHolder = false;
    renderSection();

    expect(
      (await optionTitles(METHOD)).some((title) =>
        title.startsWith("Pass-through")
      )
    ).toBe(false);
  });

  test("a personal integration offers only the user's own sign-in", async () => {
    renderSection({ personal: true });

    const methods = await optionTitles(METHOD);
    expect(methods).toHaveLength(3);
    ["No sign-in", "API key", "OAuth"].forEach((title, index) =>
      expect(methods[index]).toMatch(new RegExp(`^${title}`))
    );
    // Only one account is the user's own, so there is no choice.
    expect(screen.queryByRole("tablist", { name: ACCOUNT })).toBeNull();
    // The OAuth client block is the same as the admin's.
    expect(screen.getByRole("combobox", { name: CLIENT })).toBeVisible();
  });

  test("a personal OAuth sign-in shows the required client fields and no fold", () => {
    renderSection({
      personal: true,
      draft: { ...OAUTH_EACH_USER, client: "manual" },
      probe: makeProbe({
        token_endpoint_auth_method: null,
        supports_automatic_registration: false,
      }),
    });

    for (const field of [
      signIn.oauth.authorizationUrl,
      signIn.oauth.tokenUrl,
      signIn.oauth.clientId,
    ])
      expect(screen.getByRole("textbox", { name: field })).toBeVisible();
    expect(screen.getByLabelText(signIn.oauth.clientSecret)).toBeVisible();
    // The client authentication and the scopes are in the Advanced section.
    expect(screen.queryByRole("button", { name: /^Expand/ })).toBeNull();
    expect(
      screen.queryByRole("combobox", {
        name: signIn.oauth.clientAuthentication.title,
      })
    ).toBeNull();
    expect(
      screen.queryByRole("textbox", { name: signIn.oauth.scopes.title })
    ).toBeNull();
  });

  test("a personal API key has no account choice", () => {
    renderSection({
      personal: true,
      draft: {
        ...DEFAULT_SIGN_IN,
        authMode: "individual",
        authMethod: "api_key",
      },
    });

    expect(screen.queryByRole("tablist", { name: ACCOUNT })).toBeNull();
    expect(
      screen.getByRole("combobox", { name: signIn.sendAsTitle })
    ).toBeVisible();
  });

  test("an API key offers one key or each user's own", () => {
    renderSection({
      draft: { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" },
    });

    expect(accountNames()).toEqual(["Organization", "Each User"]);
    // One line describes the selected choice.
    expect(
      screen.getByText("You paste one key now. Everyone uses it.")
    ).toBeVisible();
    expect(
      screen.queryByText("Each user enters a key when they connect.")
    ).toBeNull();
    expect(screen.queryByRole("combobox", { name: CLIENT })).toBeNull();
  });

  test("no sign-in shows no account or client", () => {
    renderSection({ draft: DEFAULT_SIGN_IN });

    expect(screen.queryByRole("tablist", { name: ACCOUNT })).toBeNull();
    expect(screen.queryByRole("combobox", { name: CLIENT })).toBeNull();
  });

  test("a scoped manager can switch back to a saved pass-through", async () => {
    mockGlobalHolder = false;
    renderSection({
      integration: makeDetail({
        auth_mode: "individual",
        auth_method: "onyx_login",
      }),
    });

    expect(
      (await optionTitles(METHOD)).some((title) =>
        title.startsWith("Pass-through")
      )
    ).toBe(true);
  });

  test("a method change selects the first account of the new method and keeps the typed fields", async () => {
    const u = setupUser();
    const draft: SignInDraft = {
      ...DEFAULT_SIGN_IN,
      authMode: "shared",
      authMethod: "api_key",
      clientId: "typed",
    };
    const { onChange } = renderSection({ draft });

    await u.click(screen.getByRole("combobox", { name: METHOD }));
    await u.click(screen.getByRole("option", { name: /^OAuth/ }));

    expect(onChange).toHaveBeenLastCalledWith({
      ...draft,
      authMode: "individual",
      authMethod: "oauth2",
    });
  });

  test("an account tab sets the account", async () => {
    const u = setupUser();
    const { onChange } = renderSection();

    expect(screen.getByRole("tab", { name: "Each User" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    await u.click(screen.getByRole("tab", { name: "Machine to Machine" }));

    expect(onChange).toHaveBeenLastCalledWith({
      ...OAUTH_EACH_USER,
      authMode: "shared",
      authMethod: "client_credentials",
    });
  });
});

/** Configuration's draft: the saved sign-in until the admin edits it, built
 * again on each render. */
function ConfigurationSignIn({
  integration,
  onDraft = () => undefined,
  probe,
}: {
  integration: AdminIntegrationDetail;
  onDraft?: (draft: SignInDraft) => void;
  probe?: McpProbe;
}) {
  const [edited, setEdited] = useState<SignInDraft | null>(null);
  return (
    <IntegrationSignInSection
      integration={integration}
      draft={edited ?? signInDraftFromDetail(integration)}
      onChange={(next) => {
        setEdited(next);
        onDraft(next);
      }}
      shape="mcp_server"
      showErrors={false}
      disabled={false}
      probe={probe}
    />
  );
}

describe("saved sign-in on Configuration", () => {
  const OWN_CLIENT = makeDetail({
    auth_mode: "individual",
    auth_method: "oauth2",
    oauth_client: {
      ...makeDetail().oauth_client!,
      provider_mode: "discovery",
      authorization_url: "",
      token_url: "",
      client_id: "own-client",
    },
  });

  test("machine to machine and back restores the own client, and the section is clean", async () => {
    const u = setupUser();
    const onDraft = jest.fn();
    render(<ConfigurationSignIn integration={OWN_CLIENT} onDraft={onDraft} />);
    expect(screen.getByRole("combobox", { name: CLIENT })).toHaveValue(OWN);

    await u.click(screen.getByRole("tab", { name: "Machine to Machine" }));
    await u.click(screen.getByRole("tab", { name: "Each User" }));

    expect(screen.getByRole("combobox", { name: CLIENT })).toHaveValue(OWN);
    expect(
      screen.queryByRole("textbox", { name: signIn.oauth.authorizationUrl })
    ).toBeNull();
    expect(
      screen.getByRole("textbox", { name: signIn.oauth.clientId })
    ).toHaveValue("own-client");
    expect(signInPayload(onDraft.mock.calls.at(-1)?.[0])).toEqual(
      signInPayload(signInDraftFromDetail(OWN_CLIENT))
    );
  });

  test("machine to machine fills the token URL from the checked server", async () => {
    const u = setupUser();
    render(
      <ConfigurationSignIn integration={OWN_CLIENT} probe={OAUTH_PROBE} />
    );

    await u.click(screen.getByRole("tab", { name: "Machine to Machine" }));

    expect(
      screen.getByRole("textbox", { name: signIn.oauth.tokenUrl })
    ).toHaveValue("https://mcp.example.com/token");
  });

  test("a custom header template on an unedited saved key stays chosen", async () => {
    const u = setupUser();
    const saved = makeDetail({
      auth_mode: "shared",
      auth_method: "api_key",
      header_template: { Authorization: "Bearer {api_key}" },
      oauth_client: null,
    });
    const { rerender } = render(<ConfigurationSignIn integration={saved} />);

    await u.click(screen.getByRole("combobox", { name: signIn.sendAsTitle }));
    await u.click(
      screen.getByRole("option", { name: "Custom header template" })
    );
    // A refetch renders the page again with the same saved sign-in.
    rerender(<ConfigurationSignIn integration={{ ...saved }} />);

    expect(
      screen.getByRole("combobox", { name: signIn.sendAsTitle })
    ).toHaveValue("Custom header template");
    expect(
      screen.getByRole("textbox", { name: signIn.header.value.title })
    ).toHaveValue("Bearer {api_key}");
  });
});

describe("catalog client", () => {
  const ENTRY = {
    key: "google",
    name: "Google",
    needs_oauth_client: true,
    onyx_client_available: true,
    products: [
      { key: "gmail", name: "Gmail" },
      { key: "docs", name: "Docs" },
    ],
    setup_steps: [
      { text: "Open the console.", url: null },
      { text: "Add this redirect URI.", url: null, shows: "redirect_uri" },
    ],
    redirect_uri: "https://onyx.example.com/callback",
    enable_command: null,
  } as unknown as CatalogIntegrationView;
  const catalogSteps = messages.admin.integrations.catalog.steps;

  test("offers Onyx's client and the organization's own client", async () => {
    renderSection({
      catalog: ENTRY,
      draft: { ...OAUTH_EACH_USER, client: "onyx" },
    });

    // A catalog app signs in only with OAuth.
    expect(screen.queryByRole("combobox", { name: METHOD })).toBeNull();
    expect(accountNames()).toEqual(["Each User", "Organization"]);
    const clients = await optionTitles(CLIENT);
    expect(clients[0]).toMatch(/^Onyx's client/);
    expect(clients[1]).toMatch(/^Enter client ID and secret/);
    expect(screen.queryByText("Open the console.")).toBeNull();
  });

  test("the own client shows the console steps and the client, with no fold", async () => {
    const u = setupUser();
    const { onChange, rerender } = renderSection({
      catalog: ENTRY,
      draft: { ...OAUTH_EACH_USER, client: "onyx" },
    });
    await u.click(screen.getByRole("combobox", { name: CLIENT }));
    await u.click(
      screen.getByRole("option", { name: /^Enter client ID and secret/ })
    );
    const next = onChange.mock.calls.at(-1)?.[0] as SignInDraft;
    expect(next.client).toBe("own");

    rerender(
      <IntegrationSignInSection
        draft={next}
        onChange={onChange}
        shape="mcp_server"
        showErrors
        disabled={false}
        catalog={ENTRY}
      />
    );
    expect(screen.getByText("Open the console.")).toBeVisible();
    expect(screen.getByText(signIn.oauth.clientIdError)).toBeVisible();
    // The redirect URI shows only inside the step that names it, as a
    // monospace value with a small muted label.
    const redirectUris = screen.getAllByRole("textbox", {
      name: catalogSteps.redirectUri,
    });
    expect(redirectUris).toHaveLength(1);
    expect(redirectUris[0]).toHaveValue(ENTRY.redirect_uri);
    expect(redirectUris[0]!.closest("li")).toHaveTextContent(
      "Add this redirect URI."
    );
    expect(redirectUris[0]).toHaveAttribute("data-font", "mono");
    expect(screen.queryByRole("button", { name: /^Expand/ })).toBeNull();
  });

  test("an entry that needs no client shows Before Users Connect with its step values and no client fields", () => {
    renderSection({
      catalog: {
        ...ENTRY,
        needs_oauth_client: false,
        enable_command: "/mcp enable",
        setup_steps: [
          { text: "Approve Onyx.", url: null, shows: "redirect_uri" },
          { text: "Run this command.", url: null, shows: "enable_command" },
        ],
      },
      draft: { ...OAUTH_EACH_USER, client: "discovery" },
    });
    expect(screen.getByText(catalogSteps.beforeConnectTitle)).toBeVisible();
    expect(
      screen
        .getByRole("textbox", { name: catalogSteps.redirectUri })
        .closest("li")
    ).toHaveTextContent("Approve Onyx.");
    expect(
      screen
        .getByRole("textbox", { name: catalogSteps.enableCommand })
        .closest("li")
    ).toHaveTextContent("Run this command.");
    expect(
      screen.queryByRole("textbox", { name: signIn.oauth.clientId })
    ).toBeNull();
  });

  test("the own client reads the scopes of the selected products into the step that names them, and copies them comma-separated", async () => {
    const fetchMock = mockFetch({
      "/api/integrations/catalog/google/scopes?products=gmail&products=docs": [
        "scope.read",
        "scope.write",
      ],
    });
    renderSection({
      catalog: {
        ...ENTRY,
        setup_steps: [
          { text: "Add these scopes.", url: null, shows: "scopes" },
        ],
      },
      catalogProducts: new Set(["docs", "gmail"]),
      draft: { ...OAUTH_EACH_USER, client: "own" },
    });
    const scopes = await screen.findByRole("textbox", {
      name: catalogSteps.scopes,
    });
    expect(scopes).toHaveValue("scope.read, scope.write");
    expect(scopes.closest("li")).toHaveTextContent("Add these scopes.");
    await setupUser().click(
      screen.getByRole("button", { name: catalogSteps.copyScopes })
    );
    await waitFor(async () =>
      expect(await navigator.clipboard.readText()).toBe(
        "scope.read,scope.write"
      )
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  test("Onyx's client reads no scopes", () => {
    const fetchMock = mockFetch({});
    renderSection({
      catalog: {
        ...ENTRY,
        setup_steps: [
          { text: "Add these scopes.", url: null, shows: "scopes" },
        ],
      },
      catalogProducts: new Set(["gmail"]),
      draft: { ...OAUTH_EACH_USER, client: "onyx" },
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("an entry with no Onyx client shows only the own client", () => {
    renderSection({
      catalog: { ...ENTRY, onyx_client_available: false },
      draft: { ...OAUTH_EACH_USER, client: "own" },
    });

    expect(screen.queryByRole("combobox", { name: CLIENT })).toBeNull();
    expect(
      screen.getByRole("textbox", { name: signIn.oauth.clientId })
    ).toBeVisible();
  });
});

describe("detection", () => {
  test("marks the detected method Recommended in the list and in the closed select", async () => {
    renderSection({ probe: OAUTH_PROBE });

    expect(within(selectField(METHOD)).getByText(RECOMMENDED)).toBeVisible();
    await setupUser().click(screen.getByRole("combobox", { name: METHOD }));
    expect(screen.getByRole("option", { name: /^OAuth/ })).toHaveTextContent(
      RECOMMENDED
    );
    expect(
      screen.getByRole("option", { name: /^No sign-in/ })
    ).not.toHaveTextContent(RECOMMENDED);
  });

  test("another method than the detected one keeps the mark in the list only", async () => {
    renderSection({
      probe: OAUTH_PROBE,
      draft: { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" },
    });

    expect(within(selectField(METHOD)).queryByText(RECOMMENDED)).toBeNull();
    await setupUser().click(screen.getByRole("combobox", { name: METHOD }));
    expect(screen.getByRole("option", { name: /^OAuth/ })).toHaveTextContent(
      RECOMMENDED
    );
  });

  test("a public server recommends no sign-in, with no notice", async () => {
    const { container } = renderSection({
      draft: DEFAULT_SIGN_IN,
      probe: {
        kind: "public",
        transport: MCPTransportType.STREAMABLE_HTTP,
        tool_count: 2,
        server_name: "Docs",
      },
    });

    expect(container.querySelector(".opal-message-card")).toBeNull();
    expect(within(selectField(METHOD)).getByText(RECOMMENDED)).toBeVisible();
    await setupUser().click(screen.getByRole("combobox", { name: METHOD }));
    expect(
      screen.getByRole("option", { name: /^No sign-in/ })
    ).toHaveTextContent(RECOMMENDED);
  });

  test.each([
    [
      "registration",
      makeProbe({ token_endpoint_auth_method: null }),
      "discovery",
      "Register automatically",
    ],
    [
      "metadata with no registration",
      makeProbe({
        token_endpoint_auth_method: null,
        supports_automatic_registration: false,
      }),
      "own",
      OWN,
    ],
    [
      "no metadata",
      makeProbe({ token_endpoint_auth_method: null, status: "unreachable" }),
      "manual",
      "Enter all details",
    ],
  ] as const)(
    "a server with %s recommends one client, in the list and in the closed select",
    async (_, probe, client, title) => {
      const { container } = renderSection({
        probe,
        draft: { ...OAUTH_EACH_USER, client },
      });

      // The badges say what the check found, so no notice repeats it.
      expect(container.querySelector(".opal-message-card")).toBeNull();
      expect(within(selectField(CLIENT)).getByText(RECOMMENDED)).toBeVisible();
      await setupUser().click(screen.getByRole("combobox", { name: CLIENT }));
      const marked = screen
        .getAllByRole("option")
        .filter((option) => option.textContent?.includes(RECOMMENDED));
      expect(marked).toHaveLength(1);
      expect(marked[0]?.textContent).toMatch(new RegExp(`^${title}`));
    }
  );

  test("another client than the recommended one has no badge in the closed select", () => {
    renderSection({
      probe: OAUTH_PROBE,
      draft: { ...OAUTH_EACH_USER, client: "manual" },
    });

    expect(within(selectField(CLIENT)).queryByText(RECOMMENDED)).toBeNull();
  });

  test.each([
    ["an unknown sign-in", { kind: "auth_unknown" }, probeCopy.authUnknown],
    ["a refused check", { kind: "forbidden" }, probeCopy.forbidden],
    [
      "an unreachable server",
      { kind: "unreachable", reason: "connection_failed" },
      probeCopy.unreachable,
    ],
  ])(
    "%s is a warning right above the footer, with no Recommended mark",
    async (_, probe, text) => {
      renderSection({
        probe: probe as McpProbe,
        footer: <button type="button">Save</button>,
      });

      const warning = screen.getByText(text);
      expect(warning).toBeVisible();
      expect(
        warning.compareDocumentPosition(
          screen.getByRole("button", { name: "Save" })
        ) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
      expect(
        warning.compareDocumentPosition(
          screen.getByRole("combobox", { name: CLIENT })
        ) & Node.DOCUMENT_POSITION_PRECEDING
      ).toBeTruthy();
      await setupUser().click(screen.getByRole("combobox", { name: METHOD }));
      expect(screen.queryByText(RECOMMENDED)).toBeNull();
    }
  );

  test("a user who cannot add learns it from the refused check", () => {
    renderSection({ probe: { kind: "forbidden" }, cannotAdd: true });

    expect(screen.getByText(probeCopy.forbiddenCannotAdd)).toBeVisible();
  });

  test("a server with no registration turns the automatic client off and says why", async () => {
    const u = setupUser();
    renderSection({
      draft: { ...OAUTH_EACH_USER, client: "manual" },
      probe: makeProbe({
        token_endpoint_auth_method: null,
        supports_automatic_registration: false,
      }),
    });

    await u.click(screen.getByRole("combobox", { name: CLIENT }));
    const automatic = screen.getByRole("option", {
      name: /^Register automatically/,
    });
    expect(automatic).toHaveAttribute("aria-disabled", "true");
    // The reason reads in the option itself.
    expect(automatic).toHaveTextContent(
      "This server does not support automatic client registration."
    );
  });

  test("a server with no metadata turns the own client off and says why", async () => {
    const u = setupUser();
    renderSection({
      draft: { ...OAUTH_EACH_USER, client: "manual" },
      probe: {
        ...OAUTH_PROBE,
        discovery: {
          ...(OAUTH_PROBE.kind === "oauth" && OAUTH_PROBE.discovery),
          status: "unreachable",
          supports_automatic_registration: null,
        },
      } as McpProbe,
    });

    await u.click(screen.getByRole("combobox", { name: CLIENT }));
    const own = screen.getByRole("option", { name: new RegExp(`^${OWN}`) });
    expect(own).toHaveAttribute("aria-disabled", "true");
    expect(own).toHaveTextContent(signIn.oauth.providerMode.noAnswer);
  });

  test("the section has no Check Server button", () => {
    renderSection({ integration: makeDetail() });

    expect(screen.queryByRole("button", { name: /Check Server/ })).toBeNull();
  });
});

describe("client details", () => {
  test("the redirect URI is a read-only field with its copy button inside", () => {
    renderSection({ draft: { ...OAUTH_EACH_USER, client: "manual" } });
    const catalogCopy = messages.admin.integrations.catalog.steps;

    const field = screen.getByRole("textbox", {
      name: catalogCopy.redirectUri,
    });
    expect(field).toHaveAttribute("readonly");
    expect(field).toHaveValue(`${window.location.origin}/mcp/oauth/callback`);
    expect(
      screen.getByText("Add this redirect URI to your OAuth app.")
    ).toBeVisible();
    const box = field.closest(".opal-input");
    expect(box).not.toBeNull();
    expect(
      within(box as HTMLElement).getByRole("button", {
        name: catalogCopy.copyRedirectUri,
      })
    ).toBeVisible();
  });

  test("a stored client secret shows its masked value, not a placeholder", () => {
    renderSection({
      draft: {
        ...OAUTH_EACH_USER,
        client: "manual",
        clientSecret: "abcd...wxyz",
        storedClientSecret: "abcd...wxyz",
      },
    });

    expect(screen.getByText("abcd...wxyz")).toBeVisible();
  });

  test("an own client shows its client fields and the redirect URI, not the endpoints", () => {
    renderSection({ draft: { ...OAUTH_EACH_USER, client: "own" } });

    expect(screen.getByRole("combobox", { name: CLIENT })).toHaveValue(OWN);
    expect(
      screen.getByRole("textbox", { name: signIn.oauth.clientId })
    ).toBeVisible();
    expect(screen.getByLabelText(signIn.oauth.clientSecret)).toBeVisible();
    expect(
      screen.getByRole("textbox", {
        name: messages.admin.integrations.catalog.steps.redirectUri,
      })
    ).toHaveValue(`${window.location.origin}/mcp/oauth/callback`);
    for (const field of [signIn.oauth.authorizationUrl, signIn.oauth.tokenUrl])
      expect(screen.queryByRole("textbox", { name: field })).toBeNull();
  });

  test("machine to machine shows the client without a client choice", () => {
    renderSection({
      draft: {
        ...DEFAULT_SIGN_IN,
        authMode: "shared",
        authMethod: "client_credentials",
      },
    });

    expect(screen.queryByRole("combobox", { name: CLIENT })).toBeNull();
    // The account choice describes it; no second line repeats it.
    expect(screen.queryByText(/from the token URL/)).toBeNull();
    expect(
      screen.getByRole("textbox", { name: signIn.oauth.tokenUrl })
    ).toBeVisible();
  });
});

describe("organization account", () => {
  test("an add of one account says that the admin signs in after it", () => {
    renderSection({ draft: { ...OAUTH_EACH_USER, authMode: "shared" } });

    expect(screen.getByText(signIn.afterAdd)).toBeVisible();
  });

  test("an add of one key asks for the key", () => {
    renderSection({
      draft: { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" },
      keyValues: {},
    });

    expect(screen.getByLabelText(signIn.keyTitle)).toBeVisible();
    expect(screen.queryByText(signIn.afterAdd)).toBeNull();
  });

  test.each([
    ["connected", organization.disconnect],
    ["not_connected", organization.connect],
  ] as const)("a saved account that is %s shows its row", (state, button) => {
    const integration = makeDetail({
      auth_mode: "shared",
      auth_method: "oauth2",
      organization_status: {
        state,
        reason: null,
        uses_organization_connection: true,
      },
    });
    renderSection({
      integration,
      draft: { ...OAUTH_EACH_USER, authMode: "shared" },
    });

    const row = screen.getByRole("group", { name: organization.title });
    expect(within(row).getByRole("button", { name: button })).toBeVisible();
    expect(screen.queryByText(signIn.afterAdd)).toBeNull();
  });

  test("the row uses the words of the account choice and shows only the status", () => {
    renderSection({
      integration: makeDetail({
        auth_mode: "shared",
        auth_method: "oauth2",
        organization_status: {
          state: "connected",
          reason: null,
          uses_organization_connection: true,
        },
      }),
      draft: { ...OAUTH_EACH_USER, authMode: "shared" },
    });

    const row = screen.getByRole("group", { name: organization.title });
    expect(within(row).getByText("Everyone uses this account.")).toBeVisible();
    expect(within(row).getByText("Connected")).toBeVisible();
    expect(within(row).queryByText(/acts with/)).toBeNull();
  });

  test.each([
    ["not_set_up", organization.connect],
    ["needs_reconnect", organization.reconnect],
  ] as const)(
    "a saved OAuth account that is %s has one button and no status text",
    (state, button) => {
      renderSection({
        integration: makeDetail({
          auth_mode: "shared",
          auth_method: "oauth2",
          setup_reason: "organization_not_connected",
          organization_status: {
            state,
            reason: "The service refused the sign-in. Connect it again.",
            uses_organization_connection: true,
          },
        }),
        draft: { ...OAUTH_EACH_USER, authMode: "shared" },
      });

      const row = screen.getByRole("group", { name: organization.title });
      expect(within(row).getAllByRole("button")).toHaveLength(1);
      expect(within(row).getByRole("button", { name: button })).toBeVisible();
      expect(within(row).queryByText("Not connected")).toBeNull();
      expect(within(row).queryByText("Needs reconnect")).toBeNull();
      expect(
        within(row).queryByText("Connect the organization account.")
      ).toBeNull();
      expect(
        within(row).queryByText(
          "The service refused the sign-in. Connect it again."
        )
      ).toBeNull();
    }
  );

  test("the row waits until another account choice is saved", () => {
    renderSection({
      integration: makeDetail({ auth_mode: "shared", auth_method: "oauth2" }),
      draft: OAUTH_EACH_USER,
    });

    expect(screen.queryByLabelText(organization.title)).toBeNull();
  });
});

describe("create error", () => {
  test("shows the error as a warning inside the section", () => {
    renderSection({ error: "The service refused the sign-in." });

    const message = screen.getByText("The service refused the sign-in.");
    expect(message.closest(".opal-message-card")).toHaveAttribute(
      "data-variant",
      "warning"
    );
  });

  test("shows no warning without an error", () => {
    const { container } = renderSection();

    expect(container.querySelector(".opal-message-card")).toBeNull();
  });
});

type AdvancedProps = Parameters<typeof IntegrationAdvancedSection>[0];

function renderAdvanced(props: Partial<AdvancedProps> = {}) {
  const onSignInChange = jest.fn();
  render(
    <IntegrationAdvancedSection
      signIn={OAUTH_EACH_USER}
      onSignInChange={onSignInChange}
      transport={null}
      serverAuthentication={null}
      disabled={false}
      {...props}
    />
  );
  return { onSignInChange };
}

/** Opens the Advanced fold. */
async function openAdvanced(): Promise<void> {
  await setupUser().click(
    screen.getByRole("button", { name: `Expand ${ADVANCED}` })
  );
}

describe("advanced section", () => {
  test("starts folded with only its name when every value is the default", () => {
    renderAdvanced({
      signIn: { ...OAUTH_EACH_USER, client: "manual" },
      transport: "STREAMABLE_HTTP",
    });

    expect(
      screen.getByRole("button", { name: `Expand ${ADVANCED}` })
    ).toBeVisible();
    expect(
      screen.queryByRole("textbox", { name: signIn.oauth.scopes.title })
    ).toBeNull();
  });

  test("the folded header is only its name, also with values that are not the default", () => {
    renderAdvanced({
      signIn: {
        ...OAUTH_EACH_USER,
        client: "manual",
        scopes: "read write",
        tokenEndpointAuthMethod: "client_secret_basic",
      },
      transport: "SSE",
    });

    expect(
      screen.getByRole("button", { name: `Expand ${ADVANCED}` })
    ).toBeVisible();
  });

  test("an entered client edits its scopes and client authentication", async () => {
    const u = setupUser();
    const manual: SignInDraft = { ...OAUTH_EACH_USER, client: "manual" };
    const { onSignInChange } = renderAdvanced({ signIn: manual });
    await openAdvanced();

    await u.click(
      screen.getByRole("combobox", {
        name: signIn.oauth.clientAuthentication.title,
      })
    );
    await u.click(
      screen.getByRole("option", {
        name: signIn.oauth.clientAuthentication.basic,
      })
    );
    expect(onSignInChange).toHaveBeenLastCalledWith({
      ...manual,
      tokenEndpointAuthMethod: "client_secret_basic",
    });
    await u.type(
      screen.getByRole("textbox", { name: signIn.oauth.scopes.title }),
      "r"
    );
    expect(onSignInChange).toHaveBeenLastCalledWith({
      ...manual,
      scopes: "r",
    });
  });

  test("machine to machine edits its client authentication and scopes", async () => {
    renderAdvanced({
      signIn: {
        ...DEFAULT_SIGN_IN,
        authMode: "shared",
        authMethod: "client_credentials",
      },
    });
    await openAdvanced();

    expect(
      screen.getByRole("combobox", {
        name: signIn.oauth.clientAuthentication.title,
      })
    ).toBeVisible();
    expect(
      screen.getByRole("textbox", { name: signIn.oauth.scopes.title })
    ).toBeVisible();
  });

  test("an own client shows the server's client authentication read-only, with no scopes", async () => {
    renderAdvanced({
      signIn: { ...OAUTH_EACH_USER, client: "own" },
      serverAuthentication: "client_secret_basic",
    });
    await openAdvanced();

    expect(
      screen.queryByRole("combobox", {
        name: signIn.oauth.clientAuthentication.title,
      })
    ).toBeNull();
    expect(
      screen.getByRole("textbox", {
        name: signIn.oauth.clientAuthentication.title,
      })
    ).toHaveValue("HTTP Basic (from the server)");
    expect(
      screen.queryByRole("textbox", { name: signIn.oauth.scopes.title })
    ).toBeNull();
  });

  test("automatic registration shows the published endpoints read-only", async () => {
    renderAdvanced({
      signIn: {
        ...OAUTH_EACH_USER,
        authorizationUrl: "https://mcp.example.com/authorize",
      },
    });
    await openAdvanced();

    expect(
      screen.getByRole("textbox", { name: signIn.oauth.authorizationUrl })
    ).toHaveAttribute("readonly");
    expect(
      screen.queryByRole("textbox", { name: signIn.oauth.tokenUrl })
    ).toBeNull();
    expect(
      screen.queryByRole("textbox", { name: signIn.oauth.scopes.title })
    ).toBeNull();
  });

  test.each([
    ["no sign-in", DEFAULT_SIGN_IN],
    [
      "an API key",
      { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" },
    ],
    ["Onyx's client", { ...OAUTH_EACH_USER, client: "onyx" }],
  ] as const)("%s with no transport shows no section", (_, draft) => {
    renderAdvanced({ signIn: draft as SignInDraft });

    expect(screen.queryByRole("region", { name: ADVANCED })).toBeNull();
  });

  test("the transport alone shows the section", async () => {
    renderAdvanced({ signIn: DEFAULT_SIGN_IN, transport: "STREAMABLE_HTTP" });
    await openAdvanced();

    expect(
      screen.getByRole("combobox", {
        name: messages.admin.integrations.add.mcp.transport.title,
      })
    ).toBeVisible();
  });
});
