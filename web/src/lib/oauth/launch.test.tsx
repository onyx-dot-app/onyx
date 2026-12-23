import { BroadcastChannel as NativeBroadcastChannel } from "node:worker_threads";
import { loadPage } from "@opal/navigation";
import { FetchError } from "@/lib/fetcher";
import { isDesktopOAuthCallback } from "@/lib/oauth/desktopCallback";
import {
  desktopOAuthReturnUrl,
  handOffSignIn,
  launchOAuth,
  notifyOAuthComplete,
  oauthFailureDetail,
  oauthFailureMessage,
  reportOAuthCallback,
  stripDesktopOAuthState,
} from "@/lib/oauth/launch";

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  loadPage: jest.fn(),
}));

const originalBroadcastChannel = window.BroadcastChannel;
const channels: NativeBroadcastChannel[] = [];
const authUrl = "https://provider.example/authorize?client_id=c&state=abc_123";

beforeEach(() => {
  Object.defineProperty(window, "BroadcastChannel", {
    configurable: true,
    value: jest.fn((name: string) => {
      const channel = new NativeBroadcastChannel(name);
      channels.push(channel);
      return channel;
    }),
  });
});

afterEach(() => {
  channels.splice(0).forEach((channel) => channel.close());
  Object.defineProperty(window, "BroadcastChannel", {
    configurable: true,
    value: originalBroadcastChannel,
  });
  delete window.__ONYX_DESKTOP__;
  delete window.__TAURI_INTERNALS__;
  jest.restoreAllMocks();
  jest.useRealTimers();
});

function openPopup() {
  const popup = {
    close: jest.fn(),
    opener: window as Window | null,
    location: { href: "about:blank" },
    sessionStorage: { setItem: jest.fn() },
  };
  const popupWindow = popup as unknown as Window;
  jest.spyOn(window, "open").mockReturnValue(popupWindow);
  return { popup, popupWindow };
}

async function flush() {
  for (let i = 0; i < 5; i++) await Promise.resolve();
}

test("rejects a blocked tab without starting authorization", async () => {
  jest.spyOn(window, "open").mockReturnValue(null);
  const start = jest.fn();
  await expect(launchOAuth(start)).rejects.toMatchObject({
    reason: "popup_blocked",
  });
  expect(start).not.toHaveBeenCalled();
});

test("opens a new tab and resolves on the matching same-origin message", async () => {
  const { popup, popupWindow } = openPopup();
  const promise = launchOAuth(async () => authUrl);
  expect(window.open).toHaveBeenCalledWith("about:blank", "_blank");
  await flush();
  expect(popup.location.href).toBe(authUrl);
  expect(popup.opener).toBeNull();
  expect(popup.sessionStorage.setItem).toHaveBeenCalledWith(
    "onyx:oauth-launch",
    "abc_123"
  );
  const emit = (origin: string, source: MessageEventSource, state: string) =>
    window.dispatchEvent(
      new MessageEvent("message", {
        origin,
        source,
        data: { type: "onyx:oauth-complete", state, ok: true },
      })
    );
  emit("https://evil.example", popupWindow, "abc_123");
  emit(window.location.origin, window, "abc_123");
  emit(window.location.origin, popupWindow, "other");
  expect(popup.close).not.toHaveBeenCalled();
  emit(window.location.origin, popupWindow, "abc_123");
  await promise;
  expect(popup.close).toHaveBeenCalledTimes(1);
});

