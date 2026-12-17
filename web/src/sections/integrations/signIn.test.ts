import { FetchError } from "@/lib/fetcher";
import { MCPTransportType } from "@/lib/mcp/types";
import {
  makeDetail,
  makeProbe,
  mockProbe,
} from "@tests/setup/integrationTestUtils";
import {
  DEFAULT_SIGN_IN,
  draftOf,
  intentOf,
  isHttpsUrl,
  mcpSignIn,
  probeServer,
  reconnectsAfterChange,
  signInDraftFromDetail,
  signInDraftFromDetected,
  signInErrors,
  signInPayload,
  setupPendingAfterAdd,
  type SignInDraft,
  type SignInIntent,
  type SignInPayload,
} from "@/sections/integrations/signIn";

jest.mock("@/lib/mcp/svc", () => ({
  streamMCPServerProbe: (...args: unknown[]) => mockProbe(...args),
}));

describe("probeServer", () => {
  beforeEach(() => mockProbe.mockReset());

  test("returns what the check found", async () => {
    const found = {
      kind: "public",
      transport: MCPTransportType.STREAMABLE_HTTP,
      tool_count: 1,
      server_name: "Docs",
    };
    mockProbe.mockResolvedValue(found);
    const signal = new AbortController().signal;

    await expect(probeServer("https://mcp.example.com", signal)).resolves.toBe(
      found
    );
    expect(mockProbe).toHaveBeenCalledWith(
      "https://mcp.example.com",
      expect.any(Function),
      signal
    );
  });

  test.each([
    ["a refused check", new FetchError("Forbidden", 403, null), "forbidden"],
    ["a failed check", new FetchError("Bad", 502, null), "unreachable"],
    ["a network error", new Error("down"), "unreachable"],
  ])("%s is %s", async (_, failure, kind) => {
    mockProbe.mockRejectedValue(failure);

    expect((await probeServer("https://mcp.example.com")).kind).toBe(kind);
  });
});

describe("stored client secret", () => {
  const STORED: SignInDraft = {
    ...DEFAULT_SIGN_IN,
    authMode: "individual",
    authMethod: "oauth2",
    client: "manual",
    clientId: "client-1",
    clientSecret: "abcd...wxyz",
    storedClientSecret: "abcd...wxyz",
  };

  test("an unchanged masked secret saves as the masked value, which the server keeps", () => {
    expect(signInPayload(STORED).oauth_client?.client_secret).toBe(
      "abcd...wxyz"
    );
  });

  test("a new secret saves as typed", () => {
    expect(
      signInPayload({ ...STORED, clientSecret: "new-secret" }).oauth_client
        ?.client_secret
    ).toBe("new-secret");
  });

  test("machine to machine needs no new secret while one is stored", () => {
    const machine: SignInDraft = {
      ...STORED,
      authMode: "shared",
      authMethod: "client_credentials",
      tokenUrl: "https://auth.example.com/token",
    };
    expect(signInErrors({ ...machine, clientSecret: "" })).toEqual([]);
    expect(
      signInErrors({ ...machine, clientSecret: "", storedClientSecret: null })
    ).toEqual(["clientSecret"]);
  });
});

describe("isHttpsUrl", () => {
  test.each([
    ["https://auth.example.com/authorize", true],
    [" https://auth.example.com/token ", true],
    ["http://auth.example.com/authorize", false],
    ["auth.example.com", false],
    ["", false],
  ])("%s is https: %s", (value, https) => {
    expect(isHttpsUrl(value)).toBe(https);
  });
});

describe("signInErrors", () => {
  test("a manual OAuth client needs https endpoints", () => {
    const draft = {
      ...DEFAULT_SIGN_IN,
      authMode: "individual" as const,
      authMethod: "oauth2" as const,
      client: "manual" as const,
      authorizationUrl: "http://auth.example.com/authorize",
      tokenUrl: "http://auth.example.com/token",
      clientId: "client-1",
    };
    expect(signInErrors(draft)).toEqual(["authorizationUrl", "tokenUrl"]);
    expect(
      signInErrors({
        ...draft,
        authorizationUrl: "https://auth.example.com/authorize",
        tokenUrl: "https://auth.example.com/token",
      })
    ).toEqual([]);
  });

  test("machine to machine needs an https token URL", () => {
    expect(
      signInErrors({
        ...DEFAULT_SIGN_IN,
        authMode: "shared",
        authMethod: "client_credentials",
        tokenUrl: "http://auth.example.com/token",
        clientId: "client-1",
        clientSecret: "secret",
      })
    ).toEqual(["tokenUrl"]);
  });
});

