import { act, renderHook } from "@tests/setup/test-utils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { useWindowPlaces } from "@/lib/sidebar/hooks";
import { clearWindowPlaces, getWindowPlaces } from "@/lib/sidebar/windowPlaces";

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

beforeEach(() => {
  clearWindowPlaces();
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: null });
});

test("the page shown is its window's place", () => {
  at("/app/customize/plugins");
  renderHook(() => useWindowPlaces());
  expect(getWindowPlaces().customize).toBe("/app/customize/plugins");
});

test("a chat stops being a place once it turns incognito", () => {
  at("/app?chatId=private");
  renderHook(() => useWindowPlaces());
  expect(getWindowPlaces().chat).toBe("/app?chatId=private");

  act(() => {
    useChatSessionStore.getState().createSession("private", {
      incognito: true,
    });
  });
  // No place: the Chats tab opens its home, a new session.
  expect(getWindowPlaces().chat).toBeUndefined();
});

test("a shared chat is not the user's place in Chats", () => {
  at("/app?chatId=own");
  const view = renderHook(() => useWindowPlaces());
  at("/app/shared/someone-elses");
  view.rerender();
  expect(getWindowPlaces().chat).toBe("/app?chatId=own");
});