test("cancels when the user is back and the sign-in tab is closed", async () => {
  jest.useFakeTimers();
  const hasFocus = jest.spyOn(document, "hasFocus").mockReturnValue(true);
  const { popup } = openPopup();
  const state = popup as unknown as { closed: boolean };
  state.closed = false;
  const promise = launchOAuth(async () => authUrl);
  await flush();
  window.dispatchEvent(new Event("focus"));
  jest.advanceTimersByTime(5000);
  state.closed = true;
  window.dispatchEvent(new Event("focus"));
  jest.advanceTimersByTime(999);
  notifyOAuthComplete("abc_123");
  await expect(promise).resolves.toEqual({});

  const second = openPopup().popup as unknown as { closed: boolean };
  second.closed = false;
  const cancelled = launchOAuth(async () => authUrl);
  await flush();
  second.closed = true;
  window.dispatchEvent(new Event("focus"));
  jest.advanceTimersByTime(1000);
  await expect(cancelled).rejects.toMatchObject({ reason: "cancelled" });

  hasFocus.mockReturnValue(false);
  const third = openPopup().popup as unknown as { closed: boolean };
  third.closed = false;
  const waiting = launchOAuth(async () => authUrl);
  let settled = false;
  waiting.catch(() => {}).finally(() => (settled = true));
  await flush();
  third.closed = true;
  jest.advanceTimersByTime(5000);
  await flush();
  expect(settled).toBe(false);
  hasFocus.mockReturnValue(true);
  jest.advanceTimersByTime(2000);
  await expect(waiting).rejects.toMatchObject({ reason: "cancelled" });

  const fourth = openPopup().popup as unknown as { closed: boolean };
  fourth.closed = false;
  const left = launchOAuth(async () => authUrl);
  let leftSettled = false;
  left.catch(() => {}).finally(() => (leftSettled = true));
  await flush();
  fourth.closed = true;
  window.dispatchEvent(new Event("focus"));
  hasFocus.mockReturnValue(false);
  jest.advanceTimersByTime(1500);
  await flush();
  expect(leftSettled).toBe(false);
  notifyOAuthComplete("abc_123");
  await expect(left).resolves.toEqual({});
});

test("resolves from a BroadcastChannel completion and rejects a failed one", async () => {
  openPopup();
  const ok = launchOAuth(async () => authUrl);
  await flush();
  notifyOAuthComplete("abc_123");
  await expect(ok).resolves.toEqual({});

  openPopup();
  const failed = launchOAuth(async () => authUrl);
  await flush();
  notifyOAuthComplete("abc_123", false);
  await expect(failed).rejects.toMatchObject({ reason: "failed" });
});

test("a failed completion carries the callback page's explanation", async () => {
  openPopup();
  const failed = launchOAuth(async () => authUrl);
  await flush();
  const detail = {
    title: "Token exchange failed",
    description: "Check the client credentials.",
  };
  // Callback pages pass richer objects; a function would break structured clone.
  reportOAuthCallback("abc_123", false, undefined, {
    ...detail,
    illustration: () => null,
  } as typeof detail);
  const error: unknown = await failed.catch((e: unknown) => e);
  expect(error).toMatchObject({ reason: "failed" });
  expect(oauthFailureDetail(error)).toEqual(detail);
  expect(oauthFailureDetail(new Error("other"))).toBeNull();
});

test("rejects non-http authorization URLs and URLs without state", async () => {
  const { popup } = openPopup();
  await expect(
    launchOAuth(async () => "javascript:alert(1)")
  ).rejects.toMatchObject({ reason: "request_failed" });
  await expect(
    launchOAuth(async () => "https://provider.example/authorize")
  ).rejects.toMatchObject({ reason: "request_failed" });
  expect(popup.location.href).toBe("about:blank");
});

test("cancels on abort and times out", async () => {
  jest.useFakeTimers();
  const { popup } = openPopup();
  const controller = new AbortController();
  const cancelled = launchOAuth(async () => authUrl, {
    signal: controller.signal,
  });
  controller.abort();
  await expect(cancelled).rejects.toMatchObject({ reason: "cancelled" });

  const timedOut = launchOAuth(() => new Promise(() => {}));
  jest.advanceTimersByTime(10 * 60 * 1000);
  await expect(timedOut).rejects.toMatchObject({ reason: "timed_out" });
  expect(popup.close).toHaveBeenCalledTimes(2);
  expect(jest.getTimerCount()).toBe(0);
});

test("desktop opens the system browser with a marked state", async () => {
  const invoke = jest.fn().mockResolvedValue(undefined);
  window.__TAURI_INTERNALS__ = { invoke };
  window.__ONYX_DESKTOP__ = { oauthInBrowser: true };
  const open = jest.spyOn(window, "open");
  const promise = launchOAuth(async () => authUrl);
  await flush();
  expect(open).not.toHaveBeenCalled();
  expect(invoke).toHaveBeenCalledWith("plugin:shell|open", {
    path: "https://provider.example/authorize?client_id=c&state=abc_123.desktop",
  });
  notifyOAuthComplete("abc_123");
  await promise;
});

