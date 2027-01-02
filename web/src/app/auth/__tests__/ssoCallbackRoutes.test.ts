/**
 * Guards the OAuth and OIDC callback wrappers: a 302 from the FastAPI callback
 * is a completed login and must reach the post-login destination with its
 * cookies intact and un-merged, while 4xx/5xx and cookieless 302s go to
 * /auth/error. On the playground the OAuth wrapper first sends a browser
 * sign-in to a progress page, which calls it again for JSON.
 */
import { NextRequest } from "next/server";
import { GET as oauthCallback } from "@/app/auth/oauth/callback/route";
import { GET as oidcCallback } from "@/app/auth/oidc/callback/route";
import { GET as samlComplete } from "@/app/auth/saml/complete/route";

const APP_DOMAIN = "https://onyx.example.com";

// Next resolves this build-time marker itself, so it has no module to load here.
jest.mock("server-only", () => ({}), { virtual: true });

jest.mock("@/lib/utilsSS", () => ({
  buildUrl: (path: string) => `http://api-server:8080${path}`,
}));

jest.mock("@/lib/redirectSS", () => ({
  getDomain: () => APP_DOMAIN,
}));

const SESSION_COOKIE =
  "fastapiusersauth=session-token; Path=/; HttpOnly; Secure; SameSite=lax";
const PKCE_CLEANUP_COOKIE = "pkce_verifier=; Path=/; Max-Age=0";

function loginSucceeded(): Response {
  const headers = new Headers({ location: "/app?new_team=true" });
  headers.append("set-cookie", SESSION_COOKIE);
  headers.append("set-cookie", PKCE_CLEANUP_COOKIE);
  return new Response(null, { status: 302, headers });
}

function loginRejected(detail: string): Response {
  const headers = new Headers({ "content-type": "application/json" });
  headers.append("set-cookie", PKCE_CLEANUP_COOKIE);
  return new Response(
    JSON.stringify({ error_code: "VALIDATION_ERROR", detail }),
    {
      status: 400,
      headers,
    }
  );
}

function callbackRequest(path: string): NextRequest {
  return new NextRequest(
    `${APP_DOMAIN}${path}?state=state-value&code=auth-code`
  );
}

afterEach(() => {
  jest.restoreAllMocks();
});