describe("signInDraftFromDetected", () => {
  test("fills only https OAuth endpoints from the spec", () => {
    const draft = signInDraftFromDetected({
      auth_method: "oauth2",
      authorization_url: "http://auth.example.com/authorize",
      token_url: "https://auth.example.com/token",
      scopes: [],
    });
    expect(draft.authorizationUrl).toBe("");
    expect(draft.tokenUrl).toBe("https://auth.example.com/token");
  });
});

/** Each row of the sign-in table: the intent, the draft fields it sets, and
 * the payload that a save sends for it. */
type Row = [string, SignInIntent, Partial<SignInDraft>, Partial<SignInPayload>];
const ROWS: Row[] = [
  [
    "no sign-in",
    { method: "none", account: null, client: null },
    { authMode: "none" },
    { auth_mode: "none", auth_method: null, oauth_client: null },
  ],
  [
    "one API key for everyone",
    { method: "api_key", account: "shared", client: null },
    { authMode: "shared", authMethod: "api_key" },
    {
      auth_mode: "shared",
      auth_method: "api_key",
      header_template: { Authorization: "Bearer {api_key}" },
    },
  ],
  [
    "each user's own API key",
    { method: "api_key", account: "individual", client: null },
    { authMode: "individual", authMethod: "api_key" },
    {
      auth_mode: "individual",
      auth_method: "api_key",
      header_template: { Authorization: "Bearer {api_key}" },
    },
  ],
  ...(
    [
      ["discovery", { client: "discovery" }],
      ["own", { client: "own" }],
      ["manual", { client: "manual" }],
      ["onyx", { client: "onyx" }],
    ] as const
  ).flatMap(([client, clientFields]): Row[] => [
    [
      `OAuth that each user signs in, ${client} client`,
      { method: "oauth", account: "individual", client },
      { authMode: "individual", authMethod: "oauth2", ...clientFields },
      { auth_mode: "individual", auth_method: "oauth2" },
    ],
    [
      `OAuth with one account, ${client} client`,
      { method: "oauth", account: "shared", client },
      { authMode: "shared", authMethod: "oauth2", ...clientFields },
      { auth_mode: "shared", auth_method: "oauth2" },
    ],
  ]),
  [
    "machine to machine",
    { method: "oauth", account: "machine", client: null },
    { authMode: "shared", authMethod: "client_credentials" },
    { auth_mode: "shared", auth_method: "client_credentials" },
  ],
  [
    "pass-through",
    { method: "onyx_login", account: null, client: null },
    { authMode: "individual", authMethod: "onyx_login" },
    {
      auth_mode: "individual",
      auth_method: "onyx_login",
      header_template: null,
      oauth_client: null,
    },
  ],
];

/** A draft with every field typed, so a mapping that drops one shows. */
const TYPED: SignInDraft = {
  ...DEFAULT_SIGN_IN,
  authMode: "individual",
  authMethod: "api_key",
  headers: [{ name: "X-Key", value: "{api_key}" }],
  client: "manual",
  authorizationUrl: "https://auth.example.com/authorize",
  tokenUrl: "https://auth.example.com/token",
  scopes: "read",
  clientId: "client-1",
  clientSecret: "secret",
  tokenEndpointAuthMethod: "client_secret_basic",
};