/** The bridge as the native app's `handoff_script` defines it. */
function defineNativeBridge() {
  window.__TAURI_INTERNALS__ = { invoke: jest.fn() };
  Object.defineProperty(window, "__ONYX_DESKTOP__", {
    configurable: true,
    value: Object.defineProperties(
      {},
      { handoffToken: { value: "token" }, oauthHandoff: { value: true } }
    ),
  });
}

test.each([
  "https://provider.example",
  // Behind a proxy, a provider can share this origin.
  window.location.origin,
])(
  "the native desktop app opens %s in the browser and takes the callback back",
  async (provider) => {
    defineNativeBridge();
    const open = jest.spyOn(window, "open");
    const promise = launchOAuth(
      async () => `${provider}/authorize?state=abc_123`
    );
    await flush();
    expect(open).not.toHaveBeenCalled();
    expect(window.__TAURI_INTERNALS__?.invoke).not.toHaveBeenCalled();
    const handoff = new URL(jest.mocked(loadPage).mock.lastCall?.[0] ?? "");
    expect(handoff.pathname).toBe("/__desktop/open");
    expect(handoff.searchParams.get("url")).toBe(
      `${provider}/authorize?state=abc_123.desktop`
    );
    const callback = `${window.location.origin}/mcp/oauth/callback?code=c1&state=abc_123`;
    expect(window.__ONYX_DESKTOP__?.claimOAuthCallback?.(callback)).toBe(true);
    expect(document.querySelector("iframe")?.src).toBe(callback);
    notifyOAuthComplete("abc_123");
    await promise;
  }
);

test("the native desktop app hands a sign-in to the browser as the provider wrote it", () => {
  defineNativeBridge();
  const url =
    "https://provider.example/authorize?scope=a%20b&state=s%2B1&prompt=consent";
  expect(handOffSignIn(url)).toBe(true);
  const handoff = new URL(jest.mocked(loadPage).mock.lastCall?.[0] ?? "");
  expect(handoff.searchParams.get("url")).toBe(
    "https://provider.example/authorize?scope=a%20b&state=s%2B1.desktop&prompt=consent"
  );
});

test("a sign-in stays with the caller outside the native app or without a state", () => {
  jest.mocked(loadPage).mockClear();
  expect(handOffSignIn(authUrl)).toBe(false);
  defineNativeBridge();
  expect(handOffSignIn("https://provider.example/authorize")).toBe(false);
  expect(loadPage).not.toHaveBeenCalled();
});

test("the native desktop app reports a browser that did not open", async () => {
  defineNativeBridge();
  const promise = launchOAuth(async () => authUrl);
  await flush();
  window.dispatchEvent(new Event("onyx:open-failed"));
  await expect(promise).rejects.toMatchObject({ reason: "request_failed" });
});

test("desktop completes a claimed callback in a hidden frame of the waiting page", async () => {
  window.__TAURI_INTERNALS__ = {
    invoke: jest.fn().mockResolvedValue(undefined),
  };
  window.__ONYX_DESKTOP__ = { oauthInBrowser: true };
  const promise = launchOAuth(async () => authUrl);
  await flush();
  const claim = window.__ONYX_DESKTOP__?.claimOAuthCallback;
  const callback = `${window.location.origin}/mcp/oauth/callback?code=c1&state=abc_123`;
  expect(claim?.("https://evil.example/mcp/oauth/callback?state=abc_123")).toBe(
    false
  );
  expect(
    claim?.(`${window.location.origin}/mcp/oauth/callback?state=other`)
  ).toBe(false);
  expect(claim?.(callback)).toBe(true);
  const frame = document.querySelector("iframe");
  expect(frame?.hidden).toBe(true);
  expect(frame?.src).toBe(callback);
  expect(claim?.(callback)).toBe(false);
  notifyOAuthComplete("abc_123");
  await promise;
  expect(document.querySelector("iframe")).toBeNull();
  expect(claim?.(callback)).toBe(false);
});