describe.each([
  { name: "oauth", handler: oauthCallback, path: "/auth/oauth/callback" },
  { name: "oidc", handler: oidcCallback, path: "/auth/oidc/callback" },
])("$name callback wrapper", ({ handler, path }) => {
  it("sends a completed login to the post-login destination", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(loginSucceeded());

    const result = await handler(callbackRequest(path));

    expect(result.headers.get("location")).toBe(
      `${APP_DOMAIN}/app?new_team=true`
    );
    expect(result.headers.getSetCookie()).toContain(SESSION_COOKIE);
  });

  it("re-emits each Set-Cookie separately so attributes cannot bleed", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(loginSucceeded());

    const result = await handler(callbackRequest(path));

    expect(result.headers.getSetCookie()).toEqual([
      SESSION_COOKIE,
      PKCE_CLEANUP_COOKIE,
    ]);
  });

  it("sends a rejected login to the error page with the backend detail", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(loginRejected("Authorization code exchange failed"));

    const result = await handler(callbackRequest(path));

    const location = new URL(result.headers.get("location") ?? "");
    expect(location.pathname).toBe("/auth/error");
    expect(location.searchParams.get("error")).toBe(
      "Authorization code exchange failed"
    );
    expect(result.headers.getSetCookie()).toContain(PKCE_CLEANUP_COOKIE);
  });

  it("sends an unknown account to account creation", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(null, { status: 401 }));

    const result = await handler(callbackRequest(path));

    expect(new URL(result.headers.get("location") ?? "").pathname).toBe(
      "/auth/create-account"
    );
  });

  it("hands a native app's sign-in back to its deep link", async () => {
    const deepLink = "onyx://auth/callback?code=one-time&state=app-state";
    const headers = new Headers({ location: deepLink });
    headers.append("set-cookie", PKCE_CLEANUP_COOKIE);
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(null, { status: 302, headers }));

    const result = await handler(callbackRequest(path));

    expect(result.status).toBe(302);
    expect(result.headers.get("location")).toBe(deepLink);
    expect(result.headers.getSetCookie()).toEqual([PKCE_CLEANUP_COOKIE]);
  });

  it.each([
    [
      "a desktop browser to the handoff page",
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 15_6) AppleWebKit/605.1.15 Safari/605.1.15",
      true,
    ],
    [
      "a phone's auth session straight to the deep link",
      "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148",
      false,
    ],
  ])("sends %s", async (_label, userAgent, toPage) => {
    const deepLink = "onyx://auth/callback?code=one-time&state=app-state";
    const headers = new Headers({ location: deepLink });
    headers.append("set-cookie", PKCE_CLEANUP_COOKIE);
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(null, { status: 302, headers }));
    const request = new NextRequest(
      `${APP_DOMAIN}${path}?state=state-value&code=auth-code`,
      { headers: { "user-agent": userAgent } }
    );

    const result = await handler(request);

    const location = result.headers.get("location") ?? "";
    if (toPage) {
      const page = new URL(location);
      expect(`${page.origin}${page.pathname}`).toBe(
        `${APP_DOMAIN}/auth/app-handoff`
      );
      expect(decodeURIComponent(page.hash.slice(1))).toBe(deepLink);
      expect(page.search).toBe("");
    } else {
      expect(location).toBe(deepLink);
    }
    expect(result.headers.getSetCookie()).toEqual([PKCE_CLEANUP_COOKIE]);
  });

  it("sends a cookieless success to the error page", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(
      new Response(null, {
        status: 302,
        headers: new Headers({ location: "/app" }),
      })
    );

    const result = await handler(callbackRequest(path));

    expect(new URL(result.headers.get("location") ?? "").pathname).toBe(
      "/auth/error"
    );
  });
});

function signedState(payload: object): string {
  const body = Buffer.from(JSON.stringify(payload)).toString("base64url");
  return `header.${body}.signature`;
}

const ATTEMPT = "123e4567-e89b-42d3-a456-426614174000";
const QUERY_COOKIE = `onyx_oauth_query_${ATTEMPT}`;
const CLEARED_QUERY_COOKIE = `${QUERY_COOKIE}=; Path=/auth/oauth/callback; Max-Age=0; HttpOnly; SameSite=Lax; Secure`;

describe("oauth callback for a playground sign-in", () => {
  it("keeps the query in a cookie and sends the browser to the progress page", async () => {
    const fetchMock = jest.spyOn(global, "fetch");
    jest.spyOn(crypto, "randomUUID").mockReturnValue(ATTEMPT);
    const query = `?state=${signedState({ progress_page: "true" })}&code=auth-code`;

    const result = await oauthCallback(
      new NextRequest(`${APP_DOMAIN}/auth/oauth/callback${query}`)
    );

    // The page URL carries no code or state, so analytics never records them.
    expect(result.headers.get("location")).toBe(
      `${APP_DOMAIN}/auth/oauth/finishing?attempt=${ATTEMPT}`
    );
    expect(result.headers.getSetCookie()).toEqual([
      `${QUERY_COOKIE}=${encodeURIComponent(query)}; Path=/auth/oauth/callback; Max-Age=300; HttpOnly; SameSite=Lax; Secure`,
    ]);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("finishes at once without the mark", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(loginSucceeded());
    const request = new NextRequest(
      `${APP_DOMAIN}/auth/oauth/callback?state=${signedState({})}&code=auth-code`
    );

    const result = await oauthCallback(request);

    expect(result.headers.get("location")).toBe(
      `${APP_DOMAIN}/app?new_team=true`
    );
  });

  it("finishes at once when the query is too long for a cookie", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(loginSucceeded());
    const state = signedState({
      progress_page: "true",
      next_url: `/app?user-prompt=${"a".repeat(4000)}`,
    });
    const request = new NextRequest(
      `${APP_DOMAIN}/auth/oauth/callback?state=${state}&code=auth-code`
    );

    const result = await oauthCallback(request);

    expect(result.headers.get("location")).toBe(
      `${APP_DOMAIN}/app?new_team=true`
    );
  });
});

