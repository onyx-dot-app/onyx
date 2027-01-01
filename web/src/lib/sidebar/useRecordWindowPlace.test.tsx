import { act, renderHook, waitFor } from "@tests/setup/test-utils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { useRailLink, useRecordWindowPlace } from "@/lib/sidebar/hooks";
import {
  clearWindowPlaces,
  getWindowPlaces,
  rememberWindowPlace,
} from "@/lib/sidebar/windowPlaces";

let mockPathname = "/app";
let mockSearch = new URLSearchParams();

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
  useSearchParams: () => mockSearch,
}));

function at(url: string) {
  const [pathname, search = ""] = url.split("?");
  mockPathname = pathname!;
  mockSearch = new URLSearchParams(search);
}

// The scheduled run of each chat; a chat with none is not a run.
let mockRuns: Record<string, { task_id: string }> = {};

beforeEach(() => {
  clearWindowPlaces();
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
  mockRuns = {};
  jest.spyOn(global, "fetch").mockImplementation(async (input) => {
    const chatId = /chat-sessions\/([^/]+)\/run/.exec(String(input))?.[1];
    return new Response(
      JSON.stringify(chatId ? (mockRuns[chatId] ?? null) : null)
    );
  });
});

afterEach(() => jest.restoreAllMocks());

function loadChat(chatId: string, incognito: boolean) {
  act(() => {
    useChatSessionStore.getState().createSession(chatId, { incognito });
  });
}

test("the page shown is its window's place", () => {
  at("/app/customize/plugins");
  renderHook(() => useRecordWindowPlace());
  expect(getWindowPlaces().customize).toBe("/app/customize/plugins");
});

test("a place drops the one-shot prompt that opened the page", () => {
  at("/app?agentId=7&user-prompt=hello&submit-on-load=true&skills=a");
  renderHook(() => useRecordWindowPlace());
  expect(getWindowPlaces().chat).toBe("/app?agentId=7");
});

test("a chat becomes the Chats place once it loads as not incognito", async () => {
  at("/app?chatId=own");
  renderHook(() => useRecordWindowPlace());
  loadChat("own", false);
  await waitFor(() => expect(getWindowPlaces().chat).toBe("/app?chatId=own"));
});

test("an incognito chat leaves the Chats place as it was", async () => {
  rememberWindowPlace("chat", "/app?chatId=own");
  at("/app?chatId=private");
  renderHook(() => useRecordWindowPlace());
  // The run lookup ends before the chat's load says it is incognito.
  await act(async () => {});
  expect(getWindowPlaces().chat).toBe("/app?chatId=own");

  loadChat("private", true);
  expect(getWindowPlaces().chat).toBe("/app?chatId=own");
});

test("a run's chat opened by a plain link leaves the Chats place as it was", async () => {
  rememberWindowPlace("chat", "/app?chatId=own");
  mockRuns = { run: { task_id: "task" } };
  at("/app?chatId=run");
  renderHook(() => useRecordWindowPlace());
  loadChat("run", false);
  await waitFor(() =>
    expect(getWindowPlaces().scheduled).toBe("/app?chatId=run")
  );
  expect(getWindowPlaces().chat).toBe("/app?chatId=own");
});

test("a shared chat is not the user's place in Chats", () => {
  rememberWindowPlace("chat", "/app?chatId=own");
  at("/app?sharedChatId=someone-elses");
  renderHook(() => useRecordWindowPlace());
  expect(getWindowPlaces().chat).toBe("/app?chatId=own");
});

test("a page without the rail records no place", () => {
  at("/auth/login");
  renderHook(() => useRailLink());
  expect(getWindowPlaces().chat).toBeUndefined();
});

test("the rail, still mounted on the sign-in page, records no place", () => {
  at("/auth/login?next=%2Fapp%2Fsettings%2Faccount&autoRedirectToSso=false");
  renderHook(() => useRecordWindowPlace());
  expect(getWindowPlaces().chat).toBeUndefined();
});

test("a stored sign-in page sends the Chats tab home", () => {
  at("/app/settings/account");
  rememberWindowPlace("chat", "/auth/login?next=%2Fapp%2Fsettings%2Faccount");
  const view = renderHook(() => useRailLink());
  expect(view.result.current("chat").href).toBe("/app");
});

test("a place that is not a page of this app sends the tab home", () => {
  at("/app/customize/plugins");
  // A stored place this app never writes, e.g. edited by hand.
  rememberWindowPlace("settings", "//evil.example/app");
  const view = renderHook(() => useRailLink());
  expect(view.result.current("settings").href).toBe("/app/settings/account");
});

test("Customize links directly to Skills until the user visits another tab", () => {
  at("/app");
  const { result } = renderHook(() => useRailLink());
  expect(result.current("customize").href).toBe("/app/customize/skills");
  act(() => rememberWindowPlace("customize", "/app/customize/plugins"));
  expect(result.current("customize").href).toBe("/app/customize/plugins");
});