test("a claimed desktop callback that fails or never reports rejects", async () => {
  jest.useFakeTimers();
  window.__TAURI_INTERNALS__ = {
    invoke: jest.fn().mockResolvedValue(undefined),
  };
  window.__ONYX_DESKTOP__ = { oauthInBrowser: true };
  const callback = `${window.location.origin}/mcp/oauth/callback?state=abc_123`;

  const failed = launchOAuth(async () => authUrl);
  await flush();
  window.__ONYX_DESKTOP__?.claimOAuthCallback?.(callback);
  notifyOAuthComplete("abc_123", false);
  await expect(failed).rejects.toMatchObject({ reason: "failed" });

  const silent = launchOAuth(async () => authUrl);
  await flush();
  window.__ONYX_DESKTOP__?.claimOAuthCallback?.(callback);
  jest.advanceTimersByTime(60 * 1000);
  await expect(silent).rejects.toMatchObject({ reason: "failed" });
  expect(document.querySelector("iframe")).toBeNull();
  expect(jest.getTimerCount()).toBe(0);
});

test("older desktop builds without the flag keep the in-app tab", async () => {
  window.__TAURI_INTERNALS__ = { invoke: jest.fn() };
  const { popup } = openPopup();
  const promise = launchOAuth(async () => authUrl);
  await flush();
  expect(popup.location.href).toBe(authUrl);
  notifyOAuthComplete("abc_123");
  await promise;
});

test("desktop callbacks are recognised only on allowlisted paths", () => {
  expect(isDesktopOAuthCallback("/mcp/oauth/callback", "s.desktop")).toBe(true);
  expect(
    isDesktopOAuthCallback(
      "/admin/connectors/google_drive/oauth/callback",
      "s.desktop"
    )
  ).toBe(true);
  expect(
    isDesktopOAuthCallback("/admin/connectors/gmail/auth/callback", "s.desktop")
  ).toBe(true);
  expect(
    isDesktopOAuthCallback("/connector/oauth/callback/slack", "s.desktop")
  ).toBe(true);
  expect(isDesktopOAuthCallback("/mcp/oauth/callback", "s")).toBe(false);
  expect(isDesktopOAuthCallback("/mcp/oauth/callback", null)).toBe(false);
  expect(isDesktopOAuthCallback("/admin/users", "s.desktop")).toBe(false);
  expect(
    isDesktopOAuthCallback("/admin/connectors/../oauth/callback", "s.desktop")
  ).toBe(false);
});

test("only a tab that launchOAuth opened closes itself", () => {
  const close = jest.spyOn(window, "close").mockImplementation(() => {});
  expect(reportOAuthCallback("abc_123", true)).toBe(false);
  window.sessionStorage.setItem("onyx:oauth-launch", "other");
  expect(reportOAuthCallback("abc_123", true)).toBe(false);
  window.sessionStorage.setItem("onyx:oauth-launch", "abc_123");
  expect(reportOAuthCallback("abc_123.desktop", true)).toBe(true);
  expect(window.sessionStorage.getItem("onyx:oauth-launch")).toBeNull();
  expect(close).toHaveBeenCalledTimes(1);
  window.__ONYX_DESKTOP__ = { oauthCallbackWindow: true };
  expect(reportOAuthCallback("abc_123", true)).toBe(true);
  expect(reportOAuthCallback("abc_123", false)).toBe(false);
});

test("desktop state helpers", () => {
  expect(stripDesktopOAuthState("abc.desktop")).toBe("abc");
  expect(stripDesktopOAuthState("abc")).toBe("abc");
  const callback = new URL(
    "https://onyx.example/mcp/oauth/callback?code=x&state=abc.desktop"
  );
  const returnUrl = new URL(desktopOAuthReturnUrl(callback));
  expect(returnUrl.protocol).toBe("onyx:");
  expect(returnUrl.searchParams.get("origin")).toBe("https://onyx.example");
  expect(returnUrl.searchParams.get("path")).toBe(
    "/mcp/oauth/callback?code=x&state=abc.desktop"
  );
});

test("a failed sign-in request shows the server's detail, never the raw error", () => {
  expect(
    oauthFailureMessage(
      new FetchError("Failed to fetch", 400, { detail: "No client." }),
      "Could not connect."
    )
  ).toBe("No client.");
  expect(
    oauthFailureMessage(
      new FetchError("Bad Request", 500, null),
      "Could not connect."
    )
  ).toBe("Could not connect.");
  expect(oauthFailureMessage(new Error("boom"), "Could not connect.")).toBe(
    "Could not connect."
  );
});
