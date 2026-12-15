import {
  DEFAULT_SIGN_IN,
  isHttpsUrl,
  signInDraftFromDetected,
  signInErrors,
  setupPendingAfterAdd,
} from "@/sections/integrations/signIn";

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
      providerMode: "manual" as const,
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