describe("sign-in intent", () => {
  test.each(ROWS)("%s maps to its draft and back", (_, intent, fields) => {
    const draft = draftOf(intent, DEFAULT_SIGN_IN);
    expect(draft).toMatchObject(fields);
    expect(intentOf(draft)).toEqual(intent);
  });

  test.each(ROWS)(
    "%s keeps every field that it does not set",
    (_, intent, fields) => {
      const { authMode, authMethod, client, ...rest } = draftOf(intent, TYPED);
      const {
        authMode: _mode,
        authMethod: _method,
        client: _client,
        ...typed
      } = TYPED;
      expect(rest).toEqual(typed);
      expect({ authMode, authMethod, client }).toMatchObject({
        authMethod: TYPED.authMethod,
        client: TYPED.client,
        ...fields,
      });
    }
  );

  test("a draft maps to an intent whose draft is the same draft", () => {
    const drafts: SignInDraft[] = [
      DEFAULT_SIGN_IN,
      TYPED,
      { ...TYPED, authMode: "shared", authMethod: "client_credentials" },
      {
        ...TYPED,
        authMode: "shared",
        authMethod: "oauth2",
        client: "onyx",
      },
      { ...TYPED, authMode: "individual", authMethod: "onyx_login" },
      { ...TYPED, authMethod: "oauth2", client: "own" },
      { ...TYPED, authMethod: "oauth2", client: "discovery" },
      // No sign-in keeps the method, so a later choice starts from it.
      { ...TYPED, authMode: "none", authMethod: "oauth2" },
    ];
    for (const draft of drafts)
      expect(draftOf(intentOf(draft), draft)).toEqual(draft);
  });

  test.each(ROWS)(
    "a save of %s sends the same payload as its backend fields",
    (_, intent, fields, payload) => {
      const draft = draftOf(intent, DEFAULT_SIGN_IN);
      expect(signInPayload(draft)).toEqual(
        signInPayload({ ...DEFAULT_SIGN_IN, ...fields })
      );
      expect(signInPayload(draft)).toMatchObject(payload);
    }
  );

  test("machine to machine always sends a manual client", () => {
    const draft = draftOf(
      { method: "oauth", account: "machine", client: null },
      { ...TYPED, client: "discovery" }
    );
    expect(signInPayload(draft).oauth_client?.provider_mode).toBe("manual");
  });

  test("machine to machine and back restores the client choice", () => {
    const own: SignInDraft = { ...TYPED, authMethod: "oauth2", client: "own" };
    const machine = draftOf(
      { method: "oauth", account: "machine", client: null },
      own
    );
    expect(
      draftOf({ ...intentOf(machine), account: "individual" }, machine)
    ).toEqual(own);
  });

  test("entered endpoints that are blank start as the published ones", () => {
    const found = {
      authorizationUrl: "https://auth.example.com/authorize",
      tokenUrl: "https://auth.example.com/token",
    };
    const own: SignInDraft = {
      ...TYPED,
      authMethod: "oauth2",
      client: "own",
      authorizationUrl: "",
      tokenUrl: "",
    };
    expect(
      draftOf({ method: "oauth", account: "machine", client: null }, own, found)
    ).toMatchObject(found);
    expect(
      draftOf(
        { method: "oauth", account: "individual", client: "manual" },
        { ...own, tokenUrl: "https://typed.example.com/token" },
        found
      )
    ).toMatchObject({
      authorizationUrl: found.authorizationUrl,
      tokenUrl: "https://typed.example.com/token",
    });
    // A client at the published endpoints keeps its draft as it is.
    expect(
      draftOf(
        { method: "oauth", account: "individual", client: "own" },
        own,
        found
      )
    ).toEqual(own);
  });

  test.each(["onyx", "discovery"] as const)(
    "the %s client sends no client of the organization",
    (client) => {
      const draft = draftOf(
        { method: "oauth", account: "individual", client },
        TYPED
      );
      expect(signInPayload(draft).oauth_client).toMatchObject({
        client_id: null,
        client_secret: null,
      });
    }
  );
});

describe("catalog sign-in", () => {
  const ONYX_CLIENT = makeDetail({
    auth_mode: "individual",
    auth_method: "oauth2",
    oauth_client: {
      ...makeDetail().oauth_client!,
      provider_mode: "onyx",
      authorization_url: "",
      token_url: "",
      client_id: null,
      client_secret: null,
    },
  });

  test.each([
    ["with Onyx's client", true, "onyx"],
    ["without Onyx's client", false, "own"],
  ] as const)(
    "a saved Onyx client of an entry %s reads as %s",
    (_, available, client) => {
      const draft = signInDraftFromDetail(ONYX_CLIENT, {
        needs_oauth_client: true,
        onyx_client_available: available,
      });
      expect(draft.client).toBe(client);
    }
  );

  test("the own client needs its client ID, and saves as discovery", () => {
    const draft = signInDraftFromDetail(ONYX_CLIENT, {
      needs_oauth_client: true,
      onyx_client_available: false,
    });
    expect(signInErrors(draft)).toEqual(["clientId"]);
    expect(
      signInPayload({ ...draft, clientId: "org-client" }).oauth_client
    ).toMatchObject({ provider_mode: "discovery", client_id: "org-client" });
  });
});

