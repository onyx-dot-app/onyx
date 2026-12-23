import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@tests/setup/test-utils";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";

let mockPathname = "/app";
let mockParams = new URLSearchParams();
const mockRouter = { push: jest.fn(), replace: jest.fn() };

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
  useSearchParams: () => mockParams,
  useRouter: () => mockRouter,
}));

beforeEach(() => {
  mockPathname = "/app";
  mockParams = new URLSearchParams();
});

test.each(["/app/customize", "/app/customize/skills/7"])(
  "recognizes %s without highlighting New chat",
  (pathname) => {
    mockPathname = pathname;
    mockParams = new URLSearchParams("chatId=existing-chat");
    const { result } = renderHook(() => useAppPosition());
    expect(result.current.isCustomize()).toBe(true);
    expect(result.current.isNewSession()).toBe(false);
    expect(result.current.isChat()).toBe(false);
    expect(result.current.href()).toBe("/app/customize");
  }
);

test.each(["/app/automations", "/app/automations/task-1/edit"])(
  "recognizes %s as Scheduled Tasks",
  (pathname) => {
    mockPathname = pathname;
    const { result } = renderHook(() => useAppPosition());
    expect(result.current.isNewSession()).toBe(false);
    expect(result.current.href()).toBe("/app/automations");
  }
);

test.each(["/app/library", "/app/library/folders/folder-1"])(
  "recognizes %s as the Library",
  (pathname) => {
    mockPathname = pathname;
    const { result } = renderHook(() => useAppPosition());
    expect(result.current.isNewSession()).toBe(false);
    expect(result.current.href()).toBe("/app/library");
  }
);

test("keeps conversation routing separate from Customize", () => {
  mockParams = new URLSearchParams("chatId=existing-chat");
  const { result } = renderHook(() => useAppPosition());
  expect(result.current.isCustomize()).toBe(false);
  expect(result.current.chat()).toBe("existing-chat");
  expect(result.current.href()).toBe("/app?chatId=existing-chat");
});

test("a shared chat is its own position, not the user's chat", () => {
  mockParams = new URLSearchParams("sharedChatId=someone-elses");
  const { result } = renderHook(() => useAppPosition());
  expect(result.current.isSharedChat()).toBe(true);
  expect(result.current.chat()).toBeNull();
  expect(result.current.href()).toBe("/app?sharedChatId=someone-elses");
});

describe("going to a new session while a sent chat's URL is not rendered yet", () => {
  // A send from a new session makes its chat current and writes its URL; the
  // page still renders the new session until that URL lands.
  beforeEach(() => {
    window.history.replaceState(null, "", "/app?chatId=sent-chat");
    useChatSessionStore.getState().setCurrentSession("sent-chat");
  });
  afterEach(() => {
    useChatSessionStore.setState({
      sessions: new Map(),
      currentSessionId: null,
    });
    window.history.replaceState(null, "", "/");
  });

  test("openNewSession clears the sent chat", () => {
    const { result } = renderHook(() => useAppPosition());
    result.current.openNewSession();
    expect(useChatSessionStore.getState().currentSessionId).toBeNull();
    expect(window.location.search).toBe("");
  });

  test("a click on the new-session link clears the sent chat", () => {
    const { result } = renderHook(() => useAppPosition());
    render(<a {...result.current.linkToNewSession()}>New Session</a>);
    fireEvent.click(screen.getByText("New Session"));
    expect(useChatSessionStore.getState().currentSessionId).toBeNull();
  });

  test("a new-session link with a prompt also clears the sent chat", () => {
    const { result } = renderHook(() => useAppPosition());
    const link = result.current.linkToNewSession("Make a one-page PDF.");
    render(<a {...link}>Make a file</a>);

    expect(link.href).toBe("/app?user-prompt=Make+a+one-page+PDF.");
    fireEvent.click(screen.getByText("Make a file"));
    expect(useChatSessionStore.getState().currentSessionId).toBeNull();
  });

  test("a new-session link can open a file in the panel", () => {
    const { result } = renderHook(() => useAppPosition());
    expect(result.current.linkToNewSession(undefined, "art-1").href).toBe(
      "/app?artifactId=art-1"
    );
    expect(result.current.linkToNewSession("Summarize it", "art-1").href).toBe(
      "/app?user-prompt=Summarize+it&artifactId=art-1"
    );
  });

  test("a chat link can open one of its files in the panel", () => {
    const { result } = renderHook(() => useAppPosition());
    expect(result.current.linkToChat("chat-1", "art-1").href).toBe(
      "/app?chatId=chat-1&artifactId=art-1"
    );
  });

  test("leaves a rendered chat to the page", () => {
    mockParams = new URLSearchParams("chatId=sent-chat");
    const { result } = renderHook(() => useAppPosition());
    act(() => result.current.openNewSession());
    expect(useChatSessionStore.getState().currentSessionId).toBe("sent-chat");
  });
});