function progressPageCall(
  query: string | null,
  attempt: string = ATTEMPT
): NextRequest {
  const headers: Record<string, string> = { accept: "application/json" };
  if (query !== null) {
    headers.cookie = `${QUERY_COOKIE}=${encodeURIComponent(query)}`;
  }
  return new NextRequest(
    `${APP_DOMAIN}/auth/oauth/callback?attempt=${attempt}`,
    { headers }
  );
}

function backendFailure(code: string): TypeError {
  return new TypeError("fetch failed", { cause: { code } });
}

describe("oauth callback called by the progress page", () => {
  it("runs the stored query and answers where to go with the session cookie", async () => {
    const fetchMock = jest
      .spyOn(global, "fetch")
      .mockResolvedValue(loginSucceeded());

    const result = await oauthCallback(
      progressPageCall("?state=state-value&code=auth-code")
    );

    expect(result.status).toBe(200);
    expect(await result.json()).toEqual({
      location: `${APP_DOMAIN}/app?new_team=true`,
    });
    expect(result.headers.getSetCookie()).toEqual([
      SESSION_COOKIE,
      PKCE_CLEANUP_COOKIE,
      CLEARED_QUERY_COOKIE,
    ]);
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe(
      "http://api-server:8080/auth/oauth/callback?state=state-value&code=auth-code"
    );
  });

  it("answers a refusal with its error page", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(loginRejected("PLAYGROUND_SIGNUP_FULL"));

    const result = await oauthCallback(
      progressPageCall("?state=state-value&code=auth-code")
    );

    const { location } = await result.json();
    expect(location).toBe(
      `${APP_DOMAIN}/auth/error?error=PLAYGROUND_SIGNUP_FULL`
    );
    expect(result.headers.getSetCookie()).toEqual([
      PKCE_CLEANUP_COOKIE,
      CLEARED_QUERY_COOKIE,
    ]);
  });

  it.each([
    ["the stored query is gone", progressPageCall(null)],
    [
      "the attempt is not one the route made",
      progressPageCall("?state=state-value&code=auth-code", "../other"),
    ],
  ])("answers the error page when %s", async (_label, request) => {
    const fetchMock = jest.spyOn(global, "fetch");

    const result = await oauthCallback(request);

    expect(await result.json()).toEqual({
      location: `${APP_DOMAIN}/auth/error`,
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["a backend that stops answering", "UND_ERR_HEADERS_TIMEOUT", 504],
    ["a backend that refuses the connection", "ECONNREFUSED", 502],
  ])("answers %s with %s", async (_label, code, status) => {
    jest.spyOn(console, "error").mockImplementation(() => {});
    jest.spyOn(global, "fetch").mockRejectedValue(backendFailure(code));

    const result = await oauthCallback(
      progressPageCall("?state=state-value&code=auth-code")
    );

    expect(result.status).toBe(status);
  });
});

describe("saml complete wrapper", () => {
  it("sends a completed login on with its cookies", async () => {
    jest.spyOn(global, "fetch").mockResolvedValue(loginSucceeded());

    const result = await samlComplete(callbackRequest("/auth/saml/complete"));

    expect(result.status).toBe(302);
    expect(result.headers.get("location")).toBe(
      `${APP_DOMAIN}/app?new_team=true`
    );
    expect(result.headers.getSetCookie()).toEqual([
      SESSION_COOKIE,
      PKCE_CLEANUP_COOKIE,
    ]);
  });

  it("sends a failed login to the error page with the backend detail", async () => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(loginRejected("SAML response invalid"));

    const result = await samlComplete(callbackRequest("/auth/saml/complete"));

    const location = new URL(result.headers.get("location") ?? "");
    expect(location.pathname).toBe("/auth/error");
    expect(location.searchParams.get("error")).toBe("SAML response invalid");
  });
});