describe("reconnectsAfterChange", () => {
  const status = (state: "connected" | "not_connected") => ({
    state,
    reason: null,
    uses_organization_connection: true,
  });
  test.each([
    ["individual", "oauth2", null, false, "users"],
    ["individual", "api_key", null, true, "users"],
    ["shared", "oauth2", status("connected"), false, "organization"],
    ["shared", "oauth2", status("connected"), true, null],
    ["shared", "api_key", status("not_connected"), false, null],
    ["shared", "client_credentials", status("connected"), false, null],
    ["individual", "onyx_login", null, false, null],
    ["none", null, null, false, null],
  ] as const)(
    "%s %s with %j (own: %s) reconnects %s",
    (mode, method, organization, own, who) => {
      expect(
        reconnectsAfterChange(
          {
            auth_mode: mode,
            auth_method: method,
            organization_status: organization,
          },
          own
        )
      ).toBe(who);
    }
  );
});

describe("setupPendingAfterAdd", () => {
  test.each([
    ["shared", "oauth2", true],
    ["individual", "oauth2", false],
    ["shared", "api_key", false],
    ["shared", "client_credentials", false],
    ["none", null, false],
  ] as const)("%s %s leaves the setup pending: %s", (mode, method, pending) => {
    expect(
      setupPendingAfterAdd({
        ...DEFAULT_SIGN_IN,
        authMode: mode,
        authMethod: method,
      })
    ).toBe(pending);
  });
});

describe("own client of a custom MCP server", () => {
  test.each([
    ["registration", makeProbe(), "discovery"],
    [
      "metadata with no registration",
      makeProbe({ supports_automatic_registration: false }),
      "own",
    ],
    [
      "no metadata",
      makeProbe({
        status: "unreachable",
        supports_automatic_registration: null,
      }),
      "manual",
    ],
  ] as const)("a server with %s defaults to its client", (_, probe, client) => {
    expect(intentOf(mcpSignIn(probe)).client).toBe(client);
  });

  test("its payload is discovery with the client and no endpoints", () => {
    const draft: SignInDraft = {
      ...mcpSignIn(makeProbe({ supports_automatic_registration: false })),
      clientId: "own-client",
      clientSecret: "own-secret",
    };
    expect(signInErrors(draft)).toEqual([]);
    expect(signInPayload(draft).oauth_client).toMatchObject({
      provider_mode: "discovery",
      authorization_url: "",
      token_url: "",
      token_endpoint_auth_method: null,
      client_id: "own-client",
      client_secret: "own-secret",
    });
  });

  test("it needs the client ID", () => {
    expect(
      signInErrors(
        draftOf(
          { method: "oauth", account: "individual", client: "own" },
          DEFAULT_SIGN_IN
        )
      )
    ).toEqual(["clientId"]);
  });

  test("automatic registration sends no client", () => {
    const draft = draftOf(
      { method: "oauth", account: "individual", client: "discovery" },
      { ...DEFAULT_SIGN_IN, clientId: "typed", clientSecret: "typed" }
    );
    expect(signInPayload(draft).oauth_client).toMatchObject({
      client_id: null,
      client_secret: null,
    });
  });

  test.each([
    ["with a client ID", "own-client", "own"],
    ["without a client ID", null, "discovery"],
  ] as const)(
    "a saved discovery client %s reads as its client",
    (_, clientId, client) => {
      const detail = makeDetail({
        oauth_client: {
          ...makeDetail().oauth_client!,
          provider_mode: "discovery",
          authorization_url: "",
          token_url: "",
          client_id: clientId,
          client_secret: null,
        },
      });
      expect(intentOf(signInDraftFromDetail(detail)).client).toBe(client);
    }
  );
});
